"""运行期日志与操作日志（从 services.py 拆出，2026-11-17）。
"""
import os
import sqlite3
import datetime
import shutil
import time

from typing import List, Optional, Tuple

from db_utils import DatabaseUtils
from logger_module import log_error, log_info, log_warning, log_debug

def get_runtime_logs(lines: int = 200) -> dict:
    """读取最近运行日志"""
    # 延迟导入：避免与 services 的循环依赖（services 又再导出本模块）。
    # 延迟导入：避免与 services 的循环依赖（services 又再导出本模块）。
    from services import ConfigManager
    try:
        log_cfg = ConfigManager.get_logging_config()
        log_dir = log_cfg.get("log_dir", "logs")
        if not os.path.isabs(log_dir):
            base = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
            log_dir = os.path.join(base, log_dir)
        month = datetime.datetime.now().strftime("%Y%m")
        log_file = os.path.join(log_dir, f"app_{month}.log")
        if not os.path.exists(log_file):
            return {"file": log_file, "content": "（暂无日志文件）"}
        with open(log_file, "r", encoding="utf-8", errors="replace") as f:
            content_lines = f.readlines()
        return {"file": log_file, "content": "".join(content_lines[-lines:])}
    except Exception as e:
        return {"file": "", "content": f"读取日志失败: {str(e)}"}

def _runtime_log_file() -> str:
    """定位当前运行日志文件（logs/app_YYYYMM.log）"""
    # 延迟导入：避免与 services 的循环依赖（services 又再导出本模块）。
    # 延迟导入：避免与 services 的循环依赖（services 又再导出本模块）。
    from services import ConfigManager
    log_cfg = ConfigManager.get_logging_config()
    log_dir = log_cfg.get("log_dir", "logs")
    if not os.path.isabs(log_dir):
        base = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        log_dir = os.path.join(base, log_dir)
    month = datetime.datetime.now().strftime("%Y%m")
    return os.path.join(log_dir, f"app_{month}.log")

def clear_runtime_logs() -> dict:
    """清空当前运行日志文件（服务继续写入，新日志从空文件开始累积）"""
    try:
        log_file = _runtime_log_file()
        if os.path.exists(log_file):
            with open(log_file, "w", encoding="utf-8") as f:
                f.write("")
        return {"ok": True, "file": log_file, "message": "运行日志已清除"}
    except Exception as e:
        return {"ok": False, "file": "", "message": f"清除运行日志失败: {str(e)}"}

def clear_operation_logs() -> dict:
    """清空操作日志表（operation_logs）"""
    conn = None
    try:
        conn = DatabaseUtils.get_connection()
        if conn is None:
            return {"ok": False, "message": "数据库连接失败"}
        conn.execute("DELETE FROM operation_logs")
        conn.commit()
        return {"ok": True, "message": "操作日志已清除"}
    except Exception as e:
        return {"ok": False, "message": f"清除操作日志失败: {str(e)}"}
    finally:
        if conn:
            DatabaseUtils.close_connection(conn)
