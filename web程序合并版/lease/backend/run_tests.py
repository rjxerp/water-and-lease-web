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
"""
import os
import shutil
import sys
import time
import subprocess

BASE = os.path.dirname(os.path.abspath(__file__))
PYTHON = sys.executable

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
]


def main():
    args = [a.lower() for a in sys.argv[1:]]
    selected = [t for t in ALL_TESTS
                if not args or any(a in t.lower() for a in args)]
    if not selected:
        print("没有匹配的测试用例。可用:", ", ".join(ALL_TESTS))
        return 2
    print("=" * 62)
    print(f"统一测试入口：共 {len(selected)} 个用例，Python: {PYTHON}")
    print("=" * 62)
    failed = []
    missing = []
    for t in selected:
        path = os.path.join(BASE, t)
        if not os.path.isfile(path):
            print(f"⚠️  {t}: 文件不存在，跳过")
            missing.append(t)
            continue
        print(f"\n▶ 运行 {t} ...")
        start = time.time()
        proc = subprocess.run([PYTHON, path], cwd=BASE)
        cost = time.time() - start
        if proc.returncode == 0:
            print(f"✅ {t} 通过 ({cost:.1f}s)")
        else:
            print(f"❌ {t} 失败 (exit={proc.returncode}, {cost:.1f}s)")
            failed.append(t)

    # 统一清理本轮测试产生的副产物（2026-11-17 新增）。
    # 放在跑完用例之后 —— 每个用例的 atexit 清理不可靠（Windows 文件占用），
    # 统一在这里兜底，避免工作区越跑越脏。
    print("\n" + "=" * 62)
    print("🧹 清理测试副产物")
    d, f, freed = cleanup_test_artifacts()
    print(f"   清理临时目录 {d} 个、文件 {f} 个，释放 {freed} 字节")

    print("\n" + "=" * 62)
    passed = len(selected) - len(failed) - len(missing)
    # 关键红线：一个用例都没真正跑过时，绝不能报「全部通过」
    if passed == 0:
        print(f"结果: 0/{len(selected)} —— 用例文件均不存在，未执行任何测试")
        print("      如需恢复测试套件: git checkout 2182ae6^ -- run_tests.py water/tests/ lease/backend/test_*.py")
        return 2
    if missing:
        print(f"结果: {passed}/{len(selected)} 通过，{len(missing)} 个缺失: {', '.join(missing)}")
        return 1
    if failed:
        print(f"结果: {passed}/{len(selected)} 通过；失败: {', '.join(failed)}")
        return 1
    print(f"结果: {passed}/{len(selected)} 全部通过 🎉")
    return 0


if __name__ == "__main__":
    sys.exit(main())
