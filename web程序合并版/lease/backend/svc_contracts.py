"""合同业务逻辑（从 services.py 拆出，2026-11-17）。

合同列表 / 详情 / 编号生成 / 增删改 / 续签 / 收款明细 / 统计。

**红线**：金额一律走 `DatabaseUtils` 的元分换算层（`MoneyCursor` 只换算
普通 SELECT 列，**禁止** `SUM(deposit)` 之类聚合列）。
"""
import sqlite3
import datetime

from typing import List, Optional, Tuple

from db_utils import DatabaseUtils
from db_money_layer import normalize_amount
from logger_module import log_error, log_info, log_warning, log_debug
# 2026-11-20：业务字段长度 / 数值上限校验（只依赖标准库，模块级导入不会成环）。
from svc_validation import validate_contract

def _contract_filter_clause(search: str = "", statuses: Optional[List[str]] = None,
                            payment_statuses: Optional[List[str]] = None,
                            start_date_from: str = "", end_date_to: str = "") -> tuple:
    """合同列表 / 统计共用的 WHERE 条件（一处定义，保证列表与底部统计口径一致）

    日期条件（均为可选，空值表示不限制；库内日期为 YYYY-MM-DD 文本，可直接比大小）：
      语义 = 「合同租期 与 查询区间 有交集」，即
          合同到期日期 >= start_date_from  且  合同起租日期 <= end_date_to
      这样跨年合同（如 2025-10-25 ~ 2026-10-24）也能被「2026 年度」查到；
      参数名与页面「起租日期 / 到期日期」两个输入框一一对应（取的是框里的值，不是被比较的列）。
      若需改成「合同完全落在区间内」，把下面两个比较符换成 c.start_date >= ? / c.end_date <= ?。
    """
    # 延迟导入：避免与 services 的循环依赖（services 又再导出本模块）。
    from services import CONTRACT_SEARCH_COLS
    conds, params = [], []
    if search:
        like = f"%{search}%"
        conds.append("(" + " OR ".join([f"{c} LIKE ?" for c in CONTRACT_SEARCH_COLS]) + ")")
        params.extend([like] * len(CONTRACT_SEARCH_COLS))
    if statuses:
        conds.append("c.status IN (%s)" % ",".join("?" * len(statuses)))
        params.extend(statuses)
    if payment_statuses:
        conds.append("c.payment_status IN (%s)" % ",".join("?" * len(payment_statuses)))
        params.extend(payment_statuses)
    if start_date_from:
        conds.append("c.end_date >= ?")   # 合同到期不早于区间起点
        params.append(start_date_from)
    if end_date_to:
        conds.append("c.start_date <= ?")  # 合同起租不晚于区间终点
        params.append(end_date_to)
    return (" WHERE " + " AND ".join(conds)) if conds else "", params

def list_contracts(search: str = "", statuses: Optional[List[str]] = None,
                   payment_statuses: Optional[List[str]] = None,
                   start_date_from: str = "", end_date_to: str = "") -> List[dict]:
    # 延迟导入：避免与 services 的循环依赖（services 又再导出本模块）。
    from services import CONTRACT_LIST_SQL, _fix_received_rent, _rows
    conn = None
    try:
        conn = DatabaseUtils.get_connection()
        if not conn:
            return []
        where, params = _contract_filter_clause(search, statuses, payment_statuses,
                                                start_date_from, end_date_to)
        cursor = DatabaseUtils.execute_query(conn, CONTRACT_LIST_SQL + where + " ORDER BY c.contract_no", params)
        rows = _fix_received_rent(cursor, _rows(cursor))
        keys = ["contract_no", "sign_date", "house_no", "house_type", "house_location", "lessee", "tenant",
                "start_date", "end_date", "rent_period_end", "status", "payment_method",
                "monthly_rent", "quarterly_rent", "total_rent", "annual_rent", "deposit", "received_rent",
                "payment_status", "remarks"]
        result = []
        for r in rows:
            d = dict(zip(keys, list(r) + [None] * (len(keys) - len(r))))
            # 应收总租金 = 合同总租 - 已收（租金调整后 total_rent 为含首尾分段累加口径）
            try:
                d["receivable_rent"] = max(0.0, float(d.get("total_rent") or 0) - float(d.get("received_rent") or 0))
            except Exception:
                d["receivable_rent"] = 0.0
            result.append(d)
        return result
    finally:
        if conn:
            DatabaseUtils.close_connection(conn)

def get_contract(contract_no: str) -> Optional[dict]:
    conn = None
    try:
        conn = DatabaseUtils.get_connection()
        if not conn:
            return None
        cursor = DatabaseUtils.execute_query(conn, "SELECT * FROM contracts WHERE contract_no = ?", (contract_no,))
        row = cursor.fetchone() if cursor else None
        if row is None:
            return None
        keys = [d[0] for d in cursor.description] if cursor.description else []
        return dict(zip(keys, row))
    finally:
        if conn:
            DatabaseUtils.close_connection(conn)

def next_contract_no() -> str:
    """生成合同编号: HT + 4位年份 + 3位序号（对齐桌面版 generateContractNo）"""
    current_year = str(datetime.date.today().year)
    conn = None
    try:
        conn = DatabaseUtils.get_connection()
        if not conn:
            return f"HT{current_year}001"
        cursor = conn.cursor()
        cursor.execute("SELECT MAX(contract_no) FROM contracts WHERE contract_no LIKE ?", (f"HT{current_year}%",))
        row = cursor.fetchone()
        max_no = row[0] if row else None
        if max_no:
            try:
                seq = int(str(max_no)[6:]) + 1
            except ValueError:
                seq = 1
        else:
            seq = 1
        return f"HT{current_year}{seq:03d}"
    except Exception:
        return f"HT{current_year}001"
    finally:
        if conn:
            DatabaseUtils.close_connection(conn)

def _calc_rents(sign_date, start_date, end_date, monthly_rent):
    """按原桌面版规则计算派生租金字段（total_rent 用含首尾整月数，与租金调整分段口径一致）"""
    annual_rent = float(monthly_rent or 0) * 12
    try:
        s = datetime.datetime.strptime(start_date, "%Y-%m-%d")
        e = datetime.datetime.strptime(end_date, "%Y-%m-%d")
        months = (e.year - s.year) * 12 + (e.month - s.month)
        if e.day >= s.day:
            months += 1  # 含首尾整月数（对齐 _segment_month_count，修复月初~月末型少算1个月）
        total_rent = float(monthly_rent or 0) * months
    except Exception:
        total_rent = annual_rent
    try:
        sd = datetime.datetime.strptime(sign_date, "%Y-%m-%d")
        sign_year_month = f"{sd.year}-{sd.month:02d}"
    except Exception:
        sign_year_month = datetime.datetime.now().strftime("%Y-%m")
    return sign_year_month, annual_rent, total_rent

def add_contract(data: dict, username: str) -> Tuple[bool, str]:
    # 延迟导入：避免与 services 的循环依赖（services 又再导出本模块）。
    from services import _log_op, normalize_contract_status, normalize_payment_status
    contract_no = (data.get("contract_no") or "").strip()
    if not contract_no:
        return False, "合同编号不能为空"
    # 2026-11-20：字段长度 / 数值上限（此前 data: dict 内的 25+ 个字段零校验）。
    err = validate_contract(data)
    if err:
        return False, err
    # 与编辑入口同一白名单，防绕过 UI 写入非法状态。
    try:
        status = normalize_contract_status(data.get("status"), "执行中")
    except ValueError as e:
        return False, str(e)
    # 2026-11-20（B-1 修复）：金额字段统一数值化（在 float()/_calc_rents 之前）。
    # 原先 monthly_rent 直接 float(...)、deposit / quarterly_rent / water_fee /
    # electricity_fee 用 `data.get(x) or 0` 原样透传 —— 字符串型金额（'-5000'）
    # 既绕过负数校验、又被 SQLite 亲和性转成负数真实入库（已实测复现）；
    # 字符串正数（'5000'）则没走 ×100 元→分换算（差 100 倍）。
    # normalize_amount 负责：转数字、拒负数、拒 bool/NaN/Inf、给中文错误提示。
    try:
        monthly_rent = normalize_amount(data.get("monthly_rent"), "月租金")
        deposit = normalize_amount(data.get("deposit"), "押金")
        quarterly_rent = normalize_amount(data.get("quarterly_rent"), "季租金")
        water_fee = normalize_amount(data.get("water_fee"), "水费")
        electricity_fee = normalize_amount(data.get("electricity_fee"), "电费")
    except ValueError as e:
        return False, str(e)
    # NOT NULL 列的空值兜底：沿用原 `data.get(x) or 0` 的语义（空 → 0，不落 NULL）
    if monthly_rent is None:
        monthly_rent = 0
    if deposit is None:
        deposit = 0
    sign_year_month, annual_rent, total_rent = _calc_rents(
        data.get("sign_date"), data.get("start_date"), data.get("end_date"), monthly_rent
    )
    # 续签来源合同编号（续签预填保存新合同时由前端传入）：
    # 仅当原合同真实存在且不是自己时才记录，避免悬空链接（原合同不存在时静默忽略，不影响新增）
    renewed_from = (data.get("renewed_from") or "").strip() or None
    conn = None
    try:
        conn = DatabaseUtils.get_connection()
        if not conn:
            return False, "无法获取数据库连接"
        if renewed_from:
            if renewed_from == contract_no:
                renewed_from = None
            else:
                _cur = DatabaseUtils.execute_query(
                    conn, "SELECT 1 FROM contracts WHERE contract_no = ?", (renewed_from,))
                if _cur is None or not _cur.fetchone():
                    renewed_from = None
        cur = DatabaseUtils.execute_query(conn, """INSERT INTO contracts (
            contract_no, sign_date, sign_year_month, house_no, house_location, house_area,
            lessor, legal_representative, person_in_charge, contact_phone,
            lessee, tenant, tenant_id, tenant_phone,
            start_date, end_date, status, payment_method, monthly_rent,
            total_rent, annual_rent, deposit, usage, utility_method, water_fee, electricity_fee,
            remarks, quarterly_rent, house_type, attachment_path, payment_status, renewed_from
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (contract_no, data.get("sign_date"), sign_year_month,
         data.get("house_no"), data.get("house_location"), data.get("house_area"),
         data.get("lessor"), data.get("legal_representative"), data.get("person_in_charge"), data.get("contact_phone"),
         data.get("lessee"), data.get("tenant"), data.get("tenant_id"), data.get("tenant_phone"),
         data.get("start_date"), data.get("end_date"), status, data.get("payment_method"),
         monthly_rent, total_rent, annual_rent, deposit,
         data.get("usage"), data.get("utility_method"), water_fee, electricity_fee,
         data.get("remarks"), quarterly_rent, data.get("house_type"), data.get("attachment_path"),
         normalize_payment_status(data.get("payment_status")), renewed_from))
        if cur is None:
            return False, "合同编号已存在或数据不完整"
        conn.commit()
        _log_op(username, "合同管理", "添加合同", "成功",
                f"合同编号: {contract_no}, 承租方: {data.get('lessee')}"
                + (f", 续签自: {renewed_from}" if renewed_from else ""))
        return True, "合同添加成功"
    except Exception as e:
        return False, f"添加合同失败: {str(e)}"
    finally:
        if conn:
            DatabaseUtils.close_connection(conn)

def update_contract(contract_no: str, data: dict, username: str) -> Tuple[bool, str]:
    # 延迟导入：避免与 services 的循环依赖（services 又再导出本模块）。
    from services import _log_op
    # 2026-11-20：字段长度 / 数值上限（表述见 add_contract 处的说明）。
    err = validate_contract(data)
    if err:
        return False, err
    # 2026-11-20（B-1 修复）：金额字段统一数值化（在 float()/_calc_rents 之前）。
    # 原先 monthly_rent 直接 float(...)、deposit / quarterly_rent / water_fee /
    # electricity_fee 用 `data.get(x) or 0` 原样透传 —— 字符串型金额（'-5000'）
    # 既绕过负数校验、又被 SQLite 亲和性转成负数真实入库（已实测复现）；
    # 字符串正数（'5000'）则没走 ×100 元→分换算（差 100 倍）。
    # normalize_amount 负责：转数字、拒负数、拒 bool/NaN/Inf、给中文错误提示。
    try:
        monthly_rent = normalize_amount(data.get("monthly_rent"), "月租金")
        deposit = normalize_amount(data.get("deposit"), "押金")
        water_fee = normalize_amount(data.get("water_fee"), "水费")
        electricity_fee = normalize_amount(data.get("electricity_fee"), "电费")
    except ValueError as e:
        return False, str(e)
    # NOT NULL 列的空值兜底：沿用原 `data.get(x) or 0` 的语义（空 → 0，不落 NULL）
    if monthly_rent is None:
        monthly_rent = 0
    if deposit is None:
        deposit = 0
    sign_year_month, annual_rent, total_rent = _calc_rents(
        data.get("sign_date"), data.get("start_date"), data.get("end_date"), monthly_rent
    )
    # 状态白名单：表单里「合同状态」下拉是禁用的，但后端不能因此信任入参，
    # 否则可直接构造 PUT 写入任意 ≤64 字符的非法状态，污染统计与报表口径。
    try:
        from services import normalize_contract_status
        status = normalize_contract_status(data.get("status"), "执行中")
    except ValueError as e:
        return False, str(e)
    conn = None
    try:
        conn = DatabaseUtils.get_connection()
        if not conn:
            return False, "无法获取数据库连接"
        cur = DatabaseUtils.execute_query(conn, """UPDATE contracts SET
            sign_date = ?, sign_year_month = ?, house_no = ?, house_location = ?, house_area = ?,
            lessor = ?, legal_representative = ?, person_in_charge = ?, contact_phone = ?,
            lessee = ?, tenant = ?, tenant_id = ?, tenant_phone = ?,
            start_date = ?, end_date = ?, status = ?, payment_method = ?, monthly_rent = ?, total_rent = ?, annual_rent = ?, deposit = ?,
            usage = ?, utility_method = ?, water_fee = ?, electricity_fee = ?, remarks = ?, attachment_path = ?
            WHERE contract_no = ?""",
        (data.get("sign_date"), sign_year_month,
         data.get("house_no"), data.get("house_location"), data.get("house_area"),
         data.get("lessor"), data.get("legal_representative"), data.get("person_in_charge"), data.get("contact_phone"),
         data.get("lessee"), data.get("tenant"), data.get("tenant_id"), data.get("tenant_phone"),
         data.get("start_date"), data.get("end_date"), status, data.get("payment_method"),
         monthly_rent, total_rent, annual_rent, deposit,
         data.get("usage"), data.get("utility_method"), water_fee, electricity_fee,
         data.get("remarks"), data.get("attachment_path"), contract_no))
        if cur is None:
            return False, "更新合同失败（数据可能不合法）"
        conn.commit()
        _log_op(username, "合同管理", "编辑合同", "成功", f"合同编号: {contract_no}")
        return True, "合同更新成功"
    except Exception as e:
        return False, f"更新合同失败: {str(e)}"
    finally:
        if conn:
            DatabaseUtils.close_connection(conn)

def delete_contract(contract_no: str, username: str) -> Tuple[bool, str, int]:
    """删除合同：若已发生收款行为则禁止删除。返回 (是否成功, 消息, 收款次数)

    续签联动（2026-09-17）：若被删合同是「续签产生的新合同」（renewed_from 有值；
    历史数据无该值时按同房屋前序已续签合同兜底定位），则在同一事务内把原合同
    is_renewed 复位为「未续签」——删除与状态复位要么同时成功、要么同时回滚，保证数据一致。
    """
    # 延迟导入：避免与 services 的循环依赖（services 又再导出本模块）。
    from services import _log_op
    conn = None
    try:
        conn = DatabaseUtils.get_connection()
        if not conn:
            return False, "无法获取数据库连接", 0
        cursor = conn.cursor()
        cursor.execute("SELECT COUNT(*) FROM rent_records WHERE contract_no = ?", (contract_no,))
        payment_count = cursor.fetchone()[0] or 0
        if payment_count > 0:
            return False, f"该合同已发生 {payment_count} 次收款，不能删除", payment_count
        # 删除前读取续签来源信息（旧数据可能没有 renewed_from 值，需按同房屋前序合同兜底）
        cursor.execute("SELECT renewed_from, house_no, sign_date FROM contracts WHERE contract_no = ?",
                       (contract_no,))
        row = cursor.fetchone()
        if row is None:
            return False, "找不到该合同，可能已被删除", 0
        renewed_from, house_no, sign_date = row[0], row[1], row[2]
        conn.execute("BEGIN TRANSACTION")
        try:
            cursor.execute("DELETE FROM rent_records WHERE contract_no = ?", (contract_no,))
            cursor.execute("DELETE FROM contracts WHERE contract_no = ?", (contract_no,))
            if cursor.rowcount == 0:
                conn.rollback()
                return False, "找不到该合同，可能已被删除", 0
            # 同步复位原合同「续签状态」（与删除同事务，保证数据一致）
            reset_target, reset_note = None, ""
            if renewed_from:
                cursor.execute("SELECT 1 FROM contracts WHERE contract_no = ?", (renewed_from,))
                if cursor.fetchone():
                    reset_target = renewed_from
                    reset_note = f"续签来源合同 {renewed_from}"
                else:
                    # 原合同已不存在（可能已被先行删除）：不阻塞本次删除，仅记录
                    reset_note = f"续签来源合同 {renewed_from} 已不存在，跳过复位"
            elif house_no:
                # 兜底（历史数据无 renewed_from）：同房屋、已标记已续签、签约日期早于被删合同的最近一张
                cursor.execute(
                    """SELECT contract_no FROM contracts
                       WHERE is_renewed = '已续签' AND house_no = ? AND sign_date < ?
                       ORDER BY sign_date DESC LIMIT 1""", (house_no, sign_date or ""))
                r2 = cursor.fetchone()
                if r2:
                    reset_target = r2[0]
                    reset_note = f"按同房屋前序合同兜底定位 {r2[0]}"
            if reset_target:
                cursor.execute(
                    "UPDATE contracts SET is_renewed = '未续签' WHERE contract_no = ? AND is_renewed = '已续签'",
                    (reset_target,))
                if cursor.rowcount:
                    _log_op(username, "合同管理", "删除合同", "成功",
                            f"合同编号: {contract_no}；已同步复位{reset_note}的续签状态为未续签")
                else:
                    # 原合同存在但未处于已续签状态（可能已被人工复位）：不阻塞删除，仅记录
                    _log_op(username, "合同管理", "删除合同", "成功",
                            f"合同编号: {contract_no}；{reset_note}未处于已续签状态，无需复位")
            else:
                _log_op(username, "合同管理", "删除合同", "成功",
                        f"合同编号: {contract_no}；{reset_note or '未找到续签来源合同，仅删除本合同'}")
            conn.commit()
            if reset_target:
                return True, f"合同删除成功，原合同（{reset_target}）续签状态已恢复为未续签", 0
            return True, "合同删除成功", 0
        except sqlite3.Error as e:
            conn.rollback()
            return False, f"删除数据失败: {str(e)}", 0
    finally:
        if conn:
            DatabaseUtils.close_connection(conn)

def get_contract_payments(contract_no: str) -> List[dict]:
    # 延迟导入：避免与 services 的循环依赖（services 又再导出本模块）。
    from services import _rows
    conn = None
    try:
        conn = DatabaseUtils.get_connection()
        if not conn:
            return []
        cursor = DatabaseUtils.execute_query(conn, """SELECT contract_no, lessee, tenant, receipt_date, amount,
            period_start, period_end, account, invoice_date, description, house_no, payment_method, payment_status
            FROM rent_records WHERE contract_no = ? ORDER BY receipt_date""", (contract_no,))
        rows = _rows(cursor)
        keys = ["contract_no", "lessee", "tenant", "receipt_date", "amount", "period_start", "period_end",
                "account", "invoice_date", "description", "house_no", "payment_method", "payment_status"]
        return [dict(zip(keys, r)) for r in rows]
    finally:
        if conn:
            DatabaseUtils.close_connection(conn)

def renew_contract(contract_no: str, username: str) -> Tuple[bool, str]:
    """续签：将原合同标记已完成/已续签"""
    # 延迟导入：避免与 services 的循环依赖（services 又再导出本模块）。
    from services import _log_op
    conn = None
    try:
        conn = DatabaseUtils.get_connection()
        if not conn:
            return False, "无法获取数据库连接"
        cursor = conn.cursor()
        cursor.execute("SELECT is_renewed FROM contracts WHERE contract_no = ?", (contract_no,))
        row = cursor.fetchone()
        if row is None:
            return False, "找不到该合同"
        if row[0] == "已续签":
            return False, f"该合同（{contract_no}）已续签，不能重复续签"
        cursor.execute("UPDATE contracts SET status = '已完成', is_renewed = '已续签' WHERE contract_no = ?", (contract_no,))
        conn.commit()
        _log_op(username, "合同管理", "续签合同", "成功", f"将合同 {contract_no} 状态更新为已完成并标记为已续签")
        return True, "合同状态已更新为已完成（已续签），请创建新合同"
    except Exception as e:
        return False, f"续签失败: {str(e)}"
    finally:
        if conn:
            DatabaseUtils.close_connection(conn)

def contract_statistics(search: str = "", statuses: Optional[List[str]] = None,
                        payment_statuses: Optional[List[str]] = None,
                        start_date_from: str = "", end_date_to: str = "") -> dict:
    """合同列表底部统计信息（对齐原版 ui_contract_tab.updateStatistics 口径）
    支持按搜索词、状态、收款情况、起租/到期日期过滤，使统计值反映当前筛选结果"""
    # 延迟导入：避免与 services 的循环依赖（services 又再导出本模块）。
    from services import PAYMENT_STATUS_PARTIAL, PAYMENT_STATUS_SETTLED, PAYMENT_STATUS_UNSETTLED, _rows
    conn = None
    try:
        conn = DatabaseUtils.get_connection()
        if not conn:
            return {}
        # 构建 WHERE 子句（与 list_contracts 共用同一函数，口径必然一致）
        where, params = _contract_filter_clause(search, statuses, payment_statuses,
                                                start_date_from, end_date_to)
        conds = bool(where)

        # 合同总数 / 状态分布 / 收款情况分布 / 租金合计 / 押金合计
        base_sql = "FROM contracts c LEFT JOIN houses h ON c.house_no = h.house_no"
        cursor = DatabaseUtils.execute_query(conn, f"SELECT COUNT(*) {base_sql}{where}", params)
        total = _rows(cursor)[0][0] if cursor else 0
        cursor = DatabaseUtils.execute_query(conn, f"SELECT c.status, COUNT(*) {base_sql}{where} GROUP BY c.status", params)
        status_counts = {r[0]: r[1] for r in _rows(cursor)}
        cursor = DatabaseUtils.execute_query(conn, f"SELECT c.payment_status, COUNT(*) {base_sql}{where} GROUP BY c.payment_status", params)
        pay_counts = {r[0]: r[1] for r in _rows(cursor)}
        cursor = DatabaseUtils.execute_query(conn,
            f"SELECT SUM(monthly_rent), SUM(quarterly_rent), SUM(annual_rent), SUM(deposit) {base_sql}{where}",
            params)
        sums = _rows(cursor)[0] if cursor else (0, 0, 0, 0)
        # 合同总租合计（含首尾分段累加口径，供应收总租金计算）
        cursor = DatabaseUtils.execute_query(conn,
            f"SELECT SUM(total_rent) {base_sql}{where}", params)
        total_sum = _rows(cursor)[0][0] if cursor else 0
        # 已收租金：仅统计当前过滤合同关联的 rent_records（与列表口径一致）
        if conds:
            contract_nos_sub = f"SELECT c.contract_no {base_sql}{where}"
            cursor = DatabaseUtils.execute_query(
                conn,
                f"SELECT SUM(amount) FROM rent_records r WHERE r.contract_no IN ({contract_nos_sub})",
                params)
        else:
            cursor = DatabaseUtils.execute_query(conn, "SELECT SUM(amount) FROM rent_records")
        received = _rows(cursor)[0][0] if cursor else 0
        # 应收总租金 = 合同总租合计 - 已收（对齐列表「应收总租金」口径，含首尾分段累加）
        try:
            receivable = max(0.0, float(total_sum or 0) - float(received or 0))
        except Exception:
            receivable = 0.0
        return {
            "total": total,
            "status_counts": status_counts,
            "monthly_rent_total": sums[0] or 0,
            "quarterly_rent_total": sums[1] or 0,
            "annual_rent_total": sums[2] or 0,
            "deposit_total": sums[3] or 0,
            "received_rent": received,
            "receivable_rent": receivable,
            "payment_counts": pay_counts,
            "settled_count": pay_counts.get(PAYMENT_STATUS_SETTLED, 0),
            "partial_count": pay_counts.get(PAYMENT_STATUS_PARTIAL, 0),
            "unsettled_count": pay_counts.get(PAYMENT_STATUS_UNSETTLED, 0),
        }
    finally:
        if conn:
            DatabaseUtils.close_connection(conn)
