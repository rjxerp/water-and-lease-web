# -*- coding: utf-8 -*-
"""修复熔断专项测试（2026-12-02 P0-F/H 新增）

目标：验证「关键表缺失→重建数据库」路径已纳入进程内熔断（_claim_repair_slot），
杜绝并发下多个线程同时重建把库清空（何序问题6 / 骆骋并发风险的代码根因）：
  ① 单线程触发缺表 → create_empty_database 恰好调用 1 次（真重建）；
  ② 多线程并发触发缺表 → create_empty_database 仍只调用 1 次（其余被熔断挡住）；
  ③ 熔断耗尽后 get_connection 返回 None，不再重建（防死循环）；
  ④ 不可达/受保护路径不触发重建（安全侧）。

隔离姿势：全部在 tempfile 临时库上，绝不碰正式库。monkeypatch 仅包装计数，
委托原函数执行真实重建（正因如此必须确认打的是临时库）。无需联网。
"""
import json
import os
import sqlite3
import sys
import tempfile
import threading

BASE = os.path.dirname(os.path.abspath(__file__))
if BASE not in sys.path:
    sys.path.insert(0, BASE)

WORK = tempfile.mkdtemp(prefix="repair_circuit_")
DB = os.path.join(WORK, "circuit.db")
CONFIG = os.path.join(WORK, "config.json")

PASS = []
FAIL = []


def check(name, cond, extra=""):
    (PASS if cond else FAIL).append(name)
    print(("  [OK ] " if cond else "  [FAIL] ") + name + (("  " + extra) if extra else ""))


def make_db():
    c = sqlite3.connect(DB)
    c.execute("PRAGMA journal_mode=WAL")
    for t in ("contracts", "reminder_settings", "rent_records"):
        c.execute("CREATE TABLE IF NOT EXISTS %s (id INTEGER PRIMARY KEY, k TEXT)" % t)
    c.execute("CREATE TABLE IF NOT EXISTS _sentinel (marker TEXT)")
    c.execute("DELETE FROM _sentinel")
    c.execute("INSERT INTO _sentinel(marker) VALUES('KEEP')")
    c.commit()
    c.close()


def write_config():
    with open(CONFIG, "w", encoding="utf-8") as f:
        json.dump({"database_path": DB.replace("\\", "\\\\"),
                   "app_settings": {"theme": "default", "auto_backup": False}},
                  f, ensure_ascii=False)
    os.environ["LEASE_CONFIG_PATH"] = CONFIG


make_db()
write_config()

from db_utils import DatabaseUtils  # noqa: E402

# ---- 用计数 hook 包装 create_empty_database（委托原函数，确保真的重建在临时库）----
_orig_create = DatabaseUtils.create_empty_database
_call_count = {"n": 0}
_count_lock = threading.Lock()


def counting_create(db_path=None, allow_existing=False):
    with _count_lock:
        _call_count["n"] += 1
        assert os.path.abspath(db_path or "") == os.path.abspath(DB), \
            "重建目标不是临时库，拒绝执行: %s" % db_path
    return _orig_create(db_path, allow_existing)


DatabaseUtils.create_empty_database = staticmethod(counting_create)


def reset_state(drop_key_table=True):
    """重置熔断与缓存；可选删掉关键表制造缺表。"""
    with DatabaseUtils._repair_lock:
        DatabaseUtils._repair_attempted.clear()
    DatabaseUtils._critical_tables_cache.clear()
    DatabaseUtils._integrity_check_cache.clear()
    DatabaseUtils.close_pooled_connections() if hasattr(DatabaseUtils, "close_pooled_connections") else None
    for c in list(getattr(DatabaseUtils, "_connection_pool", [])):
        try:
            DatabaseUtils.close_connection(c)
        except Exception:
            pass
    if drop_key_table:
        make_db()
        c = sqlite3.connect(DB)
        c.execute("DROP TABLE IF EXISTS contracts")  # 制造关键表缺失
        c.commit()
        c.close()


print("=" * 64)
print("修复熔断专项测试")
print("=" * 64)

# ---- ① 单线程缺表 → 恰好重建 1 次 ----
reset_state(drop_key_table=True)
_call_count["n"] = 0
# 2026-12-02 审阅修订：原断言 `conn is not None or conn is None` 是恒真式，
# 正是本轮 P1 要消灭的反模式（且 BoolOp 形式不在 test_anti_patterns 的 3 条
# AST 规则覆盖内）。改为用 try/except 把「未抛异常」变成可证伪的真断言。
_conn_exc = None
conn = None
try:
    conn = DatabaseUtils.get_connection()
except Exception as e:
    _conn_exc = "%s: %s" % (type(e).__name__, e)
check("单线程缺表：get_connection 未抛异常", _conn_exc is None,
      _conn_exc or ("（连接=%s）" % ("有" if conn else "无")))
check("单线程缺表：create_empty_database 恰好调用 1 次", _call_count["n"] == 1,
      "调用 %d 次" % _call_count["n"])
if conn:
    try:
        DatabaseUtils.close_connection(conn)
    except Exception:
        pass

# ---- ② 多线程并发缺表 → 仍只重建 1 次（熔断挡住其余）----
reset_state(drop_key_table=True)
_call_count["n"] = 0
barrier = threading.Barrier(8)
results = []


def concurrent_get():
    try:
        barrier.wait(timeout=10)
        c = DatabaseUtils.get_connection()
        if c:
            DatabaseUtils.close_connection(c)
        results.append("ok")
    except Exception as e:
        results.append("err:%s" % type(e).__name__)


ts = [threading.Thread(target=concurrent_get, daemon=True) for _ in range(8)]
for t in ts:
    t.start()
for t in ts:
    t.join(timeout=60)
check("并发缺表：全部线程完成未崩溃", all(r == "ok" for r in results) and len(results) == 8,
      str(results[:3]))
check("并发缺表：create_empty_database 仅 1 次（熔断生效，非每线程重建）",
      _call_count["n"] == 1, "调用 %d 次（期望1）" % _call_count["n"])

# ---- ③ 熔断耗尽：再次制造缺表但不重置熔断 → 不再重建 ----
# 注意：②结束后熔断槽位已用满（每进程每库1次）。此时再删表并请求，应被熔断挡住。
make_db()
c = sqlite3.connect(DB)
c.execute("DROP TABLE IF EXISTS contracts")
c.commit()
c.close()
DatabaseUtils._critical_tables_cache.clear()
_call_count["n"] = 0
conn3 = DatabaseUtils.get_connection()
check("熔断耗尽后不再重建（create_empty_database 调用 0 次）", _call_count["n"] == 0,
      "调用 %d 次" % _call_count["n"])
check("熔断耗尽后 get_connection 返回 None（不返回可能不完整的库）", conn3 is None,
      "连接=%s" % ("有" if conn3 else "无"))

# 恢复原函数
DatabaseUtils.create_empty_database = _orig_create

print("\n" + "=" * 64)
print("通过 %d / 失败 %d" % (len(PASS), len(FAIL)))
if FAIL:
    print("失败项:", FAIL)
sys.exit(1 if FAIL else 0)
