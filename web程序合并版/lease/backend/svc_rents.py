"""租金业务逻辑（从 services.py 拆出，2026-11-17）。

租金记录列表 / 详情 / 增删改 / 收款状态重算 / 统计。
"""
import sqlite3
import datetime

from typing import List, Optional, Tuple

from db_utils import DatabaseUtils
from db_money_layer import normalize_amount
from logger_module import log_error, log_info, log_warning, log_debug
# 2026-11-20：业务字段长度 / 数值上限校验（只依赖标准库，模块级导入不会成环）。
from svc_validation import validate_rent_record

# received_rent 列（别名非白名单列）在迁移库需手动 /100
def _fix_received_rent(cursor, rows):
    try:
        if rows and DatabaseUtils._check_money_migrated():
            desc = cursor.description
            idx = None
            if desc:
                for i, d in enumerate(desc):
                    if d and d[0] == 'received_rent':
                        idx = i
                        break
            if idx is not None:
                return [row[:idx] + (row[idx] / 100.0 if row[idx] is not None else 0,) + row[idx+1:] for row in rows]
    except Exception as e:
        # 归一化失败就按原样返回，属回退；记 debug 以免"金额显示成 100 倍"无从解释。
        log_debug(f"租金记录金额归一化失败，按原值返回: {e}")
    return rows

# ================================================================ 租金管理
def _rent_filter_clause(statuses: Optional[List[str]] = None, search: str = "",
                        receipt_date_from: str = "", receipt_date_to: str = "") -> tuple:
    """租金列表 / 统计共用的 WHERE 条件（一处定义，保证列表与底部统计口径一致）

    收款日期为「时点」而非区间，故直接按闭区间过滤（均可选，空值表示不限制）：
      receipt_date_from —— 收款日期不早于该值（r.receipt_date >= ?）
      receipt_date_to   —— 收款日期不晚于该值（r.receipt_date <= ?）
    """
    conds, params = [], []
    if statuses:
        conds.append("r.payment_status IN (%s)" % ",".join("?" * len(statuses)))
        params.extend(statuses)
    if search:
        like = f"%{search}%"
        conds.append("(r.contract_no LIKE ? OR r.lessee LIKE ? OR r.tenant LIKE ? OR c.house_no LIKE ?)")
        params.extend([like] * 4)
    if receipt_date_from:
        conds.append("r.receipt_date >= ?")
        params.append(receipt_date_from)
    if receipt_date_to:
        conds.append("r.receipt_date <= ?")
        params.append(receipt_date_to)
    return (" WHERE " + " AND ".join(conds)) if conds else "", params

def list_rent_records(statuses: Optional[List[str]] = None, search: str = "",
                      receipt_date_from: str = "", receipt_date_to: str = "") -> List[dict]:
    # 延迟导入：避免与 services 的循环依赖（services 又再导出本模块）。
    from services import _rows
    conn = None
    try:
        conn = DatabaseUtils.get_connection()
        if not conn:
            return []
        sql = """SELECT r.id, r.contract_no, c.house_no, r.lessee, r.tenant, r.receipt_date,
                 r.amount, r.period_start, r.period_end, r.account, r.invoice_date, r.description,
                 r.payment_method, r.payment_status, r.monthly_rent
            FROM rent_records r
            LEFT JOIN contracts c ON r.contract_no = c.contract_no"""
        where, params = _rent_filter_clause(statuses, search, receipt_date_from, receipt_date_to)
        if where:
            sql += where
        sql += " ORDER BY r.receipt_date DESC, r.id DESC"
        cursor = DatabaseUtils.execute_query(conn, sql, params)
        rows = _rows(cursor)
        keys = ["id", "contract_no", "house_no", "lessee", "tenant", "receipt_date", "amount",
                "period_start", "period_end", "account", "invoice_date", "description",
                "payment_method", "payment_status", "monthly_rent"]
        return [dict(zip(keys, list(r) + [None] * (len(keys) - len(r)))) for r in rows]
    finally:
        if conn:
            DatabaseUtils.close_connection(conn)

def get_rent_record(record_id: int) -> Optional[dict]:
    conn = None
    try:
        conn = DatabaseUtils.get_connection()
        if not conn:
            return None
        cursor = DatabaseUtils.execute_query(conn, "SELECT * FROM rent_records WHERE id = ?", (record_id,))
        row = cursor.fetchone() if cursor else None
        if row is None:
            return None
        keys = [d[0] for d in cursor.description] if cursor.description else []
        return dict(zip(keys, row))
    finally:
        if conn:
            DatabaseUtils.close_connection(conn)

def recalc_all_payment_statuses(username: str = "") -> Tuple[bool, str, dict]:
    """按「累计已收 vs 合同应收」全量重算收款状态，使合同管理与租金管理两个页面完全一致。

    用于修复历史脏数据（如误判「已结清」的部分收款合同），也可作为日常校准入口。
    返回 (是否成功, 消息, {"changed": [变更明细], "contracts": 处理合同数})
    """
    # 延迟导入：避免与 services 的循环依赖（services 又再导出本模块）。
    from services import _log_op, compute_payment_status
    conn = None
    changed = []
    count = 0
    try:
        conn = DatabaseUtils.get_connection()
        if not conn:
            return False, "无法获取数据库连接", {"changed": changed, "contracts": 0}
        cursor = conn.cursor()
        cursor.execute("SELECT contract_no, lessee, total_rent, annual_rent, payment_status FROM contracts ORDER BY contract_no")
        contracts = cursor.fetchall()
        conn.execute("BEGIN TRANSACTION")
        try:
            for contract_no, lessee, total_rent, annual_rent, old_status in contracts:
                count += 1
                cursor.execute("SELECT COALESCE(SUM(amount), 0) FROM rent_records WHERE contract_no = ?", (contract_no,))
                received = cursor.fetchone()[0] or 0
                total = total_rent if (total_rent is not None and float(total_rent or 0) != 0) else annual_rent
                new_status = compute_payment_status(received, total)
                if new_status != old_status:
                    # 记录变更前该合同名下的收款记录条数，便于报告影响面
                    cursor.execute("SELECT COUNT(*) FROM rent_records WHERE contract_no = ?", (contract_no,))
                    rcnt = cursor.fetchone()[0] or 0
                    changed.append({
                        "contract_no": contract_no, "lessee": lessee,
                        "old_status": old_status, "new_status": new_status,
                        "total_rent": (float(total or 0)) / 100.0,
                        "received": float(received) / 100.0,
                        "rent_records": rcnt,
                    })
                cursor.execute("UPDATE contracts SET payment_status = ? WHERE contract_no = ?", (new_status, contract_no))
                cursor.execute("UPDATE rent_records SET payment_status = ? WHERE contract_no = ?", (new_status, contract_no))
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        msg = f"已重算 {count} 个合同的收款状态，修正 {len(changed)} 处"
        if username:
            _log_op(username, "系统维护", "重算收款状态", "成功", msg)
        return True, msg, {"changed": changed, "contracts": count}
    except Exception as e:
        return False, f"重算收款状态失败: {str(e)}", {"changed": [], "contracts": 0}
    finally:
        if conn:
            DatabaseUtils.close_connection(conn)

def _sync_contract_status_after_rent(conn, contract_no, period_end=None):
    """收款变动后同步合同状态（唯一入口，统一走 services.derive_contract_status）。

    period_end 为本次收款记录的所属期间截止；删除记录或记录改挂到别的合同时不传，
    按当前到期日与收款状态重新推导，从而实现「删收款 → 状态回退」。
    异常只留痕、不阻断收款业务本身。
    """
    from services import _rows, derive_contract_status
    try:
        q = DatabaseUtils.execute_query(
            conn,
            "SELECT status, payment_status, end_date, is_renewed FROM contracts WHERE contract_no = ?",
            (contract_no,))
        rows = _rows(q) if q else []
        if not rows:
            return None
        cur_status, pay_status, end_date, renewed = rows[0]
        target = derive_contract_status(cur_status, pay_status, end_date,
                                        is_renewed=renewed, settled_period_end=period_end or None)
        if target != cur_status:
            conn.cursor().execute("UPDATE contracts SET status = ? WHERE contract_no = ?",
                                  (target, contract_no))
        return target
    except Exception as e:
        log_warning(f"合同 {contract_no} 收款后状态同步失败: {e}")
        return None


def add_rent_record(data: dict, username: str) -> Tuple[bool, str]:
    # 延迟导入：避免与 services 的循环依赖（services 又再导出本模块）。
    from services import PAYMENT_STATUS_SETTLED, _log_op, normalize_payment_status, recalc_contract_payment_status
    contract_no = (data.get("contract_no") or "").strip()
    if not contract_no:
        return False, "合同编号不能为空"
    # 2026-11-20：字段长度 / 数值上限（此前只有「不能为空」）。
    err = validate_rent_record(data)
    if err:
        return False, err
    # 2026-11-20（B-1 修复）：收款金额统一数值化。
    # 原先 `data.get("amount")` 原样透传给 SQL —— 字符串型金额（'-5000'）
    # 既绕过负数校验、又被 SQLite 亲和性转成负数真实入库（已实测复现），
    # 字符串型正数（'5000'）则没走 ×100 元→分换算（差 100 倍）。
    # normalize_amount 负责：转数字、拒负数、拒 bool/NaN/Inf、给中文错误提示。
    try:
        _amount = normalize_amount(data.get("amount"), "收款金额")
    except ValueError as e:
        return False, str(e)
    conn = None
    try:
        conn = DatabaseUtils.get_connection()
        if not conn:
            return False, "无法获取数据库连接"
        conn.execute("BEGIN TRANSACTION")
        try:
            cur = DatabaseUtils.execute_query(conn, """INSERT INTO rent_records (
                contract_no, lessee, tenant, receipt_date, amount, period_start, period_end,
                account, invoice_date, description, payment_status, house_no, payment_method, monthly_rent
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (contract_no, data.get("lessee"), data.get("tenant"),
             data.get("receipt_date"), _amount,
             data.get("period_start"), data.get("period_end"),
             data.get("account"), data.get("invoice_date"),
             data.get("description"), normalize_payment_status(data.get("payment_status")),
             data.get("house_no"), data.get("payment_method"), data.get("monthly_rent")))
            if cur is None:
                conn.rollback()
                return False, "租金记录数据不完整或违反完整性约束"
            # 收款状态一律由「累计已收 vs 合同应收」重算，不采信前端传入值
            recalc_contract_payment_status(conn, contract_no)
            # 合同状态统一推导：已中止/已续签终态不再被收款回写覆盖；
            # 已结清且本次收款期间截止 ≤ 今天 → 已完成，其余按合同到期日判定。
            _sync_contract_status_after_rent(conn, contract_no, data.get("period_end"))
            conn.commit()
            _log_op(username, "租金管理", "添加租金记录", "成功",
                    f"合同编号: {contract_no}, 收款日期: {data.get('receipt_date')}, 金额: {data.get('amount')}")
            return True, "租金记录添加成功"
        except sqlite3.IntegrityError as e:
            conn.rollback()
            return False, f"租金记录数据不完整或违反完整性约束: {str(e)}"
        except sqlite3.Error as e:
            conn.rollback()
            return False, f"数据库错误: {str(e)}"
    finally:
        if conn:
            DatabaseUtils.close_connection(conn)

def update_rent_record(record_id: int, data: dict, username: str) -> Tuple[bool, str]:
    # 延迟导入：避免与 services 的循环依赖（services 又再导出本模块）。
    from services import PAYMENT_STATUS_SETTLED, _log_op, _rows, normalize_payment_status, recalc_contract_payment_status
    # 2026-11-20：字段长度 / 数值上限（表述见 add_rent_record 处的说明）。
    err = validate_rent_record(data)
    if err:
        return False, err
    # 2026-11-20（B-1 修复）：收款金额统一数值化（理由同 add_rent_record）。
    try:
        _amount = normalize_amount(data.get("amount"), "收款金额")
    except ValueError as e:
        return False, str(e)
    conn = None
    try:
        conn = DatabaseUtils.get_connection()
        if not conn:
            return False, "无法获取数据库连接"
        conn.execute("BEGIN TRANSACTION")
        try:
            # 记录可能改挂到别的合同 → 需同时重算新旧两个合同
            old_no = None
            q = DatabaseUtils.execute_query(conn, "SELECT contract_no FROM rent_records WHERE id = ?", (record_id,))
            qrows = _rows(q) if q else []
            if qrows:
                old_no = qrows[0][0]
            cur = DatabaseUtils.execute_query(conn, """UPDATE rent_records SET
                contract_no=?, lessee=?, tenant=?, receipt_date=?, amount=?, period_start=?, period_end=?,
                account=?, invoice_date=?, description=?, payment_status=?, house_no=?, payment_method=?, monthly_rent=?
                WHERE id=?""",
            (data.get("contract_no"), data.get("lessee"), data.get("tenant"),
             data.get("receipt_date"), _amount,
             data.get("period_start"), data.get("period_end"),
             data.get("account"), data.get("invoice_date"),
             data.get("description"), normalize_payment_status(data.get("payment_status")),
             data.get("house_no"), data.get("payment_method"), data.get("monthly_rent"), record_id))
            if cur is None:
                conn.rollback()
                return False, "更新失败（数据可能不合法）"
            new_no = data.get("contract_no")
            recalc_contract_payment_status(conn, new_no)
            if old_no and old_no != new_no:
                recalc_contract_payment_status(conn, old_no)
            # 新合同带本次收款期间；旧合同（记录已迁走）不带期间，按当前口径重判
            _sync_contract_status_after_rent(conn, new_no, data.get("period_end"))
            if old_no and old_no != new_no:
                _sync_contract_status_after_rent(conn, old_no)
            conn.commit()
            _log_op(username, "租金管理", "编辑租金记录", "成功", f"记录ID: {record_id}")
            return True, "租金记录更新成功"
        except sqlite3.Error as e:
            conn.rollback()
            return False, f"更新失败: {str(e)}"
    finally:
        if conn:
            DatabaseUtils.close_connection(conn)

def delete_rent_record(record_id: int, username: str) -> Tuple[bool, str]:
    # 延迟导入：避免与 services 的循环依赖（services 又再导出本模块）。
    from services import _log_op, _rows, recalc_contract_payment_status
    conn = None
    try:
        conn = DatabaseUtils.get_connection()
        if not conn:
            return False, "无法获取数据库连接"
        # 先取被删记录的合同编号（删除后需重算合同收款状态）
        q = DatabaseUtils.execute_query(conn, "SELECT contract_no FROM rent_records WHERE id = ?", (record_id,))
        qrows = _rows(q) if q else []
        DatabaseUtils.execute_query(conn, "DELETE FROM rent_records WHERE id = ?", (record_id,))
        # 删除后重算该合同及其剩余收款记录的收款状态；再按统一口径回退合同状态
        #（已中止/已续签终态受保护，避免删一笔收款把人工决策或续签结果冲掉）
        if qrows:
            no = qrows[0][0]
            recalc_contract_payment_status(conn, no)
            _sync_contract_status_after_rent(conn, no)
        conn.commit()
        _log_op(username, "租金管理", "删除租金记录", "成功", f"记录ID: {record_id}")
        return True, "租金记录删除成功"
    except Exception as e:
        return False, f"删除失败: {str(e)}"
    finally:
        if conn:
            DatabaseUtils.close_connection(conn)

def rent_statistics(statuses: Optional[List[str]] = None, search: str = "",
                    receipt_date_from: str = "", receipt_date_to: str = "") -> dict:
    """租金列表底部统计信息（对齐原版 ui_rent_tab.updateStatistics 口径）
    支持按状态、搜索词、收款日期区间过滤，使统计值反映当前筛选结果
    
    关键实现细节：
    - SUM(amount) 不使用 r. 前缀或 COALESCE 包裹，确保 MoneyCursor 能通过
      r'^(SUM|TOTAL)\\(([\\w]+)\\)$' 检测列名并做分→元转换
    """
    # 延迟导入：避免与 services 的循环依赖（services 又再导出本模块）。
    from services import PAYMENT_STATUS_PARTIAL, PAYMENT_STATUS_SETTLED, PAYMENT_STATUS_UNSETTLED, _rows
    conn = None
    try:
        conn = DatabaseUtils.get_connection()
        if not conn:
            return {}
        # 构建 WHERE 子句（与 list_rent_records 共用同一函数，口径必然一致）
        where, params = _rent_filter_clause(statuses, search, receipt_date_from, receipt_date_to)
        base_sql = "FROM rent_records r LEFT JOIN contracts c ON r.contract_no = c.contract_no"

        # 记录总数
        cursor = DatabaseUtils.execute_query(conn, f"SELECT COUNT(*) {base_sql}{where}", params)
        total = _rows(cursor)[0][0] if cursor else 0
        # 收款情况分布
        cursor = DatabaseUtils.execute_query(conn, f"SELECT r.payment_status, COUNT(*) {base_sql}{where} GROUP BY r.payment_status", params)
        pay_counts = {r[0]: r[1] for r in _rows(cursor)}
        # 收款金额合计
        # SUM(amount) 不带表前缀，MoneyCursor 通过列名 SUM(amount) 检测分→元
        cursor = DatabaseUtils.execute_query(conn, f"SELECT SUM(amount) {base_sql}{where}", params)
        amount_rows = _rows(cursor)
        total_amount = amount_rows[0][0] if amount_rows and amount_rows[0][0] is not None else 0.0

        return {
            "count": total,
            "total_amount": total_amount,
            "settled_count": pay_counts.get(PAYMENT_STATUS_SETTLED, 0),
            "partial_count": pay_counts.get(PAYMENT_STATUS_PARTIAL, 0),
            "unsettled_count": pay_counts.get(PAYMENT_STATUS_UNSETTLED, 0),
        }
    finally:
        if conn:
            DatabaseUtils.close_connection(conn)
