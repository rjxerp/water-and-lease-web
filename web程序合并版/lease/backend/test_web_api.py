# -*- coding: utf-8 -*-
"""Web 版隔离回归测试：使用测试库副本 + 金额迁移标记，验证 API 全流程"""
import os
import sys
import json
import shutil
import sqlite3

BASE = os.path.dirname(os.path.abspath(__file__))
PROJECT = os.path.dirname(BASE)
sys.path.insert(0, os.path.join(BASE, 'backend'))

# 准备隔离测试库副本（带金额迁移标记，验证转换层）
# 2026-11-20：临时目录改用系统临时目录（tempfile.mkdtemp），不再用仓库内的
# _smoke_test/ —— 仓库内目录删除会走安全删除中间件，被占用时删不掉且被静默吞掉，
# 残留的 config.json / smoke.db 会让下一轮读到别的库、撞 UNIQUE 约束 → 随机红。
# mkdtemp 每次都是全新目录，天然无残留。
import tempfile  # noqa: E402
TEST_DIR = tempfile.mkdtemp(prefix="smoke_test_")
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
# 2026-09-18 加固（事故复盘）：
#   旧版对 SRC_DB 直接执行 PRAGMA wal_checkpoint(TRUNCATE) —— 这是**写操作**，
#   会落到 Data/ 下的共享源库上；若该文件已损坏/被清零，checkpoint 会把主文件
#   一并截断为 0 字节（当日 Data/Test_Contract_SQLite.db 即因此归零）。
#   现在改为：先用 test_support 挑一个可用源库，复制到临时目录，
#   此后所有读写（含 checkpoint）都只发生在副本上。
sys.path.insert(0, BASE)
from test_support import make_test_copy, purge_test_dir, resolve_source_db  # noqa: E402

# 2026-11-20：临时目录已改为 tempfile.mkdtemp（见文件上方）——
# 每次都是**全新空目录**，天然没有上一轮残留，不需要再 purge。
# （原先用仓库内 _smoke_test/，残留的旧副本带着 op1 / WEB-TEST-001 …，
#   且本环境下删除 .db 会被安全删除中间件接管并失败 → 旧副本删不掉/被沿用
#   → 「创建操作员」撞 UNIQUE(users.username) → 同一个用例时红时绿。
#   mkdtemp 从根上消除了残留源。）
os.makedirs(TEST_DIR, exist_ok=True)

_src_path = resolve_source_db()
if not _src_path:
    print("  [SKIP] 找不到可用数据库源（Data/ 与 backup/ 均不可用），本套件跳过")
    sys.exit(0)
TMP_DB = os.path.join(TEST_DIR, 'smoke.db')
# 2026-11-20 修复：改用 test_support.make_test_copy（backup API 复制 + 先清残留）。
# 原先用 shutil.copy2 —— 只复制主文件、**丢掉 -wal 里的数据**，
# 且删除残留 -wal 时把失败静默吞掉（except OSError: pass）。
# 结果：上一轮遗留的 -wal 删不掉时，「新主文件 + 旧 -wal」salt 不匹配，
# SQLite 判库 malformed → 应用侧触发「库损坏修复」→ 副本 admin 密码被重置
# → 登录 401 → 用例成片失败（已在**未含本次业务改动的基线上复现**，与业务改动无关）。
# backup API 产出的副本主文件自洽，不依赖 -wal，从根上避免该问题。
_copy_err = make_test_copy(_src_path, TMP_DB)
if _copy_err:
    print("  [ERROR] %s" % _copy_err)
    sys.exit(1)
# 副本为 WAL 模式：checkpoint 确保 schema 完整（此处只动副本，安全）
_check = sqlite3.connect(TMP_DB)
try:
    _check.execute("PRAGMA wal_checkpoint(TRUNCATE)")
finally:
    _check.close()
conn = sqlite3.connect(TMP_DB)
conn.execute("CREATE TABLE IF NOT EXISTS schema_meta (key TEXT PRIMARY KEY, value TEXT)")
conn.execute("INSERT OR REPLACE INTO schema_meta (key, value) VALUES ('amount_cents_migrated', '1')")
# 重置 admin 密码为已知值（隔离副本，不影响原测试库）
import hashlib, base64
_salt = b'test-salt-16-bytes!'
_dk = hashlib.pbkdf2_hmac('sha256', b'admin', _salt, 210000)
_pw = "pbkdf2$210000$" + base64.b64encode(_salt).decode() + "$" + base64.b64encode(_dk).decode()
conn.execute("UPDATE users SET password=? WHERE username='admin'", (_pw,))
conn.commit()
conn.close()

# 隔离 config.json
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
DatabaseUtils._money_migrated = None  # 重置缓存，指向隔离库

client = TestClient(app_module.app)

PASS = []
FAIL = []

def check(name, cond, extra=""):
    if cond:
        PASS.append(name)
        print(f"  ✅ {name}")
    else:
        FAIL.append(name)
        print(f"  ❌ {name} {extra}")

print("=" * 60)
print("1. 登录认证")
r = client.post("/api/auth/login", json={"username": "admin", "password": "admin"})
check("登录成功", r.status_code == 200, f"status={r.status_code} body={r.text[:200]}")
token = r.json().get("token", "") if r.status_code == 200 else ""
headers = {"Authorization": f"Bearer {token}"}
check("返回token", bool(token))
r = client.post("/api/auth/login", json={"username": "admin", "password": "wrong"})
check("错误密码被拒", r.status_code == 401)
r = client.get("/api/auth/me", headers=headers)
check("获取当前用户", r.status_code == 200 and r.json()["user"]["username"] == "admin")
r = client.get("/api/contracts")
check("无token被拒", r.status_code == 401)

print("=" * 60)
print("2. 系统信息 / 仪表盘")
r = client.get("/api/system/info", headers=headers)
check("系统信息", r.status_code == 200 and r.json().get("software_name"))
r = client.get("/api/dashboard/stats", headers=headers)
check("仪表盘统计", r.status_code == 200, f"body={r.text[:200]}")
r = client.get("/api/dashboard/rent-trend", headers=headers)
check("租金趋势", r.status_code == 200)
r = client.get("/api/reminders", headers=headers)
check("提醒数据", r.status_code == 200 and "contract_expiry" in r.json())

print("=" * 60)
print("3. 合同管理")
r = client.get("/api/contracts", headers=headers)
contracts = r.json().get("data", [])
check("合同列表", r.status_code == 200 and len(contracts) > 0, f"count={len(contracts)}")
if contracts:
    c0 = contracts[0]
    print(f"    首条: {c0['contract_no']} 月租={c0['monthly_rent']} 年租={c0['annual_rent']} 已收={c0['received_rent']}")
    check("金额正常(非100倍)", c0['monthly_rent'] is not None and c0['monthly_rent'] < 1000000,
          f"monthly_rent={c0['monthly_rent']}")
check("统计信息", "statistics" in r.json() and r.json()["statistics"]["total"] == len(contracts))
# 添加合同
# 2026-09-18：先清掉本套件自己的夹具编号，保证可重复运行。
# 源库（Data/Test_Contract_SQLite.db 或 backup/ 副本）可能残留历史运行写入的
# WEB-TEST-001，导致「添加合同」被正确的重号校验拒绝而误判为失败。
_fx = sqlite3.connect(TMP_DB)
_fx.execute("DELETE FROM rent_records WHERE contract_no='WEB-TEST-001'")
_fx.execute("DELETE FROM contracts WHERE contract_no='WEB-TEST-001'")
_fx.commit()
_fx.close()
new_contract = {
    "contract_no": "WEB-TEST-001", "sign_date": "2026-08-18", "house_no": "001",
    "house_location": "测试位置", "house_area": 30, "lessor": "测试出租方",
    "legal_representative": "", "person_in_charge": "", "contact_phone": "",
    "lessee": "测试承租方", "tenant": "测试承租人", "tenant_id": "430502199001011234",
    "tenant_phone": "13800000000", "start_date": "2026-09-01", "end_date": "2027-08-31",
    "status": "执行中", "payment_method": "年付", "monthly_rent": 1200,
    "deposit": 1200, "usage": "商用", "utility_method": "按表计量",
    "water_fee": None, "electricity_fee": None, "remarks": "Web测试", "quarterly_rent": 3600,
    "house_type": "门面", "attachment_path": "", "payment_status": "未结清",
}
r = client.post("/api/contracts", json={"data": new_contract}, headers=headers)
check("添加合同", r.status_code == 200, f"body={r.text[:200]}")
# 验证金额存库为分
conn2 = sqlite3.connect(TMP_DB)
cur = conn2.cursor()
cur.execute("SELECT monthly_rent, annual_rent, total_rent, deposit FROM contracts WHERE contract_no='WEB-TEST-001'")
row = cur.fetchone()
check("金额以分存储", row and row[0] == 120000 and row[1] == 1440000 and row[3] == 120000, f"row={row}")
conn2.close()
# 编辑合同
new_contract["monthly_rent"] = 1500
r = client.put("/api/contracts/WEB-TEST-001", json={"data": new_contract}, headers=headers)
check("编辑合同", r.status_code == 200, f"body={r.text[:200]}")
# 重复添加被拒
r = client.post("/api/contracts", json={"data": new_contract}, headers=headers)
check("重复合同编号被拒", r.status_code == 400)
# 收款明细
r = client.get("/api/contracts/WEB-TEST-001/payments", headers=headers)
check("收款明细", r.status_code == 200 and isinstance(r.json()["data"], list))
# 搜索
r = client.get("/api/contracts", params={"search": "测试承租方"}, headers=headers)
check("搜索合同", r.status_code == 200 and any(c["contract_no"] == "WEB-TEST-001" for c in r.json()["data"]))

print("=" * 60)
print("4. 租金管理")
r = client.get("/api/rents", headers=headers)
rents = r.json().get("data", [])
check("租金列表", r.status_code == 200, f"count={len(r.json()['data'])}")
if rents:
    check("租金金额正常", rents[0]["amount"] is not None and rents[0]["amount"] < 1000000,
          f"amount={rents[0]['amount']}")
new_rent = {
    "contract_no": "WEB-TEST-001", "lessee": "测试承租方", "tenant": "测试承租人",
    "receipt_date": "2026-08-18", "amount": 1500, "period_start": "2026-09-01",
    "period_end": "2026-09-30", "account": "银行转账", "invoice_date": "2026-08-18",
    "description": "Web测试租金", "payment_status": "已结清", "house_no": "001",
    "payment_method": "银行转账", "monthly_rent": "1500",
}
r = client.post("/api/rents", json={"data": new_rent}, headers=headers)
check("添加租金记录", r.status_code == 200, f"body={r.text[:200]}")
conn2 = sqlite3.connect(TMP_DB)
cur = conn2.cursor()
cur.execute("SELECT amount FROM rent_records WHERE contract_no='WEB-TEST-001'")
row = cur.fetchone()
check("租金以分存储", row and row[0] == 150000, f"row={row}")
conn2.close()
# 列表含新记录
r = client.get("/api/rents", headers=headers)
check("列表含新租金", any(x["contract_no"] == "WEB-TEST-001" for x in r.json()["data"]))
# 获取新记录 id
new_id = None
for x in r.json()["data"]:
    if x["contract_no"] == "WEB-TEST-001":
        new_id = x["id"]
# 编辑
new_rent["amount"] = 1600
r = client.put(f"/api/rents/{new_id}", json={"data": new_rent}, headers=headers)
check("编辑租金记录", r.status_code == 200, f"body={r.text[:200]}")
# 删除
r = client.delete(f"/api/rents/{new_id}", headers=headers)
check("删除租金记录", r.status_code == 200, f"body={r.text[:200]}")

print("=" * 60)
print("5. 报表")
for rt in ["合同统计报表", "租金收入报表", "收款状态报表", "押金报表"]:
    r = client.get("/api/reports", params={"report_type": rt, "start_date": "2024-01-01", "end_date": "2026-12-31"}, headers=headers)
    check(f"报表[{rt}]", r.status_code == 200 and "rows" in r.json(), f"body={r.text[:120]}")
# 押金报表口径固定：明细 5 列（序号/房屋编号/房屋类型/租户名称/押金金额）+ 柱状图按房屋编号
r = client.get("/api/reports", params={"report_type": "押金报表", "start_date": "2024-01-01", "end_date": "2026-12-31"}, headers=headers)
_dep = r.json() if r.status_code == 200 else {}
check("报表[押金报表]表头",
      _dep.get("headers") == ["序号", "房屋编号", "房屋类型", "租户名称", "押金金额"],
      f"headers={_dep.get('headers')}")
check("报表[押金报表]柱状图按房屋编号",
      _dep.get("chart", {}).get("title") == "押金汇总（按房屋编号）" and bool(_dep.get("chart", {}).get("labels")),
      f"title={_dep.get('chart', {}).get('title')}")
check("报表[押金报表]明细逐份合同一行（5 字段、序号连续）",
      bool(_dep.get("rows")) and all(len(x) == 5 for x in _dep["rows"]) and
      [x[0] for x in _dep["rows"]] == list(range(1, len(_dep["rows"]) + 1)),
      f"rows={len(_dep.get('rows', []))}")
# 旧名称「到期提醒报表」必须已彻底移除
r = client.get("/api/reports", params={"report_type": "到期提醒报表", "start_date": "2024-01-01", "end_date": "2026-12-31"}, headers=headers)
check("旧报表类型「到期提醒报表」已废弃（400）", r.status_code == 400, f"status={r.status_code}")
r = client.get("/api/reports/export", params={"report_type": "合同统计报表", "start_date": "2024-01-01", "end_date": "2026-12-31", "fmt": "excel"}, headers=headers)
check("报表导出Excel", r.status_code == 200 and len(r.content) > 1000, f"len={len(r.content)}")
r = client.get("/api/reports/export", params={"report_type": "合同统计报表", "start_date": "2024-01-01", "end_date": "2026-12-31", "fmt": "pdf"}, headers=headers)
check("报表导出PDF", r.status_code == 200 and len(r.content) > 1000, f"len={len(r.content)}")

print("=" * 60)
print("6. 基础资料")
for ep, key in [("houses", "house_no"), ("tenants", "tenant_name"), ("landlords", "landlord_name"), ("utility-fees", "house_type")]:
    r = client.get(f"/api/basic/{ep}", headers=headers)
    check(f"{ep}列表", r.status_code == 200 and isinstance(r.json()["data"], list), f"body={r.text[:120]}")
# 添加房屋
r = client.post("/api/basic/houses", json={"data": {"house_no": "WEB-001", "house_type": "门面", "house_location": "测试街1号", "house_area": 25, "usage": "商用"}}, headers=headers)
check("添加房屋", r.status_code == 200, f"body={r.text[:200]}")
r = client.get("/api/basic/houses", headers=headers)
hid = [x for x in r.json()["data"] if x["house_no"] == "WEB-001"]
check("房屋已加入列表", len(hid) == 1)
if hid:
    r = client.put(f"/api/basic/houses/{hid[0]['id']}", json={"data": {"house_no": "WEB-001", "house_type": "办公室", "house_location": "测试街1号", "house_area": 25, "usage": "商用"}}, headers=headers)
    check("编辑房屋", r.status_code == 200)
    r = client.delete(f"/api/basic/houses/{hid[0]['id']}", headers=headers)
    check("删除房屋", r.status_code == 200)
# 添加承租人
r = client.post("/api/basic/tenants", json={"data": {"tenant_name": "Web测试承租人", "contact_person": "张三", "contact_id": "430502199001011234", "contact_phone": "13800000001"}}, headers=headers)
check("添加承租人", r.status_code == 200, f"body={r.text[:200]}")
r = client.get("/api/basic/tenants", headers=headers)
tid = [x for x in r.json()["data"] if x["tenant_name"] == "Web测试承租人"]
if tid:
    r = client.delete(f"/api/basic/tenants/{tid[0]['id']}", headers=headers)
    check("删除承租人", r.status_code == 200)
# 出租人
r = client.post("/api/basic/landlords", json={"data": {"landlord_name": "Web测试出租方", "legal_representative": "李四", "person_in_charge": "王五", "contact_phone": "13800000002", "is_default": False}}, headers=headers)
check("添加出租人", r.status_code == 200, f"body={r.text[:200]}")
r = client.get("/api/basic/landlords", headers=headers)
lid = [x for x in r.json()["data"] if x["landlord_name"] == "Web测试出租方"]
if lid:
    r = client.delete(f"/api/basic/landlords/{lid[0]['id']}", headers=headers)
    check("删除出租人", r.status_code == 200)
# 水电费标准
r = client.post("/api/basic/utility-fees", json={"data": {"house_type": "测试房型", "water_fee": 6.0, "electricity_fee": 1.1}}, headers=headers)
check("添加水电费标准", r.status_code == 200, f"body={r.text[:200]}")
r = client.get("/api/basic/utility-fees", headers=headers)
uid = [x for x in r.json()["data"] if x["house_type"] == "测试房型"]
if uid:
    r = client.delete(f"/api/basic/utility-fees/{uid[0]['id']}", headers=headers)
    check("删除水电费标准", r.status_code == 200)
# 导出
r = client.get("/api/basic/houses/export/excel", headers=headers)
check("房屋导出Excel", r.status_code == 200 and len(r.content) > 500, f"len={len(r.content)}")
r = client.get("/api/basic/tenants/export/excel", headers=headers)
check("承租人导出Excel", r.status_code == 200 and len(r.content) > 500)

print("=" * 60)
print("7. 系统设置")
r = client.get("/api/settings/users", headers=headers)
check("用户列表(管理员)", r.status_code == 200, f"body={r.text[:120]}")
r = client.post("/api/settings/users", json={"username": "webop", "password": "op123456", "role": "操作员"}, headers=headers)
check("添加用户", r.status_code == 200, f"body={r.text[:200]}")
r = client.post("/api/settings/users", json={"username": "webop", "password": "op123456", "role": "操作员"}, headers=headers)
check("重复用户名被拒", r.status_code == 400)
r = client.put("/api/settings/users/webop", json={"role": "管理员"}, headers=headers)
check("更新用户角色", r.status_code == 200)
r = client.delete("/api/settings/users/webop", headers=headers)
check("删除用户", r.status_code == 200)
r = client.delete("/api/settings/users/admin", headers=headers)
check("不能删除自己", r.status_code == 400)
r = client.get("/api/settings/software-info", headers=headers)
check("软件信息", r.status_code == 200)
r = client.post("/api/settings/software-info", json={"data": {"brand": "综合贸易", "software_name": "门面租赁管理系统", "version": "v2.2.6-web", "dev_time": "2026-08-18"}}, headers=headers)
check("保存软件信息", r.status_code == 200)
r = client.get("/api/settings/reminder-settings", headers=headers)
check("提醒设置", r.status_code == 200)
r = client.post("/api/settings/reminder-settings", json={"data": {"contract_reminder_days": 30, "rent_reminder_days": 7, "screen_timeout_minutes": 30, "reminder_frequency": 60}}, headers=headers)
check("保存提醒设置", r.status_code == 200)
r = client.get("/api/settings/auto-backup", headers=headers)
check("自动备份设置", r.status_code == 200)
r = client.post("/api/settings/auto-backup", json={"data": {"enabled": False, "frequency": "每天", "backup_time": "00:00", "backup_path": ""}}, headers=headers)
check("保存自动备份设置", r.status_code == 200)
r = client.post("/api/settings/backup", headers=headers)
check("备份数据", r.status_code == 200, f"body={r.text[:200]}")
backup_path = r.json().get("path", "") if r.status_code == 200 else ""
if backup_path:
    check("备份文件存在", os.path.exists(backup_path), backup_path)
    r = client.post("/api/settings/restore", json={"backup_path": backup_path}, headers=headers)
    check("恢复数据", r.status_code == 200, f"body={r.text[:200]}")
r = client.get("/api/settings/logs", params={"kind": "operation"}, headers=headers)
check("操作日志", r.status_code == 200)
r = client.get("/api/settings/logs", params={"kind": "runtime"}, headers=headers)
check("运行日志", r.status_code == 200)

print("=" * 60)
print("8. 笔记")
r = client.get("/api/notes", headers=headers)
check("笔记列表", r.status_code == 200)
r = client.post("/api/notes", json={"note_name": "Web测试笔记", "content": "这是一条测试笔记"}, headers=headers)
check("新建笔记", r.status_code == 200, f"body={r.text[:200]}")
note_id = r.json().get("id") if r.status_code == 200 else None
r = client.post("/api/notes", json={"note_id": note_id, "note_name": "Web测试笔记", "content": "修改后的内容"}, headers=headers)
check("编辑笔记", r.status_code == 200)
if note_id:
    r = client.delete(f"/api/notes/{note_id}", headers=headers)
    check("删除笔记", r.status_code == 200)

print("=" * 60)
print("9. 权限控制（操作员）")
# 创建操作员并验证其不能访问系统设置
r = client.post("/api/settings/users", json={"username": "op1", "password": "op123456", "role": "操作员"}, headers=headers)
check("创建操作员", r.status_code == 200)
r = client.post("/api/auth/login", json={"username": "op1", "password": "op123456"})
op_token = r.json().get("token", "")
op_headers = {"Authorization": f"Bearer {op_token}"}
r = client.get("/api/settings/users", headers=op_headers)
check("操作员不能访问用户管理", r.status_code == 403)
r = client.get("/api/contracts", headers=op_headers)
check("操作员可访问合同", r.status_code == 200)
r = client.post("/api/settings/backup", headers=op_headers)
check("操作员不能备份", r.status_code == 403)

print("=" * 60)
print("10. 修改密码")
r = client.post("/api/auth/change-password", json={"old_password": "op123456", "new_password": "op5678abcd"}, headers=op_headers)
check("修改密码", r.status_code == 200, f"body={r.text[:200]}")
r = client.post("/api/auth/login", json={"username": "op1", "password": "op5678abcd"})
check("新密码登录", r.status_code == 200)
r = client.post("/api/auth/login", json={"username": "op1", "password": "op123456"})
check("旧密码失效", r.status_code == 401)

print("=" * 60)
print(f"结果: 通过 {len(PASS)} / {len(PASS)+len(FAIL)}")
if FAIL:
    print("失败项:")
    for f in FAIL:
        print("  -", f)
    sys.exit(1)
else:
    print("全部通过 🎉")
