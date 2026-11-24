# -*- coding: utf-8 -*-
"""
租赁合同管理系统 Web 版 - 业务服务层

所有金额参数/返回均为「元」（execute_query 自动 元↔分 转换，迁移库生效）。
"""
import os
import sqlite3
import datetime
from typing import Optional, List, Tuple

from db_utils import DatabaseUtils
from db_money_layer import normalize_amount

# 以下业务模块已拆分（2026-11-17）；此处再导出，保证外部既有
# `services.xxx` 与 `from services import (...)` 两条路径都不破。
# 以下业务模块已拆分（2026-11-17）；此处**显式**再导出，保证外部既有
# `services.xxx` 与 `from services import (...)` 两条路径都不破。
# ⚠️ 必须显式列举：`import *` 不导出下划线开头的私有符号
#    （如 _contract_filter_clause），而外部确实在用。
from svc_contracts import _contract_filter_clause  # noqa: F401
from svc_contracts import list_contracts  # noqa: F401
from svc_contracts import get_contract  # noqa: F401
from svc_contracts import next_contract_no  # noqa: F401
from svc_contracts import _calc_rents  # noqa: F401
from svc_contracts import add_contract  # noqa: F401
from svc_contracts import update_contract  # noqa: F401
from svc_contracts import delete_contract  # noqa: F401
from svc_contracts import get_contract_payments  # noqa: F401
from svc_contracts import renew_contract  # noqa: F401
from svc_contracts import contract_statistics  # noqa: F401
from svc_rents import _fix_received_rent  # noqa: F401
from svc_rents import _rent_filter_clause  # noqa: F401
from svc_rents import list_rent_records  # noqa: F401
from svc_rents import get_rent_record  # noqa: F401
from svc_rents import recalc_all_payment_statuses  # noqa: F401
from svc_rents import add_rent_record  # noqa: F401
from svc_rents import update_rent_record  # noqa: F401
from svc_rents import delete_rent_record  # noqa: F401
from svc_rents import rent_statistics  # noqa: F401
from svc_master_data import list_houses  # noqa: F401
from svc_master_data import add_house  # noqa: F401
from svc_master_data import update_house  # noqa: F401
from svc_master_data import delete_house  # noqa: F401
from svc_master_data import list_tenants  # noqa: F401
from svc_master_data import add_tenant  # noqa: F401
from svc_master_data import update_tenant  # noqa: F401
from svc_master_data import delete_tenant  # noqa: F401
from svc_master_data import list_landlords  # noqa: F401
from svc_master_data import add_landlord  # noqa: F401
from svc_master_data import update_landlord  # noqa: F401
from svc_master_data import delete_landlord  # noqa: F401
from svc_master_data import list_utility_fees  # noqa: F401
from svc_master_data import add_utility_fee  # noqa: F401
from svc_master_data import update_utility_fee  # noqa: F401
from svc_master_data import delete_utility_fee  # noqa: F401
from svc_master_data import get_house_types  # noqa: F401
from svc_settings_backup import get_reminder_settings  # noqa: F401
from svc_settings_backup import save_reminder_settings  # noqa: F401
from svc_settings_backup import get_auto_backup_settings  # noqa: F401
from svc_settings_backup import save_auto_backup_settings  # noqa: F401
from svc_settings_backup import get_db_path  # noqa: F401
from svc_settings_backup import BACKUP_KEEP_COUNT  # noqa: F401
from svc_settings_backup import _prune_old_backups  # noqa: F401
from svc_settings_backup import _get_offsite_backup_dir  # noqa: F401
from svc_settings_backup import backup_database  # noqa: F401
from svc_settings_backup import restore_database  # noqa: F401
from svc_settings_backup import initialize_database  # noqa: F401
from svc_settings_backup import auth_hash_password  # noqa: F401
from svc_settings_backup import optimize_database  # noqa: F401
from svc_reminders import generate_reminders  # noqa: F401
from svc_reminders import get_reminders  # noqa: F401
from svc_db_switch import inspect_database_file  # noqa: F401
from svc_db_switch import _list_windows_drives  # noqa: F401
from svc_db_switch import _build_db_places  # noqa: F401
from svc_db_switch import list_db_dir_entries  # noqa: F401
from svc_db_switch import switch_database  # noqa: F401
from svc_db_switch import _read_all_accounts  # noqa: F401
from svc_db_switch import _write_accounts_into  # noqa: F401
from svc_db_switch import carry_over_user_accounts  # noqa: F401
from svc_db_switch import create_database  # noqa: F401
from svc_schedule import _get_adjust_param  # noqa: F401
from svc_schedule import _segment_month_count  # noqa: F401
from svc_schedule import _align_effective_day  # noqa: F401
from svc_schedule import _calc_schedule_total_rent  # noqa: F401
from svc_schedule import _init_contract_schedule  # noqa: F401
from svc_schedule import _split_schedule  # noqa: F401
from svc_schedule import _apply_adjustment  # noqa: F401
from svc_schedule import _repair_schedule  # noqa: F401

# 以下业务模块已拆分（2026-11-17）；此处再导出，保证外部既有
# `services.xxx` 与 `from services import (...)` 两条路径都不破。
from svc_notes import list_notes  # noqa: F401
from svc_notes import get_note  # noqa: F401
from svc_notes import save_note  # noqa: F401
from svc_notes import delete_note  # noqa: F401
from svc_notes import get_software_info  # noqa: F401
from svc_notes import save_software_info  # noqa: F401
from svc_runtime_log import get_runtime_logs  # noqa: F401
from svc_runtime_log import _runtime_log_file  # noqa: F401
from svc_runtime_log import clear_runtime_logs  # noqa: F401
from svc_runtime_log import clear_operation_logs  # noqa: F401
from svc_auto_backup import _auto_backup_marker_file  # noqa: F401
from svc_auto_backup import _load_last_auto_backup  # noqa: F401
from svc_auto_backup import _save_last_auto_backup  # noqa: F401
from svc_auto_backup import _auto_backup_due  # noqa: F401
from svc_auto_backup import auto_backup_worker  # noqa: F401
from operation_logger import record_operation
from config_utils import ConfigManager
from logger_module import log_warning, log_debug
from notify import notify_rent_adjustment

# 项目根（lease/）与其下的默认数据目录 Data/。
# 仅用于「文件浏览器」的默认落点提示与 places 快捷入口，不参与路径合法性判断
# （换机迁移 / 网盘库允许落在项目目录之外，见 _validate_admin_db_path 的审计口径）。
PROJECT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PROJECT_DIR_DATA = os.path.join(PROJECT_DIR, "Data")

# ================================================================ 工具
def _rows(cursor):
    """安全取行：cursor 可能为 None"""
    if cursor is None:
        return []
    return cursor.fetchall()


def _now_str():
    return datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


# ================================================================ 收款状态（三态）
# 历史缺陷：原实现只有「已结清 / 未结清」二值，且判据是「本次收款金额 >= 当前欠款余额」。
# 编辑保存时合同「已收」已包含本笔，导致 本次金额 == 余额 时被误判为「已结清」
# （典型：应收 48000、已收 36000、本次收 12000 → 余额 12000 → 误判已结清）。
# 现统一为按「累计已收 vs 合同应收总租」判定，并支持「部分收款」中间态。
PAYMENT_STATUS_SETTLED = "已结清"      # 累计已收 >= 合同应收
PAYMENT_STATUS_PARTIAL = "部分收款"    # 0 < 累计已收 < 合同应收
PAYMENT_STATUS_UNSETTLED = "未结清"    # 累计已收 = 0
VALID_PAYMENT_STATUSES = (PAYMENT_STATUS_SETTLED, PAYMENT_STATUS_PARTIAL, PAYMENT_STATUS_UNSETTLED)

# 分→元换算与四舍五入产生的尾差容忍值（50 分 = 0.5 元）
_PAYMENT_TOLERANCE_CENTS = 50


def normalize_payment_status(value) -> str:
    """把外部传入的收款状态收敛到合法取值，非法值一律回退「未结清」"""
    v = (value or "").strip()
    return v if v in VALID_PAYMENT_STATUSES else PAYMENT_STATUS_UNSETTLED


def compute_payment_status(received_cents, total_cents) -> str:
    """按「累计已收 vs 合同应收总租」判定收款状态。

    入参单位为「分」（与库内金额列一致）：
      应收 <= 0                → 已结清（无应收可收）
      已收 <= 0                → 未结清
      已收 >= 应收 - 0.5 元     → 已结清（容忍分→元换算尾差）
      其余                     → 部分收款
    """
    try:
        total = float(total_cents or 0)
        received = float(received_cents or 0)
    except (TypeError, ValueError):
        return PAYMENT_STATUS_UNSETTLED
    if total <= 0:
        return PAYMENT_STATUS_SETTLED
    if received <= 0:
        return PAYMENT_STATUS_UNSETTLED
    if received >= total - _PAYMENT_TOLERANCE_CENTS:
        return PAYMENT_STATUS_SETTLED
    return PAYMENT_STATUS_PARTIAL


def recalc_contract_payment_status(conn, contract_no) -> Optional[str]:
    """收款状态的唯一真源：按累计已收重算合同表 + 该合同全部收款记录，保证两处一致。

    替代旧的 _sync_payment_status（后者只是把外部传入的状态无差别广播，会把单条
    记录的错误状态扩散到整个合同）。返回重算后的状态；合同不存在时返回 None。
    """
    if not contract_no:
        return None
    cursor = conn.cursor()
    cursor.execute("SELECT total_rent, annual_rent FROM contracts WHERE contract_no = ?", (contract_no,))
    row = cursor.fetchone()
    if not row:
        return None
    total = row[0]
    if total is None or float(total or 0) == 0:
        total = row[1]
    cursor.execute("SELECT COALESCE(SUM(amount), 0) FROM rent_records WHERE contract_no = ?", (contract_no,))
    received = cursor.fetchone()[0] or 0
    status = compute_payment_status(received, total)
    cursor.execute("UPDATE contracts SET payment_status = ? WHERE contract_no = ?", (status, contract_no))
    cursor.execute("UPDATE rent_records SET payment_status = ? WHERE contract_no = ?", (status, contract_no))
    return status


# 合同状态合法取值（Web 版与桌面版一致）；后端唯一白名单，防绕过前端禁用下拉写入任意状态。
VALID_CONTRACT_STATUSES = ("执行中", "已完成", "已逾期", "已中止")


def normalize_contract_status(value, default="执行中") -> str:
    """归一化合同状态：合法值原样返回；空值走默认值；非法值明确拒绝。"""
    s = value.strip() if isinstance(value, str) else ""
    if not s:
        return default
    if s not in VALID_CONTRACT_STATUSES:
        raise ValueError(f"合同状态无效：{s}（应为 {'/'.join(VALID_CONTRACT_STATUSES)}）")
    return s


def derive_contract_status(current_status, payment_status, end_date, today=None,
                           is_renewed="", settled_period_end=None) -> str:
    """合同状态推导的唯一真源：按优先级决定合同应处状态。

    优先级（高 → 低）：
      1. 已中止：人工终止态，任何自动逻辑都不得改写（防收款结清覆盖人工决策）
      2. 已续签且已完成：续签产生的终态，不因收款增减回退
      3. 已结清且本次收款期间截止 ≤ 今天 → 已完成（支持提前收清全期）
      4. 合同 end_date ≤ 今天 → 已结清则已完成，否则已逾期
      5. 其余 → 执行中

    settled_period_end 只在「本次租金记录变动」时传入；到期扫描与删除回退不传，
    从而让删除收款后能按当前合同到期日与收款状态正确回退。
    """
    today = today or datetime.date.today().isoformat()
    if current_status == "已中止":
        return "已中止"
    if is_renewed == "已续签" and current_status == "已完成":
        return "已完成"
    if (payment_status == PAYMENT_STATUS_SETTLED and settled_period_end
            and str(settled_period_end)[:10] <= str(today)):
        return "已完成"
    if end_date and str(end_date)[:10] <= str(today):
        return "已完成" if payment_status == PAYMENT_STATUS_SETTLED else "已逾期"
    return "执行中"


def auto_update_contract_statuses(username: str = "") -> dict:
    """自动更新合同状态（对齐原版 checkAndUpdateExpiredContracts / OverdueContracts）

    统一走 derive_contract_status，只扫描「执行中」且已到期的合同：
      - 已结清 → 已完成；未结清/部分收款 → 已逾期
    已中止、已完成、已逾期一律不再被本函数改写；已续签终态同样受保护。
    返回 {'expired': [...], 'overdue': [...], 'error'?: str}；error 用于前端提示。
    """
    result = {"expired": [], "overdue": []}
    conn = None
    try:
        conn = DatabaseUtils.get_connection()
        if conn is None:
            result["error"] = "无法获取数据库连接"
            return result
        cursor = conn.cursor()
        today = datetime.date.today().isoformat()
        # 单次扫描取代原两条几乎相同的 SQL；条件与推导函数同源，避免口径漂移。
        cursor.execute("""
            SELECT contract_no, house_no, payment_status, end_date
            FROM contracts
            WHERE status = '执行中' AND end_date IS NOT NULL AND end_date != '' AND end_date <= ?
            ORDER BY end_date ASC
        """, (today,))
        rows = cursor.fetchall()
        for contract_no, house_no, pay_status, end_date in rows:
            target = derive_contract_status("执行中", pay_status, end_date, today=today)
            if target == "执行中":
                continue
            cursor.execute("UPDATE contracts SET status = ? WHERE contract_no = ? AND status = '执行中'",
                           (target, contract_no))
            if not cursor.rowcount:
                continue
            result["expired" if target == "已完成" else "overdue"].append(
                {"contract_no": contract_no, "house_no": house_no})
        if result["expired"] or result["overdue"]:
            conn.commit()
            detail = []
            if result["expired"]:
                detail.append(f"已完成 {len(result['expired'])} 个到期已结清合同")
            if result["overdue"]:
                detail.append(f"已逾期 {len(result['overdue'])} 个到期未结清合同")
            _log_op(username, "合同管理", "自动更新合同状态", "成功", "; ".join(detail))
        return result
    except Exception as e:
        try:
            if conn:
                conn.rollback()
        except Exception as rollback_err:
            # 回滚失败说明连接已不可用，且本次操作结果已不确定 —— 必须留痕。
            log_warning(f"操作异常后回滚失败（连接可能已损坏）: {rollback_err}")
        log_warning(f"auto_update_contract_statuses 失败: {e}")
        result["error"] = f"自动更新合同状态失败：{e}"
        return result
    finally:
        if conn:
            DatabaseUtils.close_connection(conn)


def _log_op(username, module, content, result="成功", detail=None):
    try:
        record_operation(username=username, operation_module=module,
                         operation_content=content, operation_result=result, detail=detail)
    except Exception as e:
        # 审计日志写失败不该让业务失败，但必须留痕（否则"操作成功但日志缺失"无从排查）。
        log_warning(f"_log_op: 记录操作日志失败（{module}/{content}）: {e}")


# ================================================================ 合同管理
CONTRACT_LIST_SQL = """
SELECT c.contract_no, c.sign_date, c.house_no, h.house_type, c.house_location, c.lessee, c.tenant,
       c.start_date, c.end_date,
       COALESCE(rp.period_end, '') as rent_period_end,
       c.status, c.payment_method, c.monthly_rent, c.quarterly_rent, c.total_rent, c.annual_rent, c.deposit,
       COALESCE(rr.received_rent, 0) as received_rent,
       c.payment_status, c.remarks
 FROM contracts c
LEFT JOIN houses h ON c.house_no = h.house_no
LEFT JOIN (SELECT contract_no, SUM(amount) AS received_rent FROM rent_records GROUP BY contract_no) rr ON rr.contract_no = c.contract_no
LEFT JOIN (SELECT contract_no, period_end,
                  ROW_NUMBER() OVER (PARTITION BY contract_no ORDER BY receipt_date DESC, id DESC) AS rn
           FROM rent_records) rp
       ON rp.contract_no = c.contract_no AND rp.rn = 1
"""

CONTRACT_SEARCH_COLS = [
    "c.contract_no", "c.sign_date", "c.sign_year_month", "c.house_location",
    "h.house_type", "c.lessor", "c.legal_representative", "c.person_in_charge",
    "c.contact_phone", "c.lessee", "c.tenant", "c.tenant_id", "c.tenant_phone",
    "c.start_date", "c.end_date", "c.status", "c.payment_method", "c.usage",
    "c.utility_method", "c.remarks", "c.payment_status",
]


# 自动备份保留份数（P1-8，2026-09-11）：超过则删除最旧的
# BACKUP_KEEP_COUNT 已随备份模块搬到 svc_settings_backup.py，由其再导出。


# ================================================================ 自动备份调度
_AUTO_BACKUP_CHECK_INTERVAL = 60  # 检查周期（秒）


# ================================================================ 数据库切换
# 切换数据库前必须确认「它确实是本系统可用的库」，否则切过去等于把系统置于
# 半残状态：登录接口查不到 users、列表接口查不到 contracts，表现为大面积 500，
# 而用户看到的只是一句「切换成功」。故统一走「先只读探活校验、后切换」。

# 核心业务表（与 main.py 启动期 _CRITICAL_TABLES 同源口径）。
# notes / reminder_logs / auto_backup_settings / schema_meta 为按需或元数据表，不列入。
REQUIRED_DB_TABLES = (
    "contracts", "rent_records", "rent_adjustments", "rent_schedule",
    "houses", "tenants", "landlords", "utility_fee",
    "users", "reminder_settings", "operation_logs", "system_params",
)

# SQLite 文件魔数（文件头 16 字节）。非 SQLite 容器即使扩展名是 .db 也一律拒绝，
# 否则 sqlite3.connect 会在后续查询时才炸，报错信息对用户毫无指向性。
_SQLITE_MAGIC = b"SQLite format 3\x00"


# ================================================================ 租金调整
# 合同期内租金调整：申请 → 审批 → 落地（拆分租金分段 + 更新当前租金）→ 历史可追溯
# 金额单位约定：services 层一律以「元」工作，execute_query 自动完成元↔分转换。


def _is_admin(conn, username: str) -> bool:
    """按 users 表判定账号是否管理员。

    以**库内角色**为准，不采信调用方传入的角色标记 —— 否则任何调用方
    都能自称管理员来绕过归属校验。

    查不到用户 / 查表失败 → 按「非管理员」处理（失败时收紧权限，而非放宽）。
    """
    try:
        cur = conn.cursor()
        cur.execute("SELECT role FROM users WHERE username=?", (username,))
        row = cur.fetchone()
        return bool(row) and str(row[0] or "").strip() == "管理员"
    except Exception as e:
        log_warning(f"查询用户角色失败（{username}），按非管理员处理: {e}")
        return False


def _rebuild_schedule_after_delete(conn, contract_no: str, exclude_adjust_id: int):
    """删除已通过调整后重建该合同租金分段（从初始段重放剩余已通过调整）。

    返回 (ok, err_msg)。金额单位：初始月租从 rent_schedule 裸读为分；
    重放时与 approve 一致，把每条调整的 old/new 月租分→元后再走 _apply_adjustment。
    """
    cur = conn.cursor()
    cur.execute(
        "SELECT monthly_rent FROM rent_schedule WHERE contract_no=? AND segment_no=1 AND source='initial'",
        (contract_no,)
    )
    row = cur.fetchone()
    if not row:
        return False, "无法确定该合同初始月租，已中止删除（请检查租金分段数据）"
    init_rent_fen = row[0]
    crow = cur.execute(
        "SELECT start_date, end_date FROM contracts WHERE contract_no=?", (contract_no,)
    ).fetchone()
    if not crow or not crow[0] or not crow[1]:
        return False, "合同缺少起止日期，无法重建租金分段"
    start_date, end_date = crow[0], crow[1]
    # 清空并重建：初始段 = 初始月租
    cur.execute("DELETE FROM rent_schedule WHERE contract_no=?", (contract_no,))
    cur.execute(
        "INSERT INTO rent_schedule (contract_no, segment_no, start_date, end_date, monthly_rent, source, created_at) "
        "VALUES (?, 1, ?, ?, ?, 'initial', ?)",
        (contract_no, start_date, end_date, init_rent_fen, _now_str())
    )
    # 重放剩余已通过调整（按生效日升序）
    cur.execute(
        "SELECT * FROM rent_adjustments WHERE contract_no=? AND status='已通过' AND id != ? "
        "ORDER BY effective_date ASC",
        (contract_no, exclude_adjust_id)
    )
    cols = [d[0] for d in cur.description]
    remaining = cur.fetchall()
    for r in remaining:
        adj = dict(zip(cols, r))
        adj["old_monthly_rent"] = float(adj["old_monthly_rent"] or 0) / 100.0
        adj["new_monthly_rent"] = float(adj["new_monthly_rent"] or 0) / 100.0
        _apply_adjustment(conn, adj)
    if not remaining:
        # 无剩余已通过调整：contracts 租金字段恢复初始值（初始月租元）
        init_yuan = float(init_rent_fen) / 100.0
        total_rent = _calc_schedule_total_rent(conn, contract_no)
        DatabaseUtils.execute_query(
            conn,
            "UPDATE contracts SET monthly_rent=?, quarterly_rent=?, annual_rent=?, total_rent=? WHERE contract_no=?",
            (init_yuan, round(init_yuan * 3, 2), round(init_yuan * 12, 2), total_rent, contract_no)
        )
    return True, ""


def _validate_adjustment(conn, contract_no: str, new_rent: float, effective_date: str, exclude_id=None):
    """校验调整合法性。返回 (ok, err_msg)。"""
    if new_rent is None or float(new_rent) <= 0:
        return False, "调整后月租必须大于 0"
    new_rent = float(new_rent)
    cur = conn.cursor()
    cur.execute("SELECT monthly_rent, start_date, end_date, status FROM contracts WHERE contract_no=?", (contract_no,))
    row = cur.fetchone()
    if not row:
        return False, "合同不存在"
    old_rent, start_date, end_date, status = row
    if status not in ("执行中", "已逾期"):
        return False, f"仅「执行中/已逾期」合同可调整，当前状态：{status}"
    if not start_date or not end_date:
        return False, "合同缺少起止日期，无法调整"
    # 生效日对齐起租日
    effective = _align_effective_day(start_date, effective_date)
    if not (start_date < effective < end_date):
        return False, f"生效日期须在租期内（{start_date} ~ {end_date}），且晚于起租日"
    # 统一为元比较（old_rent 裸读为分，转元）
    old_rent_yuan = float(old_rent or 0) / 100.0
    if abs(new_rent - old_rent_yuan) < 0.01:
        return False, "调整后月租与原月租相同，无需调整"
    # 幅度校验（2026-09-01 改：仅提示，不限制——超 ±30% 放行但附带提示；须继续执行下方频率/在途校验）
    hint = ""
    max_ratio = _get_adjust_param(conn, "rent_adjust_max_ratio", 30.0)
    if old_rent_yuan > 0:
        ratio = (new_rent - old_rent_yuan) / old_rent_yuan * 100  # 百分比
        if abs(ratio) > max_ratio:
            hint = f"调整幅度 {ratio:.1f}% 超过 ±{max_ratio:.0f}%（仅提示，不限制）"
    # 频率校验：距上次「已通过」调整生效日 ≥ min_interval_months
    min_interval = _get_adjust_param(conn, "rent_adjust_min_interval_months", 12.0)
    cur.execute(
        "SELECT MAX(effective_date) FROM rent_adjustments WHERE contract_no=? AND status='已通过'",
        (contract_no,)
    )
    last = cur.fetchone()[0]
    if last:
        if last >= effective:
            return False, f"生效日期不能早于上次调整生效日 {last}"
        ly, lm = int(last[:4]), int(last[5:7])
        ey, em = int(effective[:4]), int(effective[5:7])
        diff = (ey - ly) * 12 + (em - lm)
        if diff < min_interval:
            return False, f"距上次调整（{last}）不足 {int(min_interval)} 个月"
    # 无在途申请（同一合同不允许重复发起未决申请）
    cur.execute(
        "SELECT COUNT(*) FROM rent_adjustments WHERE contract_no=? AND status='待审批' "
        + (" AND id != ?" if exclude_id else ""),
        (contract_no, exclude_id) if exclude_id else (contract_no,)
    )
    if cur.fetchone()[0] > 0:
        return False, "该合同已有待审批的调整申请"
    return True, hint


def create_rent_adjustment(data: dict, username: str) -> Tuple[bool, str]:
    """发起租金调整申请（状态=待审批）。old 价取自库（不信任前端）。"""
    contract_no = (data.get("contract_no") or "").strip()
    if not contract_no:
        return False, "合同编号不能为空"
    # 2026-11-20（B-1 修复）：调整后月租先数值化再算数。
    # 原先 `float(data.get("new_monthly_rent") or 0)` 会把 bool/非法字符串
    # 静默吞掉（float(True) → 1.0 元），与「bool 必须拒绝」的口径不一致。
    try:
        new_rent = normalize_amount(data.get("new_monthly_rent"), "调整后月租")
    except ValueError as e:
        return False, str(e)
    effective_date = (data.get("effective_date") or "").strip()
    if not effective_date:
        return False, "生效日期不能为空"
    conn = None
    try:
        conn = DatabaseUtils.get_connection()
        if not conn:
            return False, "无法获取数据库连接"
        # 读旧月租（分，裸读用于幅度计算）+ 起止日（对齐）
        cur = conn.cursor()
        cur.execute("SELECT monthly_rent, start_date, end_date, status FROM contracts WHERE contract_no=?", (contract_no,))
        row = cur.fetchone()
        if not row:
            return False, "合同不存在"
        old_rent_fen, start_date, end_date, status = row
        effective = _align_effective_day(start_date, effective_date)
        ok, err = _validate_adjustment(conn, contract_no, new_rent, effective_date)
        if not ok:
            return False, err
        old_rent = float(old_rent_fen or 0) / 100.0  # 分→元
        ratio = round((new_rent - old_rent) / old_rent * 100, 2) if old_rent else 0
        adjust_type = "上调" if new_rent > old_rent else "下调"
        adjust_no = "TZ" + datetime.datetime.now().strftime("%Y%m%d%H%M%S%f")[:17]
        cursor = DatabaseUtils.execute_query(
            conn,
            "INSERT INTO rent_adjustments (adjust_no, contract_no, adjust_type, old_monthly_rent, new_monthly_rent, "
            "adjust_ratio, effective_date, reason, clause_basis, attachment_path, status, applicant, apply_time, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, '待审批', ?, ?, ?)",
            (adjust_no, contract_no, adjust_type, old_rent, new_rent, ratio, effective,
             data.get("reason") or "", data.get("clause_basis") or "", data.get("attachment_path") or "",
             username, _now_str(), _now_str())
        )
        if cursor is None:
            return False, "调整申请写入失败"
        conn.commit()
        _log_op(username, "租金调整", "发起调整申请", "成功",
                f"合同 {contract_no}：{old_rent:.2f} → {new_rent:.2f} 元/月（{adjust_type} {ratio}%），生效 {effective}")
        notify_rent_adjustment(
            conn, "提交",
            f"【租金调整待审批】合同 {contract_no}：月租 {old_rent:.2f} → {new_rent:.2f} 元/月（{adjust_type} {ratio}%），生效 {effective}。申请人 {username}，请及时审批。",
            f"租金调整待审批：合同 {contract_no}，月租 {old_rent:.2f}→{new_rent:.2f} 元/月，生效 {effective}",
        )
        return True, err if err else "调整申请已提交，待审批"
    except Exception as e:
        return False, f"发起调整申请失败: {str(e)}"
    finally:
        if conn:
            DatabaseUtils.close_connection(conn)


def approve_rent_adjustment(adjust_id: int, action: str, data: dict, username: str) -> Tuple[bool, str]:
    """审批调整申请。action=approve 通过落地 / reject 驳回。"""
    conn = None
    try:
        conn = DatabaseUtils.get_connection()
        if not conn:
            return False, "无法获取数据库连接"
        cur = conn.cursor()
        cur.execute("SELECT * FROM rent_adjustments WHERE id=?", (adjust_id,))
        row = cur.fetchone()
        if not row:
            return False, "调整申请不存在"
        cols = [d[0] for d in cur.description]
        adjust = dict(zip(cols, row))
        if adjust["status"] != "待审批":
            return False, f"该申请当前状态为「{adjust['status']}」，不可审批"
        # 金额列裸读是分，转元
        old_rent = float(adjust["old_monthly_rent"] or 0) / 100.0
        new_rent = float(adjust["new_monthly_rent"] or 0) / 100.0
        adjust["old_monthly_rent"] = old_rent
        adjust["new_monthly_rent"] = new_rent
        contract_no = adjust["contract_no"]

        if action == "approve":
            ok, err = _validate_adjustment(conn, contract_no, new_rent, adjust["effective_date"], exclude_id=adjust_id)
            if not ok:
                return False, err
            _apply_adjustment(conn, adjust)
            cur.execute(
                "UPDATE rent_adjustments SET status='已通过', approver=?, approve_time=? WHERE id=?",
                (username, _now_str(), adjust_id)
            )
            conn.commit()
            _log_op(username, "租金调整", "审批通过", "成功",
                    f"合同 {contract_no}：月租调整为 {new_rent:.2f} 元/月，生效 {adjust['effective_date']}")
            notify_rent_adjustment(
                conn, "通过",
                f"【租金调整已通过】合同 {contract_no}：月租已调整为 {new_rent:.2f} 元/月，生效 {adjust['effective_date']}。审批人 {username}。",
                f"租金调整已通过：合同 {contract_no}，月租 {new_rent:.2f} 元/月，生效 {adjust['effective_date']}",
            )
            return True, "调整已通过并生效"
        elif action == "reject":
            reject_reason = (data.get("reject_reason") or "").strip()
            if not reject_reason:
                return False, "驳回须填写原因"
            cur.execute(
                "UPDATE rent_adjustments SET status='已驳回', approver=?, reject_reason=?, approve_time=? WHERE id=?",
                (username, reject_reason, _now_str(), adjust_id)
            )
            conn.commit()
            _log_op(username, "租金调整", "审批驳回", "成功",
                    f"合同 {contract_no}：驳回，原因 {reject_reason}")
            notify_rent_adjustment(
                conn, "驳回",
                f"【租金调整已驳回】合同 {contract_no}：调整申请被驳回，原因：{reject_reason}。审批人 {username}。",
                f"租金调整已驳回：合同 {contract_no}，原因 {reject_reason}",
            )
            return True, "已驳回该调整申请"
        else:
            return False, "无效的审批动作"
    except Exception as e:
        return False, f"审批失败: {str(e)}"
    finally:
        if conn:
            DatabaseUtils.close_connection(conn)


def cancel_rent_adjustment(adjust_id: int, username: str) -> Tuple[bool, str]:
    """作废调整申请（仅待审批可作废；且仅申请人本人或管理员可作废）。

    S-2 归属校验（2026-11-20）：原实现任何登录用户都能作废**他人**提交的
    调整申请（横向越权）。现按 rent_adjustments.applicant 校验归属：
      - 申请人本人 → 放行
      - 管理员     → 放行（管理员有权处置任何待审批单）
      - 其余       → 拒绝
    历史数据 applicant 为空的申请单，只能由管理员作废（失败时收紧而非放宽）。
    """
    conn = None
    try:
        conn = DatabaseUtils.get_connection()
        if not conn:
            return False, "无法获取数据库连接"
        cur = conn.cursor()
        cur.execute("SELECT status, contract_no, applicant FROM rent_adjustments WHERE id=?", (adjust_id,))
        row = cur.fetchone()
        if not row:
            return False, "调整申请不存在"
        status, contract_no, applicant = row
        if status != "待审批":
            return False, f"仅「待审批」申请可作废，当前状态：{status}"
        # 归属校验：申请人本人 或 管理员
        applicant = (applicant or "").strip()
        if applicant != (username or "").strip() and not _is_admin(conn, username):
            return False, "只能作废本人提交的调整申请"
        cur.execute("UPDATE rent_adjustments SET status='已作废', approve_time=? WHERE id=?", (_now_str(), adjust_id))
        conn.commit()
        _log_op(username, "租金调整", "作废申请", "成功", f"合同 {contract_no}，申请单 #{adjust_id}")
        notify_rent_adjustment(
            conn, "作废",
            f"【租金调整已作废】合同 {contract_no}：申请单 #{adjust_id} 已被 {username} 作废。",
            f"租金调整已作废：合同 {contract_no}，申请单 #{adjust_id}",
        )
        return True, "已作废该调整申请"
    except Exception as e:
        return False, f"作废失败: {str(e)}"
    finally:
        if conn:
            DatabaseUtils.close_connection(conn)


def delete_rent_adjustment(adjust_id: int, username: str) -> Tuple[bool, str]:
    """删除租金调整明细记录（仅管理员，路由层 require_admin 鉴权）。

    - 已通过：删除后重建该合同租金分段（从初始段重放剩余已通过调整），
      重算 total_rent / monthly_rent / quarterly_rent / annual_rent 并同步收款状态；
    - 待审批 / 已驳回 / 已作废：未产生分段，直接删除记录。
    删除前自动备份数据库（sqlite3 backup API，WAL 安全）。
    """
    conn = None
    try:
        conn = DatabaseUtils.get_connection()
        if not conn:
            return False, "无法获取数据库连接"
        cur = conn.cursor()
        cur.execute("SELECT * FROM rent_adjustments WHERE id=?", (adjust_id,))
        row = cur.fetchone()
        if not row:
            return False, "调整记录不存在"
        cols = [d[0] for d in cur.description]
        adjust = dict(zip(cols, row))
        status = adjust["status"]
        contract_no = adjust["contract_no"]
        # 删除前自动备份（WAL 安全；默认目录=项目根 backup/）
        try:
            backup_database()
        except Exception as be:
            return False, f"删除前备份失败，已中止: {str(be)}"
        conn.execute("BEGIN TRANSACTION")
        try:
            if status == "已通过":
                # 合同存在且起止日期完整 → 正常级联重建；否则（合同已删除/缺日期）跳过重建，
                # 仅清理该调整产生的分段残留，仍删除调整记录
                crow2 = cur.execute(
                    "SELECT start_date, end_date FROM contracts WHERE contract_no=?", (contract_no,)
                ).fetchone()
                if crow2 and crow2[0] and crow2[1]:
                    ok, err = _rebuild_schedule_after_delete(conn, contract_no, adjust_id)
                    if not ok:
                        raise ValueError(err)
                    # 同步收款状态：按「累计已收 vs 合同应收」统一重算（裸读分，分-分比较）
                    recalc_contract_payment_status(conn, contract_no)
                else:
                    # 合同不存在（孤儿残留）：清理该调整产生的分段，不重建
                    cur.execute(
                        "DELETE FROM rent_schedule WHERE contract_no=? AND adjust_id=?",
                        (contract_no, adjust_id)
                    )
            cur.execute("DELETE FROM rent_adjustments WHERE id=?", (adjust_id,))
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        _log_op(username, "租金调整", "删除记录", "成功",
                f"合同 {contract_no}，申请单 #{adjust_id}，原状态 {status}")
        notify_rent_adjustment(
            conn, "删除",
            f"【租金调整记录已删除】合同 {contract_no}：申请单 #{adjust_id}（{status}）已被管理员 {username} 删除，相关租金数据已同步更新。",
            f"租金调整记录已删除：合同 {contract_no}，申请单 #{adjust_id}",
        )
        return True, "删除成功，相关数据已同步更新"
    except Exception as e:
        return False, f"删除失败: {str(e)}"
    finally:
        if conn:
            DatabaseUtils.close_connection(conn)


def list_rent_adjustments(statuses=None, search: str = "") -> dict:
    """租金调整列表（含合同承租方/房屋/当前月租）与状态统计。金额均为元。"""
    conn = None
    try:
        conn = DatabaseUtils.get_connection()
        if not conn:
            return {"items": [], "statistics": {}}
        sql = ("SELECT a.id, a.adjust_no, a.contract_no, a.adjust_type, a.old_monthly_rent, a.new_monthly_rent, "
               "a.adjust_ratio, a.effective_date, a.reason, a.clause_basis, a.attachment_path, a.status, "
               "a.applicant, a.approver, a.reject_reason, a.apply_time, a.approve_time, "
               "c.lessee, c.house_no, c.house_location, c.start_date, c.end_date, c.monthly_rent "
               "FROM rent_adjustments a LEFT JOIN contracts c ON c.contract_no = a.contract_no")
        conds, params = [], []
        if statuses:
            conds.append("a.status IN (" + ",".join("?" * len(statuses)) + ")")
            params.extend(statuses)
        if search:
            conds.append("(a.contract_no LIKE ? OR a.adjust_no LIKE ? OR c.lessee LIKE ? OR c.house_no LIKE ?)")
            like = f"%{search}%"
            params.extend([like, like, like, like])
        if conds:
            sql += " WHERE " + " AND ".join(conds)
        sql += " ORDER BY a.id DESC"
        cursor = DatabaseUtils.execute_query(conn, sql, params)
        rows = _rows(cursor)
        items = []
        for r in rows:
            items.append({
                "id": r[0], "adjust_no": r[1], "contract_no": r[2], "adjust_type": r[3],
                "old_monthly_rent": r[4], "new_monthly_rent": r[5], "adjust_ratio": r[6],
                "effective_date": r[7], "reason": r[8], "clause_basis": r[9], "attachment_path": r[10],
                "status": r[11], "applicant": r[12], "approver": r[13], "reject_reason": r[14],
                "apply_time": r[15], "approve_time": r[16],
                "lessee": r[17], "house_no": r[18], "house_location": r[19],
                "start_date": r[20], "end_date": r[21], "current_monthly_rent": r[22],
            })
        # 状态统计
        cur = conn.cursor()
        cur.execute("SELECT status, COUNT(*) FROM rent_adjustments GROUP BY status")
        status_rows = cur.fetchall()
        stat = {"total": sum(v for _, v in status_rows), "pending": 0, "approved": 0,
                "rejected": 0, "cancelled": 0}
        for s, v in status_rows:
            if s == "待审批":
                stat["pending"] = v
            elif s == "已通过":
                stat["approved"] = v
            elif s == "已驳回":
                stat["rejected"] = v
            elif s == "已作废":
                stat["cancelled"] = v
        return {"items": items, "statistics": stat}
    except Exception:
        return {"items": [], "statistics": {}}
    finally:
        if conn:
            DatabaseUtils.close_connection(conn)


def get_rent_schedule(contract_no: str) -> dict:
    """查某合同租金分段（元）与累加总租金。"""
    conn = None
    try:
        conn = DatabaseUtils.get_connection()
        if not conn:
            return {"segments": [], "total_rent": 0, "current_monthly_rent": 0}
        _init_contract_schedule(conn, contract_no)
        cursor = DatabaseUtils.execute_query(
            conn,
            "SELECT segment_no, start_date, end_date, monthly_rent, source, adjust_id FROM rent_schedule "
            "WHERE contract_no=? ORDER BY segment_no",
            (contract_no,)
        )
        segments = [{"segment_no": r[0], "start_date": r[1], "end_date": r[2], "monthly_rent": r[3],
                     "source": r[4], "adjust_id": r[5]} for r in _rows(cursor)]
        total_rent = _calc_schedule_total_rent(conn, contract_no)
        cur = conn.cursor()
        cur.execute("SELECT monthly_rent FROM contracts WHERE contract_no=?", (contract_no,))
        row = cur.fetchone()
        current = float(row[0] or 0) / 100.0 if row else 0
        return {"segments": segments, "total_rent": total_rent, "current_monthly_rent": current}
    except Exception:
        return {"segments": [], "total_rent": 0, "current_monthly_rent": 0}
    finally:
        if conn:
            DatabaseUtils.close_connection(conn)
