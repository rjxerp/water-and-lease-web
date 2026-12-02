# -*- coding: utf-8 -*-
"""统一测试入口 —— 一键跑全部回归（P1-11，2026-09-11）

用法：
  python run_tests.py            # 跑全部
  python run_tests.py schema     # 只跑名字含 schema 的用例
  python run_tests.py web money  # 只跑指定用例

包含用例：
  test_web_api.py             75 断言 API 回归（登录/合同/租金/权限/备份/报表等）
  test_schema_regression.py   新建库 schema 冒烟 + 幂等补列（P0-1）
  test_fix_regression.py      历史修复回归
  test_money_regression.py    金额 元/分 换算回归
  test_pdf_security.py        PDF 导出安全回归（R-01 / CVE-2023-33733 防护 + reportlab 版本护栏）
  test_payment_status.py      收款状态三态判定 + 仪表盘口径统一回归（2026-09-14）
  test_contract_export.py     合同导出 Excel 与页面表格一致性回归（2026-09-14）
  test_rent_export.py         租金导出 Excel 与页面表格一致性回归（2026-09-14）
  test_contract_date_filter.py  合同起租/到期日期筛选回归（2026-09-14）
  test_rent_date_filter.py    租金收款日期区间筛选回归（2026-09-14）
  test_report_payment_status.py 收款状态报表口径回归（仅两表 / 仅执行中 / 三态 / 份数去重，2026-09-15）
  test_report_contract_stats.py 合同统计报表口径回归（三态金额折线 / 分→元 / 回退口径，2026-09-18）
  test_create_database_safety.py 创建数据库安全性回归（已存在拒绝覆盖 / 不再误报初始化失败，2026-09-18）
  test_renew_delete_reset.py   删除续签新合同 → 复位原合同续签状态回归（2026-09-17）
  test_security_hardening.py   安全加固回归：docs 关闭/CORS/安全头/权限矩阵/路径校验（2026-09-17）
  test_jwt_and_attachment.py   JWT 攻击面 + 合同附件路径穿越回归（2026-11-19 纳入统一入口）
  test_excel_injection.py      Excel 公式注入（CSV Injection）防护回归（2026-11-20 新增）
  test_import_limits.py        Excel 导入行数上限 + Pydantic 字段约束回归（2026-11-20 新增）
  test_db_transactions.py      事务深度计数回归（含「连接对象不能挂属性」反向守卫，2026-11-20 新增）
  test_anti_patterns.py        静态反模式扫描：断言/语义层防假绿守卫（2026-12-02 新增）
  test_concurrent_write.py     并发写可靠性：16线程×20事务无锁异常/数据一致（2026-12-02 新增）
  test_repair_circuit_breaker.py 修复熔断：缺表重建仅1次/并发不重复重建（2026-12-02 新增）

清单守卫（2026-11-19 新增）：
  跑用例前先比对「ALL_TESTS + EXCLUDED_TESTS」与「磁盘上实际的 test_*.py」，
  有差异直接以退出码 3 结束 —— 清单不全时，「全部通过」不代表真的跑到了
  该跑的用例（test_jwt_and_attachment.py 曾长期漏跑，是个真实的安全缺口）。
"""
import os
import shutil
import sys
import time
import subprocess

BASE = os.path.dirname(os.path.abspath(__file__))
PYTHON = sys.executable

# 并发执行锁（2026-11-20 新增）
# ---------------------------------------------------------------
# 背景：本套件会在 lease/backup/ 下造并清理 *_backup_*.db 副产物。
#   若与另一个进程（例如 _verify_delivery.py 内部会真跑本套件）
#   **并发**执行，两边会互相删对方的备份文件 → 随机出现
#   「database is locked」/「用例失败」的**假红**。
#   我在交付审查中实测踩到过：手动跑 run_tests.py 的同时后台跑
#   _verify_delivery.py，结果 test_report_contract_stats.py 假失败。
#
# 处置：用 O_EXCL 创建一个锁文件，同一时刻只允许一个进程跑本套件。
#   第二个进程会**等待**（而不是直接失败）—— 交付验证经常要跑两遍。
#   锁文件带进程号，进程异常退出后残留的锁可自动判定失效。
LOCK_FILE_NAME = ".run_tests.lock"
LOCK_WAIT_SECONDS = 900


def _acquire_run_lock():
    """获取执行锁（独占创建锁文件）。返回锁文件路径；失败返回 None。"""
    lock_path = os.path.join(os.path.dirname(BASE), LOCK_FILE_NAME)
    deadline = time.time() + LOCK_WAIT_SECONDS
    while True:
        try:
            fd = os.open(lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            with os.fdopen(fd, "w") as f:
                f.write(str(os.getpid()))
            return lock_path
        except FileExistsError:
            # 已有锁：判断持有者是否还活着（进程不存在则锁是残留的）
            holder = None
            try:
                with open(lock_path, "r", encoding="utf-8") as f:
                    holder = f.read().strip()
            except OSError:
                holder = None
            alive = False
            if holder and holder.isdigit():
                try:
                    os.kill(int(holder), 0)
                    alive = True
                except (OSError, ValueError):
                    alive = False
            if not alive:
                # 残留锁（上次进程异常退出）→ 清掉重试
                if _remove_lock_file(lock_path):
                    continue
            if time.time() > deadline:
                return None
            print("  ⏳ 另一个测试进程正在运行（PID %s），等待中…" % holder)
            time.sleep(3)
        except OSError:
            return None


def _remove_lock_file(lock_path):
    """删掉锁文件，返回是否确实删掉了。

    为什么要单独一个函数：os.remove 在部分环境下会被安全删除中间件接管
    （转回收站），失败时抛异常且**文件仍在** —— 锁就永远留在盘上，
    下一轮 run_tests.py 会一直等一个已经不存在的持有者。
    这里删除后再确认一次「文件确实不在了」，把「删不掉」如实反馈给调用方。

    删不掉时的退路：用 os.replace 把锁挪到临时名再删 —— replace 走的是
    原生 rename 路径，不经过回收站，成功率高得多。
    """
    try:
        os.remove(lock_path)
    except OSError:
        pass
    if not os.path.exists(lock_path):
        return True
    # 退路：改名后再删
    tmp_path = lock_path + ".stale"
    try:
        os.replace(lock_path, tmp_path)
    except OSError:
        return not os.path.exists(lock_path)
    try:
        os.remove(tmp_path)
    except OSError:
        pass
    return not os.path.exists(lock_path)


def _release_run_lock(lock_path):
    if not lock_path:
        return
    # 删不掉就说明锁还留在盘上 —— 留痕，否则下一轮会一直等一个已死的持有者。
    if not _remove_lock_file(lock_path):
        print("  ⚠️ 未能删除执行锁 %s（可能被占用），下轮可能需要人工清理" % lock_path)

# 测试副产物清理范围（2026-11-17 新增）：
#   用例会在 backend/_*_test/ 下建临时目录（atexit 清理常因 Windows 文件占用失败），
#   并在项目 backup/ 下留 *backup_*.db 及其 -wal/-shm 附属文件。
#   这些是**测试产物**，不是业务备份 —— 真实业务备份在 auto_backup/ 与 Data/。
TEST_TMP_DIR_PREFIX = "_"
TEST_TMP_DIR_SUFFIX = "_test"
BACKUP_DIR_NAME = "backup"
# 只清「用例前缀 + backup_」命名的文件，避免误伤真实备份
BACKUP_FILE_PATTERNS = ("_backup_",)


def _is_test_tmp_dir(name):
    return (name.startswith(TEST_TMP_DIR_PREFIX)
            and name.endswith(TEST_TMP_DIR_SUFFIX))


def _is_test_backup_file(name):
    """判定是否为测试生成的备份文件（排除真实业务备份）。"""
    if not name.endswith((".db", ".db-wal", ".db-shm")):
        return False
    stem = name
    for suf in (".db-wal", ".db-shm", ".db"):
        if stem.endswith(suf):
            stem = stem[: -len(suf)]
            break
    return any(p in stem for p in BACKUP_FILE_PATTERNS)


def cleanup_test_artifacts(verbose=True):
    """清理本轮测试产生的副产物。

    返回 (清理目录数, 清理文件数, 释放字节数)。

    安全约束（红线）：
      - 只删「用例目录」形态的 _*_test/ 与「含 _backup_ 字样」的备份文件，
        绝不碰 auto_backup/（真实业务自动备份）与 Data/（业务库）；
      - 只在项目内 lease/backup/ 与 lease/backend/ 两个确定位置操作，
        路径越界直接放弃；
      - 删不掉不抛异常（Windows 上文件可能被占用），只统计不报错。
    """
    dirs_cleaned = files_cleaned = freed = 0
    project = os.path.dirname(BASE)  # lease/

    # ① backend/_*_test/ 临时目录
    try:
        for name in os.listdir(BASE):
            if not _is_test_tmp_dir(name):
                continue
            path = os.path.join(BASE, name)
            if not os.path.isdir(path):
                continue
            size = 0
            for b, _d, fs in os.walk(path):
                for f in fs:
                    try:
                        size += os.path.getsize(os.path.join(b, f))
                    except OSError:
                        pass
            shutil.rmtree(path, ignore_errors=True)
            if os.path.isdir(path):
                continue          # 删不掉（文件被占用），不算已清理
            dirs_cleaned += 1
            files_cleaned += len([f for _b, _d, fs in os.walk(path) for f in fs])
            freed += size
            if verbose:
                print(f"🧹 已清理临时目录: {name} ({size} 字节)")
    except Exception as e:
        if verbose:
            print(f"⚠️ 清理临时目录时出错: {e}")

    # ② lease/backup/ 下的测试备份文件
    backup_dir = os.path.join(project, BACKUP_DIR_NAME)
    try:
        if os.path.isdir(backup_dir):
            for name in os.listdir(backup_dir):
                if not _is_test_backup_file(name):
                    continue
                path = os.path.join(backup_dir, name)
                if not os.path.isfile(path):
                    continue
                try:
                    size = os.path.getsize(path)
                    os.remove(path)
                except OSError:
                    continue
                files_cleaned += 1
                freed += size
                if verbose:
                    print(f"🧹 已清理测试备份: {BACKUP_DIR_NAME}/{name} ({size} 字节)")
    except Exception as e:
        if verbose:
            print(f"⚠️ 清理测试备份时出错: {e}")

    return dirs_cleaned, files_cleaned, freed


ALL_TESTS = [
    "test_web_api.py",
    "test_schema_regression.py",
    "test_fix_regression.py",
    "test_money_regression.py",
    "test_pdf_security.py",
    "test_payment_status.py",
    "test_contract_export.py",
    "test_rent_export.py",
    "test_contract_date_filter.py",
    "test_rent_date_filter.py",
    "test_report_payment_status.py",
    "test_report_contract_stats.py",
    "test_create_database_safety.py",
    "test_renew_delete_reset.py",
    "test_security_hardening.py",
    # JWT 攻击面 + 合同附件路径穿越回归（2026-11-19 纳入）。
    # 此前漏在清单外 → 统一回归跑不到，安全防线存在缺口；
    # 依赖 httpx2（starlette TestClient），已实测可独立运行并全部通过。
    "test_jwt_and_attachment.py",
    # Excel 公式注入（CSV Injection）防护回归（2026-11-20 新增）。
    # 此前 lease 的 build_xlsx 全文无净化，而导出含承租方/备注/身份证号等
    # 用户可控列 → 以 = + - @ 开头的文本会被 Excel 当公式执行。
    # 必须登记进清单，否则统一回归跑不到（漏登记会让 check_manifest() 直接退出码 3）。
    "test_excel_injection.py",
    # Excel 导入行数上限 + Pydantic 请求模型字段约束（2026-11-20 新增）。
    # 导入侧：此前 parse_excel_upload 未加 read_only=True 且无行数上限 →
    #   50MB 的 xlsx 解压后可展开成数百万行，整表驻留内存 → 进程被拖垮。
    # 模型侧：此前 17 个 Pydantic 请求模型**全部零字段约束**。
    "test_import_limits.py",
    # 事务深度计数回归（2026-11-20 新增）。
    # 此前 db_transactions 里写的是 conn._transaction_depth = 1，而 sqlite3.Connection
    # 没有 __dict__ → 每次 begin_transaction 第一行就抛 AttributeError，事务机制形同虚设。
    # 本用例含「连接对象不能挂属性」的反向守卫，防止将来有人改回旧写法。
    "test_db_transactions.py",
    # 恢复流程回归（2026-11-20 新增）：旧 WAL 复活旧数据 + 恢复前快照 + 失败不动现库。
    # 隔离姿势警告：不要用 DatabaseUtils.set_db_path() 切副本 —— get_db_path()
    # 每次都从 config.json 重读，会把 set_db_path 的设置覆盖掉 → 恢复操作打到正式库。
    "test_restore_database.py",
    # 业务字段长度 / 数值上限回归（2026-11-20 新增）。
    # 此前 svc_contracts / svc_master_data / svc_notes / svc_rents 里只有「不能为空」，
    # data: dict 内的 25+ 个字段零上限 → 任意长度文本与任意大小金额都能入库。
    # 含 AST 结构断言：8 类 svc 入口必须真的接上 validate_*（不依赖源码字面文本）。
    "test_field_validation.py",
    # 静态反模式扫描（2026-12-02 P1 防假绿改造新增）：AST 扫描断言/语义层反模式
    # （条件分支裸 exit(0) / 硬编码旧库名路径 / 恒真比较），纯静态、无外部依赖。
    "test_anti_patterns.py",
    # 并发写可靠性 + 修复熔断（2026-12-02 P0 改造新增）：
    # 16线程×20事务验证无锁异常/数据一致；熔断测试验证缺表重建仅发生1次。
    "test_concurrent_write.py",
    "test_repair_circuit_breaker.py",
]

# 有意**排除**在 ALL_TESTS 之外的用例 —— 这不是遗漏，各自原因如下。
# 写成机器可读的清单（而非注释），才能被 check_manifest() 断言守住：
#   test_support.py            —— 公共工具模块（被其他用例 import），本身不是独立用例
#   test_create_db_path_e2e.py —— 需要 8000 端口 lease 服务在线，否则只能 SKIP
# （上述文件仍保留在仓库中，可按需单独运行）
EXCLUDED_TESTS = {
    "test_support.py": "公共工具模块，被其他用例 import，本身不是独立用例",
    "test_create_db_path_e2e.py": "需要 8000 端口 lease 服务在线，否则只能 SKIP",
}


def check_manifest():
    """校验「清单」与「仓库实际文件」是否一致，返回 (问题列表, 说明)。

    为什么要有这道断言（2026-11-19 补）：
      `test_jwt_and_attachment.py` 曾长期存在于仓库、依赖齐全、能独立跑通，
      却不在这份清单里 —— 统一回归**根本不会执行它**，安全防线静默缺口。
      根因是「清单」与「实际文件」之间没有任何校验：新增用例没人提醒，
      删除用例也没人发现。

    三类问题都要拦住：
      1. 清单里有、磁盘上没有 → 跑起来会「跳过」，等于没测
      2. 磁盘上有、清单里没有 → 漏跑（新用例默认不被执行）
      3. 磁盘上有、但既不在清单也不在 EXCLUDED_TESTS → 漏跑且没说明原因
    """
    problems = []
    on_disk = sorted(f for f in os.listdir(BASE)
                     if f.startswith("test_") and f.endswith(".py"))
    listed = set(ALL_TESTS)

    # 1. 清单里有、磁盘上没有
    for t in sorted(listed):
        if not os.path.isfile(os.path.join(BASE, t)):
            problems.append("清单中的 %s 在磁盘上不存在（会被跳过，等于没测）" % t)

    # 2 & 3. 磁盘上有、清单里没有
    for f in on_disk:
        if f in listed:
            continue
        if f in EXCLUDED_TESTS:
            continue
        problems.append("磁盘上的 %s 不在 ALL_TESTS 也不在 EXCLUDED_TESTS —— "
                        "统一回归不会执行它" % f)

    # 4. EXCLUDED_TESTS 里的文件已不存在 → 排除理由失效，清单该清理
    for f in sorted(EXCLUDED_TESTS):
        if not os.path.isfile(os.path.join(BASE, f)):
            problems.append("EXCLUDED_TESTS 中的 %s 已不存在，排除理由失效" % f)

    detail = ("清单 %d 个 + 排除 %d 个 = 覆盖 %d 个，磁盘上共 %d 个 test_*.py"
              % (len(listed), len(EXCLUDED_TESTS),
                 len(listed) + len(EXCLUDED_TESTS), len(on_disk)))
    return problems, detail


def main():
    args = [a.lower() for a in sys.argv[1:]]
    # 内部跳过探针：不走清单守卫，直接验证三态统计。
    if "--probe-skip" in args:
        return _run_skip_probe()
    selected = [t for t in ALL_TESTS
                if not args or any(a in t.lower() for a in args)]
    if not selected:
        print("没有匹配的测试用例。可用:", ", ".join(ALL_TESTS))
        return 2

    # ---- 清单与仓库实际文件的差异断言（必须在跑用例之前）----
    # 顺序原则：这是「前置条件检查」—— 清单本身有问题时，后面跑出来的
    # 「全部通过」没有意义（可能根本没跑该跑的用例）。所以先查、先报。
    print("=" * 62)
    print("统一测试入口：共 %d 个用例，Python: %s" % (len(selected), PYTHON))
    print("=" * 62)
    _problems, _detail = check_manifest()
    if _problems:
        print("\n❌ 用例清单与仓库实际文件不一致：")
        for _p in _problems:
            print("   - " + _p)
        print("   （先修清单再跑 —— 清单不全时，下面的「通过」不能代表全部覆盖）")
        return 3
    print("✅ 用例清单完整：" + _detail)

    # ---- 并发执行锁（2026-11-20）----
    # 与 _verify_delivery.py 并发跑会互相删 lease/backup/ 下的副产物 → 假红。
    _lock = _acquire_run_lock()
    if not _lock:
        print("\n❌ 等待另一个测试进程超时（%d 秒），本次放弃执行。" % LOCK_WAIT_SECONDS)
        return 4
    try:
        return _run_selected(selected)
    finally:
        _release_run_lock(_lock)


EXIT_SKIP = 5  # 与 test_support.EXIT_SKIP 保持一致


def _run_selected(selected):
    """真正跑用例（由 main() 在持有执行锁后调用）。

    2026-12-02 P1 防假绿改造 —— 退出码三态统计：
      PASS=0 / SKIP=5 / 其他=FAIL。
    SKIP 绝不能冒充 PASS：报告显式分列三态，只要存在跳过就不报「全部通过」。
    """
    passed_list, skipped_list, failed_list, missing = [], [], [], []
    for t in selected:
        # 内部 SKIP 探针（供 _verify_delivery.py 行为断言用）：不落磁盘、不污染清单。
        is_probe = (t == "__PROBE_SKIP__")
        path = None if is_probe else os.path.join(BASE, t)
        if not is_probe and not os.path.isfile(path):
            print(f"⚠️  {t}: 文件不存在，跳过")
            missing.append(t)
            continue
        print(f"\n▶ 运行 {t} ...")
        start = time.time()
        # 用例输出落盘再回显：Windows 上子进程 stdout 与父进程 stdout 是两个
        # 句柄，交错时序不可靠；失败用例的输出若没落盘，事后根本无法定位。
        _log_path = os.path.join(BASE, ".run_tests_last_case.log")
        if is_probe:
            cmd = [PYTHON, "-c",
                   "import sys; print('[SKIP] 探针模拟源库不可用'); sys.exit(%d)" % EXIT_SKIP]
        else:
            cmd = [PYTHON, path]
        try:
            with open(_log_path, "w", encoding="utf-8", errors="replace") as _lf:
                proc = subprocess.run(cmd, cwd=BASE,
                                      stdout=_lf, stderr=subprocess.STDOUT)
        except OSError:
            proc = subprocess.run(cmd, cwd=BASE)
        cost = time.time() - start
        rc = proc.returncode
        _out = ""
        try:
            with open(_log_path, "r", encoding="utf-8", errors="replace") as _lf:
                _out = _lf.read().rstrip()
        except OSError:
            pass
        if rc == 0:
            passed_list.append(t)
            print(f"✅ {t} 通过 ({cost:.1f}s)")
        elif rc == EXIT_SKIP:
            skipped_list.append(t)
            print(f"⏭️  {t} 跳过（未执行，exit={rc}, {cost:.1f}s）")
            if _out.strip():
                print("    " + _out.splitlines()[-1])
        else:
            failed_list.append(t)
            print(f"❌ {t} 失败 (exit={rc}, {cost:.1f}s)")
            if _out.strip():
                print(f"---- {t} 输出开始 ----")
                print(_out)
                print(f"---- {t} 输出结束 ----")

    # 统一清理本轮测试产生的副产物（2026-11-17 新增）。
    # 放在跑完用例之后 —— 每个用例的 atexit 清理不可靠（Windows 文件占用），
    # 统一在这里兜底，避免工作区越跑越脏。
    print("\n" + "=" * 62)
    print("🧹 清理测试副产物")
    d, f, freed = cleanup_test_artifacts()
    print(f"   清理临时目录 {d} 个、文件 {f} 个，释放 {freed} 字节")

    print("\n" + "=" * 62)
    passed = len(passed_list)
    skipped = len(skipped_list)
    # 关键红线：一个用例都没真正跑过时，绝不能报「通过」
    if passed == 0 and skipped == 0:
        print(f"结果: 通过 0 / 跳过 {skipped} / 失败 {len(failed_list)} / 共 {len(selected)} —— 未执行任何测试")
        print("      如需恢复测试套件: git checkout 2182ae6^ -- run_tests.py water/tests/ lease/backend/test_*.py")
        return 2

    # 安全用例被跳过 → 视为失败（安全防线不可静默跳过）
    security_skipped = [t for t in skipped_list
                        if ("security" in t.lower() or "jwt" in t.lower())]
    if security_skipped:
        print("⚠️ 安全用例被跳过（视为失败）: " + ", ".join(security_skipped))
        failed_list.extend(security_skipped)

    parts = [f"通过 {passed}", f"跳过 {skipped}", f"失败 {len(failed_list)}"]
    if missing:
        parts.append(f"缺失 {len(missing)}")
    summary = "结果: " + " / ".join(parts) + f" / 共 {len(selected)}"

    if missing:
        print(summary + "；缺失: " + ", ".join(missing))
        return 1
    if failed_list:
        print(summary + "；失败: " + ", ".join(failed_list))
        return 1
    if skipped:
        # 有跳过但无失败：绝不报「全部通过」，退出码非 0。
        # 注意措辞刻意不含「全部通过」四字，避免 _verify_delivery 的绑定断言误判。
        print(summary + "；存在跳过用例，不判为通过（SKIP 不计入 PASS）")
        return 1
    print(summary + " 全部通过 🎉")
    return 0


def _run_skip_probe():
    """内部探针：验证 exit=5 的 SKIP 被计为跳过、绝不报「全部通过」。

    供 _verify_delivery.py 调用；复用 _run_selected 的三态逻辑，
    用内存中的伪用例（__PROBE_SKIP__）触发，不落磁盘、不污染清单守卫。
    """
    print("=" * 62)
    print("SKIP 三态探针：exit=5 必须计为跳过，且不得判为通过")
    print("=" * 62)
    return _run_selected(["__PROBE_SKIP__"])


if __name__ == "__main__":
    sys.exit(main())
