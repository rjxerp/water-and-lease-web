"""自动备份调度（从 services.py 拆出，2026-11-17）。

按 `auto_backup` 设置周期把正式库复制到 auto_backup/ 目录。
调度时间戳记在标记文件里（运行态记录，不入库）。
"""
import os
import sqlite3
import datetime
import shutil
import time

from typing import List, Optional, Tuple

from db_utils import DatabaseUtils
from logger_module import log_error, log_info, log_warning, log_debug

def _auto_backup_marker_file() -> str:
    """上次自动备份执行标记文件（放项目根 auto_backup 目录，与备份保存路径无关）"""
    backup_dir = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "auto_backup")
    os.makedirs(backup_dir, exist_ok=True)
    return os.path.join(backup_dir, ".last_run.txt")

def _load_last_auto_backup():
    """读取上次自动备份执行时间（ISO 字符串）"""
    try:
        with open(_auto_backup_marker_file(), "r", encoding="utf-8") as f:
            return datetime.datetime.fromisoformat(f.read().strip())
    except Exception:
        return None

def _save_last_auto_backup(dt: datetime.datetime) -> None:
    try:
        with open(_auto_backup_marker_file(), "w", encoding="utf-8") as f:
            f.write(dt.isoformat())
    except Exception as e:
        # 标记文件写不了，会导致自动备份"看起来没跑过"，必须留痕。
        log_warning(f"写入自动备份时间标记失败: {e}")

def _auto_backup_due(st: dict, last, now: datetime.datetime) -> bool:
    """判断当前是否到自动备份时间点"""
    if not st.get("enabled"):
        return False
    if last is None:
        return True  # 首次启用立即备份一次
    freq = st.get("frequency") or "每天"
    if freq == "每天":
        bt = st.get("backup_time") or "00:00"
        try:
            hh, mm = int(bt[:2]), int(bt[3:5])
        except Exception:
            hh, mm = 0, 0
        today_due = now.hour > hh or (now.hour == hh and now.minute >= mm)
        return today_due and (last.strftime("%Y%m%d") != now.strftime("%Y%m%d"))
    if freq == "每周":
        return (now - last).total_seconds() >= 7 * 86400
    if freq == "每月":
        return (now - last).total_seconds() >= 30 * 86400
    return False

def auto_backup_worker():
    """后台自动备份线程：每 60 秒检查设置，到点调用 backup_database（main.py startup 启动）"""
    # 延迟导入：避免与 services 的循环依赖（services 又再导出本模块）。
    # 延迟导入：避免与 services 的循环依赖（services 又再导出本模块）。
    from services import _AUTO_BACKUP_CHECK_INTERVAL, backup_database, get_auto_backup_settings
    while True:
        try:
            st = get_auto_backup_settings()
            now = datetime.datetime.now()
            if _auto_backup_due(st, _load_last_auto_backup(), now):
                target = (st.get("backup_path") or "").strip()
                if not target:
                    # 自动备份默认仍用 auto_backup/（手动备份默认 backup/，两者独立）
                    target = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "auto_backup")
                ok, msg, path = backup_database(target_dir=target, username="auto")
                if ok:
                    _save_last_auto_backup(datetime.datetime.now())
                    print(f"[auto_backup] 自动备份成功: {path}")
                else:
                    print(f"[auto_backup] 自动备份失败: {msg}")
        except Exception as e:
            print(f"[auto_backup] 检查异常: {e}")
        time.sleep(_AUTO_BACKUP_CHECK_INTERVAL)
