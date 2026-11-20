# -*- coding: utf-8 -*-
"""收款状态三态判定回归测试（2026-09-14）

背景缺陷：#145（合同 HT2026011，应收 48000 / 已收 36000 / 欠 12000）被误判为「已结清」。
根因是判据写成「本次收款金额 >= 当前欠款余额」，编辑模式下合同的已收已包含本笔，
于是「本次金额 == 余额」时误判已结清，再被同步广播到整个合同与合同表。

本用例锁定修复后的口径：收款状态 = f(累计已收, 合同应收总额)，三态 已结清/部分收款/未结清。
"""
import os
import sqlite3
import sys
import shutil

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE)

from test_support import purge_test_dir  # noqa: E402

from services import (  # noqa: E402
    compute_payment_status,
    normalize_payment_status,
    recalc_contract_payment_status,
    PAYMENT_STATUS_SETTLED,
    PAYMENT_STATUS_PARTIAL,
    PAYMENT_STATUS_UNSETTLED,
)
# 仪表盘必须与合同管理/租金管理同口径（2026-09-14 统一后不再自造算法）
from dashboard_services import DashboardService  # noqa: E402

# 2026-11-20：临时目录改用系统临时目录（tempfile.mkdtemp），不再用仓库内的
# _paystatus_test/ —— 仓库内目录删除会走安全删除中间件，被占用时删不掉且被静默
# 吞掉，残留的 .db 会让下一轮撞 UNIQUE 约束 → 随机红。
import tempfile  # noqa: E402
TEST_DIR = tempfile.mkdtemp(prefix="paystatus_test_")
import atexit
def _cleanup_test_dir():
    try:  # 先释放连接池里的连接，否则 Windows 下打开的 .db 文件删不掉
        import db_utils as _du
        for _c in list(getattr(_du.DatabaseUtils, "_connection_pool", [])):
            try: _du.DatabaseUtils.close_connection(_c)
            except Exception: pass
    except Exception: pass
    purge_test_dir(TEST_DIR)
atexit.register(_cleanup_test_dir)  # T-05：运行结束即清理临时目录

if os.path.exists(TEST_DIR):
    # ignore_errors=True：删不掉（Windows 文件占用 / 安全删除中间件走回收站失败）
    # 不该让整个用例崩在初始化阶段 —— 下面的建库步骤会覆盖残留文件。
    purge_test_dir(TEST_DIR)
os.makedirs(TEST_DIR, exist_ok=True)
DB = os.path.join(TEST_DIR, 'pay.db')

FAILED = []
COUNT = [0]


def check(name, cond, extra=""):
    COUNT[0] += 1
    if cond:
        print(f"  ✓ {name}")
    else:
        print(f"  ✗ {name} {extra}")
        FAILED.append(name)


YUAN = 100  # 1 元 = 100 分

# ---------------------------------------------------------------- 1. 纯函数判定
print("\n[1] compute_payment_status 三态判定（入参单位：分）")
check("已收 0 → 未结清",
      compute_payment_status(0, 48000 * YUAN) == PAYMENT_STATUS_UNSETTLED)
check("已收 36000 / 应收 48000 → 部分收款（#145 缺陷场景）",
      compute_payment_status(36000 * YUAN, 48000 * YUAN) == PAYMENT_STATUS_PARTIAL)
check("已收 12000 / 应收 48000 → 部分收款",
      compute_payment_status(12000 * YUAN, 48000 * YUAN) == PAYMENT_STATUS_PARTIAL)
check("已收 48000 / 应收 48000 → 已结清",
      compute_payment_status(48000 * YUAN, 48000 * YUAN) == PAYMENT_STATUS_SETTLED)
check("已收 48001 / 应收 48000（超收）→ 已结清",
      compute_payment_status(48001 * YUAN, 48000 * YUAN) == PAYMENT_STATUS_SETTLED)
check("差 0.40 元（分→元尾差）→ 已结清",
      compute_payment_status(4799960, 48000 * YUAN) == PAYMENT_STATUS_SETTLED)
check("差 1.00 元 → 部分收款",
      compute_payment_status(47900 * YUAN // 100 * 100, 48000 * YUAN) == PAYMENT_STATUS_PARTIAL)
check("应收为 0 → 已结清",
      compute_payment_status(0, 0) == PAYMENT_STATUS_SETTLED)
check("应收为 None → 已结清",
      compute_payment_status(100, None) == PAYMENT_STATUS_SETTLED)

print("\n[2] normalize_payment_status 取值收敛")
check("已结清 保留", normalize_payment_status("已结清") == PAYMENT_STATUS_SETTLED)
check("部分收款 保留", normalize_payment_status("部分收款") == PAYMENT_STATUS_PARTIAL)
check("未结清 保留", normalize_payment_status("未结清") == PAYMENT_STATUS_UNSETTLED)
check("非法值 → 未结清", normalize_payment_status("已支付") == PAYMENT_STATUS_UNSETTLED)
check("空值 → 未结清", normalize_payment_status(None) == PAYMENT_STATUS_UNSETTLED)

# ---------------------------------------------------------------- 3. 库级重算
conn = sqlite3.connect(DB)
conn.execute("""CREATE TABLE contracts (
    id INTEGER PRIMARY KEY, contract_no TEXT, total_rent INTEGER, annual_rent INTEGER,
    payment_status TEXT)""")
conn.execute("""CREATE TABLE rent_records (
    id INTEGER PRIMARY KEY, contract_no TEXT, amount INTEGER, payment_status TEXT)""")


def mk_contract(no, total, annual=None):
    conn.execute("INSERT INTO contracts (contract_no, total_rent, annual_rent, payment_status) VALUES (?,?,?,?)",
                 (no, total, annual if annual is not None else total, PAYMENT_STATUS_UNSETTLED))


def mk_rent(no, amount):
    conn.execute("INSERT INTO rent_records (contract_no, amount, payment_status) VALUES (?,?,?)",
                 (no, amount, PAYMENT_STATUS_UNSETTLED))


print("\n[3] recalc_contract_payment_status：合同表与收款记录同步重算")
# 复刻 HT2026011：季租 12000，收了 3 个季度，第 4 个季度未收
mk_contract("HT2026011", 48000 * YUAN)
for _ in range(3):
    mk_rent("HT2026011", 12000 * YUAN)
conn.commit()

st = recalc_contract_payment_status(conn, "HT2026011")
conn.commit()
check("累计 3 季（36000/48000）→ 部分收款", st == PAYMENT_STATUS_PARTIAL, f"实际={st}")
check("合同表已写入 部分收款",
      conn.execute("SELECT payment_status FROM contracts WHERE contract_no='HT2026011'").fetchone()[0] == PAYMENT_STATUS_PARTIAL)
check("名下 3 条收款记录全部同步为 部分收款",
      conn.execute("SELECT COUNT(*) FROM rent_records WHERE contract_no='HT2026011' "
                   "AND payment_status='部分收款'").fetchone()[0] == 3)

# 补收第 4 个季度 → 应自动变已结清（这正是旧逻辑修不好的场景）
mk_rent("HT2026011", 12000 * YUAN)
conn.commit()
st = recalc_contract_payment_status(conn, "HT2026011")
conn.commit()
check("补收第 4 季后 → 已结清", st == PAYMENT_STATUS_SETTLED, f"实际={st}")
check("合同表与 4 条记录一致为 已结清",
      conn.execute("SELECT payment_status FROM contracts WHERE contract_no='HT2026011'").fetchone()[0] == PAYMENT_STATUS_SETTLED
      and conn.execute("SELECT COUNT(*) FROM rent_records WHERE contract_no='HT2026011' "
                       "AND payment_status='已结清'").fetchone()[0] == 4)

# 删除一笔 → 回退为部分收款
conn.execute("DELETE FROM rent_records WHERE contract_no='HT2026011' AND id=(SELECT MAX(id) FROM rent_records WHERE contract_no='HT2026011')")
conn.commit()
st = recalc_contract_payment_status(conn, "HT2026011")
conn.commit()
check("删除一笔后 → 回到 部分收款", st == PAYMENT_STATUS_PARTIAL, f"实际={st}")

print("\n[4] 无收款记录 / 边界合同")
mk_contract("EMPTY-1", 30000 * YUAN)
conn.commit()
st = recalc_contract_payment_status(conn, "EMPTY-1")
conn.commit()
check("零收款 → 未结清", st == PAYMENT_STATUS_UNSETTLED, f"实际={st}")
check("不存在的合同 → 返回 None", recalc_contract_payment_status(conn, "NOT-EXIST") is None)
check("空合同号 → 返回 None", recalc_contract_payment_status(conn, "") is None)

# total_rent 为 0 时回退 annual_rent
conn.execute("INSERT INTO contracts (contract_no, total_rent, annual_rent, payment_status) VALUES (?,?,?,?)",
             ("FALLBACK-1", 0, 24000 * YUAN, PAYMENT_STATUS_UNSETTLED))
mk_rent("FALLBACK-1", 24000 * YUAN)
conn.commit()
st = recalc_contract_payment_status(conn, "FALLBACK-1")
conn.commit()
check("total_rent=0 时回退 annual_rent 判定 → 已结清", st == PAYMENT_STATUS_SETTLED, f"实际={st}")

print("\n[6] 仪表盘口径统一：DashboardService 与 services 判定必须完全一致")
# 关键区分用例：total_rent(750) 与 annual_rent(1800) 不一致且租期非整年。
# 旧算法走「年租按天数折算」，新算法走 total_rent —— 两者结论相反，可精准锁定口径。
conn.execute("INSERT INTO contracts (contract_no, total_rent, annual_rent, payment_status) VALUES (?,?,?,?)",
             ("DASH-1", 750 * YUAN, 1800 * YUAN, PAYMENT_STATUS_UNSETTLED))
mk_rent("DASH-1", 800 * YUAN)
conn.commit()
dash_cur = conn.cursor()  # DashboardService 收的是 sqlite3.Cursor
dash_st = DashboardService.get_contract_payment_status(dash_cur, "DASH-1")
check("total_rent=750 / annual=1800 时按 total_rent 判定（已收 800）→ 已结清",
      dash_st == PAYMENT_STATUS_SETTLED, f"实际={dash_st}")
check("仪表盘结果与 services 重算结果一致",
      dash_st == recalc_contract_payment_status(conn, "DASH-1"), f"实际={dash_st}")
check("is_contract_paid_up 等价于 已结清",
      DashboardService.is_contract_paid_up(dash_cur, "DASH-1") is (dash_st == PAYMENT_STATUS_SETTLED))

for no in ("HT2026011", "EMPTY-1", "FALLBACK-1"):
    svc_st = recalc_contract_payment_status(conn, no)
    conn.commit()
    check(f"{no}：仪表盘与 services 口径一致（{svc_st}）",
          DashboardService.get_contract_payment_status(dash_cur, no) == svc_st)

print("\n[7] 两页面一致性：全库无「合同状态 ≠ 其收款记录状态」")
inconsistent = conn.execute("""
    SELECT c.contract_no FROM contracts c
    WHERE EXISTS (SELECT 1 FROM rent_records r
                  WHERE r.contract_no = c.contract_no AND r.payment_status <> c.payment_status)
""").fetchall()
check("contracts 与 rent_records 状态完全一致", len(inconsistent) == 0, f"不一致={inconsistent}")

conn.close()

print("\n" + "=" * 56)
if FAILED:
    print(f"收款状态回归：{COUNT[0] - len(FAILED)}/{COUNT[0]} 通过，失败 {len(FAILED)} 项")
    for f in FAILED:
        print("   - " + f)
    sys.exit(1)
print(f"收款状态回归：{COUNT[0]}/{COUNT[0]} 全部通过 🎉")
sys.exit(0)
