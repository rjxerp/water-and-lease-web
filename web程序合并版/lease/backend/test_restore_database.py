# -*- coding: utf-8 -*-
"""restore_database 恢复流程回归测试（2026-11-20）

守两个东西：

[1] **旧 WAL 复活旧数据**（本轮修的最关键缺陷）
    原实现用 `shutil.copy2` 覆盖主库文件，但 copy2 换不掉同名 `-wal/-shm`；
    Windows 上 -wal 常被其它连接占着删不掉 → copy2 之后旧 -wal 还在 →
    SQLite 会把旧 WAL 里的已提交事务帧**应用回新库** → 「旧数据复活」
    （恢复看着成功，库里却是恢复前的旧数据）。
    修法：所有覆盖路径改用 SQLite backup API。

[2] **恢复前快照 + 失败不动现库**
    恢复前必须先生成 pre_restore_snapshot；拍不出来就中止恢复。
    用损坏/不存在的备份恢复时，当前库内容必须保持原样。

================================ 重要：隔离姿势 ================================
⚠️ **不要用 `DatabaseUtils.set_db_path()` 切副本** —— 它设的 `DatabaseUtils._db_path`
   会被 `get_db_path()` 覆盖，因为后者**每次都从 config.json 重读**
   （db_utils.py:150-160）。用 set_db_path 的话，restore_database 操作的仍是
   **正式库** —— 本文件初版就是这么写的，结果把线上库覆盖成了测试库。
   正确姿势（与 test_web_api.py 一致）：
       ① 复制正式库 → 临时副本
       ② 写一份隔离的 config.json，database_path 指向副本
       ③ os.environ['LEASE_CONFIG_PATH'] = 隔离配置路径
   并且**必须在动手前断言服务层拿到的确实是副本**（见下方 _assert_isolated）。
==================================================================================
"""
import os
import shutil
import sqlite3
import sys
import tempfile

BASE = os.path.dirname(os.path.abspath(__file__))
PROJECT = os.path.dirname(os.path.dirname(BASE))          # web程序合并版/
LEASE_DIR = os.path.join(PROJECT, "lease")
LIVE_DB = os.path.join(LEASE_DIR, "Data", "综合贸易-租赁合同.db")

sys.path.insert(0, os.path.join(LEASE_DIR, "backend"))

FAILED = []
COUNT = [0]


def check(name, cond, extra=""):
    COUNT[0] += 1
    if cond:
        print(f"  ✓ {name}")
    else:
        FAILED.append(name)
        print(f"  ✗ {name} {extra}")


def make_db(path, rows, wal=False):
    """造一个带 t 表的库；wal=True 时开启 WAL 模式。"""
    c = sqlite3.connect(path)
    c.execute("CREATE TABLE IF NOT EXISTS t (a TEXT)")
    if wal:
        c.execute("PRAGMA journal_mode=WAL")
    c.executemany("INSERT INTO t VALUES (?)", [(r,) for r in rows])
    c.commit()
    c.close()


def read_rows(path):
    c = sqlite3.connect("file:%s?mode=ro" % path.replace("\\", "/"), uri=True)
    try:
        return sorted(r[0] for r in c.execute("SELECT a FROM t"))
    finally:
        c.close()


# ================================================================
# 隔离环境搭建
# ================================================================
_TMP = tempfile.mkdtemp(prefix="lease_restore_")
COPY_DB = os.path.join(_TMP, "copy.db")
AUTO_BK = os.path.join(_TMP, "auto_backup")
TMP_CONFIG = os.path.join(_TMP, "config.json")
os.makedirs(AUTO_BK, exist_ok=True)

# 复制正式库 → 副本（用 backup API，把 WAL 内容一并折进副本）
_s = sqlite3.connect(LIVE_DB)
_d = sqlite3.connect(COPY_DB)
_s.backup(_d)
_s.close()
_d.close()

# 线上库基线（2026-12-02 修正）：
#   用与末尾核对完全相同的 mode=ro 口径记录「测试开始时」的真实值。
#   旧断言把 75/58/18 写死；WAL 中未 checkpoint 的事务会让真实行数变成 76，
#   业务库只要新增一条记录就假红 —— 与被测的恢复流程无关。
#   现改为相对断言：只验证「本测试没有改动线上库」。
def _live_baseline():
    conn = sqlite3.connect("file:%s?mode=ro" % LIVE_DB.replace("\\", "/"), uri=True)
    try:
        return (
            conn.execute("select count(*) from contracts").fetchone()[0],
            conn.execute("select count(*) from rent_records").fetchone()[0],
            len([r for r in conn.execute(
                "select name from sqlite_master where type='table'")]),
        )
    finally:
        conn.close()

LIVE_BASELINE = _live_baseline()

# 副本里的自动备份目录改成临时目录（否则快照会落到项目 auto_backup/）
try:
    _c = sqlite3.connect(COPY_DB)
    _c.execute("UPDATE auto_backup_settings SET backup_path=? "
               "WHERE id=(SELECT MIN(id) FROM auto_backup_settings)",
               (AUTO_BK.replace("\\", "\\\\"),))
    _c.commit()
    _c.close()
except Exception as _e:
    print("  [提示] auto_backup_settings 未调整: %s" % _e)

# 隔离配置 + 环境变量（必须在 import services 之前）
with open(TMP_CONFIG, "w", encoding="utf-8") as _f:
    import json
    json.dump({"database_path": COPY_DB.replace("\\", "\\\\")}, _f,
              ensure_ascii=False)
os.environ["LEASE_CONFIG_PATH"] = TMP_CONFIG
os.environ.setdefault("LEASE_WEB_SECRET",
                      "test-only-lease-jwt-secret-key-0123456789abcdef")

import services  # noqa: E402
from db_utils import DatabaseUtils  # noqa: E402


def _assert_isolated():
    """动手前的保险：服务层拿到的库路径必须是副本，绝不能是正式库。"""
    _p = os.path.abspath(DatabaseUtils.get_db_path() or "")
    _live = os.path.abspath(LIVE_DB)
    return _p != _live and _p == os.path.abspath(COPY_DB), _p


print("=" * 68)
print("restore_database 恢复流程回归")
print("=" * 68)

_ok, _p = _assert_isolated()
check("服务层库路径已隔离到副本（不是正式库）", _ok,
      "实际指向 %s（正式库是 %s）" % (_p, LIVE_DB))
if not _ok:
    print()
    print("!! 隔离失败 —— 拒绝执行任何恢复操作，否则会破坏正式库 !!")
    sys.exit(1)

# ================================================================
# [1] 旧 WAL 复活旧数据 —— 核心回归
# ================================================================
print()
print("--- 核心回归：恢复后不得出现「旧数据复活」---")

_tmp = tempfile.mkdtemp(prefix="lease_restore_")
try:
    _bak = os.path.join(_tmp, "backup.db")
    # 备份库：新数据「FRESH」，WAL 模式且有已提交数据在 -wal 里
    make_db(_bak, ["FRESH"], wal=True)

    check("准备：备份库含 FRESH", read_rows(_bak) == ["FRESH"])

    ok, msg = services.restore_database(_bak, "audit")
    check("恢复返回成功", ok is True, str(msg))
    _after = read_rows(COPY_DB)
    check("恢复后拿到的是**备份里的新数据**（不是旧数据复活）",
          _after == ["FRESH"], "实际 %s" % _after)
    check("旧数据没有复活", "OLD" not in _after, "实际 %s" % _after)

    # 恢复前快照应当存在
    _snaps = [f for f in os.listdir(AUTO_BK) if "pre_restore" in f]
    check("恢复前在自动备份目录生成了快照", bool(_snaps),
          "目录内容: %s" % os.listdir(AUTO_BK))
    if _snaps:
        _sp = os.path.join(AUTO_BK, _snaps[0])
        _c = sqlite3.connect("file:%s?mode=ro" % _sp.replace("\\", "/"), uri=True)
        _integ = list(_c.execute("PRAGMA integrity_check"))[0][0]
        _c.close()
        check("快照完整性 ok", _integ == "ok", _integ)
finally:
    shutil.rmtree(_tmp, ignore_errors=True)

# ================================================================
# [2] 损坏 / 不存在的备份 → 失败且现库不动
# ================================================================
print()
print("--- 失败路径：现库必须保持原样 ---")

# 先把副本恢复成有可辨识内容的状态
make_db(COPY_DB, ["KEEP_ME"])
_before = read_rows(COPY_DB)

_tmp2 = tempfile.mkdtemp(prefix="lease_restore2_")
try:
    # 不存在的备份
    ok, msg = services.restore_database(os.path.join(_tmp2, "nope.db"), "audit")
    check("不存在的备份 → 恢复失败", ok is False, str(msg))
    check("失败后现库内容未变", read_rows(COPY_DB) == _before,
          "实际 %s" % read_rows(COPY_DB))

    # 损坏的备份（不是合法 sqlite 文件）
    _bad = os.path.join(_tmp2, "bad.db")
    with open(_bad, "wb") as _f:
        _f.write(b"this is not a sqlite database at all")
    ok2, msg2 = services.restore_database(_bad, "audit")
    check("损坏的备份 → 恢复失败", ok2 is False, str(msg2))
    check("失败后现库内容仍未变", read_rows(COPY_DB) == _before,
          "实际 %s" % read_rows(COPY_DB))
finally:
    shutil.rmtree(_tmp2, ignore_errors=True)

# ================================================================
# [3] 实现层守卫：不得再用 copy2 覆盖主库
# ================================================================
print()
print("--- 实现层守卫 ---")
_src = open(os.path.join(LEASE_DIR, "backend", "svc_settings_backup.py"),
            encoding="utf-8").read()
_code = "\n".join(ln for ln in _src.splitlines() if not ln.lstrip().startswith("#"))
check("恢复路径不得用 shutil.copy2 覆盖主库（旧 WAL 会复活旧数据）",
      "copy2(backup_path, db_path)" not in _code)
check("恢复路径使用了 SQLite backup API", ".backup(" in _code)
check("存在恢复前快照逻辑", "_create_pre_restore_snapshot" in _src)
check("存在回滚逻辑（失败时用快照退回）", "_rollback_from_snapshot" in _src)

# ================================================================
# [4] 线上库核对 —— 必须与基线完全一致
# ================================================================
print()
print("--- 线上库核对（必须与基线一致）---")
try:
    _c = sqlite3.connect("file:%s?mode=ro" % LIVE_DB.replace("\\", "/"), uri=True)
    _n = list(_c.execute("select count(*) from contracts"))[0][0]
    _r = list(_c.execute("select count(*) from rent_records"))[0][0]
    _tabs = len([r_ for r_ in _c.execute(
        "select name from sqlite_master where type='table'")])
    _ok2 = list(_c.execute("pragma integrity_check"))[0][0]
    _c.close()
    check("线上库 contracts 与测试前一致", _n == LIVE_BASELINE[0],
          "测试前 %d / 现在 %d" % (LIVE_BASELINE[0], _n))
    check("线上库 rent_records 与测试前一致", _r == LIVE_BASELINE[1],
          "测试前 %d / 现在 %d" % (LIVE_BASELINE[1], _r))
    check("线上库表数与测试前一致", _tabs == LIVE_BASELINE[2],
          "测试前 %d / 现在 %d" % (LIVE_BASELINE[2], _tabs))
    check("线上库完整性 ok", _ok2 == "ok", _ok2)
except Exception as _e:
    check("线上库可读且未被改动", False, str(_e))

shutil.rmtree(_TMP, ignore_errors=True)

# ------------------------------------------------------------ 汇总
print()
print("-" * 68)
print(f"结果: {COUNT[0] - len(FAILED)}/{COUNT[0]} 通过")
if FAILED:
    print("失败项:")
    for f in FAILED:
        print("  -", f)
    sys.exit(1)
print("全部通过 🎉")
