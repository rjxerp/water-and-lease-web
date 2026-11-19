"""数据库文件占用检测与安全删除（从 db_utils.py 拆出，2026-11-17）。

本模块提供 `FileOpsMixin`，由 `db_utils.py` 的 `DatabaseUtils` 继承。

**职责**：检测 .db 文件是否被其它进程占用、尝试关闭占用进程、
在确保安全的前提下删除文件。

**红线**：
  - 删除动作必须走 `safe_delete_file` 的完整校验链，**不得**简化为 os.remove；
  - psutil 未安装时优雅降级（提示安装命令），不报错；
  - 方法体**原样搬运**，不改逻辑。
"""

from datetime import datetime
# fcntl 在 Windows 上不存在 —— 原 db_utils.py 用 MockFcntl 兜底，
# 保持同样处理（否则本模块在 Windows 上直接 import 失败）。
try:
    import fcntl
except ImportError:
    class MockFcntl:
        LOCK_EX = 2
        LOCK_NB = 4
        LOCK_UN = 8

    fcntl = MockFcntl()
import shutil

import os
import sqlite3
import time
import traceback

from logger_module import (log_debug, log_error, log_info, log_warning)


class FileOpsMixin:
    """本 mixin 的方法体自 db_utils.py 原样搬运，未改逻辑。

    由 DatabaseUtils 继承后，调用路径与拆分前完全一致。
"""

    @staticmethod
    def is_file_locked(file_path):
        """
        检查文件是否被锁定，使用更准确的方法验证文件锁定状态
        
        Args:
            file_path (str): 要检查的文件路径
            
        Returns:
            bool: True表示文件被锁定，False表示文件未被锁定或不存在
        """
        # 首先验证参数
        if not isinstance(file_path, str) or not file_path:
            log_error("is_file_locked: 无效的文件路径参数")
            return False
            
        # 检查文件是否存在
        if not os.path.exists(file_path):
            log_info(f"is_file_locked: 文件不存在，无需检查锁定: {file_path}")
            return False
            
        # 检查是否是目录而非文件
        if os.path.isdir(file_path):
            log_error(f"is_file_locked: 指定路径是目录而非文件: {file_path}")
            return False
            
        try:
            # 尝试以读写模式打开文件（非追加模式）
            # 使用二进制模式以避免行尾转换问题
            with open(file_path, 'r+b') as f:
                # 尝试读写一小段数据
                original_position = f.tell()
                f.seek(0, os.SEEK_END)
                file_size = f.tell()
                
                # 如果文件不为空，尝试读取第一个字节然后写回
                if file_size > 0:
                    f.seek(0)
                    byte_data = f.read(1)
                    f.seek(0)
                    f.write(byte_data)
                
                # 恢复到原始位置
                f.seek(original_position)
                
            # 尝试获取文件排他锁作为额外验证
            try:
                with open(file_path, 'r+b') as f:
                    fcntl.lockf(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    fcntl.lockf(f.fileno(), fcntl.LOCK_UN)
            except (NameError, AttributeError):
                # 有意静默：Windows 无 fcntl，属平台差异；文件句柄检查本身已是额外验证，
                # 跳过它不影响"文件是否被占用"的主判断（前面已用 open 独占打开做过检查）。
                pass
                
            log_info(f"is_file_locked: 文件可访问，未被锁定: {file_path}")
            return False
            
        except (IOError, PermissionError) as e:
            # IOError通常表示文件被锁定或无法访问
            # PermissionError表示权限问题
            log_error(f"is_file_locked: 文件可能被锁定或权限不足: {file_path}, 错误: {str(e)}")
            return True
        except Exception as e:
            # 捕获其他异常
            log_error(f"is_file_locked: 检查文件锁定状态时发生意外错误: {file_path}, 错误: {str(e)}")
            # 安全起见，当发生未知错误时假设文件被锁定
            return True

    @staticmethod
    def try_close_locks():
        """
        尝试关闭锁定数据库的进程，提供针对不同操作系统的实现
        
        Returns:
            list: 操作结果信息列表
        """
        # 延迟导入：避免与 db_utils 的循环依赖（mixin 无法在模块级 import db_utils —— 此时 DatabaseUtils 类尚未定义）。
        from db_utils import DatabaseUtils
        results = []
        results.append("尝试释放数据库锁...")
        log_info("开始尝试释放数据库锁定")
        
        try:
            # Windows系统特定的锁定释放方法
            if os.name == 'nt':  # Windows系统
                try:
                    # 导入Windows特定模块
                    import psutil
                    
                    results.append("在Windows系统上寻找并尝试关闭锁定进程...")
                    db_processes = []
                    
                    # 查找可能正在使用SQLite数据库的Python进程
                    for proc in psutil.process_iter(['pid', 'name', 'exe']):
                        try:
                            proc_info = proc.info
                            # 查找Python进程或名称中包含SQLite的进程
                            if ('python' in proc_info['name'].lower() or 
                                'sqlite' in proc_info['name'].lower()):
                                # 检查进程是否打开了数据库相关文件
                                for file in proc.open_files():
                                    # 检查是否有.db文件或SQLite相关文件
                                    if file.path.endswith('.db') or 'sqlite' in file.path.lower():
                                        db_processes.append((proc_info['pid'], proc_info['name'], file.path))
                        except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
                            # 有意静默：进程在遍历途中退出、或无权限查看，属正常竞态/权限差异；
                            # 逐个记日志会在"谁占用了数据库"这种诊断场景里刷屏，反而干扰判断。
                            pass
                    
                    if db_processes:
                        results.append(f"发现 {len(db_processes)} 个可能锁定数据库的进程:")
                        for pid, name, path in db_processes:
                            results.append(f"  - PID: {pid}, 名称: {name}, 文件: {path}")
                        
                        results.append("提示: 您可能需要手动关闭这些进程。")
                        results.append("注意: 强制终止进程可能导致数据丢失。")
                    else:
                        results.append("未找到明显的锁定进程。")
                        
                except ImportError:
                    results.append("psutil模块未安装，无法自动检测锁定进程。")
                    results.append("建议: 安装psutil以启用进程检测功能。")
                    results.append("命令: pip install psutil")
                except Exception as e:
                    results.append(f"检测锁定进程时出错: {str(e)}")
            else:
                # 非Windows系统的处理逻辑
                results.append("在非Windows系统上尝试释放锁...")
                # 这里可以添加针对Linux/Unix系统的特定实现
                results.append("已尝试释放锁，可能需要手动干预。")
            
            # 通用的锁定释放方法：尝试删除可能存在的锁定文件
            db_path = DatabaseUtils.get_db_path()
            if db_path and os.path.exists(db_path):
                # 检查并删除可能存在的SQLite临时锁定文件
                lock_file_path = db_path + '-journal'  # SQLite事务日志文件
                wal_file_path = db_path + '-wal'  # SQLite WAL模式文件
                
                for file_path in [lock_file_path, wal_file_path]:
                    if os.path.exists(file_path):
                        try:
                            os.remove(file_path)
                            results.append(f"已删除临时锁定文件: {os.path.basename(file_path)}")
                            log_info(f"删除SQLite临时文件: {file_path}")
                        except Exception as e:
                            results.append(f"无法删除临时文件 {os.path.basename(file_path)}: {str(e)}")
                            log_error(f"删除临时文件失败: {file_path}, 错误: {str(e)}")
            
            results.append("锁定释放尝试完成。")
            return results
            
        except Exception as e:
            error_msg = f"尝试释放锁定时发生错误: {str(e)}"
            results.append(error_msg)
            log_error(f"尝试释放锁定异常: {str(e)}")
            return results

    @staticmethod
    def safe_delete_file(file_path, backup_before_delete=False):
        """
        安全删除文件，提供完善的异常处理和可选的备份功能
        
        Args:
            file_path (str): 要删除的文件路径
            backup_before_delete (bool): 是否在删除前创建备份（默认为False）
            
        Returns:
            tuple: (success_flag, results_list)
                - success_flag: 布尔值，表示删除是否成功
                - results_list: 字符串列表，包含详细的操作结果日志
        """
        results = []
        
        # 参数验证
        if not isinstance(file_path, str) or not file_path:
            results.append("❌ 无效的文件路径参数")
            log_error("safe_delete_file: 无效的文件路径参数")
            return False, results
        
        # 检查文件是否存在
        if not os.path.exists(file_path):
            results.append(f"ℹ️ 文件不存在，跳过删除: {file_path}")
            log_info(f"文件不存在，跳过删除: {file_path}")
            return True, results
        
        # 检查是否是目录而非文件
        if os.path.isdir(file_path):
            results.append(f"❌ 指定路径是目录而非文件: {file_path}")
            log_error(f"尝试删除目录而非常文件: {file_path}")
            return False, results
        
        # 检查文件权限
        try:
            if not os.access(file_path, os.W_OK):
                results.append(f"⚠️ 警告: 没有写入权限: {file_path}")
                log_warning(f"删除文件前检测到权限问题: {file_path}")
        except Exception as perm_error:
            results.append(f"⚠️ 检查文件权限时出错: {str(perm_error)}")
            log_error(f"检查文件权限时异常: {str(perm_error)}")
        
        # 可选的备份功能
        backup_path = None
        if backup_before_delete:
            try:
                # 创建备份文件路径（添加时间戳）
                timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
                backup_path = f"{file_path}.bak_{timestamp}"
                
                # 复制文件到备份位置
                shutil.copy2(file_path, backup_path)
                results.append(f"✅ 文件已备份到: {os.path.basename(backup_path)}")
                log_info(f"安全删除前备份文件: {file_path} -> {backup_path}")
                
            except ImportError:
                results.append("⚠️ shutil模块不可用，跳过备份")
                log_error("shutil模块不可用，无法创建备份")
            except Exception as backup_error:
                results.append(f"⚠️ 创建备份失败: {str(backup_error)}")
                log_error(f"创建文件备份失败: {str(backup_error)}")
                # 备份失败不阻止删除操作，继续执行
        
        # 尝试删除文件，使用重试机制
        max_retries = 3
        delete_success = False
        
        for attempt in range(max_retries):
            try:
                os.remove(file_path)
                delete_success = True
                results.append(f"✅ 成功删除文件: {file_path}")
                log_info(f"成功删除文件: {file_path}")
                break
            except PermissionError as perm_error:
                results.append(f"❌ 删除失败 - 权限错误: {str(perm_error)}")
                log_error(f"删除文件权限错误: {file_path}, 错误: {str(perm_error)}")
                # 权限错误不再重试，直接返回失败
                delete_success = False
                break
            except OSError as os_error:
                if attempt < max_retries - 1:
                    wait_time = 0.5 * (attempt + 1)
                    results.append(f"⚠️ 删除失败，{wait_time}秒后重试 ({attempt + 1}/{max_retries}): {str(os_error)}")
                    time.sleep(wait_time)
                else:
                    results.append(f"❌ 删除失败 - 操作系统错误: {str(os_error)}")
                    log_error(f"删除文件操作系统错误: {file_path}, 错误: {str(os_error)}")
            except Exception as e:
                results.append(f"❌ 删除失败 - 未知错误: {str(e)}")
                log_error(f"删除文件未知错误: {file_path}, 错误: {str(e)}")
                delete_success = False
                break
        
        # 如果删除成功且有备份，可以考虑删除备份（可选）
        # 这里选择保留备份，让用户自行决定
        
        return delete_success, results
