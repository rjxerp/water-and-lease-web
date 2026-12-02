# -*- coding: utf-8 -*-
"""金额换算改造回归验证（全程在隔离副本库上进行）

⚠️ 2026-09-18 加固（事故复盘）：
    本套件原先直接用 sqlite3.connect('Data/ZHMY_Contract_SQLite_2026.db') 打开
    **正式库**（line 23 旧版），并在结尾 set_db_path 回正式库。一旦 Data/ 下的
    副本源库缺失/被清零，后续步骤会在「空库」上执行，配合 WAL 清理逻辑会把
    正式库一起归零。实测已造成 Data/ZHMY_Contract_SQLite_2026.db（258048 → 0 字节）
    与 Data/Test_Contract_SQLite.db 同时损坏。

    现在起：**任何测试都不得读写 Data/ZHMY_Contract_SQLite_2026.db**。
    正式库只允许作为「只读备份源」，且必须先验证其完整性；缺失则整体跳过并给出
    明确提示，绝不静默继续。
"""
import os, sys, sqlite3, logging, shutil, tempfile
BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(BASE, 'backend'))
logging.disable(logging.CRITICAL)

# ---- 隔离工作区：所有读写都在临时目录 ----
_WORK = tempfile.mkdtemp(prefix='money_regression_')
_CLEANUP = []


def _cleanup():
    try:
        from db_utils import DatabaseUtils as _du
        for _c in list(getattr(_du, '_connection_pool', [])):
            try:
                _du.close_connection(_c)
            except Exception:
                # 测试脚本：清理失败不影响断言结果，无需处理。
                pass
    except Exception:
        # 测试脚本：清理失败不影响断言结果，无需处理。
        pass
    shutil.rmtree(_WORK, ignore_errors=True)


import atexit  # noqa: E402
atexit.register(_cleanup)

# 只读源：统一走 test_support.resolve_source_db()
#   2026-11-20 修复：原先硬编码 _LIVE = 'Data/ZHMY_Contract_SQLite_2026.db'
#   —— 本项目的正式库实际叫 '综合贸易-租赁合同.db'，那个路径**根本不存在**，
#   于是每次都退到 backup/ 里的**测试副产物**（smoke_backup_*/fix_backup_*/…），
#   拿带测试数据（op1 / webop / 测试笔记）的库当基准 → 断言随残留物变化、时红时绿。
#   resolve_source_db() 会校验「存在 + 非 0 字节 + 关键表可查」，并优先正式库。
sys.path.insert(0, os.path.join(BASE, 'backend'))
from test_support import resolve_source_db, skip_exit, LIVE_DB, assert_live_db_intact  # noqa: E402

_SRC = resolve_source_db(verbose=False)
if not _SRC:
    skip_exit('找不到可用的数据库源（正式库与 backup/ 均为空或损坏），本套件跳过')

print('  [信息] 只读数据源: %s' % _SRC)
# 2026-12-02 P1 防假绿改造：正式库护栏不再监视硬编码的不存在文件名。
# 旧代码 _LIVE 指向 'ZHMY_Contract_SQLite_2026.db'（磁盘上不存在）→ 两端恒为 0
# → 末尾「正式库未写入」断言退化为 0==0 恒真。改用 test_support.LIVE_DB（动态定位
# 真实库）并强制：文件必须存在且非 0 字节，取不到基准直接判失败，绝不静默取 0。
if not os.path.isfile(LIVE_DB):
    print('  [FAIL] 正式库不存在，无法建立护栏基准: %s' % LIVE_DB)
    sys.exit(1)
_LIVE_SIZE0 = os.path.getsize(LIVE_DB)
if _LIVE_SIZE0 <= 0:
    print('  [FAIL] 正式库为 0 字节，拒绝在此基础上建立护栏基准: %s' % LIVE_DB)
    sys.exit(1)
print('  [信息] 正式库护栏基准: %s (%d 字节)' % (LIVE_DB, _LIVE_SIZE0))

# 副本库（本套件唯一的读写目标）
TMP_DB = os.path.join(_WORK, 'money.db')
_s = sqlite3.connect('file:%s?mode=ro' % _SRC.replace('\\', '/'), uri=True)
_d = sqlite3.connect(TMP_DB)
with _d:
    _s.backup(_d)
_s.close()
_d.close()
for _sfx in ('-wal', '-shm'):
    _p = TMP_DB + _sfx
    if os.path.exists(_p):
        os.remove(_p)

TMP_CFG = os.path.join(_WORK, 'config.json')
import json  # noqa: E402
with open(TMP_CFG, 'w', encoding='utf-8') as _f:
    json.dump({'database_path': TMP_DB}, _f)
os.environ['LEASE_CONFIG_PATH'] = TMP_CFG

from db_utils import (DatabaseUtils, MoneyCursor, invalidate_db_path_cache,
                      _resolve_query_tables, _resolve_money_column)
import services
from config_utils import ConfigManager

ConfigManager._current_config_path = None
DatabaseUtils._db_path = None
invalidate_db_path_cache()
DatabaseUtils.set_db_path(TMP_DB)

PASS, FAIL = [], []


def check(name, cond, detail=''):
    (PASS if cond else FAIL).append(name)
    print('  [%s] %-46s %s' % ('OK ' if cond else 'FAIL', name, detail))


DatabaseUtils._money_migrated = None
raw = sqlite3.connect(TMP_DB)

print('\n===== 1. 迁移标记检测 =====')
check('标记检测为 True', DatabaseUtils._check_money_migrated() is True)
check('缓存绑定库路径', DatabaseUtils._money_migrated_path is not None)
DatabaseUtils._money_migrated_path = 'C:/__not_exists__.db'
check('路径变化后自动重探测', DatabaseUtils._check_money_migrated() is True)

print('\n===== 2. 结果列归属解析 =====')
conn = DatabaseUtils.get_connection()
for q, expect in [
    ("SELECT * FROM contracts WHERE contract_no=?", ['contracts']),
    ("SELECT SUM(monthly_rent) FROM contracts c LEFT JOIN houses h ON c.house_no=h.house_no", ['contracts', 'houses']),
    ("SELECT r.id, r.amount, r.monthly_rent FROM rent_records r LEFT JOIN contracts c ON c.contract_no=r.contract_no",
     ['rent_records', 'contracts']),
    ("SELECT id, house_type, water_fee, electricity_fee FROM utility_fee", ['utility_fee']),
]:
    t = _resolve_query_tables(q)
    check('表解析: ' + q[:44] + '...', t == expect, str(t))
# 关键：rent_records.monthly_rent 不应被判为金额
check('rent_records.monthly_rent 不换算',
      _resolve_money_column(conn, 'monthly_rent', ['rent_records', 'contracts']) is False)
check('contracts.monthly_rent 需换算',
      _resolve_money_column(conn, 'monthly_rent', ['contracts', 'houses']) is True)
check('SUM(amount) 需换算',
      _resolve_money_column(conn, 'SUM(amount)', ['rent_records', 'contracts']) is True)
check('COALESCE(SUM(amount),0) 需换算',
      _resolve_money_column(conn, 'COALESCE(SUM(amount), 0)', ['rent_records']) is True)
check('utility_fee.water_fee 不换算',
      _resolve_money_column(conn, 'water_fee', ['utility_fee']) is False)
check('received_rent 别名不换算',
      _resolve_money_column(conn, 'received_rent', ['contracts', 'houses']) is False)

print('\n===== 3. 业务接口取值（元）=====')
c = services.get_contract('HT2025001')
check('get_contract 月租=4000', abs(float(c['monthly_rent']) - 4000.0) < 0.01, str(c['monthly_rent']))
check('get_contract 总租=48000', abs(float(c['total_rent']) - 48000.0) < 0.01, str(c['total_rent']))

recs = services.list_rent_records()
r0 = recs[0]
raw_amt = raw.execute("SELECT amount FROM rent_records WHERE id=?", (r0['id'],)).fetchone()[0]
check('收款 amount 已 ÷100', abs(float(r0['amount']) - raw_amt / 100.0) < 0.01,
      '%s (库 %s 分)' % (r0['amount'], raw_amt))
raw_mr = raw.execute("SELECT monthly_rent FROM rent_records WHERE id=?", (r0['id'],)).fetchone()[0]
check('rent_records.monthly_rent 保持元', abs(float(r0['monthly_rent']) - float(raw_mr)) < 0.01,
      '接口 %s / 库 %s' % (r0['monthly_rent'], raw_mr))

st = services.contract_statistics()
sm = raw.execute("SELECT SUM(monthly_rent), SUM(quarterly_rent), SUM(annual_rent), SUM(deposit) FROM contracts").fetchone()
check('统计 月租合计', abs(float(st['monthly_rent_total']) - sm[0] / 100.0) < 0.01, str(st['monthly_rent_total']))
check('统计 年租合计', abs(float(st['annual_rent_total']) - sm[2] / 100.0) < 0.01, str(st['annual_rent_total']))
ta = raw.execute("SELECT SUM(amount) FROM rent_records").fetchone()[0]
check('统计 已收租金', abs(float(st['received_rent']) - ta / 100.0) < 0.01, str(st['received_rent']))

rs = services.rent_statistics()
check('租金统计 total_amount', abs(float(rs['total_amount']) - ta / 100.0) < 0.01, str(rs['total_amount']))

uf = services.list_utility_fees() if hasattr(services, 'list_utility_fees') else None
cur = DatabaseUtils.execute_query(conn, "SELECT id, house_type, water_fee, electricity_fee FROM utility_fee")
ufrow = cur.fetchone()
raw_uf = raw.execute("SELECT water_fee, electricity_fee FROM utility_fee WHERE id=?", (ufrow[0],)).fetchone()
check('utility_fee 不再被误 ÷100', abs(float(ufrow[2]) - raw_uf[0]) < 0.001,
      '接口 %s / 库 %s' % (ufrow[2], raw_uf[0]))

adj = services.list_rent_adjustments()
if adj.get('items'):
    it = adj['items'][0]
    r = raw.execute("SELECT old_monthly_rent FROM rent_adjustments WHERE id=?", (it['id'],)).fetchone()
    check('调整 old_monthly_rent 已 ÷100', abs(float(it['old_monthly_rent']) - r[0] / 100.0) < 0.01, str(it['old_monthly_rent']))

g = services.get_rent_schedule('HT2026014')
check('分段 monthly_rent 为元', abs(float(g['segments'][0]['monthly_rent']) - 4200.0) < 0.01,
      str(g['segments'][0]['monthly_rent']))
DatabaseUtils.close_connection(conn)

print('\n===== 4. MoneyCursor 复用后重建下标 =====')
conn = DatabaseUtils.get_connection()
mc = DatabaseUtils.execute_query(conn, "SELECT contract_no, monthly_rent FROM contracts LIMIT 1")
mc.fetchone()
mc.execute("SELECT annual_rent, start_date, end_date FROM contracts WHERE contract_no='HT2025001'")
row = mc.fetchone()
check('复用游标后仍正确换算', abs(float(row[0]) - 48000.0) < 0.01, str(row[0]))
DatabaseUtils.close_connection(conn)

print('\n===== 5. 写入往返（副本库，全程隔离）=====')
# 2026-09-18 加固：本节原先 copy Data/Test_Contract_SQLite.db 并 set_db_path 正式库，
# 既依赖 Data/ 下的测试源库，又会在结尾把活动库指回正式库。现在统一用本套件副本库，
# 结尾也不再触碰正式库（只读源自始至终只读）。
TMP = TMP_DB
data = {
    'contract_no': 'HT9999001', 'sign_date': '2026-01-01', 'house_no': 'TEST01',
    'house_location': '测试', 'house_area': 100, 'lessor': '甲', 'lessee': '乙',
    'tenant': '乙', 'tenant_id': '430000199001011234', 'tenant_phone': '13800000000',
    'start_date': '2026-01-01', 'end_date': '2026-12-31', 'status': '执行中',
    'payment_method': '月', 'monthly_rent': 1000, 'deposit': 2000, 'usage': '商业',
    'utility_method': '自理', 'water_fee': 50, 'electricity_fee': 100,
    'remarks': '', 'quarterly_rent': 3000, 'house_type': '商铺', 'payment_status': '未结清',
}
t = sqlite3.connect(TMP)
t.execute("DELETE FROM contracts WHERE contract_no='HT9999001'"); t.commit()
ok, msg = services.add_contract(data, 'verify')
row = t.execute("SELECT monthly_rent, total_rent, annual_rent, deposit FROM contracts WHERE contract_no='HT9999001'").fetchone()
check('写入存储为分', row == (100000, 1200000, 1200000, 200000), str(row))
got = services.get_contract('HT9999001')
check('读回为元', (got['monthly_rent'], got['total_rent'], got['annual_rent'], got['deposit'])
      == (1000.0, 12000.0, 12000.0, 2000.0),
      str((got['monthly_rent'], got['total_rent'], got['annual_rent'], got['deposit'])))
t.close()

# 结束：仅断言行尾清理，不对正式库做任何写操作。
# 2026-12-02 P1：改用 assert_live_db_intact 监视真实 LIVE_DB（非恒真 0==0）。
check('正式库全程未被本套件写入（字节数与开始前一致）',
      assert_live_db_intact(_LIVE_SIZE0))

print('\n' + '=' * 60)
print('通过 %d / 失败 %d' % (len(PASS), len(FAIL)))
if FAIL:
    print('失败项:', FAIL)
raw.close()
sys.exit(1 if FAIL else 0)
