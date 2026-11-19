# -*- coding: utf-8 -*-
"""手抄单取数层（2026-11-17 新增 / 逻辑重写）。

**背景**：原实现（`web_data.list_readings_for_handcopy`）以「上一月的抄表记录」
为清单来源 —— 于是：
  1. 清单里只有「上个月抄过的表」，本月新增的表会漏掉；
  2. 上月无任何记录时整张单子出不来；
  3. 「抄表员」被当作行过滤条件 —— 弹窗里填一个没人用过的名字，
     清单直接变成 0 行，导出返回 400。

**新口径**（按需求重写）：
  1. **清单来源 = 租户**：`tenants` 表 `deactivated = 0` 的记录，取「租户名称」，
     每个租户名称**提取两次** —— 一条「水」、一条「电」，即 2 条待抄表明细。
     表号 / 安装位置从 `meters` 按（租户, 类型）取，取不到留空。
  2. **上期读数 = 逐月向前回溯**：从上一月的抄表记录开始，按
     （租户名称, 类型）匹配，把匹配到的「本期读数」预填为本期记录的「上期读数」；
     上一月没有对应记录就继续向前逐月找，直到匹配到**有值**的月份为止。
  3. 输出待抄表清单。

**「逐月回溯」的等价实现**：把本期之前的全部抄表记录按日期**倒序**一次取回，
对每个（租户名称, 类型）只保留**第一条 `current_reading` 非空**的记录 ——
这正是「从最近一个月开始向前找，直到找到第一个有值的月份」的结果，
但只需一次查询，不必真的按月循环查库。

**红线**：
  - 「抄表员」**不是**查询条件，**不得**用于任何行过滤 —— 它只是页眉标注；
  - 共享可变状态（`DB_PATH` 等）**一律留在 web_data.py**，本模块只引用；
  - 本模块**不反向 import** web_data 的类属性，只在**文件末尾**绑定 `_wd`（防环状导入）。
"""
import os

METER_TYPES = ("水", "电")


# ============ 第 1 步：租户清单（每租户 2 条）============

def list_handcopy_tenants(tenant_id=None, keyword=""):
    """手抄单取数（第 1 步）：在册租户清单，每个租户生成「水 / 电」两条待抄表明细。

    数据源：`tenants` 表 `deactivated = 0` 的记录，取「租户名称」；
    每个租户名称**提取两次**（水表一条、电表一条）——
    即便该租户当前没有登记对应类型的表，也照样生成该行（表号留空），
    保证「在册租户」都能出现在待抄表清单里。

    表号 / 安装位置从 `meters` 按（租户, 类型）取（LEFT JOIN，取不到留空）。

    Args:
        tenant_id: 只取某个租户（None = 全部）
        keyword: 租户名称 / 表编号 关键字
    Returns:
        list[dict]: 每项含 tenant_id / tenant_name / tenant_address /
                    meter_type / meter_no / location
    """
    sql = """SELECT t.id AS tenant_id, t.name AS tenant_name,
                    t.address AS tenant_address,
                    m.meter_no, m.meter_type, m.location
             FROM tenants t
             LEFT JOIN meters m
                    ON m.tenant_id = t.id AND m.meter_type IN ('水', '电')
             WHERE t.deactivated = 0"""
    args = []
    if tenant_id:
        sql += " AND t.id = ?"
        args.append(tenant_id)
    if keyword:
        # 与列表页口径一致：租户名称 或 表编号 命中即算
        sql += (" AND (t.name LIKE ? OR EXISTS ("
                "SELECT 1 FROM meters m2 WHERE m2.tenant_id = t.id"
                " AND m2.meter_no LIKE ?))")
        args += ["%" + keyword + "%", "%" + keyword + "%"]
    sql += " ORDER BY t.id"
    raw = _wd.fetch_all(sql, args)

    # 按租户聚合 → 每租户固定产出 水/电 两条
    by_tenant = {}
    order = []
    for r in raw:
        tid = r["tenant_id"]
        if tid not in by_tenant:
            by_tenant[tid] = {
                "tenant_id": tid,
                "tenant_name": r["tenant_name"],
                "tenant_address": r["tenant_address"] or "",
                "meters": {},
            }
            order.append(tid)
        mt = r["meter_type"]
        # 同一租户同一类型有多块表时，取表号最小的一块（排序稳定）
        if mt in METER_TYPES and mt not in by_tenant[tid]["meters"]:
            by_tenant[tid]["meters"][mt] = {
                "meter_no": r["meter_no"] or "",
                "location": r["location"] or "",
            }

    out = []
    for tid in order:
        t = by_tenant[tid]
        for mt in METER_TYPES:
            m = t["meters"].get(mt) or {"meter_no": "", "location": ""}
            out.append({
                "tenant_id": t["tenant_id"],
                "tenant_name": t["tenant_name"],
                "tenant_address": t["tenant_address"],
                "meter_type": mt,
                "meter_no": m["meter_no"],
                "location": m["location"],
            })
    return out


# ============ 第 2 步：逐月向前回溯上期读数 ============

def list_reading_history_for_handcopy(period):
    """手抄单取数（第 2 步）：本期之前的抄表记录历史，供按（租户名称, 类型）回溯。

    「逐月向前回溯」的等价实现：一次取回本期之前的全部抄表记录（按日期倒序），
    对每个（租户名称, 类型）只保留**第一条 current_reading 非空**的记录 ——
    即「从上一月开始向前逐月找，直到找到第一个有值的月份」。

    Args:
        period: 本期抄表周期 YYYY-MM
    Returns:
        dict: {(租户名称, 类型): {current_reading, reading_date, meter_no, month, reader}}
    """
    period = (period or "").strip()
    if len(period) < 7:
        return {}
    # 本期首日：早于它的记录才可能作为「上期」来源
    before = period[:7] + "-01"
    sql = """SELECT substr(mr.reading_date, 1, 7) AS ym,
                    t.name AS tenant_name,
                    m.meter_type,
                    mr.current_reading,
                    mr.reading_date,
                    m.meter_no,
                    mr.reader
             FROM meter_readings mr
             JOIN meters m ON mr.meter_id = m.id
             LEFT JOIN tenants t ON m.tenant_id = t.id
             WHERE mr.reading_date < ?
             ORDER BY mr.reading_date DESC, mr.id DESC"""
    rows = _wd.fetch_all(sql, (before,))

    hist = {}
    for r in rows:
        key = ((r["tenant_name"] or "").strip(), (r["meter_type"] or "").strip())
        if key in hist:
            continue                      # 已有更近的一条（倒序遍历，先到先得）
        if r["current_reading"] is None:
            continue                      # 该月无数值 → 继续向前回溯
        if not key[0] or not key[1]:
            continue
        hist[key] = {
            "current_reading": r["current_reading"],
            "reading_date": str(r["reading_date"] or "")[:10],
            "meter_no": r["meter_no"] or "",
            "month": r["ym"],
            "reader": r["reader"] or "",
        }
    return hist


def build_handcopy_rows(period, tenant_id=None, keyword=""):
    """手抄单取数（一步到位）：返回「待抄表明细」列表。

    = 第 1 步（租户清单，每租户 水/电 两条）
      + 第 2 步（逐月向前回溯，按（租户名称, 类型）预填上期读数）

    Args:
        period: 本期抄表周期 YYYY-MM
        tenant_id / keyword: 与列表页一致的筛选口径
    Returns:
        list[dict]: 每项含 meter_no / meter_type / tenant_name / address /
                    location / previous_reading / reading_date / reader
    """
    tenants = list_handcopy_tenants(tenant_id, keyword)
    hist = list_reading_history_for_handcopy(period)
    rows = []
    for t in tenants:
        h = hist.get((t["tenant_name"], t["meter_type"])) or {}
        rows.append({
            # 表号优先取当前登记的；该租户当前没有登记该类型的表时，
            # 退回用历史上那块的表号（便于现场识别是哪块表）
            "meter_no": t["meter_no"] or (h.get("meter_no") or ""),
            "meter_type": t["meter_type"],
            "tenant_name": t["tenant_name"],
            "address": t["tenant_address"],
            "location": t["location"],
            # 上期读数 = 回溯到的那个月的「本期读数」
            "previous_reading": h.get("current_reading"),
            # 该上期读数对应的抄表日期 / 抄表人（仅供追溯，不作过滤）
            "reading_date": h.get("reading_date") or "",
            "reader": h.get("reader") or "",
        })
    return rows


# ---- 环状导入的绑定位置：必须在所有定义之后（见文件头说明）----
from core import web_data as _wd  # noqa: E402
