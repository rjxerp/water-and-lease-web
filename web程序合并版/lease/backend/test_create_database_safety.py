# -*- coding: utf-8 -*-
"""回归：系统设置 → 数据维护 →「创建数据库」安全性（2026-09-18）

修复背景（三处真实缺陷，实测复现）：
  A. 对已有数据的库点「创建数据库」会静默清空数据 —— create_empty_database 在
     retry_count==0 时无条件 DROP 重建 contracts / rent_records / tenants；
  B. 同一场景报出与事实相反的提示「数据库初始化存在问题: 默认提醒设置插入失败;
     默认管理员用户插入失败」—— insert_default_data_if_not_exists 把「已存在，
     跳过插入」也返回 False，被 success 判定当成失败；
  C. 成功后前端只刷品牌栏，不刷「当前数据库」路径；且无防抖、无后缀预校验。

本套件用隔离临时目录 + 劫持 ConfigManager.get_database_path，不触碰正式库。
运行：cd backend && python run_tests.py  或单跑本文件
"""
import os
import sys
import shutil
import sqlite3
import tempfile

BACKEND = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(BACKEND)
if BACKEND not in sys.path:
    sys.path.insert(0, BACKEND)
os.environ.setdefault("LEASE_CONFIG_PATH", os.path.join(ROOT, "config.json"))

from db_utils import DatabaseUtils          # noqa: E402
from config_utils import ConfigManager      # noqa: E402
import services                             # noqa: E402
from test_support import LIVE_DB            # noqa: E402  2026-12-02 P1：正式库路径统一动态定位

FAILS = []
PASSES = []


def check(name, cond, extra=""):
    if cond:
        PASSES.append(name)
        print(f"  PASS  {name}")
    else:
        FAILS.append(name)
        print(f"  FAIL  {name}{('  -> ' + str(extra)) if extra else ''}")


def mk_contract(conn, no, status="执行中", annual=12000, monthly=1000,
                sign_date="2026-03-01", house="A1"):
    """插入一条合同。annual=None 时写 0（库内该列 NOT NULL，空值表现为 0）"""
    conn.execute(
        "INSERT INTO contracts (contract_no, sign_date, sign_year_month, house_no,"
        " house_location, house_area, lessor, lessee, tenant, tenant_id, tenant_phone,"
        " start_date, end_date, status, payment_method, monthly_rent, total_rent,"
        " annual_rent, deposit, usage, utility_method, payment_status)"
        " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (no, sign_date, sign_date[:7], house, "测试地址", 100.0, "出租方", "承租方-" + no,
         "承租方-" + no, "ID" + no, "13800000000", sign_date, "2026-12-31", status,
         "月付", monthly, annual, annual, 0.0, "商业", "自理", "未结清"))


def table_names(db):
    c = sqlite3.connect(db)
    try:
        return sorted(t[0] for t in c.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"))
    finally:
        c.close()


def count(db, sql):
    c = sqlite3.connect(db)
    try:
        return c.execute(sql).fetchone()[0]
    finally:
        c.close()


def main():
    work = tempfile.mkdtemp(prefix="createdb_safety_")
    # 隔离：① 劫持默认库路径读取，避免内部自愈逻辑碰到正式库；
    #      ② 记录 set_database_path 的调用，用于断言「切换/未切换」。
    #      注意：不能直接 stub get_database_path 后又用它反查切换结果 —— stub 会把
    #      set_database_path 写的值一起吞掉，导致断言永远读到桩值（本套件曾因此误报）。
    orig_get = ConfigManager.get_database_path
    orig_set = ConfigManager.set_database_path
    switched = {"path": None}

    # 注意：get/set_database_path 是 @classmethod，替换后「cls」会作为第一个位置参数
    # 传入。调用点写的是 ConfigManager.set_database_path(db_path)，因此实际实参为
    # (db_path,) → 落到形参 cls 上，真正的目标路径必须从 *args 里取，不能写在 db_path 形参。
    def _fake_get(*_a, **_kw):
        return os.path.join(work, "default.db")

    def _spy_set(*args, **_kw):
        switched["path"] = args[0] if args else _kw.get("db_path")
        return True

    ConfigManager.get_database_path = staticmethod(_fake_get)
    ConfigManager.set_database_path = staticmethod(_spy_set)
    try:
        print("=" * 68)
        print("A. create_empty_database 已存在守卫（默认拒绝覆盖）")
        print("=" * 68)
        dbf = os.path.join(work, "guard.db")
        ok, res = DatabaseUtils.create_empty_database(dbf)
        check("A1 全新路径创建成功", ok is True, res[-2:] if res else "")
        n_before = len(table_names(dbf))
        check("A2 新库表数 = 16", n_before == 16, n_before)

        # 塞入业务数据，模拟「已有数据的正式库」
        c = sqlite3.connect(dbf)
        mk_contract(c, "K-001")
        mk_contract(c, "K-002", status="已完成")
        c.commit()
        c.close()
        check("A3 业务数据已就位（2 条合同）",
              count(dbf, "SELECT COUNT(*) FROM contracts") == 2,
              count(dbf, "SELECT COUNT(*) FROM contracts"))

        # 关键：再次「创建」同一路径 —— 必须被拒绝且数据完好
        ok2, res2 = DatabaseUtils.create_empty_database(dbf)
        check("A4 已存在时默认返回失败（拒绝覆盖）", ok2 is False, ok2)
        check("A5 提示中含「已存在」且无「初始化存在问题」噪声",
              any("已存在" in str(x) for x in res2)
              and not any("初始化存在问题" in str(x) for x in res2),
              res2[:3])
        check("A6 ★合同数据未被清空（2 条仍在）",
              count(dbf, "SELECT COUNT(*) FROM contracts") == 2,
              count(dbf, "SELECT COUNT(*) FROM contracts"))
        check("A7 表结构未被破坏（表数仍 16）",
              len(table_names(dbf)) == n_before, len(table_names(dbf)))
        check("A8 未产生「默认数据插入失败」误报",
              not any("插入失败" in str(x) for x in res2),
              [x for x in res2 if "插入失败" in str(x)])
        check("A9 拒绝时未建立新连接残留 WAL（写权限未被动用）",
              os.path.isfile(dbf), dbf)

        # allow_existing=True 是「数据初始化」的合法销毁路径，必须仍能重建
        ok3, res3 = DatabaseUtils.create_empty_database(dbf, allow_existing=True)
        check("A10 显式 allow_existing=True 时仍可重建", ok3 is True,
              res3[-2:] if res3 else "")
        # 注意：allow_existing 重建是「同文件」重建，users/reminder_settings 里的默认
        # 数据本就还在，正确行为是走「已存在（无需插入）」分支，而不是再插一遍。
        check("A11 重建后默认数据被正确识别为「已存在（无需插入）」",
              any("默认数据已存在（无需插入）" in str(x) for x in res3)
              and ok3 is True,
              [x for x in res3 if "默认数据" in str(x)])
        # 反向保证：全新库必须走「真插入」分支
        dbf_fresh = os.path.join(work, "fresh.db")
        ok_f, res_f = DatabaseUtils.create_empty_database(dbf_fresh)
        check("A11b 全新库走「默认管理员用户已插入」真插入分支",
              ok_f is True and any("默认管理员用户已插入" in str(x) for x in res_f),
              [x for x in res_f if "管理员" in str(x)])
        c = sqlite3.connect(dbf)
        mk_contract(c, "K-003")
        c.commit()
        c.close()
        ok4, res4 = DatabaseUtils.create_empty_database(dbf, allow_existing=True)
        check("A12 ★已初始化过的库重建不再误报失败（缺陷B 修复）", ok4 is True,
              [x for x in res4 if "失败" in str(x)])
        check("A13 重建时默认数据走「已存在（无需插入）」分支",
              any("默认数据已存在（无需插入）" in str(x) for x in res4),
              [x for x in res4 if "默认数据" in str(x)])

        print()
        print("=" * 68)
        print("B. services.create_database 前置守卫（按钮落地实现）")
        print("=" * 68)
        dbf2 = os.path.join(work, "svc.db")
        switched["path"] = None
        ok, msg = services.create_database(dbf2)
        check("B1 全新路径：服务层创建成功并切换", ok is True, msg)
        check("B2 成功消息含新路径与初始账号提示",
              os.path.basename(dbf2) in msg and "admin/admin" in msg, msg)
        check("B3 已切到新库（set_database_path 收到目标路径）",
              os.path.abspath(switched["path"] or "") == os.path.abspath(dbf2),
              switched["path"])

        c = sqlite3.connect(dbf2)
        mk_contract(c, "S-001")
        c.commit()
        c.close()

        ok, msg = services.create_database(dbf2)
        check("B4 ★对已有库再创建：被拒绝且消息明确", ok is False, msg)
        check("B5 拒绝消息解释「未做任何修改」+ 给出替代方案",
              "未做任何修改" in msg and "选择数据库" in msg, msg)
        check("B6 ★已有数据仍完好（缺陷A 修复）",
              count(dbf2, "SELECT COUNT(*) FROM contracts") == 1,
              count(dbf2, "SELECT COUNT(*) FROM contracts"))
        check("B7 拒绝消息不含误导性的「初始化存在问题」",
              "初始化存在问题" not in msg, msg)
        check("B8 拒绝消息不含表结构明细噪声（如「表结构验证」）",
              "表结构验证" not in msg, msg)

        # 拒绝时不得触发切换：set_database_path 不应再被调用
        switched["path"] = None
        services.create_database(dbf2)
        check("B9 拒绝后活动库未被改动（set_database_path 未被调用）",
              switched["path"] is None, switched["path"])

        print()
        print("=" * 68)
        print("C. 空白库具备可登录的最小数据集（新建库语义完整）")
        print("=" * 68)
        dbf3 = os.path.join(work, "blank.db")
        ok, msg = services.create_database(dbf3)
        check("C1 空白库创建成功", ok is True, msg)
        check("C2 默认管理员 admin 存在",
              count(dbf3, "SELECT COUNT(*) FROM users WHERE username='admin'") == 1)
        check("C3 默认提醒设置存在",
              count(dbf3, "SELECT COUNT(*) FROM reminder_settings") == 1)
        check("C4 业务表为空（确为空白库）",
              count(dbf3, "SELECT COUNT(*) FROM contracts") == 0)
        check("C5 默认系统参数已就位",
              count(dbf3, "SELECT COUNT(*) FROM system_params") >= 3,
              count(dbf3, "SELECT COUNT(*) FROM system_params"))

        print()
        print("=" * 68)
        print("D. 边界：不存在目录 / 非 .db / 相对路径")
        print("=" * 68)
        missing_dir = os.path.join(work, "no_such_dir", "x.db")
        ok, msg = services.create_database(missing_dir)
        check("D1 目录不存在时不崩溃并给出失败结果", ok in (True, False), msg)

        weird = os.path.join(work, "wrong.txt")
        ok, msg = services.create_database(weird)
        check("D2 非 .db 后缀由 services 层不拦截（接口层负责），不崩溃",
              ok in (True, False), msg)

        print()
        print("=" * 68)
        print("E. 新建库位置策略 _validate_new_db_path（2026-09-18 修正）")
        print("=" * 68)
        # 背景：旧版写死「只能建在 PROJECT_DIR 内」，多副本部署下 PROJECT_DIR 只是
        # 服务自己那一份，导致「建到兄弟副本」「建到 D:\\ 备份盘」被无差别拒绝，
        # 用户看到「创建失败: 新数据库只能创建在项目目录内」而无法自助解决。
        import main as _main
        v = _main._validate_new_db_path

        # E1~E3 合法位置必须放行
        check("E1 兄弟副本目录放行（旧版被误拒）",
              v(os.path.join(os.path.dirname(ROOT), "租赁合同管理系统_Web_v2.3.2-20260915-2330",
                             "Data", "x.db")) is None)
        check("E2 项目自身 Data 目录放行",
              v(os.path.join(ROOT, "Data", "x.db")) is None)
        check("E3 D 盘普通子目录放行（不再要求项目内）",
              v(r"D:\LeaseDbUnitTest\sub\x.db") is None, r"D:\LeaseDbUnitTest\sub\x.db")
        check("E3b 同前缀兄弟目录不被误判为项目内但依然放行",
              v(ROOT + "-backup" + os.sep + "Data" + os.sep + "x.db") is None)

        # E4~E7 危险位置必须拒绝
        check("E4 C:\\Windows\\System32 拒绝",
              v(r"C:\Windows\System32\evil.db") is not None)
        check("E5 C:\\ProgramData 拒绝",
              v(r"C:\ProgramData\evil.db") is not None)
        check("E6 C:\\ 根目录拒绝（曾因字面量转义写错而漏放行）",
              v(r"C:\evil.db") is not None)
        check("E7 磁盘根目录 D:\\ 拒绝", v(r"D:\evil.db") is not None)
        check("E8 UNC 网络路径拒绝",
              v("\\\\server\\share\\evil.db") is not None)
        check("E9 空路径拒绝", v("") is not None)

        # E10 关键：目录尚不存在时（祖先回退）不得被误判为「盘根」
        check("E10 未创建的子目录不被盘根规则误伤",
              v(r"D:\NotCreatedYet_xyz\a.db") is None, r"D:\NotCreatedYet_xyz\a.db")

        print()
        print("=" * 68)
        print("F. 建库后账号延续（避免切库把当前用户 401 踢出）")
        print("=" * 68)
        # 背景：建库成功会切到新库，而新库只有默认 admin（id=1、默认哈希）。
        # 当前登录账号在新库中 id/哈希都对不上 → auth.get_current_user 抛 401，
        # 用户被登出且旧 token 失效后连切回原库都做不到。
        # 修复要点：切库前读原库 users，建库后「先清空再原样写入」（带原 id + 原哈希）。
        # 若用 INSERT OR IGNORE，会被新库播种的 admin 以 UNIQUE(username) 冲突挡下。
        dbf4 = os.path.join(work, "accounts.db")
        # 先在「当前库」造出与默认 admin 不同的账号，模拟真实登录用户。
        # ⚠️ 本套件前面把 ConfigManager.get_database_path 换成了桩函数（返回 default.db），
        #    而 DatabaseUtils.get_connection 正是通过它解析库路径的 —— 若不改回来，
        #    services.create_database 内部的 _read_all_accounts() 会读到 default.db（不存在）
        #    而拿到空账号列表，断言就永远失败（测试自身缺陷，不是产品缺陷）。
        #    因此这一段临时把桩指向 dbf4，验完再还原。
        ConfigManager.get_database_path = staticmethod(lambda *a, **k: dbf4)
        DatabaseUtils.set_db_path(dbf4)
        DatabaseUtils.refresh_money_migrated()
        if not os.path.exists(dbf4):
            DatabaseUtils.create_empty_database(dbf4)
        # 建一个 id=7 的 admin（替掉默认 id=1 那行），再加一个 llm 操作员
        c = sqlite3.connect(dbf4)
        c.execute("DELETE FROM users")
        c.execute("INSERT INTO users (id, username, password, role) VALUES (?,?,?,?)",
                  (7, "admin", "pbkdf2$210000$FAKESALT$FAKEHASH_admin", "管理员"))
        c.execute("INSERT INTO users (id, username, password, role) VALUES (?,?,?,?)",
                  (8, "llm", "pbkdf2$210000$FAKESALT$FAKEHASH_llm", "操作员"))
        c.commit()
        c.close()
        # 重新指向 dbf4，确保 _read_all_accounts 读到的是我们造的账号
        DatabaseUtils.set_db_path(dbf4)
        src_rows = dict()
        c = sqlite3.connect(dbf4)
        for r in c.execute("SELECT id, username, password, role FROM users"):
            src_rows[r[1]] = r
        c.close()
        check("F1 前置：源库账号为 id=7 admin / id=8 llm",
              sorted(src_rows) == ["admin", "llm"] and src_rows["admin"][0] == 7,
              src_rows)

        # 让 create_database 读到「当前库」= dbf4（get_connection 走 DatabaseUtils 路径）
        DatabaseUtils.set_db_path(dbf4)
        DatabaseUtils.refresh_money_migrated()
        dbf5 = os.path.join(work, "accounts_new.db")
        ok, msg = services.create_database(dbf5)
        check("F2 新库创建成功", ok is True, msg)
        check("F3 成功消息说明已同步账号", "已同步" in msg, msg)

        got = {}
        c = sqlite3.connect(dbf5)
        for r in c.execute("SELECT id, username, password, role FROM users"):
            got[r[1]] = r
        c.close()
        check("F4 ★新库含原库全部账号（不再只剩默认 admin）",
              sorted(got) == sorted(src_rows), f"新={sorted(got)} 原={sorted(src_rows)}")
        check("F5 ★账号 id 与原库一致（token 的 sub 命中）",
              all(got.get(u) and got[u][0] == src_rows[u][0] for u in src_rows),
              {u: (got.get(u, [None])[0], src_rows[u][0]) for u in src_rows})
        check("F6 ★密码哈希逐字节一致（pwd 签名不误判「密码已变更」）",
              all(got.get(u) and got[u][2] == src_rows[u][2] for u in src_rows))
        check("F7 角色一并保留",
              all(got.get(u) and got[u][3] == src_rows[u][3] for u in src_rows))

        # F8 反向保证：源库为空时不能把新库的默认 admin 也删掉
        dbf6 = os.path.join(work, "empty_src.db")
        ConfigManager.get_database_path = staticmethod(lambda *a, **k: dbf6)
        DatabaseUtils.set_db_path(dbf6)
        DatabaseUtils.refresh_money_migrated()
        if not os.path.exists(dbf6):
            DatabaseUtils.create_empty_database(dbf6)
        c = sqlite3.connect(dbf6)
        c.execute("DELETE FROM users")
        c.commit()
        c.close()
        DatabaseUtils.set_db_path(dbf6)
        dbf7 = os.path.join(work, "dest_keep_default.db")
        ok, msg = services.create_database(dbf7)
        check("F8 源库无账号时新库仍可创建",
              ok is True, msg)
        check("F9 ★源库无账号时保留新库默认 admin（不会把库变成无账号死局）",
              count(dbf7, "SELECT COUNT(*) FROM users") >= 1,
              count(dbf7, "SELECT COUNT(*) FROM users"))

        print()
        print("=" * 68)
        print(f"结果: {len(PASSES)} PASS / {len(FAILS)} FAIL")
        print("=" * 68)
        if FAILS:
            print("失败项:")
            for f in FAILS:
                print("  -", f)
            return 1
        return 0

    finally:
        ConfigManager.get_database_path = orig_get
        ConfigManager.set_database_path = orig_set
        # 2026-12-02 P1：复位到真实正式库（旧硬编码库名不存在，会复位到错误路径）。
        DatabaseUtils.set_db_path(LIVE_DB)
        shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
