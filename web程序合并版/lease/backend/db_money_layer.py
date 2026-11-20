"""金额 / 日期单位换算层（从 db_utils.py 拆出，2026-11-17）。

本模块承载「元 ↔ 分」换算与写参校验的**全部**实现：

  - `MONEY_COLUMNS` / `NON_MONEY_COLUMNS`：按 (表名, 列名) 判定的白名单；
  - `MoneyCursor`：读时 /100、返回元；写时 *100、存分；
  - `_money_param_indices` / `_convert_write_params`：写参金额位换算；
  - `DATE_COLUMNS` / `_validate_write_params`：日期写参校验；
  - `_resolve_query_tables` / `_table_columns` / `_is_money_col`：
    判定某列是否该换算（普通 SELECT 列才换算）。

**红线（务必读）**：
  - ⚠️ 金额列以**分**存库。`MoneyCursor` **只换算普通 SELECT 列** ——
    `SUM(deposit)` 之类**聚合列不会触发 /100**，会把分当元，金额错 100 倍。
    聚合必须改用 Python 侧 Decimal 累加。
  - ⚠️ `NON_MONEY_COLUMNS` 是**例外清单**：列名同形但实际存「元」
    （rent_records.monthly_rent 是 TEXT 存元；utility_fee.* 未迁移存元）。
  - 判定一律以 (表名, 列名) 为准 —— 历史实现按「列名跨表并集」猜测，
    会把未迁移/存元的表列误除 100，是金额错值的根源，已废弃。
  - `_fast_db_path()` 在函数体内延迟 import db_utils（避免循环依赖）。
"""

import re as _re
import threading
from logger_module import log_debug

# 日期格式校验正则（本模块本地定义；原先住在 db_utils.py 头部）
_DATE_RE = _re.compile(r'^\d{4}-\d{2}-\d{2}$')
import time

from datetime import datetime


MONEY_COLUMNS = {
    'contracts': frozenset(['monthly_rent', 'quarterly_rent', 'total_rent', 'annual_rent',
                            'deposit', 'water_fee', 'electricity_fee']),
    'rent_records': frozenset(['amount']),
    'rent_adjustments': frozenset(['old_monthly_rent', 'new_monthly_rent']),
    'rent_schedule': frozenset(['monthly_rent']),
}

NON_MONEY_COLUMNS = frozenset([
    ('rent_records', 'monthly_rent'),
    ('utility_fee', 'water_fee'),
    ('utility_fee', 'electricity_fee'),
])

ALL_MONEY_COLUMNS = frozenset().union(*MONEY_COLUMNS.values())

def _money_param_indices(query):
    """解析 INSERT/UPDATE 语句中金额列对应的参数位置（0-indexed）

    仅支持位置参数（?）。返回参数位置列表；解析失败或非金额操作返回 None（不转换）。
    """
    try:
        q = query.strip()
        m = _re.match(r"^\s*INSERT\s+INTO\s+[\"\']?([\w_]+)[\"\']?\s*\(([^)]*)\)\s*VALUES\s*\(([^)]*)\)", q, _re.I | _re.S)
        if m:
            tbl = m.group(1).strip()
            money_cols = MONEY_COLUMNS.get(tbl)
            if not money_cols:
                return None
            cols = [c.strip().strip('"').strip("'") for c in m.group(2).split(',')]
            vals = [v.strip() for v in m.group(3).split(',')]
            indices = []
            pos = 0
            for col, val in zip(cols, vals):
                # 显式例外优先否决（如 rent_records.monthly_rent 存元，不参与 ×100）
                if col in money_cols and (tbl, col) not in NON_MONEY_COLUMNS and val.startswith('?'):
                    # 用**参数位置**而不是列序号：VALUES 里含字面量（如 '待审批'）时，
                    # 列序号与参数位置会错位，换算会落到错误的参数上。
                    indices.append(pos)
                pos += len(_re.findall(r'\?', val))
            return indices if indices else None
        m = _re.match(r"^\s*UPDATE\s+[\"\']?([\w_]+)[\"\']?\s+SET\s+(.*?)(?:\s+WHERE\s|\s*$)", q, _re.I | _re.S)
        if m:
            tbl = m.group(1).strip()
            money_cols = MONEY_COLUMNS.get(tbl)
            if not money_cols:
                return None
            set_part = m.group(2)
            indices = []
            pos = 0
            for assign in set_part.split(','):
                am = _re.match(r'^\s*["\']?([\w_]+)["\']?\s*=\s*(\?+)\s*$', assign)
                if (am and am.group(1) in money_cols
                        and (tbl, am.group(1)) not in NON_MONEY_COLUMNS):
                    for _ in range(len(am.group(2))):
                        indices.append(pos)
                        pos += 1
                else:
                    pos += len(_re.findall(r'\?', assign))
            return indices if indices else None
    except Exception:
        return None
    return None

def _msg(label, text):
    """拼接错误文案：label 以 ASCII 结尾时补一个空格，否则紧贴（中文习惯）。

    「金额字段 amount 不能为负数」（列名是 ASCII，需要分隔）
    「收款金额不能为负数」（纯中文标签，紧贴更自然）
    """
    if label and label[-1].isascii() and label[-1].isalnum():
        return f"{label} {text}"
    return f"{label}{text}"


def _to_number(value, label="金额"):
    """把金额入参解析为 float（元）。非法入参照 label 抛 ValueError。

    2026-11-20（B-1 修复）：原先金额入参只在 `isinstance(val, (int, float))`
    时才被处理，字符串金额（'-5000' / '5000'）整体绕过校验与换算 ——
      ① '-5000' 被 SQLite 类型亲和性转成**负数**真实入库（已实测复现）；
      ② '5000' 少了 ×100 换算，以「元」的数值写进「分」的列（差 100 倍）。
    现统一数值化：能转成数字的一律转，转不了的**显式拒绝**。
    """
    if isinstance(value, bool):
        raise ValueError(_msg(label, f"不能是布尔值: {value!r}"))
    if isinstance(value, str):
        s = value.strip()
        if not s:
            raise ValueError(_msg(label, "不能是空字符串"))
        try:
            num = float(s)
        except (TypeError, ValueError):
            raise ValueError(_msg(label, f"必须是数字，收到: {value!r}"))
    elif isinstance(value, (int, float)):
        num = float(value)
    else:
        # Decimal 等数值类型：能转 float 就按数值处理，否则显式拒绝
        try:
            num = float(value)
        except (TypeError, ValueError):
            raise ValueError(_msg(label, f"必须是数字，收到: {value!r}"))
    # NaN / Infinity 会污染金额列与汇总报表，一律拒绝
    if num != num or num in (float('inf'), float('-inf')):
        raise ValueError(_msg(label, f"不能是 NaN/Infinity，收到: {value!r}"))
    return num


def _money_value_to_cents(value, label="金额字段"):
    """金额入参 → 分（int）。负数 / 非数字 / bool / NaN 一律拒绝。"""
    num = _to_number(value, label)
    if num < 0:
        raise ValueError(_msg(label, f"不能为负数: {value}"))
    return int(round(num * 100))


def _convert_money_params(params, indices):
    """按 indices 指定的参数位做 元→分（×100）换算；返回同类型序列。

    与 _validate_write_params 共用 _money_value_to_cents()，保证「换算层」与
    「校验层」口径一致（不会出现换算放行、校验拦下这类两套标准）。
    """
    lst = list(params)
    for i in indices:
        if i < len(lst) and lst[i] is not None:
            lst[i] = _money_value_to_cents(lst[i])
    return tuple(lst) if isinstance(params, tuple) else lst


def _convert_write_params(query, params):
    """INSERT/UPDATE 写参数：金额列参数 元→分（×100）

    2026-11-20（B-1 修复）：金额入参一律走 _money_value_to_cents() ——
    字符串金额（'5000'）也要 ×100 换算；负数 / bool / 非数字直接拒绝。
    """
    if not params:
        return params
    indices = _money_param_indices(query)
    if not indices:
        return params
    if isinstance(params, (tuple, list)):
        return _convert_money_params(params, indices)
    # P1-8（2026-09-11）：金额列写入遇到 dict/不支持的参数类型 → 快速失败。
    # 旧逻辑对 dict 静默放行（不做元→分换算），会把「元」当「分」写库造成 100 倍错误，
    # 绝不能静默放过 —— 显式抛错，倒逼调用方改用位置参数。
    raise ValueError(
        f"金额列写入不支持参数类型 {type(params).__name__}（无法执行元→分换算），"
        f"请改为位置参数。SQL: {query.strip()[:120]}"
    )

DATE_COLUMNS = {
    'contracts': frozenset(['sign_date', 'start_date', 'end_date']),
    'rent_records': frozenset(['receipt_date', 'period_start', 'period_end']),
}


def normalize_amount(value, field_name="金额", allow_none=True):
    """把用户传入的金额统一成数值（供业务层在进 SQL 前调用）。

    2026-11-20（B-1 修复）：业务层原先直接把 `data.get("amount")` 原样交给 SQL，
    字符串型金额（'-5000' / '5000' / 'abc'）会一路传到数据层。
    数据层虽能兜底拦下非法值，但抛出的异常是 Python 原文，不适合直接给用户看。
    本函数在业务层就把数值化做完，失败时抛**中文可读**的 ValueError。

    返回：
        成功 → float 值（int 输入也返回 float，语义统一）
        失败 → raise ValueError("金额字段 xxx 必须是数字，收到: …")
    """
    if value is None:
        if allow_none:
            return None
        raise ValueError(f"{field_name}不能为空")
    if isinstance(value, str) and not value.strip():
        # 空串视同「未填」：与历史 `data.get(x) or 0` 的行为一致
        if allow_none:
            return None
        raise ValueError(f"{field_name}不能为空")
    num = _to_number(value, field_name)
    if num < 0:
        raise ValueError(f"{field_name}不能为负数: {value}")
    return num

def _write_column_param_indices(query):
    """解析 INSERT/UPDATE 语句中 (列名, 参数位置0-indexed) 列表；解析失败返回 []"""
    try:
        q = query.strip()
        m = _re.match(r"^\s*INSERT\s+INTO\s+[\"']?([\w_]+)[\"']?\s*\(([^)]*)\)\s*VALUES\s*\(([^)]*)\)", q, _re.I | _re.S)
        if m:
            cols = [c.strip().strip('"').strip("'") for c in m.group(2).split(',')]
            vals = [v.strip() for v in m.group(3).split(',')]
            result = []
            pos = 0
            for col, val in zip(cols, vals):
                if val.startswith('?'):
                    result.append((col, pos))
                    pos += 1
                else:
                    pos += len(_re.findall(r'\?', val))
            return result
        m = _re.match(r"^\s*UPDATE\s+[\"']?([\w_]+)[\"']?\s+SET\s+(.*?)(?:\s+WHERE\s|\s*$)", q, _re.I | _re.S)
        if m:
            set_part = m.group(2)
            result = []
            pos = 0
            for assign in set_part.split(','):
                am = _re.match(r'^\s*["\']?([\w_]+)["\']?\s*=\s*(.+?)\s*$', assign)
                if am:
                    col = am.group(1)
                    n_q = len(_re.findall(r'\?', am.group(2)))
                    if n_q:
                        for _ in range(n_q):
                            result.append((col, pos))
                    pos += n_q
                else:
                    pos += len(_re.findall(r'\?', assign))
            return result
    except Exception:
        return []
    return []

def _validate_write_params(query, params):
    """写路径参数校验（P2 数据层防非法输入）

    - 金额列（contracts 7 列 / rent_records.amount）：拒绝负数
    - 日期列（sign_date/start_date/end_date/receipt_date/period_start/period_end）：
      非空值必须匹配 YYYY-MM-DD 格式
    仅对 contracts / rent_records 表生效；解析失败或命名参数（dict）保守放行。
    非法输入抛 ValueError，由调用方（UI 层 try/except）拦截提示。
    """
    if not params or isinstance(params, dict):
        return
    try:
        m = _re.match(r"^\s*(?:INSERT\s+INTO|UPDATE)\s+[\"']?([\w_]+)[\"']?\s*", query, _re.I | _re.S)
        if not m:
            return
        tbl = m.group(1).strip()
        money_cols = MONEY_COLUMNS.get(tbl)
        date_cols = DATE_COLUMNS.get(tbl)
        if not money_cols and not date_cols:
            return
        col_indices = _write_column_param_indices(query)
        if not col_indices:
            return
        for col, idx in col_indices:
            if idx >= len(params):
                continue
            val = params[idx]
            if val is None:
                continue
            if money_cols and _is_money_col(tbl, col):
                # 2026-11-20（B-1 修复）：原先的判断是
                #   `isinstance(val, (int, float)) and not isinstance(val, bool)`
                # 作为**前置条件** —— 字符串型金额（如 '-5000'）会整个跳过校验，
                # 之后又被 SQLite 的类型亲和性转成负数真实入库（已实测复现）。
                # 现改为：金额列一律走与换算层（_money_param_indices）同一套数值化判定，
                # 判定用 _is_money_col()（含 NON_MONEY_COLUMNS 例外），避免两套标准。
                _money_value_to_cents(val, label=f"金额字段 {col}")
            if date_cols and col in date_cols and isinstance(val, str):
                s = val.strip()
                if s:
                    if not _DATE_RE.match(s):
                        raise ValueError(f"日期字段 {col} 格式必须为 YYYY-MM-DD，收到: {val}")
                    # 进一步校验真实日期（拒绝 2026-13-45 / 2026-08-32 等不存在日期）
                    try:
                        datetime.strptime(s, '%Y-%m-%d')
                    except (ValueError, TypeError):
                        raise ValueError(f"日期字段 {col} 不是有效日期，收到: {val}")
    except ValueError:
        raise
    except Exception:
        pass  # 解析异常保守放行，不阻塞正常写入

_FROM_RE = _re.compile(
    r'\b(?:FROM|JOIN)\s+["\']?([\w_]+)["\']?(?:\s+(?:AS\s+)?(["\']?[\w_]+["\']?))?',
    _re.I | _re.S)

_AGG_RE = _re.compile(r'^(?:SUM|TOTAL)\s*\(\s*(?:([\w_]+)\s*\.\s*)?([\w_]+)\s*\)$', _re.I)

_COALESCE_RE = _re.compile(r'^COALESCE\s*\((.+?)\s*,\s*[^()]*(?:\([^()]*\))?[^()]*\)$',
                           _re.I | _re.S)

_SQL_STOP_WORDS = frozenset(['where', 'on', 'group', 'order', 'having', 'limit', 'union',
                             'left', 'right', 'inner', 'outer', 'cross', 'full', 'join',
                             'using', 'set', 'values', 'select', 'and', 'or', 'as'])

_TABLE_COLUMNS_CACHE = {}

_TABLE_COLUMNS_LOCK = threading.Lock()

_DB_PATH_MEMO = {'path': None, 'ts': 0.0}

_DB_PATH_MEMO_TTL = 2.0

def _fast_db_path():
    """带短期记忆的库路径读取；切换数据库时由 set_db_path 主动失效。

    注意：优先返回 set_db_path() 显式设置的 DatabaseUtils._db_path，
    只有其为空时才回落到 get_db_path()（后者会读 config.json 并回写 _db_path）。
    这样临时切到副本库的调用方不会被配置文件悄悄改回正式库。
    """
    # 延迟导入：避免与 db_utils 的循环依赖（此刻 DatabaseUtils 类可能尚未定义）。
    from db_utils import DatabaseUtils

    now = time.time()
    if _DB_PATH_MEMO['path'] is not None and (now - _DB_PATH_MEMO['ts']) < _DB_PATH_MEMO_TTL:
        return _DB_PATH_MEMO['path']
    path = getattr(DatabaseUtils, '_db_path', None)
    if not path:
        try:
            path = DatabaseUtils.get_db_path()
        except Exception:
            path = None
    _DB_PATH_MEMO['path'] = path
    _DB_PATH_MEMO['ts'] = now
    return path

def invalidate_db_path_cache():
    """库路径/表结构相关缓存失效（切换数据库后调用）"""
    _DB_PATH_MEMO['path'] = None
    _DB_PATH_MEMO['ts'] = 0.0
    with _TABLE_COLUMNS_LOCK:
        _TABLE_COLUMNS_CACHE.clear()

def _resolve_query_tables(query):
    """按 FROM / JOIN 出现顺序返回被引用的基表名（小写、去重、跳过子查询）"""
    tables, seen = [], set()
    if not query:
        return tables
    try:
        stripped = _re.sub(r'/\*.*?\*/', ' ', query, flags=_re.S)
    except Exception:
        stripped = query
    for m in _FROM_RE.finditer(stripped):
        tbl = (m.group(1) or '').strip().strip('"').strip("'").lower()
        if not tbl or tbl in _SQL_STOP_WORDS or tbl in seen:
            continue
        seen.add(tbl)
        tables.append(tbl)
    return tables

def _table_columns(conn, table):
    """取表全部列名（PRAGMA table_info，结果按库路径缓存）"""
    try:
        db_path = _fast_db_path()
    except Exception:
        db_path = ''
    key = (db_path, table)
    cols = _TABLE_COLUMNS_CACHE.get(key)
    if cols is None:
        try:
            cols = frozenset(str(r[1]).lower()
                             for r in conn.execute('PRAGMA table_info("%s")' % table).fetchall())
        except Exception:
            cols = frozenset()
        with _TABLE_COLUMNS_LOCK:
            _TABLE_COLUMNS_CACHE[key] = cols
    return cols

def _is_money_col(table, col):
    """(表, 列) 是否为「存分」的金额列——显式例外优先否决"""
    if not table or not col:
        return False
    t, c = str(table).lower(), str(col).lower()
    if (t, c) in NON_MONEY_COLUMNS:
        return False
    return c in MONEY_COLUMNS.get(t, ())

def _resolve_money_column(conn, expr, tables):
    """判定结果列表达式是否为需换算的金额列。

    规则：先剥离 COALESCE/聚合外壳，去掉别名前缀，
    再按 FROM/JOIN 顺序找到第一个真正拥有该列的表，最后按 (表, 列) 判定。
    """
    e = (expr or '').strip()
    if not e:
        return False
    m = _COALESCE_RE.match(e)
    if m:
        e = m.group(1).strip()
    m = _AGG_RE.match(e)
    if m:
        prefix_tbl = (m.group(1) or '').lower()
        col = (m.group(2) or '').lower()
        if prefix_tbl:
            return _is_money_col(prefix_tbl, col)
    else:
        col = e.split('.')[-1].strip().strip('"').strip("'").lower()
    for t in tables:
        if col in _table_columns(conn, t):
            return _is_money_col(t, col)
    return False

class MoneyCursor:
    """游标包装器：SELECT 结果中金额列（存分）自动 /100 返回元。

    判定以 (表名, 列名) 为准：解析 SQL 的 FROM/JOIN 基表，
    结合 PRAGMA 表结构确定每列归属，再对照 MONEY_COLUMNS / NON_MONEY_COLUMNS。
    这样 utility_fee（未迁移）与 rent_records.monthly_rent（TEXT 存元）
    不会被误除 100。其余行为全部转发原游标。
    """

    def __init__(self, cursor, conn=None, query=None):
        self._cur = cursor
        self._conn = conn
        self._money_idx = None
        self._build_index(query)

    def _build_index(self, query):
        """根据当前 cursor.description 重建需换算的列下标"""
        self._money_idx = None
        try:
            desc = self._cur.description
        except Exception:
            desc = None
        if not desc or not query or self._conn is None:
            return
        tables = _resolve_query_tables(query)
        if not tables:
            return
        idxs = [i for i, d in enumerate(desc)
                if _resolve_money_column(self._conn, (d[0] if d else '') or '', tables)]
        self._money_idx = idxs or None

    def execute(self, *args, **kwargs):
        """复用游标再次执行时重建下标，避免沿用上一条 SQL 的列索引"""
        result = self._cur.execute(*args, **kwargs)
        self._build_index(args[0] if args else None)
        return result

    def _convert_row(self, row):
        if self._money_idx is None or row is None:
            return row
        lst = list(row)
        for i in self._money_idx:
            if i < len(lst) and lst[i] is not None:
                try:
                    lst[i] = float(lst[i]) / 100.0
                except (ValueError, TypeError) as e:
                    # 同上：读出来的不是数值就原样返回，记 debug。
                    log_debug(f"金额列元转换失败，按原值返回: {lst[i]!r} ({e})")
        return tuple(lst)

    def fetchall(self):
        rows = self._cur.fetchall()
        if self._money_idx is None:
            return rows
        return [self._convert_row(r) for r in rows]

    def fetchone(self):
        row = self._cur.fetchone()
        return self._convert_row(row) if self._money_idx is not None else row

    def fetchmany(self, size=None):
        rows = self._cur.fetchmany(size)
        if self._money_idx is None:
            return rows
        return [self._convert_row(r) for r in rows]

    def __iter__(self):
        return iter(self.fetchall())

    def __getattr__(self, name):
        return getattr(self._cur, name)
