# -*- coding: utf-8 -*-
"""Web 版差异修复回归测试：验证新增修复项（隔离测试库，不碰正式库）"""
import os
import sys
import json
import shutil
import sqlite3
import hashlib
import base64

BASE = os.path.dirname(os.path.abspath(__file__))
PROJECT = os.path.dirname(BASE)
sys.path.insert(0, os.path.join(BASE, 'backend'))

# 2026-11-20：临时目录改用系统临时目录（tempfile.mkdtemp），不再用仓库内的
# _fix_test/ —— 仓库内目录删除会走安全删除中间件，被占用时删不掉且被静默吞掉，
# 残留的 config.json / fix.db 会让下一轮读到别的库、撞 UNIQUE 约束 → 随机红。
# mkdtemp 每次都是全新目录，天然无残留。
import tempfile  # noqa: E402
TEST_DIR = tempfile.mkdtemp(prefix="fix_test_")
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

os.makedirs(TEST_DIR, exist_ok=True)
SRC_DB = os.path.join(PROJECT, 'Data', 'Test_Contract_SQLite.db')
# 2026-09-18 加固（事故复盘）：旧版对 Data/ 下的共享源库直接 wal_checkpoint(TRUNCATE)
# 属于写操作，源库损坏时会把主文件截断为 0 字节。现改为先校验可用源 → 复制副本 →
# checkpoint 只作用于副本。
sys.path.insert(0, BASE)
from test_support import make_test_copy, purge_test_dir, resolve_source_db  # noqa: E402

_src_path = resolve_source_db()
if not _src_path:
    print("  [SKIP] 找不到可用数据库源（Data/ 与 backup/ 均不可用），本套件跳过")
    sys.exit(0)
TMP_DB = os.path.join(TEST_DIR, 'fix.db')
# 2026-11-20 修复：改用 test_support.make_test_copy（backup API 复制 + 先清残留），
# 与 test_web_api.py 保持一致。
# 原先用 shutil.copy2 —— 只复制主文件、**丢掉 -wal 里的数据**；
# 且「复制主库 + 残留旧 -wal」的组合会 salt 不匹配，SQLite 判库 malformed
# → 备份时 integrity_check 报 "wrong # of entries in index ..." → 用例成片失败。
# backup API 产出的副本主文件自洽，不依赖 -wal，从根上避免该问题。
_copy_err = make_test_copy(_src_path, TMP_DB)
if _copy_err:
    print("  [ERROR] %s" % _copy_err)
    sys.exit(1)
# 副本为 WAL 模式：checkpoint 确保 schema 完整（只动副本，安全）
_check = sqlite3.connect(TMP_DB)
try:
    _check.execute("PRAGMA wal_checkpoint(TRUNCATE)")
finally:
    _check.close()
conn = sqlite3.connect(TMP_DB)
conn.execute("CREATE TABLE IF NOT EXISTS schema_meta (key TEXT PRIMARY KEY, value TEXT)")
conn.execute("INSERT OR REPLACE INTO schema_meta (key, value) VALUES ('amount_cents_migrated', '1')")
_salt = b'test-salt-16-bytes!'
_dk = hashlib.pbkdf2_hmac('sha256', b'admin', _salt, 210000)
_pw = "pbkdf2$210000$" + base64.b64encode(_salt).decode() + "$" + base64.b64encode(_dk).decode()
conn.execute("UPDATE users SET password=? WHERE username='admin'", (_pw,))
# 构造测试数据：一条"到期且已结清"合同、一条"到期且未结清"合同
def _ins(conn, no, house, lessee, tenant, start, end, status, pay):
    conn.execute(
        "INSERT OR REPLACE INTO contracts (contract_no, sign_date, sign_year_month, house_no, house_location, house_area, lessor, lessee, tenant, tenant_id, tenant_phone, start_date, end_date, status, payment_method, monthly_rent, total_rent, annual_rent, deposit, usage, utility_method, payment_status) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (no, "2025-01-01", "2025-01", house, "测试位置", 20, "测试出租方", lessee, tenant,
         "430502199001011234", "13800000000", start, end, status, "年付", 1000,
         6000 if end == "2025-06-30" else 12000, 12000, 0, "商用", "按表计量", pay))
_ins(conn, "AUTOXP-1", "H001", "测试承租", "测试人", "2025-01-01", "2025-06-30", "执行中", "已结清")
_ins(conn, "AUTOVER-1", "H002", "测试承租2", "测试人2", "2025-01-01", "2025-06-30", "执行中", "未结清")
_ins(conn, "AUTOPAY-1", "H003", "测试承租3", "测试人3", "2026-01-01", "2026-12-31", "执行中", "未结清")
conn.commit()
conn.close()

TMP_CONFIG = os.path.join(TEST_DIR, 'config.json')
cfg = {
    "database_path": TMP_DB.replace("\\", "\\\\"),
    "app_settings": {"theme": "default", "auto_backup": False, "backup_interval": 24},
    "logging": {"log_dir": os.path.join(TEST_DIR, 'logs'), "log_level": "INFO",
                "max_log_size": 10485760, "backup_count": 5, "enable_console": False},
    "operation_logging": {"batch_size": 10, "max_batch_age": 60, "async_processing": False},
}
with open(TMP_CONFIG, 'w', encoding='utf-8') as f:
    json.dump(cfg, f, ensure_ascii=False, indent=2)

os.environ['LEASE_CONFIG_PATH'] = TMP_CONFIG

from fastapi.testclient import TestClient
import main as app_module
from db_utils import DatabaseUtils
DatabaseUtils._money_migrated = None

client = TestClient(app_module.app)

PASS, FAIL = [], []
def check(name, cond, extra=""):
    if cond:
        PASS.append(name); print(f"  ✅ {name}")
    else:
        FAIL.append(name); print(f"  ❌ {name} {extra}")

r = client.post("/api/auth/login", json={"username": "admin", "password": "admin"})
check("登录成功", r.status_code == 200, f"status={r.status_code} body={r.text[:120]}")
token = r.json().get("token", "")
headers = {"Authorization": f"Bearer {token}"}

print("=" * 60)
print("1. 合同到期/逾期自动状态更新 (A1)")
r = client.post("/api/contracts/auto-update-status", headers=headers)
check("自动状态更新接口", r.status_code == 200, f"body={r.text[:200]}")
data = r.json()
check("到期已结清→已完成", any(x["contract_no"] == "AUTOXP-1" for x in data.get("expired", [])), f"expired={data.get('expired')}")
check("到期未结清→已逾期", any(x["contract_no"] == "AUTOVER-1" for x in data.get("overdue", [])), f"overdue={data.get('overdue')}")
conn2 = sqlite3.connect(TMP_DB)
r1 = conn2.execute("SELECT status FROM contracts WHERE contract_no='AUTOXP-1'").fetchone()
r2 = conn2.execute("SELECT status FROM contracts WHERE contract_no='AUTOVER-1'").fetchone()
check("AUTOXP-1 状态=已完成", r1 and r1[0] == "已完成", f"status={r1}")
check("AUTOVER-1 状态=已逾期", r2 and r2[0] == "已逾期", f"status={r2}")
conn2.close()

print("=" * 60)
print("2. 合同付款状态筛选 + 列表新列 (A3/A2)")
r = client.get("/api/contracts", params={"payment_statuses": "已结清"}, headers=headers)
check("已结清筛选", r.status_code == 200)
lst = r.json()["data"]
check("筛选结果含 AUTOXP-1", any(x["contract_no"] == "AUTOXP-1" for x in lst))
check("筛选结果不含未结清合同", all(x.get("payment_status") == "已结清" for x in lst))
r = client.get("/api/contracts", params={"statuses": "已完成", "payment_statuses": "已结清"}, headers=headers)
check("状态+付款组合筛选", r.status_code == 200 and any(x["contract_no"] == "AUTOXP-1" for x in r.json()["data"]))
r = client.get("/api/contracts", headers=headers)
first = r.json()["data"][0]
check("列表含应收总租金", "receivable_rent" in first, f"keys={list(first.keys())}")
check("列表含收款情况", first.get("payment_status") is not None)
check("应收=总租-已收", abs(float(first.get("receivable_rent") or 0) - (float(first.get("total_rent") or 0) - float(first.get("received_rent") or 0))) < 0.01)

print("=" * 60)
print("3. 合同/租金统计补齐 (A4/A5)")
r = client.get("/api/contracts", headers=headers)
stats = r.json()["statistics"]
check("统计含季度总额", "quarterly_rent_total" in stats, f"keys={list(stats.keys())}")
check("统计含应收租金", "receivable_rent" in stats)
check("统计含已结清/未结清笔数", "settled_count" in stats and "unsettled_count" in stats)
r = client.get("/api/rents", headers=headers)
rstats = r.json()["statistics"]
check("租金统计含结清笔数", "settled_count" in rstats and "unsettled_count" in rstats, f"keys={list(rstats.keys())}")

print("=" * 60)
print("4. 合同/租金 PDF 导出 (B3)")
r = client.get("/api/contracts/export/pdf", headers=headers)
check("合同 PDF 导出", r.status_code == 200 and len(r.content) > 500 and r.headers.get("content-type", "").startswith("application/pdf"), f"len={len(r.content)} type={r.headers.get('content-type')}")
r = client.get("/api/rents/export/pdf", headers=headers)
check("租金 PDF 导出", r.status_code == 200 and len(r.content) > 500 and r.headers.get("content-type", "").startswith("application/pdf"))

print("=" * 60)
print("5. 房屋/承租人 Excel 导入 (B4)")
import io
from openpyxl import Workbook
wb = Workbook(); ws = wb.active
ws.append(["房屋编号", "房屋类型", "房屋位置", "房屋面积", "用途"])
ws.append(["IMP-H-1", "门面", "导入测试位置", 25, "商用"])
buf = io.BytesIO(); wb.save(buf)
files = {"file": ("houses.xlsx", buf.getvalue(), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")}
r = client.post("/api/basic/houses/import", files=files, headers=headers)
check("房屋导入", r.status_code == 200 and r.json().get("success") == 1, f"body={r.text[:200]}")
r = client.get("/api/basic/houses", params={"search": "IMP-H-1"}, headers=headers)
check("导入房屋已入库", any(x["house_no"] == "IMP-H-1" for x in r.json()["data"]))

wb2 = Workbook(); ws2 = wb2.active
ws2.append(["承租人名称", "联系人", "证件号", "联系电话"])
ws2.append(["IMP-T-1", "联系人A", "430502199001011234", "13800000000"])
buf2 = io.BytesIO(); wb2.save(buf2)
files2 = {"file": ("tenants.xlsx", buf2.getvalue(), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")}
r = client.post("/api/basic/tenants/import", files=files2, headers=headers)
check("承租人导入", r.status_code == 200 and r.json().get("success") == 1, f"body={r.text[:200]}")
r = client.get("/api/basic/tenants", params={"search": "IMP-T-1"}, headers=headers)
check("导入承租人已入库", any(x["tenant_name"] == "IMP-T-1" for x in r.json()["data"]))

print("=" * 60)
print("6. 修改密码强度 (A7)")
r = client.post("/api/auth/change-password", json={"old_password": "admin", "new_password": "short"}, headers=headers)
check("短密码被拒(≥8)", r.status_code == 400 and "8" in r.json().get("detail", ""), f"body={r.text[:120]}")
r = client.post("/api/auth/change-password", json={"old_password": "admin", "new_password": "allletters"}, headers=headers)
check("纯字母被拒(需含数字)", r.status_code == 400, f"body={r.text[:120]}")
r = client.post("/api/auth/change-password", json={"old_password": "admin", "new_password": "goodpass123"}, headers=headers)
check("合规密码通过", r.status_code == 200, f"body={r.text[:120]}")
# 后续测试统一使用新密码 goodpass123

print("=" * 60)
print("7. 登录失败锁定 (A8)")
for i in range(5):
    client.post("/api/auth/login", json={"username": "admin", "password": "wrong"})
r = client.post("/api/auth/login", json={"username": "admin", "password": "wrong"})
check("连续失败后锁定", r.status_code == 401 and "秒" in r.json().get("detail", ""), f"body={r.text[:120]}")
r = client.post("/api/auth/login", json={"username": "admin", "password": "goodpass123"})
check("锁定期内正确密码也被拒", r.status_code == 401, f"body={r.text[:120]}")
# 手动清除锁定缓存（测试用）
import auth as auth_mod
auth_mod._login_attempts.clear()
r = client.post("/api/auth/login", json={"username": "admin", "password": "goodpass123"})
check("解锁后登录成功", r.status_code == 200, f"body={r.text[:120]}")
headers = {"Authorization": f"Bearer {r.json().get('token','')}"}

print("=" * 60)
print("8. 用户名下拉 + 系统设置密码验证 (A9/B2)")
# P1-2（2026-09-11）：usernames 已加鉴权，须带 token 访问
r = client.get("/api/auth/usernames")
check("用户名下拉接口未登录被拒", r.status_code == 401, f"body={r.text[:120]}")
r = client.get("/api/auth/usernames", headers=headers)
check("用户名下拉接口（带token）", r.status_code == 200 and "admin" in r.json()["data"], f"body={r.text[:120]}")
r = client.post("/api/auth/verify-password", json={"username": "admin", "password": "wrong"}, headers=headers)
check("系统设置密码错误被拒", r.status_code == 401)
r = client.post("/api/auth/verify-password", json={"username": "admin", "password": "goodpass123"}, headers=headers)
check("系统设置密码正确通过", r.status_code == 200)

print("=" * 60)
print("9. 数据初始化可选表 (C7)")
r = client.post("/api/settings/initialize", params={"tables": "notes"}, headers=headers)
check("可选表初始化(notes)", r.status_code == 200, f"body={r.text[:200]}")
conn3 = sqlite3.connect(TMP_DB)
cnt = conn3.execute("SELECT COUNT(*) FROM notes").fetchone()[0]
check("notes 表已清空", cnt == 0, f"count={cnt}")
cnt2 = conn3.execute("SELECT COUNT(*) FROM contracts").fetchone()[0]
check("其他表未受影响", cnt2 > 0, f"count={cnt2}")
conn3.close()

print("=" * 60)
print("10. 备份辅助信息")
r = client.get("/api/settings/backup-settings", headers=headers)
check("备份设置接口", r.status_code == 200 and "db_path" in r.json(), f"body={r.text[:120]}")

print("=" * 60)
print(f"结果: 通过 {len(PASS)} / {len(PASS)+len(FAIL)}")
if FAIL:
    print("失败项:")
    for f in FAIL:
        print("  -", f)
    sys.exit(1)
print("全部通过 🎉")
