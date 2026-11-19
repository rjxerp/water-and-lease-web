"""查询与批量执行（从 db_utils.py 拆出，2026-11-17）。

本模块提供 `QueryMixin`，由 `db_utils.py` 的 `DatabaseUtils` 继承。

**职责**：普通查询（自动套金额/日期换算层）与批量插入更新。
这是全项目调用量最大的两个方法（execute_query 95 处 / execute_batch 若干），
改动回归面最大，故单独成文件便于专项验证。

**红线**：
  - 金额/日期换算**必须**走 MoneyCursor / `_check_money_migrated`；
  - ⚠️ `MONEY_COLUMNS` 以**分**存库，`MoneyCursor` 只换算普通 SELECT 列 ——
    **禁止**在此类里写 `SUM(deposit)` 之类聚合列（不触发 /100，会把分当元）；
  - 方法体**原样搬运**，不改逻辑。
"""

from db_money_layer import (MoneyCursor, _convert_write_params, _money_param_indices, _validate_write_params)

import os
import sqlite3
import time
import traceback

from logger_module import (log_debug, log_error, log_info, log_warning)


class QueryMixin:
    """本 mixin 的方法体自 db_utils.py 原样搬运，未改逻辑。

    由 DatabaseUtils 继承后，调用路径与拆分前完全一致。
"""

    @staticmethod
    def execute_query(conn, query, params=None, timeout=None, max_retries=3):
        """
        执行SQL查询，提供完善的异常处理、参数验证、超时支持、智能重试和性能监控
        
        增强功能：
        - 全面的参数验证和连接状态检查
        - 针对临时性错误的智能重试机制
        - 详细的执行状态和性能监控
        - 完善的资源管理和清理
        - 支持命名参数和位置参数
        - 灵活的超时设置和恢复
        
        Args:
            conn: 数据库连接对象
            query (str): SQL查询语句
            params (tuple/list/dict, optional): 查询参数，默认为None
            timeout (float, optional): 查询超时时间（秒），默认为None（无超时）
            max_retries (int, optional): 最大重试次数，默认为3
            
        Returns:
            cursor: 查询游标对象，如果发生错误则返回None
        """
        # 记录执行开始时间
        # 延迟导入：避免与 db_utils 的循环依赖（mixin 无法在模块级 import db_utils —— 此时 DatabaseUtils 类尚未定义）。
        from db_utils import DatabaseUtils
        start_time = time.time()
        
        # 参数验证
        if not conn:
            log_error("execute_query: 数据库连接为空，无法执行查询")
            return None
        
        if not query or not isinstance(query, str):
            log_error("execute_query: 查询语句无效")
            return None
        
        # 检查连接状态
        try:
            # 验证连接是否仍然有效
            test_cursor = conn.cursor()
            test_cursor.execute("SELECT 1")
            test_cursor.fetchone()  # 确保查询执行完成
            test_cursor.close()
        except sqlite3.ProgrammingError as prog_error:
            log_error(f"execute_query: 连接验证时发生编程错误: {str(prog_error)}")
            return None
        except sqlite3.OperationalError as op_error:
            if 'closed' in str(op_error).lower():
                log_error("execute_query: 连接已关闭")
            else:
                log_error(f"execute_query: 连接验证时发生操作错误: {str(op_error)}")
            return None
        except Exception as conn_error:
            log_error(f"execute_query: 连接已失效或不可用: {str(conn_error)}")
            return None
        
        # 设置查询超时（如果提供）
        old_timeout = None
        if timeout is not None:
            try:
                # 保存旧的超时设置
                old_timeout = conn.execute("PRAGMA busy_timeout").fetchone()[0]
                # 设置新的超时值（毫秒）
                conn.execute(f"PRAGMA busy_timeout = {int(timeout * 1000)}")
            except Exception as timeout_error:
                log_warning(f"execute_query: 无法设置查询超时: {str(timeout_error)}")
                # 超时设置失败不阻止查询执行
        
        retry_count = 0
        last_error = None
        query_type = "未知"
        
        # 金额写参数转换（元→分），循环外执行一次避免重试时二次转换
        # 仅当数据库已执行金额迁移（schema_meta 标记）时启用，未迁移库保持原行为
        converted_params = None
        if DatabaseUtils._check_money_migrated(conn):
            converted_params = _convert_write_params(query, params)
        # 写路径参数校验（P2：金额拒绝负数、日期校验 YYYY-MM-DD，防非法输入写入）
        _validate_write_params(query, converted_params if converted_params is not None else params)
        
        # 提取查询类型（用于日志记录）
        try:
            query_type = query.strip().upper().split()[0] if query.strip() else "未知"
        except Exception:
            query_type = "未知"
        
        while retry_count <= max_retries:
            cursor = None
            query_success = False
            try:
                # 记录查询信息（不记录敏感参数）
                log_debug(f"execute_query: 执行SQL查询: {query_type} (尝试: {retry_count+1}/{max_retries+1})")
                
                # 参数验证和预处理
                if params:
                    # 参数类型验证
                    if not isinstance(params, (tuple, list, dict)):
                        log_error("execute_query: 参数类型无效，必须是元组、列表或字典")
                        # 恢复超时设置
                        if old_timeout is not None:
                            try:
                                conn.execute(f"PRAGMA busy_timeout = {old_timeout}")
                            except Exception as restore_error:
                                log_warning(f"execute_query: 无法恢复原始超时设置: {str(restore_error)}")
                        return None
                    
                    # 对于字典类型参数，进行键名验证
                    if isinstance(params, dict):
                        for key in params.keys():
                            if not isinstance(key, str) or not key.isalnum() and ':' not in key:
                                log_error(f"execute_query: 无效的命名参数键: {key}")
                                # 恢复超时设置
                                if old_timeout is not None:
                                    try:
                                        conn.execute(f"PRAGMA busy_timeout = {old_timeout}")
                                    except Exception as restore_error:
                                        log_warning(f"execute_query: 无法恢复原始超时设置: {str(restore_error)}")
                                return None
                
                # 执行查询
                cursor = conn.cursor()
                
                if params:
                    try:
                        cursor.execute(query, converted_params if converted_params is not None else params)
                    except sqlite3.ProgrammingError as e:
                        # 参数错误，不需要重试
                        error_msg = f"SQL编程错误: {query[:100]}... {str(e)}"
                        log_error(f"execute_query: {error_msg}")
                        if cursor:
                            try:
                                cursor.close()
                            except Exception as e:
                                log_debug(f"execute_query: 释放游标失败（不影响重试）: {e}")
                        # 恢复超时设置
                        if old_timeout is not None:
                            try:
                                conn.execute(f"PRAGMA busy_timeout = {old_timeout}")
                            except Exception as restore_error:
                                log_warning(f"execute_query: 无法恢复原始超时设置: {str(restore_error)}")
                        return None
                else:
                    cursor.execute(query)
                
                if old_timeout is not None:
                    try:
                        conn.execute(f"PRAGMA busy_timeout = {old_timeout}")
                    except Exception as restore_error:
                        log_warning(f"execute_query: 无法恢复原始超时设置: {str(restore_error)}")
                
                # 记录总执行时间
                total_time = time.time() - start_time
                log_debug(f"execute_query: 查询执行成功，总耗时: {total_time:.3f} 秒")
                query_success = True
                
                # 仅迁移库启用金额读转换（分→元）；按 (表, 列) 判定
                if DatabaseUtils._check_money_migrated(conn):
                    return MoneyCursor(cursor, conn=conn, query=query)
                return cursor
                
            except sqlite3.OperationalError as e:
                # 操作错误，可能是临时锁定等问题，尝试重试
                error_msg = str(e).lower()
                last_error = f"操作错误: {str(e)}"
                log_error(f"execute_query: {last_error}")
                
                # 检查是否是可重试的错误
                if any(keyword in error_msg for keyword in 
                       ['locked', 'busy', 'timeout', 'deadlock', 'database is locked']):
                    retry_count += 1
                    if retry_count <= max_retries:
                        wait_time = 0.5 * (1 + retry_count)  # 递增等待时间，从1秒开始
                        log_info(f"execute_query: 查询遇到临时性错误，{wait_time:.1f}秒后重试 ({retry_count}/{max_retries})")
                        # 释放资源
                        if cursor:
                            try:
                                cursor.close()
                            except Exception as e:
                                log_debug(f"execute_query: 释放游标失败（不影响重试）: {e}")
                        time.sleep(wait_time)
                        continue
                    else:
                        last_error += " (已达到最大重试次数)"
                break
                
            except sqlite3.IntegrityError as e:
                # 完整性错误，通常不可重试
                last_error = f"数据完整性错误: {str(e)}"
                log_error(f"execute_query: {last_error}")
                break
                
            except sqlite3.ProgrammingError as e:
                # 编程错误，如SQL语法错误
                last_error = f"SQL错误: {str(e)}"
                log_error(f"execute_query: {last_error}")
                break
                
            except sqlite3.DatabaseError as e:
                # 数据库错误，可能是连接问题
                last_error = f"数据库错误: {str(e)}"
                log_error(f"execute_query: {last_error}")
                # 检查是否可以重试
                error_msg = str(e).lower()
                if any(keyword in error_msg for keyword in 
                       ['connection', 'timeout', 'locked']):
                    retry_count += 1
                    if retry_count <= max_retries:
                        wait_time = 0.5 * (1 + retry_count)  # 递增等待时间
                        log_info(f"execute_query: 数据库错误，可能是连接问题，{wait_time:.1f}秒后重试 ({retry_count}/{max_retries})")
                        # 释放资源
                        if cursor:
                            try:
                                cursor.close()
                            except Exception as e:
                                log_debug(f"execute_query: 释放游标失败（不影响重试）: {e}")
                        time.sleep(wait_time)
                        continue
                    else:
                        last_error += " (已达到最大重试次数)"
                break
                
            except Exception as e:
                # 其他未知错误
                last_error = f"未知错误: {str(e)}"
                log_error(f"execute_query: {last_error}")
                break
            finally:
                # 仅在执行失败时关闭游标；成功时游标由调用方负责关闭与消费
                if cursor is not None and not query_success:
                    try:
                        cursor.close()
                    except Exception as e:
                        log_debug(f"execute_query: 失败路径释放游标失败: {e}")
        
        # 发生错误时尝试回滚
        try:
            conn.rollback()
            log_info("execute_query: 查询失败后执行回滚")
        except sqlite3.ProgrammingError as e:
            # 事务已在别处结束，无需回滚 —— 属预期，记 debug。
            log_debug(f"execute_query: 回滚跳过（事务已结束）: {e}")
        except sqlite3.OperationalError as op_error:
            if 'closed' in str(op_error).lower():
                pass
            else:
                  log_error(f"回滚事务时发生操作错误: {str(op_error)}")
        except Exception as rollback_error:
            log_error(f"execute_query: 回滚事务失败: {str(rollback_error)}")
        
        # 恢复超时设置（如果有错误发生）
        if old_timeout is not None:
            try:
                conn.execute(f"PRAGMA busy_timeout = {old_timeout}")
            except Exception as e:
                # 超时设置没恢复会影响该连接后续所有语句的行为，必须留痕。
                log_warning(f"execute_query: 恢复 busy_timeout={old_timeout} 失败: {e}")
        
        # 记录总执行时间和失败信息
        total_time = time.time() - start_time
        log_error(f"execute_query: 查询执行失败，所有重试均失败: {last_error}，总耗时: {total_time:.3f} 秒")
        return None

    @staticmethod
    def execute_batch(conn, query, params_list, batch_size=None, timeout=None, max_retries=3):
        """
        批量执行SQL语句，支持分批处理、事务管理、重试机制和错误处理
        
        增强功能：
        - 分批处理大数据量，防止内存溢出
        - 智能重试机制，针对临时性错误进行重试
        - 详细的执行状态日志和性能监控
        - 完善的事务管理和资源释放
        - 支持命名参数和位置参数
        - 灵活的超时设置和恢复
        
        Args:
            conn: 数据库连接对象
            query (str): SQL查询语句
            params_list (list): 参数列表，每个元素是一个元组/列表/字典
            batch_size (int, optional): 每批处理的记录数，默认None（自动调整）
            timeout (float, optional): 查询超时时间（秒），默认为None（无超时）
            max_retries (int, optional): 最大重试次数，默认为3
            
        Returns:
            tuple: (是否成功, 处理记录数)
        """
        # 参数验证
        # 延迟导入：避免与 db_utils 的循环依赖（mixin 无法在模块级 import db_utils —— 此时 DatabaseUtils 类尚未定义）。
        from db_utils import DatabaseUtils
        if not conn:
            log_error("execute_batch: 数据库连接为空，无法执行批量查询")
            return False, 0
        
        if not query or not isinstance(query, str):
            log_error("execute_batch: 查询语句无效")
            return False, 0
        
        if params_list is None:
            log_error("execute_batch: 参数列表不能为空")
            return False, 0
        
        if not isinstance(params_list, list):
            log_error("execute_batch: 参数列表必须是列表类型")
            return False, 0
        
        # 空列表的快速处理
        if not params_list:
            log_info("execute_batch: 参数列表为空，无需执行操作")
            return True, 0
        
        # 检查连接状态
        try:
            # 验证连接是否仍然有效
            test_cursor = conn.cursor()
            test_cursor.execute("SELECT 1")
            test_cursor.fetchone()  # 确保查询执行完成
            test_cursor.close()
        except sqlite3.ProgrammingError as prog_error:
            log_error(f"execute_batch: 连接验证时发生编程错误: {str(prog_error)}")
            return False, 0
        except sqlite3.OperationalError as op_error:
            if 'closed' in str(op_error).lower():
                log_error("execute_batch: 连接已关闭")
                return False, 0
            else:
                log_error(f"execute_batch: 连接验证时发生操作错误: {str(op_error)}")
                return False, 0
        except sqlite3.DatabaseError as db_error:
            log_error(f"execute_batch: 连接验证时发生数据库错误: {str(db_error)}")
            return False, 0
        except Exception as conn_error:
            log_error(f"execute_batch: 连接已失效或不可用: {str(conn_error)}")
            return False, 0
        
        # 数据验证与预处理
        validated_params = []
        invalid_count = 0
        
        for i, params in enumerate(params_list):
            if params is None:
                invalid_count += 1
                continue  # 跳过None参数
            
            # 验证和转换参数格式
            try:
                if isinstance(params, (list, tuple)):
                    # 检查是否包含None值（根据SQLite规则处理）
                    if any(item is None for item in params):
                        # 允许None值，会自动转换为NULL
                        pass
                    validated_params.append(params)
                elif isinstance(params, dict):
                    # 支持命名参数，验证键名格式
                    for key in params.keys():
                        if not isinstance(key, str) or not key.isalnum() and ':' not in key:
                            raise ValueError(f"无效的命名参数键: {key}")
                    validated_params.append(params)
                else:validated_params.append((params,))
            except Exception as val_error:
                log_warning(f"execute_batch: 参数{i+1}验证失败，跳过: {str(val_error)}")
                invalid_count += 1
        
        # 金额写参数转换（元→分），仅对金额表 INSERT/UPDATE 生效且数据库已迁移
        money_indices = None
        if DatabaseUtils._check_money_migrated(conn):
            money_indices = _money_param_indices(query)
        if money_indices:
            converted = []
            for p in validated_params:
                if isinstance(p, (tuple, list)):
                    lst = list(p)
                    for i in money_indices:
                        if i < len(lst) and lst[i] is not None and isinstance(lst[i], (int, float)):
                            try:
                                lst[i] = int(round(float(lst[i]) * 100))
                            except (ValueError, TypeError) as e:
                                log_debug(f"execute_batch 金额列分转换失败，按原值处理: {lst[i]!r} ({e})")
                    converted.append(tuple(lst) if isinstance(p, tuple) else lst)
                else:
                    converted.append(p)
            validated_params = converted
        
        # 写路径参数校验（P2：金额拒绝负数、日期校验 YYYY-MM-DD）
        # 非法参数整条跳过并计数，避免坏数据入库
        batch_invalid = 0
        final_params = []
        for p in validated_params:
            try:
                _validate_write_params(query, p)
                final_params.append(p)
            except ValueError as ve:
                batch_invalid += 1
                log_warning(f"execute_batch: 跳过非法参数: {ve}")
        validated_params = final_params
        invalid_count += batch_invalid
        
        # 记录验证结果
        total_records = len(validated_params)
        log_info(f"execute_batch: 参数验证完成 - 有效: {total_records}, 无效: {invalid_count}, 原始总数: {len(params_list)}")
        
        # 如果所有参数都被跳过，直接返回成功
        if not validated_params:
            log_info("execute_batch: 所有参数均为无效，无需执行操作")
            return True, 0
        
        # 自动确定批处理大小（如果未指定）
        if batch_size is None:
            # 根据记录总数自动调整批处理大小
            if total_records < 100:
                batch_size = total_records  # 小批量一次性处理
            elif total_records < 1000:
                batch_size = 100  # 中批量
            else:
                batch_size = 500  # 大批量
            
            log_info(f"execute_batch: 自动设置批处理大小为 {batch_size}")
        elif not isinstance(batch_size, int) or batch_size <= 0:
            log_warning(f"execute_batch: 无效的批处理大小 {batch_size}，使用默认值 100")
            batch_size = 100
        
        # 设置查询超时（如果提供）
        old_timeout = None
        if timeout is not None:
            try:
                # 保存旧的超时设置
                old_timeout = conn.execute("PRAGMA busy_timeout").fetchone()[0]
                # 设置新的超时值（毫秒）
                conn.execute(f"PRAGMA busy_timeout = {int(timeout * 1000)}")
            except Exception as timeout_error:
                log_warning(f"execute_batch: 无法设置查询超时: {str(timeout_error)}")
                # 超时设置失败不阻止查询执行
        
        cursor = None
        processed_count = 0
        start_time = time.time()
        
        try:
            # 如果记录数小于批处理大小，一次性处理
            if total_records <= batch_size:
                log_info(f"execute_batch: 记录数 {total_records} 小于等于批处理大小 {batch_size}，采用一次性处理模式")
                
                # 开始事务
                conn.execute("BEGIN TRANSACTION")
                
                # 重试机制
                retry_count = 0
                while retry_count <= max_retries:
                    try:
                        cursor = conn.cursor()
                        cursor.executemany(query, validated_params)
                        conn.commit()
                        processed_count = total_records
                        log_info(f"execute_batch: 批量操作成功执行，处理 {processed_count} 条记录")
                        return True, processed_count
                    except sqlite3.OperationalError as op_error:
                        # 操作错误，可能是临时锁定等问题
                        error_msg = str(op_error).lower()
                        if any(keyword in error_msg for keyword in 
                              ['locked', 'busy', 'timeout', 'deadlock']):
                            # 可重试的错误
                            retry_count += 1
                            if retry_count <= max_retries:
                                wait_time = 0.5 * retry_count  # 递增等待时间
                                log_info(f"execute_batch: 查询遇到临时性错误，{wait_time}秒后重试 ({retry_count}/{max_retries})")
                                time.sleep(wait_time)
                                continue
                            else:
                                log_error(f"execute_batch: 达到最大重试次数，操作失败: {str(op_error)}")
                        else:
                            # 不可重试的操作错误
                            log_error(f"execute_batch: 操作错误（不可重试）: {str(op_error)}")
                        raise
                    except Exception:
                        # 其他错误，回滚并重新抛出
                        try:
                            conn.rollback()
                        except Exception as rollback_error:
                            log_error(f"execute_batch: 一次性处理模式下回滚失败: {str(rollback_error)}")
                        raise
            else:
                # 分批处理模式
                log_info(f"execute_batch: 使用分批处理模式，每批 {batch_size} 条记录，共 {total_records} 条记录")
                
                # 开始事务
                conn.execute("BEGIN TRANSACTION")
                
                # 分批处理循环
                for i in range(0, total_records, batch_size):
                    batch_params = validated_params[i:i+batch_size]
                    batch_num = i // batch_size + 1
                    batch_count = len(batch_params)
                    log_info(f"execute_batch: 执行批处理 {batch_num}/{(total_records + batch_size - 1) // batch_size}，{batch_count} 条记录")
                    
                    # 批处理重试机制
                    batch_retry_count = 0
                    while batch_retry_count <= max_retries:
                        try:
                            cursor = conn.cursor()
                            cursor.executemany(query, batch_params)
                            cursor.close()
                            cursor = None
                            processed_count += batch_count
                            
                            # 日志记录详细执行信息
                            elapsed = time.time() - start_time
                            rate = processed_count / elapsed if elapsed > 0 else 0
                            log_info(f"execute_batch: 批处理 {batch_num} 完成，累计成功 {processed_count}/{total_records} 条记录，处理速率: {rate:.1f} 条/秒")
                            
                            break  # 批处理成功，继续下一批
                        except sqlite3.OperationalError as op_error:
                            # 操作错误，可能是临时锁定等问题
                            error_msg = str(op_error).lower()
                            if any(keyword in error_msg for keyword in 
                                  ['locked', 'busy', 'timeout', 'deadlock']):
                                # 可重试的错误
                                batch_retry_count += 1
                                if batch_retry_count <= max_retries:
                                    wait_time = 0.5 * batch_retry_count  # 递增等待时间
                                    log_info(f"execute_batch: 批处理 {batch_num} 遇到临时性错误，{wait_time}秒后重试 ({batch_retry_count}/{max_retries})")
                                    time.sleep(wait_time)
                                    continue
                                else:
                                    log_error(f"execute_batch: 批处理 {batch_num} 达到最大重试次数，操作失败: {str(op_error)}")
                            else:
                                # 不可重试的操作错误
                                log_error(f"execute_batch: 批处理 {batch_num} 操作错误（不可重试）: {str(op_error)}")
                            conn.rollback()
                            raise
                        except Exception:
                            # 其他错误，回滚并重新抛出
                            try:
                                conn.rollback()
                            except Exception as rollback_error:
                                log_error(f"execute_batch: 批处理 {batch_num} 回滚失败: {str(rollback_error)}")
                            raise
                
                # 提交事务
                conn.commit()
                log_info(f"execute_batch: 所有批处理成功完成，共处理 {total_records} 条记录，耗时: {time.time() - start_time:.2f} 秒")
                return True, processed_count
                
        except sqlite3.ProgrammingError as e:
            # SQL语法或参数错误
            error_msg = f"SQL编程错误: {query[:100]}... {str(e)}"
            log_error(f"execute_batch: {error_msg}")
            try:
                conn.rollback()
                log_info("execute_batch: 编程错误后成功回滚事务")
            except sqlite3.ProgrammingError as e:
                # 回滚时事务已结束 —— 属预期分支，记 debug 便于解释"怎么没回滚"。
                log_debug(f"execute_batch: 回滚跳过（事务已结束）: {e}")
            except sqlite3.OperationalError as rollback_op_error:
                if 'closed' in str(rollback_op_error).lower():
                    pass
                else:
                    log_error(f"execute_batch: 回滚事务时发生操作错误: {str(rollback_op_error)}")
            except Exception as rollback_error:
                log_error(f"execute_batch: 回滚事务失败: {str(rollback_error)}")
            return False, processed_count
            
        except sqlite3.IntegrityError as e:
            # 数据完整性错误
            error_msg = f"数据完整性错误: {query[:100]}... {str(e)}"
            log_error(f"execute_batch: {error_msg}")
            try:
                conn.rollback()
                log_info("execute_batch: 完整性错误后成功回滚事务")
            except sqlite3.ProgrammingError as e:
                # 回滚时事务已结束 —— 属预期分支，记 debug 便于解释"怎么没回滚"。
                log_debug(f"execute_batch: 回滚跳过（事务已结束）: {e}")
            except sqlite3.OperationalError as rollback_op_error:
                if 'closed' in str(rollback_op_error).lower():
                    pass
                else:
                    log_error(f"execute_batch: 回滚事务时发生操作错误: {str(rollback_op_error)}")
            except Exception as rollback_error:
                log_error(f"execute_batch: 回滚事务失败: {str(rollback_error)}")
            return False, processed_count
            
        except sqlite3.OperationalError as e:
            # 操作错误
            error_msg = f"数据库操作错误: {query[:100]}... {str(e)}"
            log_error(f"execute_batch: {error_msg}")
            try:
                conn.rollback()
                log_info("execute_batch: 操作错误后成功回滚事务")
            except sqlite3.ProgrammingError as e:
                # 回滚时事务已结束 —— 属预期分支，记 debug 便于解释"怎么没回滚"。
                log_debug(f"execute_batch: 回滚跳过（事务已结束）: {e}")
            except sqlite3.OperationalError as rollback_op_error:
                if 'closed' in str(rollback_op_error).lower():
                    pass
                else:
                    log_error(f"execute_batch: 回滚事务时发生操作错误: {str(rollback_op_error)}")
            except Exception as rollback_error:
                log_error(f"execute_batch: 回滚事务失败: {str(rollback_error)}")
            return False, processed_count
            
        except sqlite3.DatabaseError as e:
            # 数据库错误
            error_msg = f"数据库错误: {query[:100]}... {str(e)}"
            log_error(f"execute_batch: {error_msg}")
            try:
                conn.rollback()
                log_info("execute_batch: 数据库错误后成功回滚事务")
            except sqlite3.ProgrammingError as e:
                # 回滚时事务已结束 —— 属预期分支，记 debug 便于解释"怎么没回滚"。
                log_debug(f"execute_batch: 回滚跳过（事务已结束）: {e}")
            except sqlite3.OperationalError as rollback_op_error:
                if 'closed' in str(rollback_op_error).lower():
                    pass
                else:
                    log_error(f"execute_batch: 回滚事务时发生操作错误: {str(rollback_op_error)}")
            except Exception as rollback_error:
                log_error(f"execute_batch: 回滚事务失败: {str(rollback_error)}")
            return False, processed_count
            
        except Exception as e:
            # 其他未知错误
            error_msg = f"批量查询执行失败: {query[:100]}... {str(e)}"
            log_error(f"execute_batch: {error_msg}")
            try:
                conn.rollback()
                log_info("execute_batch: 未知错误后成功回滚事务")
            except sqlite3.ProgrammingError as e:
                # 回滚时事务已结束 —— 属预期分支，记 debug 便于解释"怎么没回滚"。
                log_debug(f"execute_batch: 回滚跳过（事务已结束）: {e}")
            except sqlite3.OperationalError as rollback_op_error:
                if 'closed' in str(rollback_op_error).lower():
                    pass
                else:
                    log_error(f"execute_batch: 回滚事务时发生操作错误: {str(rollback_op_error)}")
            except Exception as rollback_error:
                log_error(f"execute_batch: 回滚事务失败: {str(rollback_error)}")
            return False, processed_count
            
        finally:
            # 关闭游标
            if cursor is not None:
                try:
                    cursor.close()
                except Exception as close_error:
                    log_warning(f"execute_batch: 关闭游标失败: {str(close_error)}")
            
            # 恢复超时设置（如果之前有设置）
            if old_timeout is not None:
                try:
                    conn.execute(f"PRAGMA busy_timeout = {old_timeout}")
                except Exception as restore_error:
                    log_warning(f"execute_batch: 无法恢复原始超时设置: {str(restore_error)}")
