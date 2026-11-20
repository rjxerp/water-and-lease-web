# -*- coding: utf-8 -*-
"""db_transactions 事务深度计数回归测试（2026-11-20）

背景：本轮（S-4）修了一个**必抛异常**的缺陷 ——
原实现写的是 `conn._transaction_depth = 1`，而 sqlite3.Connection 是 C 扩展类型、
**没有 __dict__**，给实例挂属性会直接抛 AttributeError：
    AttributeError: 'sqlite3.Connection' object has no attribute '_transaction_depth'
于是每一次 begin_transaction 都在第一行就炸 → 整个事务机制形同虚设。

修法：改用模块级字典 `_tx_depth`，**以连接对象本身作键**。

本用例守住三件事：
  ① 事务能正常开始/提交/回滚（不抛异常）
  ② 嵌套事务用 SAVEPOINT，内层回滚不影响外层
  ③ **连接对象不支持挂属性**这件事本身要被断言住 —— 防止将来有人
     又改回 `conn._transaction_depth = ...` 的写法（那会让事务机制当场失效）

另覆盖：深度计数以连接对象作键 → 两个不同连接互不干扰。

全部用临时内存库/临时文件，**不碰线上库**。
"""
import os
import sqlite3
import sys

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE)

FAILED = []
COUNT = [0]


def check(name, cond, extra=""):
    COUNT[0] += 1
    if cond:
        print(f"  ✓ {name}")
    else:
        FAILED.append(name)
        print(f"  ✗ {name} {extra}")


from db_transactions import (  # noqa: E402
    TransactionMixin,
    _get_tx_depth,
    _set_tx_depth,
    _clear_tx_depth,
)


class Tx(TransactionMixin):
    """把 mixin 挂到一个最小宿主上，便于直接调用静态方法。"""


print("=" * 68)
print("db_transactions 事务深度计数回归")
print("=" * 68)

# ================================================================
# ① 连接对象不支持挂属性 —— 这是整个修复的根因，必须守住
# ================================================================
print()
print("--- 根因守卫：连接对象不能挂属性 ---")
_conn = sqlite3.connect(":memory:")
try:
    _conn._transaction_depth = 1
    _hanging_ok = True
    _hang_err = ""
except AttributeError as _e:
    _hanging_ok = False
    _hang_err = str(_e)
except Exception as _e:
    _hanging_ok = False
    _hang_err = "%s: %s" % (type(_e).__name__, _e)

check("sqlite3.Connection 确实不支持挂实例属性（挂上去会抛 AttributeError）",
      not _hanging_ok, "却挂上了: %s" % _hang_err)

# 只查**实际赋值**，不能只按字符串出现来判断 ——
# 源码注释里本来就留着 `conn._transaction_depth = 1` 这段历史说明（记录缺陷成因），
# 按字符串判会误报。真正要禁的是「代码路径里真的在挂属性」。
_src = open(os.path.join(BASE, "db_transactions.py"), encoding="utf-8").read()
_code_only = "\n".join(
    ln for ln in _src.splitlines() if not ln.lstrip().startswith("#"))
check("因此实现必须用模块级字典而非 conn._transaction_depth",
      "conn._transaction_depth" not in _code_only,
      "代码路径里又出现了 conn._transaction_depth")

# ================================================================
# ② 深度字典的基本行为
# ================================================================
print()
print("--- 深度字典行为 ---")
_c1 = sqlite3.connect(":memory:")
_c2 = sqlite3.connect(":memory:")

check("未记录的连接深度为 0", _get_tx_depth(_c1, 0) == 0)
_set_tx_depth(_c1, 3)
check("设置后深度为 3", _get_tx_depth(_c1, 0) == 3)
check("另一个连接不受影响（以连接对象为键）", _get_tx_depth(_c2, 0) == 0)
_clear_tx_depth(_c1)
check("清除后深度回到 0", _get_tx_depth(_c1, 0) == 0)
check("对 None 连接不崩溃（深度返回默认值）", _get_tx_depth(None, 7) == 7)
_set_tx_depth(None, 1)      # 不应抛异常
_clear_tx_depth(None)       # 不应抛异常
check("对 None 连接操作不抛异常", True)

# ================================================================
# ③ 事务开始 / 提交 / 回滚
# ================================================================
print()
print("--- 事务开始 / 提交 / 回滚 ---")
conn = sqlite3.connect(":memory:")
conn.execute("CREATE TABLE t (a TEXT)")
conn.commit()

ok = Tx.begin_transaction(conn)
check("begin_transaction 返回 True（修复前恒为 False/抛异常）", ok is True,
      "实际 %r" % (ok,))
check("begin 后深度为 1", _get_tx_depth(conn, 0) == 1)
check("begin 后 conn.in_transaction 为 True", conn.in_transaction is True)

conn.execute("INSERT INTO t VALUES ('x')")
Tx.commit_transaction(conn)
check("commit 后深度清零", _get_tx_depth(conn, 0) == 0)
check("commit 后 in_transaction 为 False", conn.in_transaction is False)
check("commit 后数据已落库",
      list(conn.execute("SELECT a FROM t")) == [("x",)])

# 回滚
ok2 = Tx.begin_transaction(conn)
check("二次 begin_transaction 返回 True", ok2 is True)
conn.execute("INSERT INTO t VALUES ('y')")
Tx.rollback_transaction(conn)
check("rollback 后深度清零", _get_tx_depth(conn, 0) == 0)
check("rollback 后数据已撤销",
      list(conn.execute("SELECT a FROM t")) == [("x",)])

# 无效连接
check("begin_transaction(None) 返回 False（不抛异常）",
      Tx.begin_transaction(None) is False)

# ================================================================
# ④ 嵌套事务（SAVEPOINT）
# ================================================================
print()
print("--- 嵌套事务 / SAVEPOINT ---")
conn2 = sqlite3.connect(":memory:")
conn2.execute("CREATE TABLE t (a TEXT)")
conn2.commit()

Tx.begin_transaction(conn2)
conn2.execute("INSERT INTO t VALUES ('outer')")
check("嵌套 begin 返回 True", Tx.begin_transaction(conn2) is True)
check("嵌套后深度为 2", _get_tx_depth(conn2, 0) == 2)

conn2.execute("INSERT INTO t VALUES ('inner')")
# 回滚到内层 savepoint → 内层数据撤销，外层保留
conn2.execute("ROLLBACK TO savepoint_1")
check("回滚到内层 savepoint 后只剩外层数据",
      sorted(r[0] for r in conn2.execute("SELECT a FROM t")) == ["outer"],
      str(list(conn2.execute("SELECT a FROM t"))))

Tx.commit_transaction(conn2)
# 嵌套提交走 RELEASE savepoint_1 —— 只释放**内层** savepoint，
# 外层事务仍在进行中，所以深度应是 1（不是 0）。再提交一次才完全清零。
check("嵌套提交后深度减为 1（内层 savepoint 已释放，外层事务仍在）",
      _get_tx_depth(conn2, 0) == 1, "实际 %d" % _get_tx_depth(conn2, 0))
check("嵌套提交后外层数据保留",
      sorted(r[0] for r in conn2.execute("SELECT a FROM t")) == ["outer"],
      str(list(conn2.execute("SELECT a FROM t"))))
Tx.commit_transaction(conn2)
check("再提交一次后深度清零", _get_tx_depth(conn2, 0) == 0,
      "实际 %d" % _get_tx_depth(conn2, 0))
check("外层事务最终提交后数据完整",
      sorted(r[0] for r in conn2.execute("SELECT a FROM t")) == ["outer"],
      str(list(conn2.execute("SELECT a FROM t"))))

# ================================================================
# ⑤ 线上库不得被改动
# ================================================================
print()
print("--- 线上库核对 ---")
try:
    _live = os.path.join(os.path.dirname(BASE), "Data", "综合贸易-租赁合同.db")
    _c = sqlite3.connect("file:%s?mode=ro" % _live.replace("\\", "/"), uri=True)
    _n = list(_c.execute("select count(*) from contracts"))[0][0]
    _ok = list(_c.execute("pragma integrity_check"))[0][0]
    _c.close()
    check("线上库 contracts 未被改动（58）", _n == 58, "实际 %d" % _n)
    check("线上库完整性 ok", _ok == "ok", _ok)
except Exception as _e:
    check("线上库可读且未被改动", False, str(_e))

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
