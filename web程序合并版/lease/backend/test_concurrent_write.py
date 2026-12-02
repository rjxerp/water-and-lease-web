# -*- coding: utf-8 -*-
"""并发写可靠性测试（2026-12-02 P0-G/H 新增）

目标：验证 DatabaseUtils 连接池 + 事务层在多线程并发写下的正确性：
  ① 无 database is locked 等未捕获异常冒泡；
  ② 事务深度计数器（_tx_depth）在每次 commit/rollback 后归零，无残留；
  ③ 最终数据行数 = 成功事务数（数据一致）；
  ④ WAL checkpoint 后 integrity_check = ok；
  ⑤ 全程哨兵表存在（库未被并发重建清空）。

隔离姿势（遵循 test_restore_database.py 的血泪教训）：
  绝不碰正式库 —— 用 tempfile 建全新库 + 隔离 config.json + LEASE_CONFIG_PATH。
  不用 DatabaseUtils.set_db_path()（会被 get_db_path 从 config 重读覆盖）。
无需联网、无需 locust，纯 threading + sqlite3，CI 可离线重复执行。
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

WORK = tempfile.mkdtemp(prefix="concurrent_write_")
DB = os.path.join(WORK, "concurrent.db")
CONFIG = os.path.join(WORK, "config.json")

PASS = []
FAIL = []


def check(name, cond, extra=""):
    (PASS if cond else FAIL).append(name)
    print(("  [OK ] " if cond else "  [FAIL] ") + name + (("  " + extra) if extra else ""))


# ---- 建隔离库 + 关键表 + 哨兵表 ----
# 必须建全 _validate_critical_tables 要求的关键表，否则 get_connection 判定缺表
# 会触发重建（P0-F 新增的熔断），导致首次连接返回 None、probe 表被清空。
_c = sqlite3.connect(DB)
_c.execute("PRAGMA journal_mode=WAL")
_c.execute("CREATE TABLE contracts (id INTEGER PRIMARY KEY, contract_no TEXT)")
_c.execute("CREATE TABLE reminder_settings (id INTEGER PRIMARY KEY, k TEXT)")
_c.execute("CREATE TABLE rent_records (id INTEGER PRIMARY KEY, val TEXT)")
_c.execute("CREATE TABLE probe (id INTEGER PRIMARY KEY, val TEXT)")
_c.execute("CREATE TABLE _sentinel (marker TEXT)")
_c.execute("INSERT INTO _sentinel(marker) VALUES('SENTINEL_KEEP')")
_c.commit()
_c.close()

with open(CONFIG, "w", encoding="utf-8") as f:
    json.dump({"database_path": DB.replace("\\", "\\\\"),
               "app_settings": {"theme": "default", "auto_backup": False}},
              f, ensure_ascii=False)
os.environ["LEASE_CONFIG_PATH"] = CONFIG

from db_utils import DatabaseUtils  # noqa: E402
from db_transactions import _get_tx_depth  # noqa: E402
import db_transactions as _txmod  # noqa: E402

N_THREADS = 16
TX_PER_THREAD = 20
errors = []
lock_errors = []


def worker(tid):
    for i in range(TX_PER_THREAD):
        conn = None
        try:
            conn = DatabaseUtils.get_connection()
            if conn is None:
                errors.append("t%d-%d: get_connection 返回 None" % (tid, i))
                return
            if not DatabaseUtils.begin_transaction(conn):
                errors.append("t%d-%d: begin_transaction 失败" % (tid, i))
                DatabaseUtils.close_connection(conn)
                return
            conn.execute("INSERT INTO probe(val) VALUES(?)", ("t%d-%d" % (tid, i),))
            DatabaseUtils.commit_transaction(conn)
            # 每次提交后深度必须归零
            # commit 后条目会被清理，_get_tx_depth 返回默认值 0 即代表已归零
            depth = _get_tx_depth(conn, 0)
            if depth != 0:
                errors.append("t%d-%d: commit 后 _tx_depth=%d（未归零）" % (tid, i, depth))
            DatabaseUtils.close_connection(conn)
            conn = None
        except sqlite3.OperationalError as e:
            if "locked" in str(e).lower() or "busy" in str(e).lower():
                lock_errors.append("t%d-%d: %s" % (tid, i, e))
            else:
                errors.append("t%d-%d: OperationalError %s" % (tid, i, e))
        except Exception as e:
            errors.append("t%d-%d: %s: %s" % (tid, i, type(e).__name__, e))
        finally:
            if conn is not None:
                try:
                    DatabaseUtils.close_connection(conn)
                except Exception:
                    pass


print("=" * 64)
print("并发写可靠性测试：%d 线程 × %d 事务 = %d 笔" % (N_THREADS, TX_PER_THREAD, N_THREADS * TX_PER_THREAD))
print("=" * 64)

threads = [threading.Thread(target=worker, args=(t,), daemon=True) for t in range(N_THREADS)]
for t in threads:
    t.start()
for t in threads:
    t.join(timeout=120)

alive = [t for t in threads if t.is_alive()]
check("全部工作线程在超时前结束", not alive, "仍存活 %d 个" % len(alive))
check("无 database is locked / busy 异常", not lock_errors,
      ("共 %d 次，样例 %s" % (len(lock_errors), lock_errors[:2])) if lock_errors else "")
check("无其它未捕获异常", not errors,
      ("共 %d 次，样例 %s" % (len(errors), errors[:2])) if errors else "")

# ---- 释放连接池后核对数据一致性 ----
try:
    DatabaseUtils.close_pooled_connections() if hasattr(DatabaseUtils, "close_pooled_connections") else None
except Exception:
    pass
for c in list(getattr(DatabaseUtils, "_connection_pool", [])):
    try:
        DatabaseUtils.close_connection(c)
    except Exception:
        pass

_c = sqlite3.connect(DB)
n_rows = _c.execute("SELECT count(*) FROM probe").fetchone()[0]
sentinel = _c.execute("SELECT count(*) FROM _sentinel WHERE marker='SENTINEL_KEEP'").fetchone()[0]
_c.execute("PRAGMA wal_checkpoint(TRUNCATE)")
integrity = _c.execute("PRAGMA integrity_check").fetchone()[0]
_c.close()

expected = N_THREADS * TX_PER_THREAD - len(errors) - len(lock_errors)
check("数据行数 = 成功事务数（无丢失/重复）", n_rows == expected,
      "实际 %d / 期望 %d" % (n_rows, expected))
check("哨兵表始终存在（库未被并发重建清空）", sentinel == 1, "sentinel=%d" % sentinel)
check("WAL checkpoint 后 integrity_check=ok", integrity == "ok", str(integrity))
_tx_residue = {k: v for k, v in getattr(_txmod, "_tx_depth", {}).items() if v != 0}
check("事务深度字典无残留非零条目", not _tx_residue,
      ("残留 %d 条" % len(_tx_residue)) if _tx_residue else "全部归零")

print("\n" + "=" * 64)
print("通过 %d / 失败 %d" % (len(PASS), len(FAIL)))
if FAIL:
    print("失败项:", FAIL)
sys.exit(1 if FAIL else 0)
