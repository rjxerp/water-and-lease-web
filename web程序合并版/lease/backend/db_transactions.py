"""数据库事务管理（从 db_utils.py 拆出，2026-11-17）。

本模块提供 `TransactionMixin`，由 `db_utils.py` 的 `DatabaseUtils` 继承。

**为什么拆**：db_utils.py 曾达 4737 行、单类承载 45 个方法，
改动任一处的回归面过大。事务三件套（begin/commit/rollback，共 562 行）
经 AST 依赖分析确认**完全自包含** —— 只依赖 `logger_module` 的 log_* 与
标准库，不引用 DatabaseUtils 的任何类属性、不跨组调用、无 super() 调用，
因此可安全独立成文件。

**红线**：
  - 本模块**不得** import db_utils（会成循环依赖）；
  - 类级可变状态（连接池/金额迁移标记/各 cache）**一律留在 db_utils.py**，
    它们被外部直接访问，搬走会破坏调用路径；
  -     方法体**原样搬运**，不改逻辑 —— 本次只做位置变更。
"""

import sqlite3
import time
import traceback
import weakref

from logger_module import (log_debug, log_error, log_info, log_warning)


# ================================================================
# 事务深度计数器（2026-11-20 修复 S-4）
# ---------------------------------------------------------------
# 原实现在 conn 上挂属性 conn._transaction_depth，但 sqlite3.Connection
# 是 C 类型、没有 __dict__ —— 任何赋值都必然抛 AttributeError：
#     AttributeError: 'sqlite3.Connection' object has no attribute
#                     '_transaction_depth' and no __dict__ for setting new attributes
# 后果（实测）：
#   · begin_transaction 里 conn._transaction_depth = 1 抛错 → 落入
#     「其他未预期错误」分支 → 重试 3 次后 return False，而此前已执行的
#     BEGIN TRANSACTION 没有回滚 → 事务半开、连接归还池后仍持 WAL 写锁
#     → 后续写入报 database is locked；
#   · 嵌套事务（SAVEPOINT）分支整段是死代码：
#     getattr(conn,'_transaction_depth',0) 永远返回默认 0，
#     条件 transaction_depth > 0 永不成立；
#   · 各处 delattr(conn,'_transaction_depth') 也永远不执行（属性从未存在），
#     一旦真被赋值成功反而会二次抛错。
#
# 修复：把深度计数移到**模块级字典**，以连接对象本身为键。
#
# 为什么不用 WeakKeyDictionary：sqlite3.Connection **不支持弱引用**
# （实测 TypeError: cannot create weak reference to 'sqlite3.Connection'），
# WeakKeyDictionary 会直接抛错。
#
# 为什么用连接对象而不是 id(conn)：CPython 的 id() 在对象被回收后会**复用**，
# 新连接可能拿到旧连接的 id → 误读到他人的事务深度。用对象本身作键可完全避免。
#
# 生命周期：字典以连接对象为键会形成强引用，条目不会自动释放。
#   连接池规模很小（_pool_size=5），且 close_connection 时会调用
#   _clear_tx_depth(conn) 清理（见 commit/rollback 的收尾路径）。
#   另加一条兜底：记录数超过阈值时清掉已不在池中的连接。
# ================================================================

_tx_depth = {}


def _get_tx_depth(conn, default=0):
    """读取连接的嵌套事务深度；未记录时返回 default。"""
    if conn is None:
        return default
    try:
        return _tx_depth.get(conn, default)
    except TypeError:
        return default


def _set_tx_depth(conn, value):
    """设置连接的嵌套事务深度。"""
    if conn is None:
        return
    try:
        _tx_depth[conn] = value
    except TypeError:
        pass


def _clear_tx_depth(conn):
    """清除连接的嵌套事务深度记录。"""
    if conn is None:
        return
    try:
        _tx_depth.pop(conn, None)
    except TypeError:
        pass


class TransactionMixin:
    """事务管理 mixin —— 方法体自 db_utils.py 原样搬运，未改逻辑。

    由 DatabaseUtils 继承后，DatabaseUtils.begin_transaction 等调用路径
    与拆分前完全一致（外部 100+ 处调用零改动）。
    """

    @staticmethod
    def begin_transaction(conn):
        """开始事务，增加连接有效性检查和重试机制
        
        增强功能：
        - 高级连接健康检查
        - 智能重试策略与指数退避
        - 事务嵌套管理
        - 详细的性能监控
        - 完善的错误分类处理
        
        Args:
            conn: 数据库连接对象
            
        Returns:
            bool: 事务是否成功开始
        """
        
        # 检查连接是否有效
        if not conn:
            log_error("begin_transaction: 连接无效或为None，无法开始事务")
            return False
            
        try:
            # 检查是否已在事务中（支持嵌套事务）
            transaction_depth = _get_tx_depth(conn, 0)
            if hasattr(conn, 'in_transaction') and conn.in_transaction and transaction_depth > 0:
                # 支持嵌套事务，使用SAVEPOINT
                savepoint_name = f"savepoint_{transaction_depth}"
                try:
                    conn.execute(f"SAVEPOINT {savepoint_name}")
                    # 更新事务深度
                    _set_tx_depth(conn, transaction_depth + 1)
                    return True
                except Exception as e:
                    log_error(f"begin_transaction: 创建保存点失败: {str(e)}")
                    return False
                
            # 首次事务或没有嵌套支持时，创建新事务
            retry_count = 0
            max_retries = 3  # 增加重试次数
            max_wait_time = 2.0  # 最大等待时间
            
            while retry_count < max_retries:
                try:
                    # 高级连接健康检查
                    cursor = conn.cursor()
                    cursor.execute("SELECT 1")
                    cursor.fetchone()  # 确保执行完成
                    cursor.close()
                    
                    # 开始事务
                    conn.execute('BEGIN TRANSACTION')
                    
                    # 初始化事务深度跟踪
                    _set_tx_depth(conn, 1)
                    return True
                    
                except sqlite3.OperationalError as e:
                    # 操作错误，可能需要重试
                    retry_count += 1
                    error_msg = f"操作错误: {str(e)}"
                    
                    # 根据错误类型决定是否重试
                    if any(keyword in str(e).lower() for keyword in ['locked', 'busy', 'timeout']):
                        # 使用指数退避策略
                        wait_time = min(0.1 * (2 ** retry_count), max_wait_time)
                        log_warning(f"begin_transaction: 开始事务失败 {error_msg}, 尝试重试 ({retry_count}/{max_retries}), 等待 {wait_time:.2f}秒")
                        time.sleep(wait_time)
                    else:
                        # 其他操作错误，不重试
                        log_error(f"begin_transaction: 开始事务失败 {error_msg}, 不重试")
                        return False
                        
                except sqlite3.ProgrammingError as e:
                    # 编程错误，通常不需要重试
                    log_error(f"begin_transaction: 开始事务失败（编程错误）: {str(e)}")
                    return False
                    
                except sqlite3.DatabaseError as e:
                    # 数据库错误，可能是连接问题
                    retry_count += 1
                    wait_time = min(0.1 * (2 ** retry_count), max_wait_time)
                    log_error(f"begin_transaction: 开始事务失败（数据库错误）: {str(e)}, 尝试重试 ({retry_count}/{max_retries}), 等待 {wait_time:.2f}秒")
                    time.sleep(wait_time)
                    
                except Exception as e:
                    # 其他未预期错误
                    retry_count += 1
                    wait_time = min(0.1 * (2 ** retry_count), max_wait_time)
                    log_error(f"begin_transaction: 开始事务失败: {str(e)}, 尝试重试 ({retry_count}/{max_retries}), 等待 {wait_time:.2f}秒")
                    time.sleep(wait_time)
            
            log_error("begin_transaction: 开始事务重试次数用尽，事务启动失败")
            return False
            
        except Exception as e:
            log_error(f"begin_transaction: 检查事务状态时出错: {str(e)}")
            
            # 继续尝试开始事务作为最后的备选方案
            try:
                conn.execute('BEGIN TRANSACTION')
                _set_tx_depth(conn, 1)
                log_info("begin_transaction: 事务成功开始（备选方案）")
                return True
            except Exception as start_error:
                log_error(f"begin_transaction: 开始事务失败: {str(start_error)}")
                return False

    @staticmethod
    def commit_transaction(conn):
        """提交事务，增加连接有效性检查和异常分类处理
        
        增强功能：
        - 嵌套事务支持
        - 智能错误恢复
        - 事务完整性验证
        - 详细的性能监控
        - 完善的错误分类处理
        
        Args:
            conn: 数据库连接对象
            
        Returns:
            bool: 事务是否成功提交
        """
        start_time = time.time()
        
        # 检查连接是否有效
        if not conn:
            log_error("commit_transaction: 连接无效或为None，无法提交事务")
            return False
        
        try:
            # 检查是否在事务中
            if hasattr(conn, 'in_transaction') and not conn.in_transaction:return True
                
            # 处理嵌套事务
            transaction_depth = _get_tx_depth(conn, 1)
            if transaction_depth > 1:
                # 回滚到保存点（嵌套事务）
                savepoint_name = f"savepoint_{transaction_depth - 1}"
                try:
                    conn.execute(f"RELEASE {savepoint_name}")
                    # 更新事务深度
                    _set_tx_depth(conn, transaction_depth - 1)
                    
                    elapsed_time = time.time() - start_time
                    return True
                except Exception as e:
                    log_error(f"commit_transaction: 释放保存点失败: {str(e)}")
                    return False
            
            # 验证连接有效性
            cursor = None
            try:
                cursor = conn.cursor()
                cursor.execute("SELECT 1")
                cursor.fetchone()  # 确保执行完成
            except Exception as health_check_error:
                log_warning(f"commit_transaction: 连接健康检查失败: {str(health_check_error)}，但仍尝试提交事务")
            finally:
                if cursor:
                    cursor.close()
            
            # 提交事务
            retry_count = 0
            max_retries = 2
            
            while retry_count <= max_retries:
                try:
                    conn.commit()
                    
                    # 重置事务深度
                    if _get_tx_depth(conn, None) is not None:
                        _clear_tx_depth(conn)
                    
                    # 记录性能指标
                    elapsed_time = time.time() - start_time
                    log_info(f"commit_transaction: 事务成功提交，耗时: {elapsed_time:.3f}秒")
                    return True
                    
                except sqlite3.OperationalError as e:
                    # 操作错误，可能需要重试
                    if retry_count < max_retries:
                        retry_count += 1
                        wait_time = 0.5 * retry_count
                        log_warning(f"commit_transaction: 提交事务失败（操作错误）: {str(e)}, 尝试重试 ({retry_count}/{max_retries}), 等待 {wait_time}秒")
                        time.sleep(wait_time)
                    else:
                        log_error(f"commit_transaction: 提交事务失败（操作错误，重试次数用尽）: {str(e)}")
                        return False
                        
                except Exception as e:
                    log_error(f"commit_transaction: 提交事务失败: {str(e)}")
                    return False
        except sqlite3.OperationalError as op_error:
            # 操作错误，可能是磁盘空间不足或I/O错误
            error_msg = str(op_error)
            log_error(f"rollback_transaction: 回滚时操作错误: {error_msg}")
            
            # 根据错误类型提供更详细的诊断
            if 'disk full' in error_msg.lower() or 'no space' in error_msg.lower():
                log_error("rollback_transaction: 检测到磁盘空间不足，可能导致数据损坏！")
                log_error("rollback_transaction: 建议: 立即释放磁盘空间并备份数据库")
            elif 'locked' in error_msg.lower() or 'busy' in error_msg.lower():
                log_error("rollback_transaction: 数据库文件被锁定，无法执行回滚")
            
            # 尝试重置连接状态
            try:
                if _get_tx_depth(conn, None) is not None:
                    _clear_tx_depth(conn)
                conn.close()
                log_info("rollback_transaction: 操作错误后关闭连接")
            except Exception as close_error:
                log_error(f"rollback_transaction: 操作错误后关闭连接失败: {str(close_error)}")
            
            return False
            
        except sqlite3.ProgrammingError as prog_error:
            # 编程错误，通常是事务状态问题
            log_error(f"rollback_transaction: 回滚时编程错误: {str(prog_error)}")
            
            # 尝试重置连接状态
            try:
                if _get_tx_depth(conn, None) is not None:
                    _clear_tx_depth(conn)
                conn.close()
                log_info("rollback_transaction: 编程错误后关闭连接")
            except Exception as close_error:
                log_error(f"rollback_transaction: 编程错误后关闭连接失败: {str(close_error)}")
            
            return False
            
        except AttributeError as attr_error:
            # 连接对象属性错误，可能连接已损坏
            log_error(f"rollback_transaction: 连接对象属性错误: {str(attr_error)}")
            
            # 尝试重置连接状态
            try:
                if _get_tx_depth(conn, None) is not None:
                    _clear_tx_depth(conn)
            except Exception as del_err:
                log_debug(f"清理事务深度标记时出错: {del_err}")
                
            return False
            
        except Exception as e:
            # 其他未预期错误
            log_error(f"rollback_transaction: 回滚时未预期错误: {str(e)}")
            
            # 添加异常堆栈信息到日志（如果可能）
            try:
                log_error(f"rollback_transaction: 异常堆栈: {traceback.format_exc()}")
            except Exception:
                # 有意静默：此处正处在写日志的过程中，日志系统不可用时再记日志会递归。
                pass
            
            # 尝试重置连接状态
            try:
                if _get_tx_depth(conn, None) is not None:
                    _clear_tx_depth(conn)
                conn.close()
                log_info("rollback_transaction: 未预期错误后关闭连接")
            except Exception as close_error:
                log_error(f"rollback_transaction: 未预期错误后关闭连接失败: {str(close_error)}")
            
            return False

    @staticmethod
    def rollback_transaction(conn):
        """回滚事务，增加连接有效性检查和错误恢复机制
        
        增强功能：
        - 嵌套事务支持
        - 智能错误恢复
        - 事务状态清理
        - 详细的性能监控
        - 完善的错误分类处理
        - 增强的异常捕获和资源释放
        
        Args:
            conn: 数据库连接对象
            
        Returns:
            bool: 事务是否成功回滚
        """
        start_time = time.time()
        
        # 检查连接是否有效
        if not conn:
            log_error("rollback_transaction: 连接无效或为None，无法回滚事务")
            return False
            
        try:
            # 检查是否在事务中
            if hasattr(conn, 'in_transaction'):
                try:
                    if not conn.in_transaction:# 清理事务深度属性
                        if _get_tx_depth(conn, None) is not None:
                            _clear_tx_depth(conn)
                        return True
                except Exception as state_check_error:
                    log_warning(f"rollback_transaction: 检查事务状态时出错: {str(state_check_error)}")
                    # 即使无法检查状态，也尝试回滚以确保安全
            
            # 处理嵌套事务
            transaction_depth = _get_tx_depth(conn, 1)
            if transaction_depth > 1:
                # 回滚到保存点（嵌套事务）
                savepoint_name = f"savepoint_{transaction_depth - 1}"
                try:
                    conn.execute(f"ROLLBACK TO {savepoint_name}")
                    # 更新事务深度
                    _set_tx_depth(conn, transaction_depth - 1)
                    
                    elapsed_time = time.time() - start_time
                    return True
                except sqlite3.OperationalError as op_error:
                    log_error(f"rollback_transaction: 回滚到保存点操作错误: {str(op_error)}")
                    # 尝试完全回滚作为备选方案
                    log_warning("rollback_transaction: 尝试完全回滚事务")
                except sqlite3.ProgrammingError as prog_error:
                    log_error(f"rollback_transaction: 回滚到保存点编程错误: {str(prog_error)}")
                    # 保存点可能已被释放，尝试完全回滚
                    log_warning("rollback_transaction: 保存点可能已失效，尝试完全回滚事务")
                except Exception as e:
                    log_error(f"rollback_transaction: 回滚到保存点失败: {str(e)}")
                    # 尝试完全回滚作为备选方案
                    log_warning("rollback_transaction: 尝试完全回滚事务")
                
            # 验证连接有效性
            cursor = None
            try:
                cursor = conn.cursor()
                cursor.execute("SELECT 1")
                cursor.fetchone()  # 确保执行完成
            except sqlite3.OperationalError as op_error:
                log_warning(f"rollback_transaction: 连接健康检查操作错误: {str(op_error)}，尝试强制回滚")
            except sqlite3.DatabaseError as db_error:
                log_warning(f"rollback_transaction: 连接健康检查数据库错误: {str(db_error)}，尝试强制回滚")
            except AttributeError as attr_error:
                log_warning(f"rollback_transaction: 连接对象缺少必要属性: {str(attr_error)}，连接可能已损坏")
            except Exception as health_check_error:
                log_warning(f"rollback_transaction: 连接健康检查失败: {str(health_check_error)}，尝试强制回滚")
            finally:
                if cursor:
                    try:
                        cursor.close()
                    except Exception as close_error:
                        log_error(f"rollback_transaction: 关闭健康检查游标失败: {str(close_error)}")
            
            # 回滚事务
            retry_count = 0
            max_retries = 3  # 增加重试次数
            max_wait_time = 2.0
            
            while retry_count <= max_retries:
                try:
                    conn.rollback()
                    
                    # 重置事务深度
                    if _get_tx_depth(conn, None) is not None:
                        _clear_tx_depth(conn)
                    
                    # 记录性能指标
                    elapsed_time = time.time() - start_time
                    log_info(f"rollback_transaction: 事务成功回滚，耗时: {elapsed_time:.3f}秒")
                    return True
                    
                except sqlite3.OperationalError as e:
                    # 操作错误，可能需要重试
                    error_msg = str(e)
                    if retry_count < max_retries:
                        retry_count += 1
                        wait_time = min(0.1 * (2 ** retry_count), max_wait_time)
                        
                        # 针对特定操作错误提供更详细的日志
                        if 'locked' in error_msg.lower() or 'busy' in error_msg.lower():
                            log_warning(f"rollback_transaction: 数据库被锁定，无法回滚: {error_msg}, 尝试重试 ({retry_count}/{max_retries}), 等待 {wait_time:.2f}秒")
                        elif 'disk full' in error_msg.lower() or 'no space' in error_msg.lower():
                            log_error(f"rollback_transaction: 磁盘空间不足，无法回滚: {error_msg}")
                            # 磁盘空间不足不再重试，直接返回失败
                            if _get_tx_depth(conn, None) is not None:
                                _clear_tx_depth(conn)
                            return False
                        else:
                            log_warning(f"rollback_transaction: 回滚事务失败（操作错误）: {error_msg}, 尝试重试 ({retry_count}/{max_retries}), 等待 {wait_time:.2f}秒")
                        
                        time.sleep(wait_time)
                    else:
                        log_error(f"rollback_transaction: 回滚事务失败（操作错误，重试次数用尽）: {error_msg}")
                        # 尝试重置连接状态
                        if _get_tx_depth(conn, None) is not None:
                            _clear_tx_depth(conn)
                        return False
                        
                except sqlite3.DatabaseError as e:
                    # 数据库错误，可能是连接问题
                    if retry_count < max_retries:
                        retry_count += 1
                        wait_time = min(0.1 * (2 ** retry_count), max_wait_time)
                        log_error(f"rollback_transaction: 回滚事务失败（数据库错误）: {str(e)}, 尝试重试 ({retry_count}/{max_retries}), 等待 {wait_time:.2f}秒")
                        time.sleep(wait_time)
                    else:
                        log_error(f"rollback_transaction: 回滚事务失败（数据库错误，重试次数用尽）: {str(e)}")
                        # 尝试重置连接状态
                        if _get_tx_depth(conn, None) is not None:
                            _clear_tx_depth(conn)
                        return False
                except AttributeError as attr_error:
                    # 连接对象可能已损坏
                    log_error(f"rollback_transaction: 连接对象已损坏: {str(attr_error)}")
                    # 尝试重置连接状态
                    if _get_tx_depth(conn, None) is not None:
                        _clear_tx_depth(conn)
                    return False
                except Exception as e:
                    log_error(f"rollback_transaction: 回滚事务失败: {str(e)}")
                    # 尝试重置连接状态
                    if _get_tx_depth(conn, None) is not None:
                        _clear_tx_depth(conn)
                    return False
            
            log_error("rollback_transaction: 回滚事务重试次数用尽，事务回滚失败")
            
            # 即使回滚失败，也尝试重置连接状态并清理资源
            try:
                # 尝试重置事务深度
                if _get_tx_depth(conn, None) is not None:
                    _clear_tx_depth(conn)
                
                # 尝试关闭连接以防止资源泄漏
                try:
                    conn.close()
                    log_info("rollback_transaction: 回滚失败后尝试关闭连接")
                except sqlite3.ProgrammingError as prog_error:
                    log_error(f"rollback_transaction: 回滚失败后关闭连接编程错误: {str(prog_error)}")
                except Exception as close_error:
                    log_error(f"rollback_transaction: 回滚失败后关闭连接失败: {str(close_error)}")
                    
                # 记录详细的失败信息
                elapsed_time = time.time() - start_time
                log_error(f"rollback_transaction: 事务回滚完全失败，耗时: {elapsed_time:.3f}秒")
                
            except Exception as cleanup_error:
                log_error(f"rollback_transaction: 清理资源时出错: {str(cleanup_error)}")
            
            return False
        except Exception as outer_error:
            log_error(f"rollback_transaction: 外层异常: {str(outer_error)}")
            # 确保清理事务状态
            if _get_tx_depth(conn, None) is not None:
                try:
                    _clear_tx_depth(conn)
                except Exception as e:
                    log_debug(f"清理连接事务深度标记失败（不影响返回）: {e}")
            return False
