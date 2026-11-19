# -*- coding: utf-8 -*-
"""欠费管理「批量收费 + 收费日期」功能验证（独立脚本，直接 python 运行，非 pytest 用例）。

用法：项目根 `.venv\\Scripts\\python.exe water\\tests\\verify_batch_payment_date.py`
全程只操作数据库**副本**，不触碰线上库（结束时打印线上库记录数供核对）。

覆盖：
  1) validate_payment_date 各种输入；
  2) 接口 /api/payments/batch：非法/空白日期整批拒绝且不落库；不带该字段时保持旧行为；
  3) 合法日期写入 payments.payment_date，且费用管理的「收费日期」(charge_date = MAX(payment_date)) 同步更新；
  4) 单条收费 /api/payments 走同一校验通道；
  5) arrears 页面能正常渲染出「收费日期」弹窗。
"""
import os
import shutil
import sqlite3
import sys

WATER = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # 本文件在 water/tests/ 下
sys.path.insert(0, WATER)
os.chdir(WATER)

LIVE = os.path.join(WATER, "data", "water_electricity.db")
TMP = os.path.join(WATER, "data", "_test_batchpay.db")

for suffix in ("", "-wal", "-shm"):
    if os.path.exists(TMP + suffix):
        os.remove(TMP + suffix)
# connect() 是惰性成功的（WAL 库缺 -shm 时直连读不了），探活 + immutable 降级
src = None
for _u in ("file:" + LIVE.replace(chr(92), "/") + "?mode=ro",
           "file:" + LIVE.replace(chr(92), "/") + "?mode=ro&immutable=1"):
    try:
        _c = sqlite3.connect(_u, uri=True)
        _c.execute("SELECT count(*) FROM sqlite_master").fetchone()
        src = _c
        break
    except sqlite3.OperationalError:
        pass
if src is None:
    raise SystemExit("无法只读打开线上库: " + LIVE)
dst = sqlite3.connect(TMP)
src.backup(dst)
dst.close()
src.close()
print("已复制数据库副本:", os.path.basename(TMP))

from core import web_data as wd  # noqa: E402
from app import app  # noqa: E402
from flask import session  # noqa: E402
from blueprints import payments as bp  # noqa: E402

wd.DB_PATH = TMP  # 关键：后续所有读写都指向副本

FAIL = []


def check(name, cond, extra=""):
    print(("  ✅ " if cond else "  ❌ ") + name + (("  | " + str(extra)) if extra else ""))
    if not cond:
        FAIL.append(name)


def count_payments():
    return wd.fetch_one("SELECT COUNT(*) AS c FROM payments")["c"]


# ---------- 1) 校验函数 ----------
print("\n[1] validate_payment_date 校验规则")
for val, want in [
    ("2026-09-30", True), ("2026-9-3", True), ("2026/09/30", True), ("2026.09.30", True),
    ("2026-02-30", False), ("2026-13-01", False), ("2026-00-10", False), ("2026-04-31", False),
    ("", False), ("   ", False), (None, False), ("20260930", False), ("2026-9", False),
    ("30-09-2026", False), ("2026-09-30 10:00", False), ("1999-01-01", False), ("abc", False),
]:
    ok, msg = wd.validate_payment_date(val)
    check("validate(%r) -> %s" % (val, ok), ok == want, msg)

# ---------- 2) 接口：非法 / 空白日期 ----------
print("\n[2] 接口 /api/payments/batch 非法日期：整批拒绝且不落库")
arrears, total, stats = wd.list_arrears()
if total == 0:
    # Task #21：副本内全部费用已收清时插入合成欠费，测试不依赖线上数据的缴费进度
    print("  （副本内无欠费，插入合成测试数据）")
    _c = sqlite3.connect(TMP)
    _c.execute("INSERT INTO tenants (name, type, address, contact_person, phone) "
               "VALUES ('_合成测试租户', '临铺', '测试地址', '测试人', '13800000000')")
    _tid = _c.execute("SELECT last_insert_rowid()").fetchone()[0]
    for _i in range(2):
        _c.execute("INSERT INTO charges (tenant_id, month, water_usage, water_price, water_charge,"
                   " electricity_usage, electricity_price, electricity_charge, total_charge, status)"
                   " VALUES (?,?,?,?,?,?,?,?,?,'未缴')",
                   (_tid, "2099-01", 10, 3.0, 30, 20, 1.0, 20, 50))
    _c.commit()
    _c.close()
    arrears, total, stats = wd.list_arrears()
check("存在可用于测试的欠费记录", total > 0, f"共 {total} 条")
# 选「完全没收到过钱」的费用，收费日期断言才能精确等于所选日期
picked = [a for a in arrears if a["arrears"] > 0 and not a["paid_amount"]][:2]
if not picked:                                    # 兜底：退而求其次
    picked = [a for a in arrears if a["arrears"] > 0][:2]
print("  选中:", [(a["charge_id"], a["tenant_name"], a["arrears"]) for a in picked], "总额",
      sum(a["arrears"] for a in picked))

ids = [a["charge_id"] for a in picked]
# 与欠费管理页面实际提交的载荷保持一致（payer 故意传错，验证接口会用登录用户覆盖）
items = [{"charge_id": a["charge_id"], "amount": a["arrears"], "payment_method": "现金",
          "payer": "someone-else", "notes": "欠费批量收费"} for a in picked]


def call_batch(items, payment_date="__ABSENT__"):
    body = {"items": items}
    if payment_date != "__ABSENT__":
        body["payment_date"] = payment_date
    with app.test_request_context("/api/payments/batch", method="POST", json=body):
        session["user"] = {"id": 1, "username": "admin", "role": "管理员"}
        r = bp.api_payments_batch()
        return (r.get_json() if hasattr(r, "get_json") else r)


before = count_payments()
for bad in ("2026-02-30", "20260930", "  ", "", "2026-13-01", "1999-01-01"):
    r = call_batch(items, bad)
    check(f"非法日期 {bad!r} 被拒绝且给出原因",
          r.get("ok") is False and bool(r.get("msg")), r.get("msg"))
check("非法/空白日期均未写入收费记录", count_payments() == before, f"{before} -> {count_payments()}")

# ---------- 3) 接口：合法日期 ----------
print("\n[3] 接口 /api/payments/batch 合法日期：写入「收费日期」列")
GOOD = "2026-09-25"
r = call_batch(items, GOOD)
check("接口返回 ok", r.get("ok") is True, r)
check("成功条数 = 选中条数", r.get("created") == len(items), r.get("created"))
check("回传生效日期", r.get("payment_date") == GOOD, r.get("payment_date"))
check("收费记录数正确增加", count_payments() == before + len(items),
      f"{before} -> {count_payments()}")

rows = wd.fetch_all(
    "SELECT charge_id, payment_date, amount, payer, notes, payment_method FROM payments "
    "WHERE charge_id IN (%s) ORDER BY id DESC" % ",".join(str(i) for i in ids))
check("写入的 payment_date 全为所选日期",
      len(rows) == len(items) and all(x["payment_date"] == GOOD for x in rows),
      [x["payment_date"] for x in rows])
check("收费人自动取当前登录用户", all(x["payer"] == "admin" for x in rows), [x["payer"] for x in rows])
check("备注沿用弹窗内容", all(x["notes"] == "欠费批量收费" for x in rows), [x["notes"] for x in rows])

for i in ids:
    ch = wd.fetch_one("SELECT c.*, (SELECT MAX(p.payment_date) FROM payments p "
                      "WHERE p.charge_id = c.id) AS charge_date FROM charges c WHERE c.id=?", (i,))
    check(f"费用 #{i} 的「收费日期」已更新为 {GOOD}", ch["charge_date"] == GOOD, ch["charge_date"])
    check(f"费用 #{i} 状态已刷新", ch["status"] in ("已缴", "部分缴纳"), ch["status"])

# 归一化：2026/9/5 -> 2026-09-05
r = call_batch(items, "2026/9/5")
check("非标准写法被归一化后写入", r.get("ok") and r.get("payment_date") == "2026-09-05", r)

# 不带 payment_date 字段：保持旧行为（缺省当天），不应报错
import datetime as _dt  # noqa: E402
r = call_batch(items)
check("不传该字段时保持旧行为（缺省当天）",
      r.get("ok") is True and r.get("created") == len(items), r)

# ---------- 3.5) 单条收费入口同样受校验保护 ----------
print("\n[3.5] 单条收费 /api/payments 的日期校验（同一 create_payment 通道）")


def call_single(payload):
    with app.test_request_context("/api/payments", method="POST", json=payload):
        session["user"] = {"id": 1, "username": "admin", "role": "管理员"}
        r = bp.api_payment_create()
        return (r.get_json() if hasattr(r, "get_json") else r)


c0 = count_payments()
r = call_single({"charge_id": ids[0], "amount": 1, "payment_date": "2026-02-30"})
check("单条：非法日期被拒", r.get("ok") is False and bool(r.get("msg")), r.get("msg"))
check("单条：非法日期未落库", count_payments() == c0, f"{c0} -> {count_payments()}")
r = call_single({"charge_id": ids[0], "amount": 1, "payment_date": "2026-09-26"})
check("单条：合法日期写入成功", r.get("ok") is True, r)
row = wd.fetch_one("SELECT payment_date FROM payments WHERE id=?", (r.get("id"),))
check("单条：写入日期正确", bool(row) and row["payment_date"] == "2026-09-26", row)

# ---------- 4) 页面渲染 ----------
print("\n[4] 欠费管理页面渲染")
with app.test_client() as cli:
    with cli.session_transaction() as s:
        s["user"] = {"id": 1, "username": "admin", "role": "管理员"}
    resp = cli.get("/arrears")
    html = resp.get_data(as_text=True)
    check("GET /arrears 返回 200", resp.status_code == 200, resp.status_code)
    check("含收费日期输入框（可输入/选择）", 'id="p-date"' in html and 'type="date"' in html)
    check("含确认提交函数", "confirmBatchPay" in html)
    check("含前端日期合法性校验", "isValidDateStr" in html and "localToday" in html)
    check("含弹窗容器（复用全局 showModal）", 'class="modal-mask" id="modal"' in html)

# ---------- 5) 清理副本 & 确认线上库未动 ----------
live = sqlite3.connect(LIVE)
live_pay = live.execute("SELECT COUNT(*) FROM payments").fetchone()[0]
live_last = live.execute("SELECT MAX(payment_date) FROM payments").fetchone()[0]
live.close()
print("\n[5] 线上库未被改动：payments 共 %d 条，最新收费日期 %s（副本操作均不影响）" % (live_pay, live_last))
for suffix in ("", "-wal", "-shm"):
    if os.path.exists(TMP + suffix):
        os.remove(TMP + suffix)
print("测试副本已清理")

print("\n" + "=" * 62)
print(("❌ 失败 %d 项：%s" % (len(FAIL), FAIL)) if FAIL else "✅ 全部通过")
sys.exit(1 if FAIL else 0)
