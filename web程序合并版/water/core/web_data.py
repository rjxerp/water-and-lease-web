#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
水电费管理系统 Web 版 - 数据访问层
与桌面版 v1.3.5 数据模型/业务规则保持一致：
  - 表结构：tenants/meters/prices/meter_readings/charges/payments/settlements/users/tenant_types/operation_logs
  - 费用计算：Decimal ROUND_HALF_UP 四舍五入整数元；总费用个位=4 时 +1 改为 5
  - 价格匹配：按租户类型精确匹配优先，否则取 tenant_type='全部'
  - 收费状态：动态计算（已收>=总额=已缴；>0=部分缴纳；否则=未缴）
"""
import os
import re
import time
import ctypes
import logging
import sqlite3
import shutil
from contextlib import contextmanager
from datetime import datetime
from decimal import Decimal, ROUND_HALF_UP
from threading import Lock, RLock

from version import APP_NAME, APP_VERSION

logger = logging.getLogger("web_data")

# ============ 登录失败限速（防暴力破解 S4；2026-10-01 第二批重构）============
# 旧实现只有一个内存字典 _failed_attempts{username: {count, expire}}，存在三个硬伤：
#   1) 维度单一：只按用户名计数，同一 IP 挨个试不同账号完全不受限；
#   2) 可定向锁死：攻击者连打 admin 5 次，就能让真正的管理员 5 分钟登录不进来（拒绝服务）；
#   3) 只在内存里：进程重启即清零，多进程/多副本部署下形同虚设。
#
# 现改为「账号 / 账号+IP / IP」三个维度、各带独立阈值的**滑动窗口**计数，状态落库
# （表 login_attempts，见 SCHEMA），重启与多副本共享同一份计数。
#
# 阈值设计的关键取舍（回应「避免按用户名定向锁死 admin」）：
#   组合维度（pair）阈值最低 → 单个来源 IP 的爆破会在这一层就被拦住；
#   账号维度（acct）阈值显著更高 → **只有来自多个源 IP 的分布式攻击**才可能触发，
#   单源攻击者打不到，因此无法靠刷 admin 把管理员锁在门外。
LOGIN_WINDOW_SECONDS = 300          # 滑动窗口长度（秒）
MAX_LOGIN_ATTEMPTS = 5              # 同一「账号+IP」组合，窗口内失败上限（最先触发；保留旧名）
MAX_LOGIN_ATTEMPTS_ACCOUNT = 20     # 同一账号（跨 IP），窗口内失败上限（需 ≥2 源 IP 才可能触发）
MAX_LOGIN_ATTEMPTS_IP = 20          # 同一 IP（跨账号），窗口内失败上限（拦同源账号扫描）
LOGIN_LOCKOUT_SECONDS = LOGIN_WINDOW_SECONDS   # 兼容旧名：锁定时长 = 滑动窗口长度

_login_lock = Lock()


# → 本组函数已抽到 core/auth_store.py（第三批 Task #20，纯搬运）；公共入口在 web_data.py 末尾 re-export

# ============ 维护模式与全局写锁（2026-10-01 第二批 · 恢复/备份加固）============
# 场景：管理员点「从备份恢复」时，其它请求可能正在写库。中途被替换/被回滚的库状态
# 会导致「提示恢复成功，但数据其实不一致」。这里做两件事：
#   - 维护开关：恢复期间所有写操作（execute / tx）立刻抛 MaintenanceInProgress，
#     由 app.py 统一转成 503 + 中文提示，而不是让请求改到一半的库上；
#   - 全局写锁：恢复方持有它，从而**等在途写事务先收尾**，再开始覆盖文件。
_maintenance = {"active": False, "reason": ""}
_maintenance_lock = Lock()
_write_lock = RLock()

# 恢复前后做计数比对的核心表
KEY_TABLES = ("tenants", "meters", "prices", "meter_readings",
              "charges", "payments", "settlements", "users")


# → 本组函数已抽到 core/backup_store.py（第三批 Task #20，纯搬运）；公共入口在 web_data.py 末尾 re-export


BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # 项目根（core 包的上一级，整合调整）
DB_PATH = os.path.join(BASE_DIR, "data", "water_electricity.db")
os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)  # 整合调整：数据库移入 data/，确保目录存在
CONFIG_PATH = os.path.join(BASE_DIR, "config.json")
BACKUP_DIR = os.path.join(BASE_DIR, "backups")
# 2026-10-01（P2 密钥治理）：会话密钥独立存放，不再进 config.json。
# 该文件**不进版本库**（也已加入 .gitignore），仅服务端可读。
SECRET_KEY_FILE = os.path.join(BASE_DIR, ".secret_key")
# 费用状态全量刷新的最小间隔（秒）：欠费页会触发刷新，读接口不该每次都重写整张 charges 表
STATUS_REFRESH_MIN_INTERVAL = 60
_status_refresh_lock = Lock()
_last_status_refresh = [0.0]
LOG_DIR = os.path.join(BASE_DIR, "logs")

# 桌面版原系统数据库（首次启动自动复制，Web 版不依赖它）
# C2：候选路径改为可配置——优先读 config.json 的 legacy_db_candidates，
# 否则回退到下列默认路径。
# 2026-11-17：移除了原 K:/ I:/ 两条**特定机器**的绝对路径 —— 换机即失效，
# 且与本注释自相矛盾。机器专属路径请写进 config.json 的 legacy_db_candidates。
DEFAULT_LEGACY_DB_CANDIDATES = [
    # 历史来源位置（K 盘那份）：K://水电费管理系统 v1.3.5-202608172016\water_electricity.db
    # 2026-11-17：原为一条**可执行**的绝对路径候选，因机器专属（换机即失效）
    # 已改为仅保留历史说明 —— 真正要用的历史库目录名仍完整保留在下面那条
    # 相对路径候选里（版本号是历史事实，禁止顺手改）。
    # 若确需从 K 盘那份恢复数据，请手动指定完整路径。
    os.path.join(BASE_DIR, "..", "水电费管理系统 v1.3.5-202608172016", "water_electricity.db"),
]


def get_legacy_db_candidates():
    """返回桌面版遗留库候选路径列表（C2：配置化，便于在不同机器/环境部署）。"""
    settings = get_settings()
    cands = settings.get("legacy_db_candidates")
    if isinstance(cands, list) and cands:
        return [str(x) for x in cands]
    return list(DEFAULT_LEGACY_DB_CANDIDATES)

SCHEMA = """
CREATE TABLE IF NOT EXISTS tenants (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT NOT NULL,
        type TEXT NOT NULL,
        address TEXT NOT NULL,
        contact_person TEXT NOT NULL,
        phone TEXT NOT NULL,
        email TEXT,
        create_time DATETIME DEFAULT CURRENT_TIMESTAMP,
        update_time DATETIME DEFAULT CURRENT_TIMESTAMP
    , deactivated INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS meters (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        meter_no TEXT NOT NULL UNIQUE,
        meter_type TEXT NOT NULL,
        tenant_id INTEGER NOT NULL,
        location TEXT NOT NULL,
        initial_reading REAL NOT NULL DEFAULT 0,
        status TEXT NOT NULL DEFAULT '正常',
        create_time DATETIME DEFAULT CURRENT_TIMESTAMP,
        update_time DATETIME DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY (tenant_id) REFERENCES tenants(id) ON DELETE CASCADE);
CREATE TABLE IF NOT EXISTS prices (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        resource_type TEXT NOT NULL,
        tenant_type TEXT,
        price REAL NOT NULL,
        start_date DATE NOT NULL,
        end_date DATE,
        create_time DATETIME DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS meter_readings (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        meter_id INTEGER NOT NULL,
        reading_date DATE NOT NULL,
        current_reading REAL NOT NULL,
        previous_reading REAL NOT NULL,
        usage REAL NOT NULL,
        reader TEXT NOT NULL,
        create_time DATETIME DEFAULT CURRENT_TIMESTAMP, adjustment REAL NOT NULL DEFAULT 0, remark TEXT,
        FOREIGN KEY (meter_id) REFERENCES meters(id) ON DELETE CASCADE);
CREATE TABLE IF NOT EXISTS charges (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        tenant_id INTEGER NOT NULL,
        month TEXT NOT NULL,
        water_usage REAL NOT NULL,
        water_price REAL NOT NULL,
        water_charge REAL NOT NULL,
        electricity_usage REAL NOT NULL,
        electricity_price REAL NOT NULL,
        electricity_charge REAL NOT NULL,
        total_charge REAL NOT NULL,
        status TEXT NOT NULL DEFAULT '未缴',
        create_time DATETIME DEFAULT CURRENT_TIMESTAMP,
        update_time DATETIME DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY (tenant_id) REFERENCES tenants(id) ON DELETE CASCADE);
CREATE TABLE IF NOT EXISTS payments (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        charge_id INTEGER NOT NULL,
        payment_date DATE NOT NULL,
        amount REAL NOT NULL,
        payment_method TEXT NOT NULL,
        payer TEXT NOT NULL,
        notes TEXT,
        create_time DATETIME DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY (charge_id) REFERENCES charges(id) ON DELETE CASCADE);
CREATE TABLE IF NOT EXISTS settlements (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        settle_date DATE NOT NULL,
        settle_month TEXT NOT NULL,
        total_amount REAL NOT NULL,
        cashier TEXT NOT NULL,
        notes TEXT,
        create_time DATETIME DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS users (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        username TEXT NOT NULL UNIQUE,
        password TEXT NOT NULL,
        role TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT '启用',
        create_time DATETIME DEFAULT CURRENT_TIMESTAMP,
        update_time DATETIME DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS tenant_types (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT NOT NULL UNIQUE,
        description TEXT,
        create_time DATETIME DEFAULT CURRENT_TIMESTAMP,
        update_time DATETIME DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS operation_logs (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        username TEXT NOT NULL,
        operation_type TEXT NOT NULL,
        operation_desc TEXT NOT NULL,
        target_table TEXT,
        target_id INTEGER,
        old_value TEXT,
        new_value TEXT,
        create_time DATETIME DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS login_attempts (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        scope TEXT NOT NULL,
        username TEXT,
        ip TEXT,
        attempt_time REAL NOT NULL);
CREATE INDEX IF NOT EXISTS idx_login_attempts_scope_time
        ON login_attempts(scope, attempt_time);
"""

DEFAULT_SETTINGS = {
    "default_reading_day": "1",        # 抄表默认日（日号）
    "date_format": "%Y-%m-%d",         # 日期格式
    "max_usage_difference": "50",      # 最大用量差
    "auto_backup_days": "7",           # 自动备份间隔（天）
    "last_backup_time": "",
    # 当前库（2026-10-15 起可切到任意目录，故必须记住完整路径）
    "db_file": "",
    "db_path": "",
}


def round_half_up(value) -> int:
    """四舍五入（round-half-up）到整数元，与桌面版一致（Decimal ROUND_HALF_UP）"""
    return int(Decimal(str(value)).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def _month_range(month):
    """把 'YYYY-MM' 转成左闭右开区间 (start, end)，用于对 reading_date 做**区间查询**。

    背景（性能 P2）：原实现用 substr(reading_date,1,7)=? 过滤月份，函数包裹列会让
    索引 idx_meter_readings_date 完全失效，EXPLAIN QUERY PLAN 显示 SCAN meter_readings。
    改成 reading_date >= '2026-09-01' AND reading_date < '2026-10-01' 后即可走索引；
    注意这里**不要**用 LIKE '2026-09%' —— SQLite 的 LIKE 大小写不敏感，BINARY 索引同样用不上。

    非法月份返回 (None, None)，调用方保持原有「查不到数据」的行为。
    """
    m = str(month or "").strip()
    if len(m) != 7 or m[4] != "-":
        return None, None
    try:
        y, mo = int(m[:4]), int(m[5:])
    except ValueError:
        return None, None
    if not (2000 <= y <= 2100) or not (1 <= mo <= 12):
        return None, None
    ny, nm = (y + 1, 1) if mo == 12 else (y, mo + 1)
    return "%04d-%02d-01" % (y, mo), "%04d-%02d-01" % (ny, nm)


def _new_connection():
    """创建一个新数据库连接（WAL + 外键 + busy_timeout）。
    busy_timeout 让并发写冲突时等待而非立即报 'database is locked'（P1/B4 相关）。

    P0：PRAGMA 失败不允许让连接不可用。只读库 / 网络盘上 `journal_mode=WAL`
    会抛 sqlite3.OperationalError，旧实现会让每个请求都直接 500（表现为页面异常）。
    这里逐条容错，仅记录告警。
    """
    conn = sqlite3.connect(DB_PATH, timeout=5)
    conn.row_factory = sqlite3.Row
    for pragma in ("PRAGMA journal_mode=WAL",
                   "PRAGMA foreign_keys=ON",
                   "PRAGMA busy_timeout=5000"):
        try:
            conn.execute(pragma)
        except sqlite3.Error as e:
            logger.warning("连接初始化 %s 失败（已忽略，继续可用）: %s", pragma, e)
    return conn


# B2：文本字段长度上限，防止超长输入撑爆 UI / 操作日志
MAX_TEXT_LEN = 255        # 短文本：名称、编号、类型、电话、联系人、角色、方式、收款人、状态等
MAX_LONG_TEXT_LEN = 1000  # 长文本：地址、邮箱、备注、说明、notes、remark 等


def _check_len(value, field, max_len=MAX_TEXT_LEN):
    """校验文本长度，超长抛 ValueError（调用方捕获后返回友好提示）。

    返回原值（str）以便直接用于 SQL 参数；None 原样返回（NOT NULL 由调用方/DB 约束）。
    """
    if value is None:
        return value
    s = str(value)
    if len(s) > max_len:
        raise ValueError(f"「{field}」输入过长（最长 {max_len} 字），请缩短后重试")
    return s


# ===== 校验下沉（第三批 · Task #18）=====
# 目标：数值范围 / 枚举白名单 / 密码强度统一在**数据层**把关，
# 使 API、Excel 导入、脚本三条入口共用同一道闸门，不再"页面拦了、API 没拦"。
#
# 数值上限依据 2026-10-01 真实库值域定档并留足余量：
#   单价 0.9~6.0 元；抄表读数 0~51246；初始读数 0~253984；用量调整 -1999~1

# --- 数值范围 ---
MAX_PRICE = 10000.0          # 单价上限（元/吨、元/度）
MAX_READING = 100000000.0    # 抄表读数上限（1 亿，够 8 位表；下限 0）
MAX_ADJUSTMENT = 1000000.0   # 用量调整的**绝对值**上限（调整值可为负，实测最小 -1999）
MAX_USAGE = 100000000.0      # 单次用量绝对值上限（用量 = 本期 - 上期 + 调整）

# --- 枚举白名单 ---
# 取值来自前端下拉与既有 Excel 导入校验，且实测库内数据全部落在其中。
TENANT_TYPE_WHITELIST = ("办公室", "门面", "仓库", "住宅", "其他")
RESOURCE_TYPE_WHITELIST = ("水", "电")                       # prices.resource_type
PRICE_TENANT_TYPE_WHITELIST = ("全部",) + TENANT_TYPE_WHITELIST
METER_TYPE_WHITELIST = ("水", "电")
METER_STATUS_WHITELIST = ("正常", "停用", "维修")
ROLE_WHITELIST = ("管理员", "抄表员")
# 登录只认 status == "启用"，其余一律视为停用；"停用" 是历史取值，
# 保留在可写白名单里，避免把老账号的既有状态判成非法而改不动。
USER_STATUS_WHITELIST = ("启用", "禁用", "停用")

# --- 密码策略 ---
PASSWORD_MIN_LEN = 8
# bcrypt 的硬上限：超长部分会被**静默截断**，导致"前 72 字节相同、之后不同"的
# 两个密码被判为同一个，属安全隐患，必须显式拦截而不是依赖库行为。
PASSWORD_MAX_BYTES = 72


def _fmt_num(value):
    """数值提示文案：整数不显示小数点"""
    try:
        f = float(value)
    except (TypeError, ValueError):
        return str(value)
    return str(int(f)) if f == int(f) else str(f)


def _check_num(value, field, min_value=0.0, max_value=None, default=None):
    """数值范围校验，返回 float；非数字 / 超范围抛 ValueError。

    value 为 None 或空串时视为"未填"：default 非 None 取其值，否则视为必填报错。
    """
    if value is None or value == "":
        if default is None:
            raise ValueError(f"「{field}」不能为空")
        return float(default)
    if isinstance(value, bool):
        # bool 是 int 的子类，float(True) == 1.0 会被静默放行，属意外，显式拒绝
        raise ValueError(f"「{field}」必须是数字")
    try:
        num = float(value)
    except (TypeError, ValueError):
        raise ValueError(f"「{field}」必须是数字")
    if num != num or num in (float("inf"), float("-inf")):
        raise ValueError(f"「{field}」不是有效数字")
    if min_value is not None and num < min_value:
        raise ValueError(f"「{field}」不能小于 {_fmt_num(min_value)}")
    if max_value is not None and num > max_value:
        raise ValueError(f"「{field}」不能大于 {_fmt_num(max_value)}")
    return num


def _check_enum(value, field, allowed, default=None):
    """枚举白名单校验，返回去掉首尾空格后的值；不在白名单内抛 ValueError。"""
    s = "" if value is None else str(value).strip()
    if not s:
        if default is None:
            raise ValueError(f"请选择「{field}」")
        return default
    if s not in allowed:
        raise ValueError(f"「{field}」只能是：{'/'.join(allowed)}")
    return s


def _check_date(value, field, allow_empty=False):
    """日期校验，返回归一化后的 YYYY-MM-DD；不合法抛 ValueError。

    与收费日期（validate_payment_date）共用同一套规则与常量：
    容错 / 与 . 分隔符、给 2026-9-3 补零、必须是真实日历日、年份限定 2000-2100。
    allow_empty=True 时空值返回 ""（对应价格"结束日期留空 = 长期有效"）。
    """
    s = ("" if value is None else str(value)).strip()
    if not s:
        if allow_empty:
            return ""
        raise ValueError(f"「{field}」不能为空")
    s = s.replace("/", "-").replace(".", "-")
    if not _DATE_RE.match(s):
        m = _DATE_LOOSE_RE.match(s)
        if not m:
            raise ValueError(f"「{field}」格式不正确：{s}，应为 YYYY-MM-DD（如 2026-09-30）")
        s = "%04d-%02d-%02d" % (int(m.group(1)), int(m.group(2)), int(m.group(3)))
    try:
        d = datetime.strptime(s, "%Y-%m-%d")
    except ValueError:
        raise ValueError(f"「{field}」不存在：{s}，请检查月份与天数")
    if not (DATE_MIN_YEAR <= d.year <= DATE_MAX_YEAR):
        raise ValueError(f"「{field}」超出可接受范围（{DATE_MIN_YEAR}-{DATE_MAX_YEAR}）：{s}")
    return s


def check_password(password, field="密码"):
    """密码强度校验：≥8 位、同时含字母与数字、UTF-8 编码后 ≤72 字节。

    公开函数：蓝图路由层复用同一个实现，保证"页面提示"与"数据层拦截"同源同口径。
    返回原密码；不合规抛 ValueError。
    """
    if not isinstance(password, str) or not password:
        raise ValueError(f"{field}不能为空")
    if len(password) < PASSWORD_MIN_LEN:
        raise ValueError(f"{field}至少 {PASSWORD_MIN_LEN} 位")
    if not any(ch.isalpha() for ch in password):
        raise ValueError(f"{field}必须包含字母")
    if not any(ch.isdigit() for ch in password):
        raise ValueError(f"{field}必须包含数字")
    if len(password.encode("utf-8")) > PASSWORD_MAX_BYTES:
        raise ValueError(f"{field}过长（UTF-8 编码后不得超过 {PASSWORD_MAX_BYTES} 字节）")
    return password


def get_db():
    """获取数据库连接（P1 连接复用）。

    - Web 请求内（Flask app context）：复用『请求级』连接（绑定 flask.g），
      整个请求内的 fetch/execute 共享同一连接，请求结束由 app.py 的
      teardown_appcontext 统一关闭 —— 显著减少反复建连/关连，并降低写冲突锁表概率。
    - 非请求上下文（独立脚本 / 单元测试 import 本模块）：每次返回新连接，
      fetch_one/fetch_all/execute 内部会自动关闭（见 _close_db）。
    """
    try:
        from flask import g, has_app_context
        if has_app_context():
            if "db" not in g:
                g.db = _new_connection()
            return g.db
    except Exception:
        # 有意静默：非请求上下文（独立脚本 / 单元测试）拿不到 flask.g 属于**预期路径**，
        # 直接回退到独立连接即可，记日志只会制造噪声。
        pass
    return _new_connection()


def _close_db(conn):
    """关闭连接：仅当『非请求上下文』才真正关闭；请求内的共享连接交给 teardown 统一关闭（P1）。"""
    try:
        from flask import g, has_app_context
        if has_app_context() and getattr(g, "db", None) is conn:
            return
    except Exception:
        # 有意静默：同上，取不到请求上下文属预期，继续走下面的正常关闭流程。
        pass
    try:
        conn.close()
    except Exception as e:
        # 只有连接已损坏才会关失败；记 debug 便于解释后续出现的连接泄漏。
        logger.debug("关闭数据库连接失败: %s", e)


def get_system_overview():
    """汇总「关于」模块所需的系统信息：版本、数据库、各表记录数、备份数。
    任何单表统计失败都不影响整体（返回 0），保证接口稳健。"""
    import os
    try:
        db_size = os.path.getsize(DB_PATH) if os.path.exists(DB_PATH) else 0
    except Exception as e:
        logger.warning("获取数据库文件大小失败: %s", e)
        db_size = 0
    backup_count = 0
    try:
        if os.path.isdir(BACKUP_DIR):
            backup_count = len([f for f in os.listdir(BACKUP_DIR)
                                 if f.lower().endswith(('.db', '.sqlite', '.sqlite3', '.bak'))])
    except Exception as e:
        logger.warning("统计备份文件数失败: %s", e)
        backup_count = 0

    def cnt(table):
        try:
            row = fetch_one(f"SELECT COUNT(*) AS n FROM {table}")
            return row["n"] if row else 0
        except Exception as e:
            # E3：不再静默吞掉异常（原实现返回 0 但无日志），记录便于排查
            logger.warning("统计表 %s 记录数失败: %s", table, e)
            return 0

    return {
        "system_name": APP_NAME,
        "version": APP_VERSION,
        "db_path": DB_PATH,
        "db_size": db_size,
        "backup_count": backup_count,
        "counts": {
            "tenants": cnt("tenants"),
            "meters": cnt("meters"),
            "prices": cnt("prices"),
            "readings": cnt("meter_readings"),
            "charges": cnt("charges"),
            "payments": cnt("payments"),
            "settlements": cnt("settlements"),
            "users": cnt("users"),
        },
    }


def _sync_schema(attempts=3, timeout=5):
    """对已有库补齐可能缺失的表（兼容旧库）。

    SCHEMA 全部为 CREATE TABLE IF NOT EXISTS，属幂等操作，执行失败不影响已有数据。
    遇到偶发占用（杀软扫描、云同步盘、上次进程残留锁）时短暂重试。
    返回 (ok, err)，由调用方决定降级策略，本函数不抛异常。
    """
    last_err = None
    for i in range(attempts):
        try:
            conn = sqlite3.connect(DB_PATH, timeout=timeout)
            try:
                conn.execute("PRAGMA busy_timeout=5000")
                conn.executescript(SCHEMA)
            finally:
                conn.close()
            return True, None
        except Exception as e:          # sqlite3.Error / OSError(PermissionError) 等
            last_err = e
            if i < attempts - 1:
                time.sleep(0.4 * (i + 1))
    return False, last_err


def init_database():
    """建库/初始化：首次运行时从桌面版复制数据库，否则仅建表。

    P0 修复（白屏根因）：本函数**不再向外抛异常**。
    旧实现在已有库分支里直接 `conn.executescript(SCHEMA)`，一旦数据库被占用、
    只读或权限不足（云同步盘、杀毒软件扫描、上一次进程未释放 WAL 锁等），
    就会抛出 sqlite3.OperationalError: unable to open database file /
    attempt to write a readonly database，导致 app.py 启动即崩溃、8088 无人监听，
    浏览器打开后是一片空白且没有任何提示，极难排查。
    数据库已存在时建表语句是幂等的，失败无碍既有数据，故降级为告警后继续启动，
    让用户至少能看到登录页或明确报错，而不是白屏。
    """
    global DB_PATH
    try:
        apply_persisted_db()
    except Exception as e:
        logger.warning("应用已保存的数据库选择失败，仍使用默认库: %s", e)
    try:
        if not os.path.exists(DB_PATH):
            copied = False
            for cand in get_legacy_db_candidates():  # C2：使用配置化的候选路径
                if os.path.exists(cand):
                    try:
                        shutil.copy2(cand, DB_PATH)
                        copied = True
                        break
                    except Exception:
                        continue
            if not copied:
                conn = sqlite3.connect(DB_PATH)
                conn.executescript(SCHEMA)
                conn.close()
                # 默认管理员
                _seed_default_user()
            return

        # 已有库：补齐可能缺失的表（兼容旧库）
        ok, err = _sync_schema()
        if not ok:
            logger.warning(
                "数据库结构同步失败，已降级继续启动（不影响既有数据）：%s；"
                "文件：%s。若个别功能报错，请确认该库未被其他程序占用且所在目录可写。",
                err, DB_PATH)
    except Exception as e:
        # 兜底：任何意外都不允许阻断服务启动
        logger.exception("数据库初始化异常，已降级继续启动：%s", e)


# ============ 数据库热切换（2026-10-15 · 设置页「选择数据库」）============
# 需求：管理员在「系统设置 → 选择数据库」里切换数据源，**无需重启**，
# 切换后当前页面（列表/统计）立刻反映新库的数据。
#
# 三条红线（都是踩过的坑）：
#  1. **先校验、后切换**。凡是切不过去的场景（文件不存在 / 不是合法 SQLite /
#     缺核心表 / 打不开），一律在**不碰 DB_PATH** 的前提下返回中文错误，
#     原连接原封不动 —— 绝不能"切一半"把系统指到一个不可用的库上。
#  2. **必须关掉请求级连接**。get_db() 在请求内复用 flask.g.db，它是在旧库上
#     建起来的；只改 DB_PATH 而不关它，本次请求后续查询仍会读到旧库，
#     表现为"提示切换成功、但页面数据没变"这种最难查的假象。
#  3. **整段持维护锁 + 全局写锁**。切换与 backup_store.restore_database 同属
#     「换库」操作，必须等在途写事务收尾，且期间拒绝新写入。

# 切换目标库必须具备的核心表（缺任一张即判定不是本系统的库）
REQUIRED_TABLES = ("tenants", "meters", "prices", "meter_readings",
                   "charges", "payments", "settlements", "users")

DEFAULT_DB_NAME = "water_electricity.db"


def _canon_path(path):
    """把路径规范化成**长路径**形式，用于比较与展示。

    2026-10-15：Windows 上 os.path.abspath 会把长用户名压成 8.3 短名
    （C:\\Users\\ADMINI~1\\...），直接显示给用户非常难懂，也可能与用户在
    文件对话框里看到的路径长得不一样。统一走 realpath 得到长名。
    """
    return os.path.realpath(os.path.normpath(os.path.abspath(path)))


def get_db_dir():
    """**默认**数据库目录（<项目根>/data）。

    2026-10-15：这是「列表来源 / 纯文件名解析基准 / 文件对话框初始目录」的**唯一锚点**，
    必须固定，不能跟着当前 DB_PATH 漂移 —— 一旦跟着漂移，切到外部目录后
    "按文件名切回默认库"就会解析到外部目录去，直接报"文件不存在"。
    """
    return _canon_path(os.path.join(BASE_DIR, "data"))
def _resolve_db_file(name):
    """把用户传入的库名/路径解析为绝对路径。

    两种输入都支持（2026-10-15 放开任意目录）：
      1. **纯文件名**（下方列表选中项）→ 落在**默认 data/ 目录**内（见 get_db_dir）；
      2. **绝对路径**（系统文件对话框选中的结果）→ 原样使用，可跨盘符、跨目录。

    安全口径：仅允许 .db 结尾；绝对路径不做目录穿越拦截（管理员本就该能选任意目录，
    这是本机单用户系统），但**相对路径**（含 ../ 与子目录）一律拒绝 —— 它会以
    data/ 目录为基准解析，在 Web 进程里等于"猜路径"，用户完全看不懂发生了什么。
    返回 (abs_path, err)，err 非空表示非法。
    """
    raw = (name or "").strip()
    if not raw:
        return None, "请选择要使用的数据库"
    if not raw.lower().endswith(".db"):
        return None, "仅支持 .db 数据库文件"
    if os.path.isabs(raw):
        # 兼容用户从地址栏粘贴的路径；_canon_path 顺带把 8.3 短名还原成长名
        return _canon_path(raw), None
    # 非绝对路径：仅接受纯文件名（只存在于默认 data/ 目录），杜绝 ../ 穿越
    if os.path.basename(raw) != raw:
        return None, "非法的数据库路径，请指定完整路径"
    return _canon_path(os.path.join(get_db_dir(), raw)), None


def validate_db_path(path):
    """校验一个数据库路径是否可用。返回 (ok, err, abs_path)。

    依次检查：路径合法 → 文件存在 → 是普通文件 → 扩展名 → **可读** → 是本系统的库。
    「可读」必须真的去 open 一次：文件存在但被占用/无权限时，
    只靠 os.access 判断在 Windows 上并不可靠，实际打开失败才有说服力。
    """
    if not path:
        return False, "请选择要使用的数据库文件", None
    raw = str(path).strip()
    abs_path = os.path.realpath(os.path.abspath(raw)) if os.path.isabs(raw) else None
    if abs_path is None:
        return False, "请提供数据库的完整路径", None
    if os.path.isdir(abs_path):
        # 目录先于扩展名判断：文件夹名一般不以 .db 结尾，但若用户选了名字碰巧
        # 带 .db 的目录（如 x.db 备份夹），必须明确说"这是目录"而不是"不是 .db 文件"
        return False, f"这是一个文件夹，请选择其中的数据库文件：{abs_path}", None
    if not abs_path.lower().endswith(".db"):
        return False, f"「{os.path.basename(abs_path)}」不是 .db 数据库文件", None
    if not os.path.exists(abs_path):
        return False, f"文件不存在：{abs_path}", None
    if not os.path.isfile(abs_path):
        return False, f"不是一个文件：{abs_path}", None
    try:
        with open(abs_path, "rb") as f:
            f.read(16)          # 读文件头即证明可读；读完即关，不长期占用句柄
    except PermissionError:
        return False, f"文件不可读（无访问权限）：{abs_path}", None
    except OSError as e:
        # 最常见的是"另一个程序正在占用该文件"
        return False, f"文件不可读（可能正被其它程序占用）：{abs_path}（{e}）", None
    ok, err = _probe_db(abs_path)
    if not ok:
        return False, err, None
    return True, "", abs_path


def _probe_db(path):
    """只读探活目标库：返回 (ok, err)。

    校验三件事，且**全部只读、不创建文件**（用 mode=ro 的 URI，避免
    误把「拼错的路径」变成一个空库）：
      1) 能打开且是合法 SQLite（查 sqlite_master）；
      2) PRAGMA integrity_check 通过；
      3) 核心表齐全。
    """
    try:
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5)
    except Exception as e:
        return False, f"数据库无法打开：{e}"
    try:
        try:
            conn.execute("SELECT count(*) FROM sqlite_master").fetchone()
        except sqlite3.Error as e:
            return False, f"不是有效的数据库文件：{e}"
        try:
            chk = conn.execute("PRAGMA integrity_check").fetchone()
            if chk and str(chk[0]).lower() != "ok":
                return False, f"数据库损坏（{chk[0]}），已拒绝切换"
        except sqlite3.Error as e:
            return False, f"数据库完整性检查失败：{e}"
        try:
            names = {r[0] for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        except sqlite3.Error as e:
            return False, f"读取表清单失败：{e}"
        missing = [t for t in REQUIRED_TABLES if t not in names]
        if missing:
            return False, f"该库缺少必要数据表（{'、'.join(missing)}），不是本系统的数据库"
    except Exception as e:
        return False, f"数据库校验失败：{e}"
    finally:
        try:
            conn.close()
        except Exception:
            pass
    return True, ""


def list_available_databases():
    """列出 data/ 目录下所有可用数据库（供设置页下拉选择）。

    每项：name / size / mtime / is_current / usable / reason。
    usable=False 的库**照常列出但不可选**，并带上原因，让用户看得见
    「这个文件我认识，但它为什么不能切」而不是凭空消失。
    """
    db_dir = get_db_dir()
    out = []
    try:
        names = sorted(os.listdir(db_dir))
    except Exception as e:
        logger.warning("列出数据库目录失败 %s: %s", db_dir, e)
        return out

    cur_name = os.path.basename(DB_PATH)
    cur_real = os.path.realpath(DB_PATH)
    for n in names:
        # 只认 .db；顺带排除 SQLite 的 -wal / -shm 附属文件
        if not n.lower().endswith(".db") or n.lower().endswith(("-wal.db", "-shm.db")):
            continue
        path = os.path.join(db_dir, n)
        if not os.path.isfile(path):
            continue
        # 2026-10-15：当前库可能已被切到其它目录（绝对路径），故不能只看文件名，
        # 必须比对 realpath，否则会把"同名不同目录"的库误标为"当前使用中"。
        is_cur = os.path.realpath(path) == cur_real
        item = {"name": n, "path": os.path.realpath(path),
                "size": os.path.getsize(path),
                "mtime": datetime.fromtimestamp(os.path.getmtime(path)).strftime("%Y-%m-%d %H:%M:%S"),
                "is_current": is_cur, "usable": True, "reason": ""}
        if is_cur:
            item["reason"] = "当前使用中"
        else:
            ok, err = _probe_db(path)
            item["usable"] = ok
            item["reason"] = err
        out.append(item)

    # 当前库排最前，其余按文件名
    out.sort(key=lambda x: (not x["is_current"], x["name"]))
    return out


def switch_database(name):
    """热切换当前数据库（支持任意目录下的绝对路径）。返回 (ok, msg)。

    成功：DB_PATH 指向新库、请求级连接已丢弃、选择已持久化到 config.json，
    后续任何查询（列表/统计/导出）自动走新库，**无需重启应用**。
    失败：DB_PATH 与现有连接均保持不变，返回明确的中文原因。

    name 既可以是下拉列表里的**文件名**，也可以是文件对话框给出的**完整绝对路径**，
    两者走同一条 _resolve_db_file + validate_db_path 校验链路。
    """
    global DB_PATH

    path, err = _resolve_db_file(name)
    if err:
        return False, err

    # ① 先只读校验（存在性 / 可读性 / 扩展名 / 是否本系统的库）
    #    这一步不碰任何全局状态，失败即原样返回
    ok, err, abs_path = validate_db_path(path)
    if not ok:
        return False, err
    path = abs_path

    if os.path.realpath(path) == os.path.realpath(DB_PATH):
        return False, "该数据库已在使用中"

    old_path = DB_PATH
    try:
        with maintenance_mode("切换数据库"):
            # ② 关掉请求级连接（它连的是旧库），否则本次请求仍读到旧数据
            try:
                from flask import g, has_app_context
                if has_app_context():
                    old_conn = g.pop("db", None)
                    if old_conn is not None:
                        try:
                            old_conn.close()
                        except Exception as ce:
                            logger.warning("切换数据库时关闭旧连接失败: %s", ce)
            except Exception as e:
                logger.warning("切换数据库时清理请求级连接异常: %s", e)

            # ③ 切换数据源 + 复位状态刷新节流（否则新库 60 秒内不重算收费状态）
            DB_PATH = path
            _last_status_refresh[0] = 0.0

            # ④ 落库探活：确认新路径真的能建连接（比文件校验更严格一步）
            probe = _new_connection()
            probe.execute("SELECT count(*) FROM sqlite_master").fetchone()
            probe.close()

            # ⑤ 持久化选择，重启后仍停留在这个库。
            #    存**完整路径**而非文件名：切换后 DB_PATH 可能在 data/ 之外
            #    （用户从任意目录选的文件），只存文件名重启后会指向错误的库。
            save_settings({"db_file": os.path.basename(path), "db_path": path})
    except Exception as e:
        # 任何一步失败都必须把数据源指回原库，绝不留在中间状态
        DB_PATH = old_path
        _last_status_refresh[0] = 0.0
        logger.exception("切换数据库失败，已保持原数据库 %s: %s", old_path, e)
        return False, f"切换失败，已保持原数据库：{e}"

    logger.info("数据库已切换：%s -> %s", old_path, DB_PATH)
    return True, f"已切换到数据库「{os.path.basename(DB_PATH)}」"


def _list_windows_drives():
    """枚举本机**真实存在**的盘符根目录。

    2026-10-15 修复：原实现硬编码 `for letter in "CDEFG"`，
    在有 H:/J:/U: 等盘的机器上会**漏掉真实存在的盘**（实测本机有 C D E F G H J
    七个盘，界面只显示到 G，H 盘上的项目根本没法用快捷按钮跳过去），
    同时在只挂 C/D 两盘的老机器上会显示一堆点不动的空盘符按钮。
    改为向系统问「当前挂载了哪些盘」，挂了几个就显示几个。

    非 Windows 或查询失败时回退 os.path.exists 扫 A~Z。
    """
    drives = []
    try:
        if os.name == "nt":
            import ctypes
            mask = ctypes.windll.kernel32.GetLogicalDrives()   # 位掩码，第 0 位 = A:
            drives = [f"{chr(65 + i)}:\\" for i in range(26) if mask & (1 << i)]
        else:
            drives = ["/"]
    except Exception:
        drives = []
    if not drives:      # 系统接口不可用时的兜底
        drives = [f"{chr(65 + i)}:\\" for i in range(26) if os.path.isdir(f"{chr(65 + i)}:\\")]
    # 双保险：只保留确实能列目录的（排除已分配但未插盘的空盘位，如 I:）
    return [p for p in drives if os.path.isdir(p)]


def _build_places(target):
    """生成「常用位置」快捷按钮列表。

    ⚠️ 2026-10-15 修复的三点（均为实测发现的问题）：
      1. **按 realpath 去重**：原实现只比字符串，盘符大小写（`C:\\` vs `c:\\`）、
         8.3 短名（`ADMINI~1` vs `Administrator`）会让同一个位置出现两个按钮。
      2. **合并同路径条目**：桌面/文档/下载若被用户重定向到同一处（如 OneDrive 接管），
         会生成三个指向同一目录的按钮，界面上就是「重复按钮」。
      3. **不再硬编码盘符**：见 _list_windows_drives。

    Returns:
        [{"label": 显示名, "path": 绝对路径, "disabled": bool, "reason": 不可用原因}]
        disabled 项前端置灰并在 title 里给出原因（如「盘符未插入或设备不可读」）。
    """
    places = []
    seen = set()

    def add(label, path):
        canon = _canon_path(path)
        key = canon.rstrip("\\").lower()
        if key in seen:
            return
        seen.add(key)
        places.append({"label": label, "path": canon,
                       "disabled": False, "reason": ""})

    for label, p in (("默认数据目录", get_db_dir()), ("项目根目录", _canon_path(BASE_DIR))):
        if os.path.isdir(p):
            add(label, p)
    # 桌面 / 文档 / 下载：Windows 上几乎一定存在，最常用的存放位置。
    # 允许重定向：OneDrive 等会把它们移到别处，逐一探测常见变体，
    # 找得到就显示，找不到就跳过（不显示点不动的按钮）。
    home = os.path.expanduser("~")
    for label, subs in (("桌面", ("Desktop", "桌面")),
                        ("文档", ("Documents", "文档")),
                        ("下载", ("Downloads", "下载"))):
        for sub in subs:
            p = os.path.join(home, sub)
            if os.path.isdir(p):
                add(label, p)
                break

    # 各盘符根目录，便于换盘找库。已分配但未插盘的盘位（移动硬盘/光驱）
    # 同样列出来但置灰，让用户知道「盘符在、设备没插」而不是凭空消失。
    try:
        mask = ctypes.windll.kernel32.GetLogicalDrives() if os.name == "nt" else 0
    except Exception:
        mask = 0
    for p in _list_windows_drives():          # 已挂载且可列目录的
        add(p, p)
    if os.name == "nt":                      # 已分配但插不进内容的
        for i in range(26):
            if not (mask & (1 << i)):
                continue
            canon = f"{chr(65 + i).upper()}:\\"
            if canon.rstrip("\\").lower() in seen or os.path.isdir(canon):
                continue
            seen.add(canon.rstrip("\\").lower())
            places.append({"label": canon, "path": canon, "disabled": True,
                           "reason": "盘符已分配但设备未插入或不可读"})
    return places


def list_dir_entries(dir_path):
    """列举目录内容，供设置页的「文件浏览器」弹窗使用。

    **为什么是 Web 目录浏览器而不是系统原生对话框（2026-10-15 实测踩坑）**：
    原生对话框依赖 tkinter，而本项目的解释器（.venv，基础为 WorkBuddy 自带的
    3.13.x 发行版）**根本没有编译 tkinter**，`import tkinter` 直接
    `No module named 'tkinter'`。该模块也不是 pip 能装的（属标准库扩展），
    换解释器又会连累整个虚拟环境。而浏览器 `<input type="file">` 出于安全
    只给 `C:\\fakepath\\` + 文件名，**永远拿不到真实绝对路径**。
    本系统跑在本机（127.0.0.1），由后端列举目录并把绝对路径交给前端，
    是既不破坏环境、又能拿到真实路径的唯一可行方案。

    返回 (ok, data_or_err)：
      - data: {"path": 当前目录, "parent": 上级目录(根目录时为 None),
               "places": 常用位置, "entries": [...]}
      - entries 项：name / path / is_dir / size / mtime / usable / reason
    """
    target = _canon_path(dir_path or get_db_dir())
    if not os.path.exists(target):
        return False, f"目录不存在：{target}"
    if not os.path.isdir(target):
        return False, f"不是一个目录：{target}"
    try:
        with os.scandir(target) as it:      # scandir 比 listdir 省一次 stat
            names = sorted(it, key=lambda e: (not e.is_dir(), e.name.lower()))
    except PermissionError:
        return False, f"无权访问该目录：{target}"
    except OSError as e:
        return False, f"读取目录失败：{target}（{e}）"

    entries = []
    for e in names:
        try:
            is_dir = e.is_dir()
        except OSError:
            continue
        # 目录全部列出；文件只列 .db（选数据库用不上别的）
        if not is_dir and not e.name.lower().endswith(".db"):
            continue
        item = {"name": e.name, "path": _canon_path(e.path), "is_dir": is_dir,
                "size": 0, "mtime": "", "usable": True, "reason": ""}
        if is_dir:
            # 目录也要探测可进入性：System Volume Information、Windows 等目录
            # 列表里显示得出、却双击就报「无权访问」，等于给了个点不动的按钮。
            # 这里直接试列一次，探不动就标记为不可用，前端置灰并给出原因。
            item["reason"] = "文件夹"
            if not os.access(e.path, os.R_OK | os.X_OK):
                item["usable"] = False
                item["reason"] = "没有访问该文件夹的权限"
            else:
                try:
                    with os.scandir(e.path):
                        pass
                except PermissionError:
                    item["usable"] = False
                    item["reason"] = "没有访问该文件夹的权限"
                except OSError as ex:
                    item["usable"] = False
                    item["reason"] = f"无法打开该文件夹：{ex}"
        else:
            try:
                item["size"] = e.stat().st_size
                item["mtime"] = datetime.fromtimestamp(e.stat().st_mtime).strftime("%Y-%m-%d %H:%M:%S")
            except OSError as ex:
                item["usable"] = False
                item["reason"] = f"无法读取文件信息：{ex}"
                entries.append(item)
                continue
            ok, err, _ = validate_db_path(item["path"])
            item["usable"] = ok
            item["reason"] = err
        entries.append(item)

    parent = os.path.dirname(target)
    parent = parent if parent and parent != target else None
    places = _build_places(target)

    return True, {"path": target, "parent": parent, "places": places, "entries": entries}


def get_current_db_name():
    """当前数据库文件名（模板/前端展示用）。"""
    return os.path.basename(DB_PATH)


def get_current_db_path():
    """当前数据库的完整绝对路径（前端展示用，让用户看清数据源到底在哪）。"""
    return _canon_path(DB_PATH)


def apply_persisted_db():
    """启动时应用 config.json 里持久化的数据库选择（2026-10-15）。

    在 init_database() 最前面调用：热切换只改了进程内的 DB_PATH，
    重启后必须靠这里恢复成用户上次选定的库，否则「切换」在重启后失效。

    优先读 db_path（完整路径，跨目录切换后唯一可靠），回退 db_file（旧版本
    只存了文件名，只能落在默认目录内）。两者都无效 → 静默保持默认库，绝不阻断启动。
    """
    global DB_PATH
    settings = get_settings()
    full = (settings.get("db_path") or "").strip()
    name = (settings.get("db_file") or "").strip()
    if full:
        candidate = full
    elif name and name != DEFAULT_DB_NAME:
        p, err = _resolve_db_file(name)
        if err:
            logger.warning("已保存的数据库选择无效（%s），仍使用 %s", err, DEFAULT_DB_NAME)
            return False
        candidate = p
    else:
        return False

    if _canon_path(candidate) == _canon_path(DB_PATH):
        return False
    ok, err, abs_path = validate_db_path(candidate)
    if not ok:
        logger.warning("已保存的数据库不可用（%s），仍使用 %s", err, DEFAULT_DB_NAME)
        return False
    DB_PATH = abs_path
    logger.info("已应用上次选择的数据库：%s", DB_PATH)
    return True


def _seed_default_user():
    """创建默认管理员 admin/admin（仅新建库时）"""
    try:
        import bcrypt
        hashed = bcrypt.hashpw(b"admin", bcrypt.gensalt()).decode()
    except Exception:
        hashed = "admin"
    conn = get_db()
    conn.execute(
        "INSERT INTO users (username, password, role, status) VALUES (?,?,?,?)",
        ("admin", hashed, "管理员", "启用"),
    )
    conn.commit()
    _close_db(conn)


# → 本组函数已抽到 core/settings_store.py（第三批 Task #20，纯搬运）；公共入口在 web_data.py 末尾 re-export


# ============ 通用查询 ============

def fetch_all(sql, args=()):
    conn = get_db()
    try:
        rows = conn.execute(sql, args).fetchall()
        return [dict(r) for r in rows]
    finally:
        _close_db(conn)


def fetch_one(sql, args=()):
    conn = get_db()
    try:
        row = conn.execute(sql, args).fetchone()
        return dict(row) if row else None
    finally:
        _close_db(conn)


def execute(sql, args=()):
    # 2026-10-01（第二批）：维护期间拒绝写入；写期间持全局写锁，
    # 与 maintenance_mode() 互斥，保证「恢复」不会和在途写事务交错。
    _assert_writable()
    with _write_lock:
        conn = get_db()
        try:
            cur = conn.execute(sql, args)
            conn.commit()
            return cur.lastrowid
        finally:
            _close_db(conn)


class _BatchAbort(Exception):
    """内部信号：批量操作中任一子项失败时抛出，用于让 tx() 整体回滚。"""


@contextmanager
def tx():
    """轻量事务上下文（2026-10-01 新增，P2 事务边界）。

    背景：execute() 每条 SQL 自带 commit，批量操作（批量收费等）中途失败会留下
    「成功一半」的中间状态，调用方却只看到「跳过 N 条」。

    用法：
        with tx() as conn:
            conn.execute(...)
            conn.execute(...)
        # 正常退出 → 统一 COMMIT；块内抛异常 → 整体 ROLLBACK

    注意：块内**必须**使用传出来的 conn，不要调用 execute()/fetch_*() 这些便捷函数
    ——它们是各自独立的连接，在持有写锁的事务中再开写连接会互相等待直到超时。
    """
    _assert_writable()
    with _write_lock:
        conn = sqlite3.connect(DB_PATH, timeout=10)
        conn.row_factory = sqlite3.Row
        for pragma in ("PRAGMA foreign_keys=ON", "PRAGMA busy_timeout=10000"):
            try:
                conn.execute(pragma)
            except sqlite3.Error as e:
                # 设置失败不致命（个别 SQLite 构建不支持某 PRAGMA），
                # 记 debug 以便解释之后可能出现的锁等待。
                logger.debug("设置 %s 失败（已忽略）: %s", pragma, e)
        try:
            conn.execute("BEGIN IMMEDIATE")
            yield conn
            conn.commit()
        except Exception:
            try:
                conn.rollback()
            except Exception as re:
                # 回滚都失败说明连接已经不可用，必须留痕（否则会表现为"数据莫名回不去"）。
                logger.warning("事务回滚失败（连接可能已损坏）: %s", re)
            raise
        finally:
            conn.close()


def log_operation(username, op_type, desc, target_table=None, target_id=None, old_value=None, new_value=None):
    """写操作日志"""
    try:
        execute(
            "INSERT INTO operation_logs (username, operation_type, operation_desc, target_table, target_id, old_value, new_value) VALUES (?,?,?,?,?,?,?)",
            (username, op_type, desc, target_table, target_id, old_value, new_value),
        )
    except Exception as e:
        # E4：不再静默吞掉异常（原实现 except: pass），记录便于排查"操作成功但日志缺失"
        logger.warning("写操作日志失败 (%s/%s): %s", op_type, username, e)


# ============ 通用分页 ============

def _paginate(sql, args, page, size):
    """分页执行：page/size 均为有效整数时返回 (当前页行, 总条数)；否则返回 (全部行, 行数)。

    内部调用方（导出/导入/下拉/报表）不传 page/size，拿到完整数据，行为与旧版一致。
    列表 API 传 page/size，仅返回当前页数据，避免响应体随数据量无限膨胀（P4）。
    """
    if page is None or size is None:
        rows = fetch_all(sql, args)
        return rows, len(rows)
    total = (fetch_one(f"SELECT COUNT(*) AS c FROM ({sql})", args) or {}).get("c", 0)
    offset = (page - 1) * size
    rows = fetch_all(f"{sql} LIMIT ? OFFSET ?", list(args) + [size, offset])
    return rows, total


# ============ 租户 ============

def list_tenants(keyword="", include_deactivated=True, page=None, size=None):
    sql = "SELECT * FROM tenants WHERE 1=1"
    args = []
    if keyword:
        sql += " AND (name LIKE ? OR contact_person LIKE ? OR phone LIKE ?)"
        kw = f"%{keyword}%"
        args += [kw, kw, kw]
    if not include_deactivated:
        sql += " AND deactivated = 0"
    sql += " ORDER BY deactivated ASC, name"
    return _paginate(sql, args, page, size)


def get_tenant(tenant_id):
    return fetch_one("SELECT * FROM tenants WHERE id = ?", (tenant_id,))


def create_tenant(data):
    _check_len(data.get("name"), "租户名称")
    _check_len(data.get("type"), "租户类型")
    _check_len(data.get("address"), "地址", MAX_LONG_TEXT_LEN)
    _check_len(data.get("contact_person"), "联系人")
    _check_len(data.get("phone"), "电话")
    _check_len(data.get("email"), "邮箱", MAX_LONG_TEXT_LEN)
    # 校验下沉（Task #18）：租户类型枚举（此前只有 Excel 导入校验过，API 直连可写任意值）
    tenant_type = _check_enum(data.get("type"), "租户类型", TENANT_TYPE_WHITELIST, default="其他")
    conn = get_db()
    try:
        cur = conn.execute(
            "INSERT INTO tenants (name, type, address, contact_person, phone, email, deactivated) VALUES (?,?,?,?,?,?,?)",
            (data["name"], tenant_type, data.get("address", ""),
             data.get("contact_person", ""), data.get("phone", ""),
             data.get("email", ""), 1 if data.get("deactivated") else 0),
        )
        conn.commit()
        return cur.lastrowid
    finally:
        _close_db(conn)


def update_tenant(tenant_id, data):
    _check_len(data.get("name"), "租户名称")
    _check_len(data.get("type"), "租户类型")
    _check_len(data.get("address"), "地址", MAX_LONG_TEXT_LEN)
    _check_len(data.get("contact_person"), "联系人")
    _check_len(data.get("phone"), "电话")
    _check_len(data.get("email"), "邮箱", MAX_LONG_TEXT_LEN)
    # 校验下沉（Task #18）：租户类型枚举
    tenant_type = _check_enum(data.get("type"), "租户类型", TENANT_TYPE_WHITELIST, default="其他")
    execute(
        "UPDATE tenants SET name=?, type=?, address=?, contact_person=?, phone=?, email=?, deactivated=?, update_time=CURRENT_TIMESTAMP WHERE id=?",
        (data["name"], tenant_type, data.get("address", ""),
         data.get("contact_person", ""), data.get("phone", ""),
         data.get("email", ""), 1 if data.get("deactivated") else 0, tenant_id),
    )


def delete_tenant(tenant_id):
    """删除租户（有抄表/费用记录则禁止）"""
    r = fetch_one("SELECT COUNT(*) AS c FROM meter_readings mr JOIN meters m ON mr.meter_id=m.id WHERE m.tenant_id=?", (tenant_id,))
    if r and r["c"] > 0:
        return False, "该租户已有抄表记录，不能删除"
    c = fetch_one("SELECT COUNT(*) AS c FROM charges WHERE tenant_id=?", (tenant_id,))
    if c and c["c"] > 0:
        return False, "该租户已有费用记录，不能删除"
    execute("DELETE FROM tenants WHERE id=?", (tenant_id,))
    return True, ""


# ============ 水电表 ============

def list_meters(keyword="", tenant_id=None, page=None, size=None):
    sql = """SELECT m.*, t.name AS tenant_name, t.type AS tenant_type
             FROM meters m LEFT JOIN tenants t ON m.tenant_id = t.id WHERE 1=1"""
    args = []
    if keyword:
        sql += " AND (m.meter_no LIKE ? OR m.location LIKE ?)"
        kw = f"%{keyword}%"
        args += [kw, kw]
    if tenant_id:
        sql += " AND m.tenant_id = ?"
        args.append(tenant_id)
    sql += " ORDER BY m.meter_type, m.meter_no"
    return _paginate(sql, args, page, size)


def get_meter(meter_id):
    return fetch_one("SELECT * FROM meters WHERE id = ?", (meter_id,))


def create_meter(data):
    _check_len(data.get("meter_no"), "表编号")
    _check_len(data.get("meter_type"), "表类型")
    _check_len(data.get("location"), "安装位置", MAX_LONG_TEXT_LEN)
    _check_len(data.get("status"), "状态")
    # 校验下沉（Task #18）：表类型/状态枚举 + 初始读数范围
    # （此前只有 Excel 导入校验了这两项枚举，API 直连可写任意值）
    meter_type = _check_enum(data.get("meter_type"), "表类型", METER_TYPE_WHITELIST)
    status = _check_enum(data.get("status"), "状态", METER_STATUS_WHITELIST, default="正常")
    initial_reading = _check_num(data.get("initial_reading"), "初始读数", 0, MAX_READING, default=0)
    try:
        return execute(
            "INSERT INTO meters (meter_no, meter_type, tenant_id, location, initial_reading, status) VALUES (?,?,?,?,?,?)",
            (data["meter_no"], meter_type, data["tenant_id"],
             data.get("location", ""), initial_reading, status),
        )
    except sqlite3.IntegrityError:
        return None


def update_meter(meter_id, data):
    _check_len(data.get("meter_no"), "表编号")
    _check_len(data.get("meter_type"), "表类型")
    _check_len(data.get("location"), "安装位置", MAX_LONG_TEXT_LEN)
    _check_len(data.get("status"), "状态")
    # 校验下沉（Task #18）：表类型/状态枚举 + 初始读数范围
    meter_type = _check_enum(data.get("meter_type"), "表类型", METER_TYPE_WHITELIST)
    status = _check_enum(data.get("status"), "状态", METER_STATUS_WHITELIST, default="正常")
    initial_reading = _check_num(data.get("initial_reading"), "初始读数", 0, MAX_READING, default=0)
    execute(
        "UPDATE meters SET meter_no=?, meter_type=?, tenant_id=?, location=?, initial_reading=?, status=?, update_time=CURRENT_TIMESTAMP WHERE id=?",
        (data["meter_no"], meter_type, data["tenant_id"],
         data.get("location", ""), initial_reading, status, meter_id),
    )


def delete_meter(meter_id):
    r = fetch_one("SELECT COUNT(*) AS c FROM meter_readings WHERE meter_id=?", (meter_id,))
    if r and r["c"] > 0:
        return False, "该表已有抄表记录，不能删除"
    execute("DELETE FROM meters WHERE id=?", (meter_id,))
    return True, ""


# ============ 价格 ============

def list_prices(resource_type="", tenant_type="", page=None, size=None):
    sql = "SELECT * FROM prices WHERE 1=1"
    args = []
    if resource_type:
        sql += " AND resource_type = ?"
        args.append(resource_type)
    if tenant_type:
        sql += " AND tenant_type = ?"
        args.append(tenant_type)
    sql += " ORDER BY resource_type, tenant_type, start_date DESC"
    return _paginate(sql, args, page, size)


def get_current_price(resource_type, tenant_type):
    """获取当前价格：特定租户类型优先，否则'全部'；取 start_date 最新且未过 end_date 的"""
    today = datetime.now().strftime("%Y-%m-%d")
    for tt in (tenant_type, "全部"):
        rows = fetch_all(
            "SELECT * FROM prices WHERE resource_type=? AND tenant_type=? AND start_date <= ? AND (end_date IS NULL OR end_date = '' OR end_date >= ?) ORDER BY start_date DESC LIMIT 1",
            (resource_type, tt, today, today),
        )
        if rows:
            return rows[0]
    return None


def create_price(data):
    _check_len(data.get("resource_type"), "资源类型")
    _check_len(data.get("tenant_type", "全部"), "租户类型")
    _check_len(data.get("start_date"), "开始日期")
    _check_len(data.get("end_date"), "结束日期")
    # 校验下沉（Task #18）：资源类型/租户类型枚举 + 单价范围
    resource_type = _check_enum(data.get("resource_type"), "资源类型", RESOURCE_TYPE_WHITELIST)
    tenant_type = _check_enum(data.get("tenant_type"), "租户类型",
                              PRICE_TENANT_TYPE_WHITELIST, default="全部")
    price = _check_num(data.get("price"), "单价", 0, MAX_PRICE)
    start_date = _check_date(data.get("start_date"), "开始日期")
    end_date = _check_date(data.get("end_date"), "结束日期", allow_empty=True)
    return execute(
        "INSERT INTO prices (resource_type, tenant_type, price, start_date, end_date) VALUES (?,?,?,?,?)",
        (resource_type, tenant_type, price, start_date, end_date or None),
    )


def update_price(price_id, data):
    _check_len(data.get("resource_type"), "资源类型")
    _check_len(data.get("tenant_type", "全部"), "租户类型")
    _check_len(data.get("start_date"), "开始日期")
    _check_len(data.get("end_date"), "结束日期")
    # 校验下沉（Task #18）：资源类型/租户类型枚举 + 单价范围
    resource_type = _check_enum(data.get("resource_type"), "资源类型", RESOURCE_TYPE_WHITELIST)
    tenant_type = _check_enum(data.get("tenant_type"), "租户类型",
                              PRICE_TENANT_TYPE_WHITELIST, default="全部")
    price = _check_num(data.get("price"), "单价", 0, MAX_PRICE)
    start_date = _check_date(data.get("start_date"), "开始日期")
    end_date = _check_date(data.get("end_date"), "结束日期", allow_empty=True)
    execute(
        "UPDATE prices SET resource_type=?, tenant_type=?, price=?, start_date=?, end_date=? WHERE id=?",
        (resource_type, tenant_type, price, start_date, end_date or None, price_id),
    )


def delete_price(price_id):
    execute("DELETE FROM prices WHERE id=?", (price_id,))


# ============ 抄表 ============

def list_readings(month="", tenant_id=None, keyword="", page=None, size=None):
    sql = """SELECT mr.*, m.meter_no, m.meter_type, m.tenant_id AS meter_tenant_id,
                    t.name AS tenant_name, t.type AS tenant_type,
                    (SELECT ch.create_time FROM charges ch
                     WHERE ch.tenant_id = m.tenant_id
                       AND mr.reading_date >= ch.month || '-01'
                       AND mr.reading_date < date(ch.month || '-01', '+1 month')
                     ORDER BY ch.month DESC, ch.id DESC LIMIT 1) AS charge_time
             FROM meter_readings mr
             JOIN meters m ON mr.meter_id = m.id
             LEFT JOIN tenants t ON m.tenant_id = t.id
             WHERE 1=1"""
    args = []
    if month:
        _ms, _me = _month_range(month)
        sql += " AND mr.reading_date >= ? AND mr.reading_date < ?"
        args += [_ms, _me]
    if tenant_id:
        sql += " AND m.tenant_id = ?"
        args.append(tenant_id)
    if keyword:
        sql += " AND (t.name LIKE ? OR m.meter_no LIKE ?)"
        kw = f"%{keyword}%"
        args += [kw, kw]
    sql += " ORDER BY mr.reading_date DESC, m.meter_no"
    return _paginate(sql, args, page, size)


def list_readings_for_handcopy(month="", tenant_id=None, keyword=""):
    """[已废弃 2026-11-17] 手抄单取数（以「上一月抄表记录」为清单来源）。

    ⚠️ 不要再用这个函数。手抄单清单已改为**以租户为源**（在册租户每户 2 条，
    水/电各一），上期读数则逐月向前回溯补齐 —— 新实现见
    `core/handcopy_store.build_handcopy_rows()`。

    旧口径的三个问题：
      1. 清单只含「上个月抄过的表」，本月新增的表会漏掉；
      2. 上月无任何记录时整张单子出不来；
      3. 「抄表员」被当作行过滤条件，填个没人用过的名字 → 0 行 + 导出 400。

    保留此函数仅为兼容可能的外部引用；内部已不再调用。
    """
    sql = """SELECT mr.*, m.meter_no, m.meter_type, m.tenant_id AS meter_tenant_id,
                    t.name AS tenant_name, t.type AS tenant_type,
                    t.address AS tenant_address, m.location AS meter_location
             FROM meter_readings mr
             JOIN meters m ON mr.meter_id = m.id
             LEFT JOIN tenants t ON m.tenant_id = t.id
             WHERE 1=1"""
    args = []
    if month:
        _ms, _me = _month_range(month)
        sql += " AND mr.reading_date >= ? AND mr.reading_date < ?"
        args += [_ms, _me]
    if tenant_id:
        sql += " AND m.tenant_id = ?"
        args.append(tenant_id)
    if keyword:
        sql += " AND (t.name LIKE ? OR m.meter_no LIKE ?)"
        kw = f"%{keyword}%"
        args += [kw, kw]
    sql += " ORDER BY m.meter_type, m.meter_no"
    return fetch_all(sql, args)


def get_reading(reading_id):
    return fetch_one("SELECT * FROM meter_readings WHERE id = ?", (reading_id,))


def get_last_usage(meter_id, exclude_reading_id=None):
    """该表最近一次用量（用于抄表自动带出上次用量/最大差校验）"""
    rows = fetch_all("SELECT id, usage, current_reading FROM meter_readings WHERE meter_id=? ORDER BY reading_date DESC, id DESC LIMIT 5", (meter_id,))
    for r in rows:
        if exclude_reading_id and r["id"] == exclude_reading_id:
            continue
        return r
    return None


def check_max_usage_difference(meter_id, usage, exclude_reading_id=None):
    """校验本次用量与上次用量差是否超限，返回 (是否超限, 上次用量, 最大差值)"""
    settings = get_settings()
    try:
        max_diff = float(settings.get("max_usage_difference", 0) or 0)
    except ValueError:
        max_diff = 0
    if not max_diff or max_diff <= 0:
        return False, None, max_diff
    last = get_last_usage(meter_id, exclude_reading_id)
    if not last or last["usage"] is None or last["usage"] <= 0:
        return False, None, max_diff
    return abs(usage - last["usage"]) > max_diff, last["usage"], max_diff


def create_reading(data):
    """新增抄表；返回 (success, message, record)"""
    _check_len(data.get("reader"), "抄表人")
    _check_len(data.get("remark"), "备注", MAX_LONG_TEXT_LEN)
    _check_len(data.get("reading_date"), "抄表日期")
    meter_id = int(data["meter_id"])
    # 校验下沉（Task #18）：读数与调整值的范围。调整值**允许为负**（实测存在 -1999 的冲减）。
    # 本函数契约是返回 (ok, msg, record)，故把 ValueError 收敛成同样的返回形式。
    try:
        current_reading = _check_num(data.get("current_reading"), "当前读数",
                                     0, MAX_READING, default=0)
        previous_reading = _check_num(data.get("previous_reading"), "上次读数",
                                      0, MAX_READING, default=0)
        adjustment = _check_num(data.get("adjustment"), "用量调整",
                                -MAX_ADJUSTMENT, MAX_ADJUSTMENT, default=0)
    except ValueError as e:
        return False, str(e), None
    usage = current_reading - previous_reading + adjustment
    if current_reading < previous_reading:
        return False, "当前读数不能小于上次读数", None
    if abs(usage) > MAX_USAGE:
        return False, f"用量异常（{_fmt_num(usage)}），请检查读数与调整值", None
    over, last_usage, max_diff = check_max_usage_difference(meter_id, usage)
    reading_date = data.get("reading_date") or datetime.now().strftime("%Y-%m-%d")
    rid = execute(
        "INSERT INTO meter_readings (meter_id, reading_date, current_reading, previous_reading, usage, reader, adjustment, remark) VALUES (?,?,?,?,?,?,?,?)",
        (meter_id, reading_date, current_reading, previous_reading, usage,
         data.get("reader", ""), adjustment, data.get("remark", "")),
    )
    record = get_reading(rid)
    return True, ("用量超限" if over else ""), record


def update_reading(reading_id, data):
    _check_len(data.get("reader"), "抄表人")
    _check_len(data.get("remark"), "备注", MAX_LONG_TEXT_LEN)
    _check_len(data.get("reading_date"), "抄表日期")
    meter_id = int(data["meter_id"])
    # 校验下沉（Task #18）：读数与调整值的范围（调整值允许为负）
    try:
        current_reading = _check_num(data.get("current_reading"), "当前读数",
                                     0, MAX_READING, default=0)
        previous_reading = _check_num(data.get("previous_reading"), "上次读数",
                                      0, MAX_READING, default=0)
        adjustment = _check_num(data.get("adjustment"), "用量调整",
                                -MAX_ADJUSTMENT, MAX_ADJUSTMENT, default=0)
    except ValueError as e:
        return False, str(e), None
    usage = current_reading - previous_reading + adjustment
    if current_reading < previous_reading:
        return False, "当前读数不能小于上次读数", None
    if abs(usage) > MAX_USAGE:
        return False, f"用量异常（{_fmt_num(usage)}），请检查读数与调整值", None
    over, last_usage, max_diff = check_max_usage_difference(meter_id, usage, reading_id)
    execute(
        "UPDATE meter_readings SET meter_id=?, reading_date=?, current_reading=?, previous_reading=?, usage=?, reader=?, adjustment=?, remark=? WHERE id=?",
        (meter_id, data.get("reading_date"), current_reading, previous_reading, usage,
         data.get("reader", ""), adjustment, data.get("remark", ""), reading_id),
    )
    return True, ("用量超限" if over else ""), get_reading(reading_id)


def delete_reading(reading_id):
    execute("DELETE FROM meter_readings WHERE id=?", (reading_id,))


def is_reading_charged(reading_id):
    """判断某笔抄表是否已被计费（从而禁止删除）。

    关联口径（与桌面版一致，F3 备注）：判定为「该租户该月存在任意一条已生成的费用记录
    （charges.create_time 非空）」即视为已计费，而非「本笔读数被某费用显式引用」。
    这是有意为之的宽口径——只要当月已出费用，就禁止删读数，避免破坏已出具的费用单据；
    极端数据下可能误拦本可删除的孤立读数，但优先保证费用数据不被破坏。"""
    r = get_reading(reading_id)
    if not r:
        return False
    m = get_meter(r.get("meter_id"))
    if not m or not m.get("tenant_id"):
        return False
    month = (r.get("reading_date") or "")[:7]
    row = fetch_one(
        "SELECT id FROM charges WHERE tenant_id=? AND month=? AND create_time IS NOT NULL LIMIT 1",
        (m["tenant_id"], month),
    )
    return bool(row)


def batch_delete_readings(ids):
    if not ids:
        return 0
    marks = ",".join("?" * len(ids))
    cur = execute(f"DELETE FROM meter_readings WHERE id IN ({marks})", tuple(ids))
    return cur


# ============ 费用 ============

def list_charges(month="", status="", tenant_id=None, keyword="", page=None, size=None):
    """费用列表。
    charge_date（收费日期）：按 charge_id 关联 payments 取该笔费用最近一次收费日期；
    一笔费用可有多笔收款，取 MAX(payment_date) 即最近一次；无任何收款记录时为 None（前端渲染为 '-'）。
    settle_date（结算日期）：按费用月份关联 settlements.settle_month 取结算日期；
    结算表同月唯一（见 _settlement_month_exists），该月未结算时为 None（前端渲染为 '-'）。
    """
    sql = """SELECT c.*, t.name AS tenant_name, t.type AS tenant_type,
                    COALESCE((SELECT SUM(amount) FROM payments p WHERE p.charge_id = c.id), 0) AS paid_amount,
                    (SELECT MAX(p.payment_date) FROM payments p WHERE p.charge_id = c.id) AS charge_date,
                    (SELECT COUNT(*) FROM payments p WHERE p.charge_id = c.id) AS payment_count,
                    (SELECT s.settle_date FROM settlements s WHERE s.settle_month = c.month LIMIT 1) AS settle_date
             FROM charges c LEFT JOIN tenants t ON c.tenant_id = t.id
             WHERE 1=1"""
    args = []
    if month:
        sql += " AND c.month = ?"
        args.append(month)
    if status:
        sql += " AND c.status = ?"
        args.append(status)
    if tenant_id:
        sql += " AND c.tenant_id = ?"
        args.append(tenant_id)
    if keyword:
        sql += " AND t.name LIKE ?"
        args.append(f"%{keyword}%")
    sql += " ORDER BY c.month DESC, c.tenant_id"
    return _paginate(sql, args, page, size)


def list_charge_readings(month):
    """按月取各租户**电表**的「上次读数 / 当前读数」，供收款表展示。

    口径与 calculate_charge_for_tenant 保持一致：
      1) 抄表记录按 reading_date 所属月份（YYYY-MM）匹配费用月份；
      2) 同一租户有多只电表时，取按电表 id 升序第一只「该月有抄表记录」的电表
         （与用量计算里的 mr[0] 同源），避免多表读数被错误相加。
    返回 {tenant_id: {"previous": float|None, "current": float|None}}；
    该月没有任何电表抄表记录的租户不会出现在结果里（收款表对应单元格留空）。
    """
    rows = fetch_all(
        """SELECT m.tenant_id AS tenant_id,
                  mr.previous_reading AS previous_reading,
                  mr.current_reading AS current_reading
           FROM meter_readings mr
           JOIN meters m ON mr.meter_id = m.id
           WHERE m.meter_type = '电' AND mr.reading_date >= ? AND mr.reading_date < ?
           ORDER BY m.tenant_id, m.id, mr.id""",
        _month_range(month),
    )
    out = {}
    for r in rows:
        tid = r["tenant_id"]
        if tid is None or tid in out:
            continue
        out[tid] = {"previous": r["previous_reading"], "current": r["current_reading"]}
    return out


def get_dashboard_stats():
    """仪表盘统计（P5：SQL 聚合替代全量拉取后 Python 计算）。

    返回：
      tenant_count / active_tenant_count / meter_count / charge_count
      by_month: {month: {"total": 应收合计, "paid": 已收合计, "count": 笔数}}
      we_by_month: {month: {"water": 水费合计, "electric": 电费合计}}
    口径与 list_charges 一致：paid 为 payments 按 charge_id 关联的 SUM(amount)。
    """
    tenant_count = (fetch_one("SELECT COUNT(*) AS c FROM tenants") or {}).get("c", 0)
    active_tenant_count = (fetch_one("SELECT COUNT(*) AS c FROM tenants WHERE deactivated=0") or {}).get("c", 0)
    meter_count = (fetch_one("SELECT COUNT(*) AS c FROM meters") or {}).get("c", 0)
    charge_count = (fetch_one("SELECT COUNT(*) AS c FROM charges") or {}).get("c", 0)

    by_month = {}
    for r in fetch_all("SELECT month, SUM(total_charge) AS total, COUNT(*) AS c FROM charges GROUP BY month"):
        by_month[r["month"]] = {"total": r["total"] or 0, "paid": 0, "count": r["c"]}
    for r in fetch_all(
        "SELECT c.month AS month, SUM(p.amount) AS paid FROM payments p "
        "JOIN charges c ON p.charge_id = c.id GROUP BY c.month"
    ):
        if r["month"] in by_month:
            by_month[r["month"]]["paid"] = r["paid"] or 0

    we_by_month = {}
    for r in fetch_all("SELECT month, SUM(water_charge) AS w, SUM(electricity_charge) AS e FROM charges GROUP BY month"):
        we_by_month[r["month"]] = {"water": r["w"] or 0, "electric": r["e"] or 0}

    # 按租户维度：水费/电费累计 TOP10（按总费用降序）
    we_by_tenant = []
    for r in fetch_all(
        "SELECT t.name AS name, SUM(c.water_charge) AS w, SUM(c.electricity_charge) AS e, "
        "SUM(c.total_charge) AS total FROM charges c JOIN tenants t ON c.tenant_id = t.id "
        "GROUP BY c.tenant_id, t.name ORDER BY total DESC LIMIT 10"
    ):
        we_by_tenant.append({"name": r["name"], "water": r["w"] or 0, "electric": r["e"] or 0})

    return {
        "tenant_count": tenant_count,
        "active_tenant_count": active_tenant_count,
        "meter_count": meter_count,
        "charge_count": charge_count,
        "by_month": by_month,
        "we_by_month": we_by_month,
        "we_by_tenant": we_by_tenant,
    }


def get_charge(charge_id):
    return fetch_one("SELECT * FROM charges WHERE id = ?", (charge_id,))


def get_charge_detail(charge_id):
    charge = fetch_one(
        """SELECT c.*, t.name AS tenant_name, t.type AS tenant_type,
                  COALESCE((SELECT SUM(amount) FROM payments p WHERE p.charge_id = c.id), 0) AS paid_amount
           FROM charges c LEFT JOIN tenants t ON c.tenant_id = t.id WHERE c.id = ?""",
        (charge_id,),
    )
    if not charge:
        return None
    charge["payments"] = list_payments(charge_id)[0]
    return charge


def calculate_charge_for_tenant(tenant_id, month):
    """计算单个租户费用（与桌面版 charge_view.calculate_tenant_charge 一致）"""
    tenant = get_tenant(tenant_id)
    if not tenant:
        return None, "租户不存在"
    meters = fetch_all("SELECT * FROM meters WHERE tenant_id=?", (tenant_id,))
    water_meters = [m for m in meters if m["meter_type"] == "水"]
    elec_meters = [m for m in meters if m["meter_type"] == "电"]
    # P2：直接在 SQL 层按月过滤，避免拉取整张抄表表再 Python 过滤（数据量大时性能更优）
    month_readings = fetch_all(
        "SELECT * FROM meter_readings WHERE reading_date >= ? AND reading_date < ?",
        _month_range(month),
    )
    water_usage = 0.0
    for m in water_meters:
        mr = [r for r in month_readings if r["meter_id"] == m["id"]]
        if mr:
            water_usage += mr[0]["usage"]
    elec_usage = 0.0
    for m in elec_meters:
        mr = [r for r in month_readings if r["meter_id"] == m["id"]]
        if mr:
            elec_usage += mr[0]["usage"]
    # 价格
    wp = get_current_price("水", tenant["type"])
    ep = get_current_price("电", tenant["type"])
    water_price = wp["price"] if wp else 0.0
    elec_price = ep["price"] if ep else 0.0
    water_charge = round_half_up(max(0.0, water_usage) * water_price)
    elec_charge = round_half_up(max(0.0, elec_usage) * elec_price)
    total = round_half_up(water_charge + elec_charge)
    adjusted = False
    original = total
    if total % 10 == 4:
        total += 1
        adjusted = True
    # 已有记录则更新，否则新增
    existing = fetch_one("SELECT * FROM charges WHERE tenant_id=? AND month=?", (tenant_id, month))
    if existing:
        execute(
            "UPDATE charges SET water_usage=?, water_price=?, water_charge=?, electricity_usage=?, electricity_price=?, electricity_charge=?, total_charge=?, update_time=CURRENT_TIMESTAMP WHERE id=?",
            (water_usage, water_price, water_charge, elec_usage, elec_price, elec_charge, total, existing["id"]),
        )
        new_id = existing["id"]
    else:
        new_id = execute(
            "INSERT INTO charges (tenant_id, month, water_usage, water_price, water_charge, electricity_usage, electricity_price, electricity_charge, total_charge, status) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (tenant_id, month, water_usage, water_price, water_charge, elec_usage, elec_price, elec_charge, total, "未缴"),
        )
    # F1：计算后按实收金额刷新费用状态（已缴/部分缴纳/未缴），避免重算后状态字段陈旧
    refresh_charge_status(new_id)
    return {"id": new_id, "tenant_name": tenant["name"], "original": original,
            "new": total, "adjusted": adjusted, "water_charge": water_charge,
            "elec_charge": elec_charge, "total": total}, None


def calculate_monthly_charges(month):
    """按月批量计算所有租户费用，返回统计"""
    tenants = list_tenants()[0]
    added, updated, failed = 0, 0, 0
    adjusted_records = []
    for t in tenants:
        existing = fetch_one("SELECT id FROM charges WHERE tenant_id=? AND month=?", (t["id"], month))
        result, err = calculate_charge_for_tenant(t["id"], month)
        if result is None:
            failed += 1
        else:
            if existing:
                updated += 1
            else:
                added += 1
            if result["adjusted"]:
                adjusted_records.append(result)
    return {"added": added, "updated": updated, "failed": failed, "adjusted": adjusted_records}


def update_charge_status(charge_id, status):
    execute("UPDATE charges SET status=?, update_time=CURRENT_TIMESTAMP WHERE id=?", (status, charge_id))


def refresh_charge_status(charge_id):
    """根据收费记录动态更新费用状态"""
    c = get_charge(charge_id)
    if not c:
        return
    paid = fetch_one("SELECT COALESCE(SUM(amount),0) AS s FROM payments WHERE charge_id=?", (charge_id,))
    paid_amt = paid["s"] if paid else 0.0
    if paid_amt >= c["total_charge"] and c["total_charge"] > 0:
        status = "已缴"
    elif paid_amt > 0:
        status = "部分缴纳"
    else:
        status = "未缴"
    update_charge_status(charge_id, status)


def delete_charge(charge_id):
    """删除费用；已结算或已有收费记录则禁止（与前端"已结算不可删除"规则一致，S2）"""
    c = get_charge(charge_id)
    if not c:
        return False, "费用不存在"
    # 已结算不可删除：按费用月份关联 settlements.settle_month（同月唯一）
    settled = fetch_one(
        "SELECT id FROM settlements WHERE settle_month = ? LIMIT 1",
        (c["month"],),
    )
    if settled:
        return False, "该记录已结算，不能删除！"
    paid = fetch_one("SELECT COUNT(*) AS c FROM payments WHERE charge_id=?", (charge_id,))
    if paid and paid["c"] > 0:
        return False, "该费用已有收费记录，不能删除"
    execute("DELETE FROM charges WHERE id=?", (charge_id,))
    return True, ""


# ============ 收费 ============

def list_payments(charge_id=None, month="", keyword="", page=None, size=None):
    """收费列表。
    settle_date（结算日期）：由收费记录所属费用的月份（c.month）关联 settlements.settle_month 取得；
    该月尚未结算时为 None（前端渲染为 '-'）。
    """
    sql = """SELECT p.*, c.month AS charge_month, c.total_charge, c.tenant_id,
                    t.name AS tenant_name,
                    (SELECT s.settle_date FROM settlements s WHERE s.settle_month = c.month LIMIT 1) AS settle_date
             FROM payments p
             JOIN charges c ON p.charge_id = c.id
             LEFT JOIN tenants t ON c.tenant_id = t.id
             WHERE 1=1"""
    args = []
    if charge_id:
        sql += " AND p.charge_id = ?"
        args.append(charge_id)
    if month:
        sql += " AND c.month = ?"
        args.append(month)
    if keyword:
        sql += " AND t.name LIKE ?"
        args.append(f"%{keyword}%")
    sql += " ORDER BY p.payment_date DESC, p.id DESC"
    return _paginate(sql, args, page, size)


# ---- 收费日期校验（欠费管理「批量收费」窗口录入 / 选择的收款日期）----
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")          # 标准写法 YYYY-MM-DD
_DATE_LOOSE_RE = re.compile(r"^(\d{4})-(\d{1,2})-(\d{1,2})$")   # 容忍 2026-9-3 这类简写
DATE_MIN_YEAR = 2000   # 合理范围下限，拦截明显手误
DATE_MAX_YEAR = 2100   # 合理范围上限


def validate_payment_date(value):
    """校验收费日期，返回 (是否合法, 归一化后的 YYYY-MM-DD 或错误说明)。

    规则：
      1) 不能为空；
      2) 形如 YYYY-MM-DD（容错把 / 与 . 分隔符归一化为 -，并给 2026-9-3 补零）；
      3) 必须是**真实存在**的日历日 —— 2026-02-30、2026-13-01 一律拒绝；
      4) 年份限定 2000-2100，防明显错值。
    """
    s = ("" if value is None else str(value)).strip()
    if not s:
        return False, "收费日期不能为空"
    s = s.replace("/", "-").replace(".", "-")
    if not _DATE_RE.match(s):
        m = _DATE_LOOSE_RE.match(s)
        if not m:
            return False, f"收费日期格式不正确：{s}，应为 YYYY-MM-DD（如 2026-09-30）"
        s = "%04d-%02d-%02d" % (int(m.group(1)), int(m.group(2)), int(m.group(3)))
    try:
        d = datetime.strptime(s, "%Y-%m-%d")
    except ValueError:
        return False, f"收费日期不存在：{s}，请检查月份与天数"
    if not (DATE_MIN_YEAR <= d.year <= DATE_MAX_YEAR):
        return False, f"收费日期超出可接受范围（{DATE_MIN_YEAR}-{DATE_MAX_YEAR}）：{s}"
    return True, s


def create_payment(data, conn=None):
    """新增收费。

    conn 不为 None 时表示处于外部事务（见 create_payment_batch）：只做 INSERT 不提交，
    也**不**在此刷新费用状态 —— 状态刷新必须在事务提交之后用新连接进行，
    否则会在持有写锁的事务里再开一个写连接，两边互相等待直到 busy_timeout 超时。
    """
    try:
        charge_id = int(data["charge_id"])
    except (KeyError, ValueError, TypeError):
        return False, "费用记录无效", None
    try:
        amount = float(data.get("amount", 0) or 0)
    except (ValueError, TypeError):
        return False, "收费金额必须是有效数字", None
    if amount <= 0:
        return False, "收费金额必须大于 0", None
    c = get_charge(charge_id)
    if not c:
        return False, "费用记录不存在", None
    # 收费日期：显式传入则严格校验（非法即拒，不再静默写入脏值）；未传则默认当天（兼容旧调用）
    raw_date = data.get("payment_date")
    if raw_date is None or str(raw_date).strip() == "":
        pay_date = datetime.now().strftime("%Y-%m-%d")
    else:
        ok_date, pay_date = validate_payment_date(raw_date)
        if not ok_date:
            return False, pay_date, None
    sql = ("INSERT INTO payments (charge_id, payment_date, amount, payment_method, payer, notes) "
           "VALUES (?,?,?,?,?,?)")
    args = (charge_id, pay_date, amount, data.get("payment_method", "现金"),
            data.get("payer", ""), data.get("notes", ""))
    if conn is not None:
        return True, "", conn.execute(sql, args).lastrowid
    pid = execute(sql, args)
    refresh_charge_status(charge_id)
    return True, "", pid


def delete_payment(payment_id):
    p = fetch_one("SELECT * FROM payments WHERE id=?", (payment_id,))
    if not p:
        return False, "收费记录不存在"
    # 已结算不可删除：按收费记录所属费用的月份关联 settlements.settle_month（S2）
    c = get_charge(p["charge_id"])
    if c:
        settled = fetch_one(
            "SELECT id FROM settlements WHERE settle_month = ? LIMIT 1",
            (c["month"],),
        )
        if settled:
            return False, "该记录已结算，不能删除！"
    execute("DELETE FROM payments WHERE id=?", (payment_id,))
    refresh_charge_status(p["charge_id"])
    return True, ""


def delete_payments_batch(ids):
    """批量删除收费记录；逐条复用 delete_payment 的既有校验规则（已结算不可删除 / 记录不存在）。
    返回 (成功条数, 失败明细)，失败明细为 [{"id": int, "reason": str}, ...] 列表。"""
    deleted, failed = 0, []
    for pid in ids:
        ok, msg = delete_payment(pid)
        if ok:
            deleted += 1
        else:
            failed.append({"id": pid, "reason": msg})
    return deleted, failed


def get_payment_receipt_data(payment_id):
    """收费凭证数据：收费记录 + 关联费用 + 租户信息"""
    p = fetch_one("SELECT * FROM payments WHERE id=?", (payment_id,))
    if not p:
        return None
    charge = get_charge(p["charge_id"])
    tenant = get_tenant(charge["tenant_id"]) if charge else None
    if not charge or not tenant:
        return None
    paid = fetch_one("SELECT COALESCE(SUM(amount),0) AS s FROM payments WHERE charge_id=?", (charge["id"],))
    return {
        "id": p["id"],
        "payment_date": p["payment_date"],
        "amount": p["amount"],
        "payment_method": p["payment_method"],
        "payer": p["payer"] or "",
        "notes": p["notes"] or "",
        "charge_month": charge["month"],
        "total_charge": charge["total_charge"],
        "paid_amount": paid["s"] if paid else 0.0,
        "tenant_name": tenant["name"],
        "tenant_type": tenant["type"],
        "generate_time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }


def refresh_all_charge_statuses(force=False):
    """用单条 SQL 批量刷新费用状态（性能 P3 + 2026-10-01 P2 改造）。

    改造前的问题：欠费页每次打开都会走这里，无条件 UPDATE 整张 charges 表 ——
    一个**读接口**却带全表写操作，既拖慢响应，又与其它写请求抢 SQLite 写锁。

    改造后：
      1) **节流**：默认 60 秒内只真正刷新一次（force=True 可强制）；
         单条费用在收款/删除收款时已由 refresh_charge_status 实时刷新，正确性不受影响。
      2) **只写变化行**：WHERE status IS NOT (<新状态>)，正常情况下零写入
         （SQLite 的 IS NOT 是 NULL-safe 比较，可安全用于表达式）。

    状态规则与 refresh_charge_status 一致：已收>=总额=已缴；>0=部分缴纳；否则=未缴。
    """
    now = time.time()
    with _status_refresh_lock:
        if not force and (now - _last_status_refresh[0]) < STATUS_REFRESH_MIN_INTERVAL:
            return
        _last_status_refresh[0] = now

    new_status = """CASE
                WHEN total_charge > 0 AND (
                    SELECT COALESCE(SUM(amount), 0) FROM payments p WHERE p.charge_id = charges.id
                ) >= total_charge THEN '已缴'
                WHEN (
                    SELECT COALESCE(SUM(amount), 0) FROM payments p WHERE p.charge_id = charges.id
                ) > 0 THEN '部分缴纳'
                ELSE '未缴'
            END"""
    sql = ("UPDATE charges SET status = %s, update_time = CURRENT_TIMESTAMP "
           "WHERE status IS NOT (%s)" % (new_status, new_status))
    try:
        execute(sql)
    except Exception as e:
        logger.warning("批量刷新费用状态失败: %s", e)


# 欠费口径：总费用 - 已收 > 0。条件写在 SQL 里，避免把整张 charges 表拉进 Python 再过滤。
_ARREARS_FROM = """
    FROM charges c LEFT JOIN tenants t ON c.tenant_id = t.id
    WHERE c.total_charge - COALESCE(
              (SELECT SUM(p.amount) FROM payments p WHERE p.charge_id = c.id), 0) > 0
"""


def list_arrears(page=None, size=None):
    """欠费列表：欠费 = 总费用 - 已收，只返回欠费 > 0 的记录。

    2026-10-01 改造（P2 性能）：
      - 欠费条件**下推到 SQL 的 WHERE**，不再「全表拉出 → Python 过滤」；
      - 分页改为 LIMIT/OFFSET **真分页**（此前是 Python 切片，仍会把全表读进内存）；
      - 合计用**独立聚合 SQL** 按全量口径计算，因此翻页时合计不变（与改造前语义一致）。

    返回 (欠费行, 总条数, 汇总统计)。
    """
    # 状态刷新已带 60 秒节流（见 refresh_all_charge_statuses），不再是「每次读都全表写」
    refresh_all_charge_statuses()

    agg = fetch_one("SELECT COUNT(*) AS cnt,"
                    " COALESCE(SUM(c.total_charge), 0) AS total_charge,"
                    " COALESCE(SUM(c.total_charge - COALESCE("
                    "     (SELECT SUM(p.amount) FROM payments p WHERE p.charge_id = c.id), 0)), 0) AS arrears"
                    + _ARREARS_FROM) or {}
    total = agg.get("cnt", 0) or 0
    stats = {
        "total_charge": round(float(agg.get("total_charge") or 0), 2),
        "arrears": round(float(agg.get("arrears") or 0), 2),
    }

    sql = ("SELECT c.id, c.tenant_id, c.month, c.total_charge, c.status,"
           " t.name AS tenant_name, t.type AS tenant_type,"
           " COALESCE((SELECT SUM(p.amount) FROM payments p WHERE p.charge_id = c.id), 0) AS paid_amount"
           + _ARREARS_FROM + " ORDER BY c.month DESC, t.name, c.id")
    if page is None or size is None:
        rows = fetch_all(sql)
    else:
        rows = fetch_all(sql + " LIMIT ? OFFSET ?", (size, (page - 1) * size))

    out = []
    for c in rows:
        paid = c["paid_amount"] or 0.0
        out.append({
            "charge_id": c["id"],
            "tenant_id": c["tenant_id"],
            "tenant_name": c["tenant_name"],
            "tenant_type": c["tenant_type"],
            "month": c["month"],
            "total_charge": c["total_charge"],
            "paid_amount": round(paid, 2),
            "arrears": round(c["total_charge"] - paid, 2),
            "status": c["status"],
        })
    return out, total, stats


def create_payment_batch(items, payment_date=None):
    """批量收费：items 为 [{charge_id, amount, payment_method, payment_date, payer, notes}, ...]

    payment_date 为整批统一的「收费日期」（欠费管理弹窗录入/选择）：先整体校验一次，
    非法则整批拒绝并返回统一说明（失败明细只有一条原因），合法则归一化后覆盖到每一条，
    保证同批写入收费记录的收费日期完全一致。
    返回 (成功条数, 失败明细说明列表)；整批日期非法时为 (0, [错误说明])。
    """
    items = [dict(it) if isinstance(it, dict) else it for it in (items or [])]
    if not items:
        return 0, ["没有需要收费的记录"]
    if payment_date is not None and str(payment_date).strip() != "":
        ok_date, val = validate_payment_date(payment_date)
        if not ok_date:
            return 0, [val]
        for it in items:
            if isinstance(it, dict):
                it["payment_date"] = val

    # 事务外先做一遍预检，把明显不合法的条目挑出来，避免无谓占用写锁
    for idx, it in enumerate(items, 1):
        try:
            cid = int(it["charge_id"])
        except (KeyError, ValueError, TypeError):
            return 0, [f"第 {idx} 条：费用记录无效"]
        if not get_charge(cid):
            return 0, [f"第 {idx} 条：费用记录不存在（可能已被删除）"]
        try:
            amt = float(it.get("amount", 0) or 0)
        except (ValueError, TypeError):
            return 0, [f"第 {idx} 条：收费金额必须是有效数字"]
        if amt <= 0:
            return 0, [f"第 {idx} 条：收费金额必须大于 0"]

    # 整批写入：要么全成功，要么全回滚（不再出现「收了一半」的中间状态）
    touched, failed = [], []
    aborted = False
    try:
        with tx() as conn:
            for idx, it in enumerate(items, 1):
                ok, msg, pid = create_payment(it, conn=conn)
                if ok:
                    touched.append(int(it["charge_id"]))
                else:
                    failed.append(f"第 {idx} 条：{msg}")
                    aborted = True
                    raise _BatchAbort()
    except _BatchAbort:
        # 有意静默：这是内部的"整批中止"控制流信号，失败明细已在事务外统一收集返回，
        # 不需要也不应该当成异常记录下来。
        pass
    except Exception as e:
        logger.warning("批量收费失败并已回滚: %s", e)
        return 0, [f"批量收费失败，已整体回滚：{e}"]

    if aborted or failed:
        return 0, failed or ["批量收费未写入任何记录"]

    # 事务已提交：再用独立连接刷新受影响费用的状态（短事务，不占写锁）
    for cid in dict.fromkeys(touched):
        try:
            refresh_charge_status(cid)
        except Exception as e:
            logger.warning("批量收费后刷新费用状态失败 #%s: %s", cid, e)
    return len(touched), []


# ============ 结算 ============

def list_settlements(month="", keyword="", page=None, size=None):
    sql = "SELECT * FROM settlements WHERE 1=1"
    args = []
    if month:
        sql += " AND settle_month = ?"
        args.append(month)
    if keyword:
        sql += " AND (cashier LIKE ? OR notes LIKE ?)"
        kw = f"%{keyword}%"
        args += [kw, kw]
    sql += " ORDER BY settle_date DESC, id DESC"
    return _paginate(sql, args, page, size)


def create_settlement(data):
    """新增结算（与桌面版 save_settlement 校验规则一致）"""
    valid, msg = _validate_settlement(data)
    if not valid:
        return False, msg, None
    if _settlement_month_exists(valid["settle_month"]):
        return False, f"{valid['settle_month']} 该月份已有结算记录", None
    sid = execute(
        "INSERT INTO settlements (settle_date, settle_month, total_amount, cashier, notes) VALUES (?,?,?,?,?)",
        (valid["settle_date"], valid["settle_month"], valid["total_amount"],
         valid["cashier"], valid["notes"]),
    )
    return True, "", sid


def update_settlement(sid, data):
    """修改结算（与桌面版 save_settlement 校验规则一致；改月时检查同月唯一）"""
    old = fetch_one("SELECT * FROM settlements WHERE id=?", (sid,))
    if not old:
        return False, "结算记录不存在", None
    valid, msg = _validate_settlement(data)
    if not valid:
        return False, msg, None
    if old["settle_month"] != valid["settle_month"] and _settlement_month_exists(
        valid["settle_month"], sid
    ):
        return False, f"{valid['settle_month']} 该月份已有结算记录，不能修改", None
    execute(
        "UPDATE settlements SET settle_date=?, settle_month=?, total_amount=?, cashier=?, notes=? WHERE id=?",
        (valid["settle_date"], valid["settle_month"], valid["total_amount"],
         valid["cashier"], valid["notes"], sid),
    )
    return True, "", sid


def delete_settlement(sid):
    execute("DELETE FROM settlements WHERE id=?", (sid,))


def calc_monthly_received(month):
    """计算当月已收金额（与桌面版 calculate_monthly_received 一致）：
    按费用月份归月（payments JOIN charges c.month），汇总金额并统计支付方式分布"""
    rows, _ = list_payments(month=month)
    total = round(sum(r["amount"] for r in rows), 2)
    methods = {}
    for r in rows:
        m = r["payment_method"] or "未知"
        methods[m] = methods.get(m, 0) + 1
    return total, len(rows), methods


def _validate_settlement(data):
    """校验结算数据（与桌面版 save_settlement 完全一致），通过则返回 (清洗后数据, None)"""
    settle_month = (data.get("settle_month") or "").strip()
    settle_date = (data.get("settle_date") or "").strip()
    amount_str = data.get("total_amount")
    cashier = (data.get("cashier") or "").strip()
    notes = (data.get("notes") or "").strip()

    # 1. 结算月份格式 YYYY-MM（月份 1-12）
    if not settle_month:
        return None, "请输入结算月份"
    try:
        month_parts = settle_month.split("-")
        if len(month_parts) != 2:
            raise ValueError
        _, month_num = map(int, month_parts)
        if not (1 <= month_num <= 12):
            raise ValueError
    except ValueError:
        return None, "结算月份格式错误，应为 YYYY-MM"

    # 2. 结算金额：必填、有效数字、不能为负
    if amount_str is None or str(amount_str).strip() == "":
        return None, "请输入结算金额"
    try:
        total_amount = float(amount_str)
        if total_amount < 0:
            return None, "结算金额不能为负数"
    except (ValueError, TypeError):
        return None, "结算金额必须是有效数字"

    # 3. 结算日期格式 YYYY-MM-DD
    if not settle_date:
        return None, "请输入结算日期"
    try:
        date_obj = datetime.strptime(settle_date, "%Y-%m-%d")
    except ValueError:
        return None, "结算日期格式错误，应为 YYYY-MM-DD"

    # 4. 结算日期合理性：不能早于结算月份第一天、不能晚于当前日期
    month_start = datetime.strptime(f"{settle_month}-01", "%Y-%m-%d")
    if date_obj < month_start:
        return None, f"结算日期不能早于 {settle_month}-01"
    if date_obj > datetime.now():
        return None, "结算日期不能晚于当前日期"

    # 5. 出纳姓名：必填、≤50 字符
    if not cashier:
        return None, "请输入出纳姓名"
    if len(cashier) > 50:
        return None, "出纳姓名不能超过 50 个字符"

    # 6. 备注 ≤200 字符
    if len(notes) > 200:
        return None, "备注不能超过 200 个字符"

    return {
        "settle_month": settle_month,
        "settle_date": settle_date,
        "total_amount": total_amount,
        "cashier": cashier,
        "notes": notes,
    }, None


def _settlement_month_exists(month, exclude_id=None):
    """检查某月份是否已有结算记录（同月唯一，与桌面版 get_by_month 语义一致）"""
    sql = "SELECT id FROM settlements WHERE settle_month = ?"
    args = [month]
    if exclude_id:
        sql += " AND id != ?"
        args.append(exclude_id)
    return fetch_one(sql, args) is not None


# ============ 列表汇总统计（跨页合计，P4） ============
# 分页后前端只拿到当前页，合计若仍在前端按页内行求和会错；改为后端基于全量过滤结果统计。

def charge_stats(month="", status="", tenant_id=None, keyword=""):
    rows, _ = list_charges(month, status, tenant_id, keyword)
    total_charge = round(sum(r["total_charge"] or 0 for r in rows), 2)
    paid = round(sum(r["paid_amount"] or 0 for r in rows), 2)
    return {"count": len(rows), "total_charge": total_charge, "paid": paid}


def payment_stats(month="", keyword=""):
    rows, _ = list_payments(month=month, keyword=keyword)
    amount = round(sum(r["amount"] or 0 for r in rows), 2)
    return {"count": len(rows), "amount": amount}


def settlement_stats(month="", keyword=""):
    rows, _ = list_settlements(month, keyword)
    total_amount = round(sum(r["total_amount"] or 0 for r in rows), 2)
    return {"count": len(rows), "total_amount": total_amount}


def reading_stats(month="", tenant_id=None, keyword=""):
    rows, _ = list_readings(month, tenant_id, keyword)
    elec = [r for r in rows if r["meter_type"] == "电"]
    water = [r for r in rows if r["meter_type"] == "水"]
    return {
        "elec_count": len(elec),
        "elec_usage": round(sum(float(r["usage"] or 0) for r in elec), 2),
        "water_count": len(water),
        "water_usage": round(sum(float(r["usage"] or 0) for r in water), 2),
    }


# ============ 用户 ============

# → 本组函数已抽到 core/auth_store.py（第三批 Task #20，纯搬运）；公共入口在 web_data.py 末尾 re-export


# ============ 操作日志 ============

def list_logs(limit=200):
    return fetch_all("SELECT * FROM operation_logs ORDER BY id DESC LIMIT ?", (limit,))


def clear_logs():
    """清空操作日志（不可逆；清空后不留审计记录，列表回到空状态）"""
    execute("DELETE FROM operation_logs")
    return True


# ============ 备份/恢复/初始化 ============

# → 本组函数已抽到 core/backup_store.py（第三批 Task #20，纯搬运）；公共入口在 web_data.py 末尾 re-export


# ============ 第三批 Task #20：抽取出去的模块统一在此 re-export ============
# 说明：这些名字原本就定义在本文件里，抽走后由这里重新绑回本模块的命名空间，
#       因此 `from core import web_data as wd; wd.xxx(...)` 以及
#       `from core.web_data import xxx` 两种用法**都不需要改**。
#       注意 re-export 必须在**文件末尾**：`_wd` 侧只做运行期查表，
#       导入期的顺序在此无关紧要，但放在末尾最不容易踩环状导入的坑。
from core.settings_store import (get_settings, save_settings, get_or_create_secret_key,
                                 _write_secret_file)  # noqa: E402,F401  re-export
from core.auth_store import (_login_scopes, _login_limit_of, _login_conn, login_lock_status,
                             is_login_locked, register_login_failure, reset_login_failure,
                             list_users, get_user_by_username, get_user_by_id,
                             password_signature, verify_user, create_user,
                             update_user, reset_password, delete_user,
                             change_own_password)  # noqa: E402,F401  re-export
from core.backup_store import (MaintenanceInProgress, in_maintenance, _assert_writable,
                               maintenance_mode, _table_counts, backup_database, list_backups,
                               delete_backup, restore_database,
                               reset_database)  # noqa: E402,F401  re-export
# 手抄单取数层（2026-11-17 新增）：清单以「在册租户」为源，每租户 水/电 各一条；
# 上期读数逐月向前回溯补齐；「抄表员」仅作页眉标注，不参与任何行过滤。
from core.handcopy_store import (list_handcopy_tenants,      # noqa: E402,F401  re-export
                                 list_reading_history_for_handcopy,
                                 build_handcopy_rows)
