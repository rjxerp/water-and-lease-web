"""到期提醒生成与查询（从 services.py 拆出，2026-11-17）。
"""
import os
import sqlite3
import datetime
import shutil
import time

from typing import List, Optional, Tuple

from db_utils import DatabaseUtils
from logger_module import log_error, log_info, log_warning, log_debug

# ================================================================ 提醒
def generate_reminders() -> dict:
    """生成并记录提醒（对齐原版 main.py checkContractExpirationReminders / checkRentDueReminders /
    checkOverdueReminders）：按提醒类型写入 reminder_logs 去重，返回本次新增提醒列表。
    返回 {'reminders': [...], 'count': N}
    """
    # 延迟导入：避免与 services 的循环依赖（services 又再导出本模块）。
    from services import _rows
    result = {"reminders": [], "count": 0}
    conn = None
    try:
        conn = DatabaseUtils.get_connection()
        if not conn:
            return result
        cursor = conn.cursor()
        today = datetime.date.today()
        # 确保 reminder_logs 表存在（正式库已有；新库/测试副本缺失时自动创建，与 scripts/insert_test_data.py 结构一致）
        try:
            cursor.execute("""CREATE TABLE IF NOT EXISTS reminder_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                reminder_type TEXT,
                related_info TEXT,
                reminder_date TEXT,
                is_read INTEGER DEFAULT 0,
                urgency_level TEXT DEFAULT 'normal',
                dismissed INTEGER DEFAULT 0,
                created_at TEXT DEFAULT (datetime('now','localtime')))""")
            conn.commit()
        except Exception as e:
            # 建表失败后续所有提醒写入都会失败，必须留痕。
            log_warning(f"确保 reminder_logs 表存在失败: {e}")
        # 读取提醒设置（直接复用本连接查询；DashboardService.get_reminder_settings 依赖独立连接
        # 且 dashboard_services 未在模块级导入，原实现 NameError 被吞 → 永远用默认 30/7）
        cdays, rdays = 30, 7
        try:
            cursor.execute("SELECT contract_reminder_days, rent_reminder_days FROM reminder_settings LIMIT 1")
            _rrow = cursor.fetchone()
            if _rrow:
                cdays = int(_rrow[0]) if _rrow[0] is not None else 30
                rdays = int(_rrow[1]) if _rrow[1] is not None else 7
        except Exception as e:
            # 读不到就用默认 30/7，属回退；记 debug 以便解释"提醒天数怎么不是我设的值"。
            log_debug(f"读取提醒设置失败，改用默认 30/7: {e}")

        def _already_logged(rtype, contract_no):
            cursor.execute(
                "SELECT COUNT(*) FROM reminder_logs WHERE reminder_type=? AND related_info LIKE ? AND reminder_date=?",
                (rtype, f"%{contract_no}%", today.strftime("%Y-%m-%d")))
            return cursor.fetchone()[0] > 0

        def _insert_log(rtype, info):
            cursor.execute(
                "INSERT INTO reminder_logs (reminder_type, related_info, reminder_date) VALUES (?, ?, ?)",
                (rtype, info, today.strftime("%Y-%m-%d")))

        # 1) 合同到期提醒（执行中，0 <= 剩余天数 <= 提醒天数）
        try:
            cur = DatabaseUtils.execute_query(conn,
                "SELECT contract_no, lessee, end_date, monthly_rent FROM contracts WHERE status='执行中'")
            for r in (_rows(cur) if cur else []):
                try:
                    end = datetime.datetime.strptime(str(r[2]), "%Y-%m-%d").date()
                    days_left = (end - today).days
                    if 0 <= days_left <= cdays and not _already_logged("合同到期", r[0]):
                        _insert_log("合同到期", f"合同编号:{r[0]},承租方:{r[1]},将在{days_left}天后到期")
                        result["reminders"].append({"type": "合同到期", "contract_no": r[0], "lessee": r[1],
                                                    "days_left": days_left, "end_date": str(r[2]),
                                                    "monthly_rent": r[3] if r[3] is not None else 0})
                except Exception as e:
                    log_debug(f"合同到期提醒：跳过一条异常记录 {r[0] if r else '?'}: {e}")
        except Exception as e:
            log_debug(f"合同到期提醒：查询失败，本次跳过: {e}")

        # 2) 租金到期提醒（执行中合同的租金记录，period_end <= 今天+提醒天数）
        try:
            future = today + datetime.timedelta(days=rdays)
            cur = DatabaseUtils.execute_query(conn, """SELECT r.contract_no, r.period_end, c.house_no, c.lessee
                FROM rent_records r JOIN contracts c ON r.contract_no = c.contract_no
                WHERE c.status='执行中' AND r.period_end <= ?""", (future.isoformat(),))
            for r in (_rows(cur) if cur else []):
                try:
                    pend = datetime.datetime.strptime(str(r[1]), "%Y-%m-%d").date()
                    days_left = (pend - today).days
                    if not _already_logged("租金到期", r[0]):
                        _insert_log("租金到期", f"合同编号:{r[0]},承租方:{r[3]},租金将在{days_left}天后到期")
                        result["reminders"].append({"type": "租金到期", "contract_no": r[0], "lessee": r[3],
                                                    "days_left": days_left, "period_end": str(r[1]),
                                                    "house_no": r[2]})
                except Exception as e:
                    log_debug(f"租金到期提醒：跳过一条异常记录 {r[0] if r else '?'}: {e}")
        except Exception as e:
            log_debug(f"租金到期提醒：查询失败，本次跳过: {e}")

        # 3) 合同逾期提醒（status=已逾期）
        try:
            cur = DatabaseUtils.execute_query(conn,
                "SELECT contract_no, lessee, end_date FROM contracts WHERE status='已逾期'")
            for r in (_rows(cur) if cur else []):
                try:
                    end = datetime.datetime.strptime(str(r[2]), "%Y-%m-%d").date()
                    days_overdue = (today - end).days
                    if not _already_logged("合同逾期", r[0]):
                        _insert_log("合同逾期", f"合同编号:{r[0]},承租方:{r[1]},已逾期{days_overdue}天")
                        result["reminders"].append({"type": "合同逾期", "contract_no": r[0], "lessee": r[1],
                                                    "days_overdue": days_overdue, "end_date": str(r[2])})
                except Exception as e:
                    log_debug(f"合同逾期提醒：跳过一条异常记录 {r[0] if r else '?'}: {e}")
        except Exception as e:
            log_debug(f"合同逾期提醒：查询失败，本次跳过: {e}")

        conn.commit()
        result["count"] = len(result["reminders"])
        return result
    except Exception:
        try:
            if conn:
                conn.rollback()
        except Exception as e:
            # 回滚失败说明连接已不可用，且本次操作的结果已不确定 —— 必须留痕。
            log_warning(f"操作异常后回滚失败（连接可能已损坏）: {e}")
        return result
    finally:
        if conn:
            DatabaseUtils.close_connection(conn)

def get_reminders() -> dict:
    """聚合提醒：合同到期/租金到期/合同逾期"""
    # 延迟导入：避免与 services 的循环依赖（services 又再导出本模块）。
    from services import _rows
    from dashboard_services import DashboardService
    try:
        contract_reminder_days, rent_reminder_days = DashboardService.get_reminder_settings()
    except Exception:
        contract_reminder_days, rent_reminder_days = 30, 7
    today = datetime.date.today()
    conn = None
    result = {"today": today.isoformat(), "contract_expiry": [], "rent_due": [], "overdue": [],
              "contract_reminder_days": contract_reminder_days, "rent_reminder_days": rent_reminder_days}
    try:
        conn = DatabaseUtils.get_connection()
        if not conn:
            return result
        future = today + datetime.timedelta(days=contract_reminder_days)
        cursor = DatabaseUtils.execute_query(conn,
            "SELECT contract_no, end_date, house_no, lessee, monthly_rent FROM contracts WHERE status IN ('执行中','已逾期') AND end_date <= ? ORDER BY end_date", (future.isoformat(),))
        for r in _rows(cursor):
            end = datetime.date.fromisoformat(str(r[1])) if r[1] else today
            result["contract_expiry"].append({
                "contract_no": r[0], "end_date": r[1], "house_no": r[2], "lessee": r[3],
                "monthly_rent": r[4], "days_left": (end - today).days})
        # 租金到期提醒：最新收款期间已过且未结清
        cursor = DatabaseUtils.execute_query(conn, """SELECT r.contract_no, r.period_end, c.house_no, c.lessee, r.payment_status
            FROM rent_records r LEFT JOIN contracts c ON r.contract_no = c.contract_no
            WHERE r.period_end <= ? AND r.payment_status != '已结清'
            ORDER BY r.period_end""", (today.isoformat(),))
        seen = set()
        for r in _rows(cursor):
            if r[0] in seen:
                continue
            seen.add(r[0])
            result["rent_due"].append({"contract_no": r[0], "period_end": r[1], "house_no": r[2],
                                       "lessee": r[3], "payment_status": r[4]})
        # 已逾期合同
        cursor = DatabaseUtils.execute_query(conn,
            "SELECT contract_no, end_date, house_no, lessee FROM contracts WHERE status = '已逾期' ORDER BY end_date")
        for r in _rows(cursor):
            result["overdue"].append({"contract_no": r[0], "end_date": r[1], "house_no": r[2], "lessee": r[3]})
    finally:
        if conn:
            DatabaseUtils.close_connection(conn)
    return result
