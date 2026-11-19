"""租金计划表（从 services.py 拆出，2026-11-17）。

按合同起租日切分月度计划、调租生效日对齐、金额调整与计划重建。
"""
import os
import sqlite3
import datetime
import shutil
import time

from typing import List, Optional, Tuple

from db_utils import DatabaseUtils
from logger_module import log_error, log_info, log_warning, log_debug

def _get_adjust_param(conn, key: str, default: float) -> float:
    """读 system_params 阈值（返回 float）。缺省/解析失败回退 default。"""
    try:
        cur = conn.cursor()
        cur.execute("SELECT value FROM system_params WHERE key=?", (key,))
        row = cur.fetchone()
        if row and row[0] not in (None, ""):
            return float(row[0])
    except Exception as e:
        # 读不到/解析不了就回退 default，属预期；记 debug 便于解释阈值为何没生效。
        log_debug(f"读取系统参数 {key} 失败，回退默认值 {default}: {e}")
    return default

def _segment_month_count(start_date: str, end_date: str) -> int:
    """精确整月数（含首尾月）：月差 + (end.day >= start.day)。

    同日型合同（03-05~03-04）与月初~月末型（01-01~12-31）均正确返回 12，
    修正了旧 _calc_rents 对「月初~月末型」少算 1 个月的口径偏差。
    切分点对齐起租日「日」时满足分段可加性（各段月数之和 == 整段月数）。
    """
    try:
        s = datetime.datetime.strptime(start_date, "%Y-%m-%d")
        e = datetime.datetime.strptime(end_date, "%Y-%m-%d")
        months = (e.year - s.year) * 12 + (e.month - s.month)
        if e.day >= s.day:
            months += 1
        return months
    except Exception:
        return 0

def _align_effective_day(contract_start_date: str, effective_date: str) -> str:
    """将生效日对齐到合同起租日的「日」，保证分段可加性。

    例：起租 03-05，用户选 09-01 → 对齐为 09-05。若该月无对应日（2 月无 30/31），取该月最后一天。
    """
    try:
        s = datetime.datetime.strptime(contract_start_date, "%Y-%m-%d")
        e = datetime.datetime.strptime(effective_date, "%Y-%m-%d")
        day = s.day
        last = (datetime.date(e.year, e.month + 1, 1) - datetime.timedelta(days=1)).day \
            if e.month < 12 else 31
        day = min(day, last)
        return f"{e.year:04d}-{e.month:02d}-{day:02d}"
    except Exception:
        return effective_date

def _calc_schedule_total_rent(conn, contract_no: str) -> float:
    """按 rent_schedule 分段累加全租期总租金（元）。execute_query 已把 monthly_rent 转元。"""
    # 延迟导入：避免与 services 的循环依赖（services 又再导出本模块）。
    from services import _rows
    cursor = DatabaseUtils.execute_query(
        conn,
        "SELECT start_date, end_date, monthly_rent FROM rent_schedule WHERE contract_no=? ORDER BY segment_no",
        (contract_no,)
    )
    total = 0.0
    for sd, ed, mr in _rows(cursor):
        total += float(mr or 0) * _segment_month_count(sd, ed)
    return round(total, 2)

def _init_contract_schedule(conn, contract_no: str) -> bool:
    """幂等初始化合同分段（首段 = 全租期当前月租）。返回是否新增。

    兜底用途：老数据若因故缺分段，后续审批/重算前先补齐。
    """
    # 延迟导入：避免与 services 的循环依赖（services 又再导出本模块）。
    from services import _now_str
    cur = conn.cursor()
    cur.execute("SELECT COUNT(*) FROM rent_schedule WHERE contract_no=?", (contract_no,))
    if cur.fetchone()[0] > 0:
        return False
    cur.execute("SELECT start_date, end_date, monthly_rent FROM contracts WHERE contract_no=?", (contract_no,))
    row = cur.fetchone()
    if not row:
        return False
    start_date, end_date, monthly_rent = row
    if not start_date or not end_date:
        return False
    # 裸读 monthly_rent 是「分」，裸写回 rent_schedule 保持分单位，避免 execute_query 元→分二次换算
    cur.execute(
        "INSERT INTO rent_schedule (contract_no, segment_no, start_date, end_date, monthly_rent, source, created_at) "
        "VALUES (?, 1, ?, ?, ?, 'initial', ?)",
        (contract_no, start_date, end_date, monthly_rent, _now_str())
    )
    conn.commit()
    return True

def _split_schedule(conn, contract_no: str, effective_date: str, new_rent: float, adjust_id: int) -> bool:
    """在 effective_date 处拆分租金分段：找到包含生效日的段，拆为两段，后半段用新价。

    增量式（保历史）：支持同一合同多次调整。旧段 end 截到 effective-1，插入新段 [effective, 原end]。
    """
    # 延迟导入：避免与 services 的循环依赖（services 又再导出本模块）。
    from services import _now_str, _rows
    cursor = DatabaseUtils.execute_query(
        conn,
        "SELECT id, segment_no, start_date, end_date, monthly_rent FROM rent_schedule "
        "WHERE contract_no=? ORDER BY segment_no",
        (contract_no,)
    )
    segs = _rows(cursor)
    if not segs:
        # 无分段则先初始化
        _init_contract_schedule(conn, contract_no)
        return _split_schedule(conn, contract_no, effective_date, new_rent, adjust_id)
    target = None
    for s in segs:
        seg_id, seg_no, sd, ed, mr = s
        if sd <= effective_date <= ed:
            target = s
            break
    if not target:
        # 分段与合同不符（孤儿残留/错段）：自愈重建后再拆，避免静默算错总租
        if _repair_schedule(conn, contract_no):
            return _split_schedule(conn, contract_no, effective_date, new_rent, adjust_id)
        return False
    seg_id, seg_no, sd, ed, old_rent = target
    if effective_date == sd:
        # 生效日恰为段首：整段换新价
        DatabaseUtils.execute_query(
            conn, "UPDATE rent_schedule SET monthly_rent=?, source='adjustment', adjust_id=? WHERE id=?",
            (new_rent, adjust_id, seg_id)
        )
    else:
        eff = datetime.datetime.strptime(effective_date, "%Y-%m-%d")
        seg_a_end = (eff - datetime.timedelta(days=1)).strftime("%Y-%m-%d")
        # 旧段截到 effective-1
        DatabaseUtils.execute_query(conn, "UPDATE rent_schedule SET end_date=? WHERE id=?", (seg_a_end, seg_id))
        # 后续段 segment_no 后移，为新段让位
        conn.cursor().execute(
            "UPDATE rent_schedule SET segment_no = segment_no + 1 WHERE contract_no=? AND segment_no > ?",
            (contract_no, seg_no)
        )
        # 插入新段 [effective, 原end] 新价
        DatabaseUtils.execute_query(
            conn,
            "INSERT INTO rent_schedule (contract_no, segment_no, start_date, end_date, monthly_rent, source, adjust_id, created_at) "
            "VALUES (?, ?, ?, ?, ?, 'adjustment', ?, ?)",
            (contract_no, seg_no + 1, effective_date, ed, new_rent, adjust_id, _now_str())
        )
    return True

def _apply_adjustment(conn, adjust: dict):
    """调整通过后落地：拆分分段 + 更新 contracts 当前租金字段（monthly/quarterly/annual/total）。"""
    contract_no = adjust["contract_no"]
    new_rent = adjust["new_monthly_rent"]  # 元
    effective = adjust["effective_date"]   # 已对齐起租日
    if not _split_schedule(conn, contract_no, effective, new_rent, adjust["id"]):
        raise ValueError(f"租金分段拆分失败（合同 {contract_no} 分段数据异常），审批已中止")
    # 重算全租期总租金（分段累加，元）
    total_rent = _calc_schedule_total_rent(conn, contract_no)
    quarterly = round(new_rent * 3, 2)
    annual = round(new_rent * 12, 2)
    DatabaseUtils.execute_query(
        conn,
        "UPDATE contracts SET monthly_rent=?, quarterly_rent=?, annual_rent=?, total_rent=? WHERE contract_no=?",
        (new_rent, quarterly, annual, total_rent, contract_no)
    )

def _repair_schedule(conn, contract_no: str) -> bool:
    """分段数据与合同不符（孤儿残留/错段）时自愈重建。

    初始月租优先取该合同第一条「已通过」调整的 old_monthly_rent（裸读=分，反映合同初始租金），
    兜底取 contracts.monthly_rent（分）。清空现有分段后按 contracts 起止插入初始段，
    再按 effective_date 升序重放全部已通过调整（金额分→元走 _apply_adjustment）。
    """
    # 延迟导入：避免与 services 的循环依赖（services 又再导出本模块）。
    from services import _now_str
    cur = conn.cursor()
    row = cur.execute(
        "SELECT start_date, end_date FROM contracts WHERE contract_no=?", (contract_no,)
    ).fetchone()
    if not row or not row[0] or not row[1]:
        return False
    start_date, end_date = row
    r = cur.execute(
        "SELECT old_monthly_rent FROM rent_adjustments WHERE contract_no=? AND status='已通过' "
        "ORDER BY effective_date ASC LIMIT 1",
        (contract_no,)
    ).fetchone()
    if r and r[0]:
        init_fen = float(r[0])
    else:
        crow = cur.execute(
            "SELECT monthly_rent FROM contracts WHERE contract_no=?", (contract_no,)
        ).fetchone()
        init_fen = float(crow[0]) if crow and crow[0] else 0
    if init_fen <= 0:
        return False
    cur.execute("DELETE FROM rent_schedule WHERE contract_no=?", (contract_no,))
    cur.execute(
        "INSERT INTO rent_schedule (contract_no, segment_no, start_date, end_date, monthly_rent, source, created_at) "
        "VALUES (?, 1, ?, ?, ?, 'initial', ?)",
        (contract_no, start_date, end_date, init_fen, _now_str())
    )
    adjs = cur.execute(
        "SELECT * FROM rent_adjustments WHERE contract_no=? AND status='已通过' ORDER BY effective_date ASC",
        (contract_no,)
    ).fetchall()
    if adjs:
        cols = [d[0] for d in cur.description]
        for ar in adjs:
            adj = dict(zip(cols, ar))
            adj["old_monthly_rent"] = float(adj["old_monthly_rent"] or 0) / 100.0
            adj["new_monthly_rent"] = float(adj["new_monthly_rent"] or 0) / 100.0
            _apply_adjustment(conn, adj)
    else:
        init_yuan = init_fen / 100.0
        total_rent = _calc_schedule_total_rent(conn, contract_no)
        DatabaseUtils.execute_query(
            conn,
            "UPDATE contracts SET monthly_rent=?, quarterly_rent=?, annual_rent=?, total_rent=? WHERE contract_no=?",
            (init_yuan, round(init_yuan * 3, 2), round(init_yuan * 12, 2), total_rent, contract_no)
        )
    return True
