# -*- coding: utf-8 -*-
"""测试公共工具：安全的数据库源解析 + 正式库只读护栏（2026-09-18 新增）

事故背景（务必保留此说明）：
    2026-09-18 17:07~17:08，`run_tests.py` 批量跑测试后，Data/ 下的
        Data/Test_Contract_SQLite.db
        Data/ZHMY_Contract_SQLite_2026.db      ← 正式库
    双双变成 0 字节。根因是 test_money_regression.py 旧版直接用
    sqlite3.connect('Data/ZHMY_Contract_SQLite_2026.db') 打开正式库并在其上读写，
    同时又依赖 Data/Test_Contract_SQLite.db 作为副本源；一旦该源库缺失/被清零，
    sqlite3 会把 0 字节文件当「空库」静默处理，后续 WAL/重建逻辑便可能把正式库
    一起归零，而测试仍「看起来在跑」。

    因此约定（所有测试必须遵守）：
      1. **Data/ZHMY_Contract_SQLite_2026.db 只读**，永远不作为写入目标；
      2. 任何「作为数据源的库」必须先过 resolve_source_db() 校验（存在 + 非 0 字节
         + 关键表可查），校验不过就跳过并打印原因，**绝不静默继续**；
      3. 所有读写都在 tempfile 建的副本上进行。

用法：
    from test_support import resolve_source_db, copy_to_temp, skip_exit
    src = resolve_source_db()          # 返回可用源库路径；None 表示应跳过
    if not src:
        skip_exit("无可用源库")        # 用专用退出码，绝不能 sys.exit(0) 冒充通过
    tmp = copy_to_temp(src, "mycase.db")   # 拿到隔离副本

退出码约定（2026-12-02 P1 防假绿改造，所有用例必须遵守）：
    EXIT_PASS=0 真正通过 / EXIT_SKIP=5 未执行需跳过 / EXIT_FAIL=1 失败。
    历史坑：源库缺失时用例 sys.exit(0)，run_tests.py 只按 returncode==0 判通过，
    导致「SKIP 冒充 PASS」，这正是防假绿体系唯一的判定面缺口。
"""
import os
import sys
import shutil
import sqlite3
import tempfile

# ── 退出码三态（2026-12-02 P1 防假绿改造）────────────────────────────
# run_tests.py 依此分三态统计。SKIP 用专用码 5，绝不与 PASS(0) 混用。
EXIT_PASS = 0
EXIT_FAIL = 1
EXIT_SKIP = 5


def skip_exit(reason):
    """数据源/服务不可用时的统一跳过出口：打印可见标记并以专用码退出。

    替代所有 `print("[SKIP]"...); sys.exit(0)` 的旧写法——旧写法会被
    run_tests.py 的 `returncode == 0` 判为「通过」，制造假绿。
    """
    print("  [SKIP] %s" % reason)
    sys.exit(EXIT_SKIP)

BASE = os.path.dirname(os.path.abspath(__file__))
PROJECT = os.path.dirname(BASE)
DATA_DIR = os.path.join(PROJECT, "Data")


def setup_test_secret():
    """给测试进程设一个固定的 JWT 签名密钥（环境变量），返回该密钥。

    为什么必须显式设（2026-11-20 定位到的随机红根因）：
      auth.py 的密钥来源优先级是 环境变量 > 独立密钥文件(.lease_secret) > config.json。
      测试用例把 LEASE_CONFIG_PATH 指向临时目录，密钥文件也就落在**临时目录**里
      —— 而临时目录会被清理。于是：
        - 上轮残留存在 → 本轮读得到 → 正常；
        - 残留被清掉 → auth 导入时无密钥可读 → 直接抛 RuntimeError
          「JWT 签名密钥未配置」→ **整个用例在 import 阶段就没了，连输出都没有**。
      显式设环境变量后，密钥来源与临时目录的清理彻底解耦，行为确定。

    固定值而非随机值：同一轮里多个用例各自独立进程，用固定值不影响隔离性，
    反而让「登录 token 过期」这类断言可复现。
    """
    key = os.environ.get("LEASE_WEB_SECRET")
    if not key:
        key = "test-only-lease-jwt-secret-key-0123456789abcdef"
        os.environ["LEASE_WEB_SECRET"] = key
    return key


# 模块导入即生效：所有用例都 import test_support，密钥在 auth 被导入前就位，
# 不用每个用例各写一遍（漏写一个就随机红）。
setup_test_secret()


def _find_live_db():
    """定位正式库。

    Task #21 修复：原先硬编码 `ZHMY_Contract_SQLite_2026.db`，而实际库文件名是
    `ZHMY_Contract_SQLite_2026A.db` —— 主候选永远判为"不存在"，测试只能退而求其次。
    这里按"文档名 → 实际名 → Data/ 下最大的非测试库"的顺序兜底。
    """
    for name in ("ZHMY_Contract_SQLite_2026.db", "ZHMY_Contract_SQLite_2026A.db"):
        p = os.path.join(DATA_DIR, name)
        if os.path.isfile(p):
            return p
    try:
        cands = [os.path.join(DATA_DIR, f) for f in os.listdir(DATA_DIR)
                 if f.endswith(".db") and not f.startswith("Test_")
                 and os.path.isfile(os.path.join(DATA_DIR, f))]
        if cands:
            return max(cands, key=os.path.getsize)
    except OSError:
        pass
    return os.path.join(DATA_DIR, "ZHMY_Contract_SQLite_2026A.db")


LIVE_DB = _find_live_db()

# 判定「库可用」的最小关键表
REQUIRED_TABLES = ("contracts", "rent_records")


def _ro_uris(path):
    """只读打开的 URI 列表，按「尽量保守 → 尽量能读」排序。

    Task #21 修复：WAL 模式的库在 -shm 不可写（或残留了无主 -wal）时，
    `?mode=ro` 会报 `unable to open database file`；追加 `immutable=1` 可以读出
    主文件内容（忽略 -wal）。测试只把它当**源库**复制走，可接受。
    """
    u = path.replace("\\", "/")
    return ["file:%s?mode=ro" % u, "file:%s?mode=ro&immutable=1" % u]


def _usable(path):
    """库文件存在、非 0 字节、关键表齐全且 contracts 可查"""
    try:
        if not os.path.isfile(path) or os.path.getsize(path) == 0:
            return False, "不存在或为 0 字节"
        last = ""
        for uri in _ro_uris(path):
            try:
                conn = sqlite3.connect(uri, uri=True)
                try:
                    names = {r[0] for r in conn.execute(
                        "SELECT name FROM sqlite_master WHERE type='table'")}
                    missing = [t for t in REQUIRED_TABLES if t not in names]
                    if missing:
                        return False, "缺少关键表: %s" % ", ".join(missing)
                    conn.execute("SELECT COUNT(*) FROM contracts").fetchone()
                    return True, "ok"
                finally:
                    conn.close()
            except Exception as e:
                last = str(e)
        return False, last
    except Exception as e:
        return False, str(e)


def _is_db_like(name):
    """认得出来的库文件命名：*.db 与本项目备份用的 *.db.backup_NNNN"""
    return name.endswith(".db") or ".db.backup_" in name


def _live_db_backup_prefix():
    """正式库备份应有的文件名前缀：<正式库名>_backup_

    备份文件的库名来自「做备份时连的是哪个库」：
      - 正式库运行时 → "综合贸易-租赁合同_backup_<时间戳>.db"
      - 测试用例运行时 → "smoke_backup_" / "fix_backup_" / "sec_backup_" 等
    只有与正式库同名的备份才配当源库；测试副本的备份里留着测试造的
    数据（op1 / webop / 测试笔记…），被当成源库会让后续用例撞 UNIQUE 约束，
    表现为**随机红**（正式库恰好不可用的那一次才会发生）。
    """
    stem = os.path.splitext(os.path.basename(LIVE_DB))[0]
    return stem + "_backup_"


def candidate_sources():
    """候选只读源库，按优先级：正式库 → Data/ 内其它库与备份（新→旧）→ backup/ → auto_backup/"""
    out = [LIVE_DB]
    if os.path.isdir(DATA_DIR):
        pairs = []
        for f in os.listdir(DATA_DIR):
            if f.startswith("Test_") or not _is_db_like(f):
                continue
            p = os.path.join(DATA_DIR, f)
            if p == LIVE_DB or not os.path.isfile(p):
                continue
            try:
                pairs.append((os.path.getmtime(p), p))
            except OSError:
                pass
        pairs.sort(reverse=True)
        out.extend(p for _, p in pairs)
    # backup/ 与 auto_backup/ 里只认「正式库自己的备份」——
    # 测试用例留下的副产物备份（smoke_backup_*/fix_backup_*/…）不是源库。
    prefix = _live_db_backup_prefix()
    for sub in ("backup", "auto_backup"):
        d = os.path.join(PROJECT, sub)
        if os.path.isdir(d):
            files = sorted((f for f in os.listdir(d) if _is_db_like(f)), reverse=True)
            out.extend(os.path.join(d, f) for f in files if f.startswith(prefix))
    # 去重保序
    seen, uniq = set(), []
    for p in out:
        if p not in seen:
            seen.add(p)
            uniq.append(p)
    return uniq


def resolve_source_db(verbose=True):
    """挑一个可用的只读源库；全部不可用时返回 None（调用方应跳过本套件）"""
    tried = []
    for p in candidate_sources():
        ok, why = _usable(p)
        if ok:
            if verbose:
                print("  [信息] 只读数据源: %s" % p)
            return p
        tried.append("%s (%s)" % (os.path.basename(p), why))
    if verbose:
        print("  [SKIP] 找不到可用数据库源，本套件跳过。已尝试:")
        for t in tried[:8]:
            print("         -", t)
    return None


def purge_test_dir(path):
    """清空测试临时目录里的内容（保留目录本身），返回未能删除的文件数。

    为什么不用 shutil.rmtree（2026-11-20 定位到的随机红根因）：
      shutil.rmtree 在部分环境下会被安全删除中间件接管（转回收站），
      失败时 ignore_errors=True 会把它**静默吞掉** —— 目录留着、旧数据留着，
      下一轮跑同一用例时：
        - 旧 contracts 行还在 → UNIQUE constraint failed: contracts.contract_no；
        - 旧笔记/用户还在 → 计数断言偏大；
        表现为「同一个用例时红时绿」，且极难定位。
      逐文件 os.remove 走的是单文件删除路径，成功率高得多；
      删不掉的（仍被占用）如实计数返回，让用例能明确知道「环境不干净」。
    """
    failed = 0
    if not os.path.isdir(path):
        return failed
    for root, dirs, files in os.walk(path, topdown=False):
        for name in files:
            try:
                os.remove(os.path.join(root, name))
            except OSError:
                failed += 1
        for name in dirs:
            try:
                os.rmdir(os.path.join(root, name))
            except OSError:
                failed += 1
    return failed


def make_test_copy(src, dst):
    """把源库复制成**全新**的测试副本 dst（原子替换，不复用上轮残留）。

    为什么要这个函数（2026-11-20 定位到的三个随机红根因）：
      1. **不能只用 shutil.copy2**：它只搬主文件、丢掉 -wal 里已提交的数据；
         且「新主文件 + 残留旧 -wal」的组合 salt 不匹配，SQLite 判库 malformed
         → 备份时 integrity_check 报 "wrong # of entries in index ..." → 用例成片失败。
         backup API 产出的副本主文件自洽，不依赖 -wal。
      2. **必须先删旧副本**：上轮残留的 db 文件会让 create_empty_database
         触发「目标库已存在，拒绝覆盖」→ 副本初始化失败 → 登录 401 → 全套红。
      3. **删不掉要区分「已不存在」**：SQLite 关闭最后一个连接时会自己删掉
         -wal/-shm，可能正好发生在 exists() 与 remove() 之间；此时目标状态
         （文件不存在）已达成，不该判失败。

    返回 None（成功）或一条错误描述（失败）。
    """
    for suffix in ("", "-wal", "-shm"):
        p = dst + suffix
        if not os.path.exists(p):
            continue
        try:
            os.remove(p)
        except OSError as e:
            if os.path.exists(p):
                return "无法删除残留 %s（%s）；请关闭占用该文件的进程后重跑本用例。" % (p, e)
    src_conn = dst_conn = None
    try:
        src_conn = sqlite3.connect(src)
        dst_conn = sqlite3.connect(dst)
        with dst_conn:
            src_conn.backup(dst_conn)
    finally:
        if src_conn is not None:
            src_conn.close()
        if dst_conn is not None:
            dst_conn.close()
    return None


def copy_to_temp(src, name):
    """把源库复制到临时目录，返回 (副本路径, 临时目录)。自动清理 -wal/-shm"""
    work = tempfile.mkdtemp(prefix="lease_test_")
    dst = os.path.join(work, name)
    d = sqlite3.connect(dst)
    s = None
    try:
        last = ""
        for uri in _ro_uris(src):        # Task #21：WAL 库 mode=ro 失败时退到 immutable=1
            try:
                s = sqlite3.connect(uri, uri=True)
                s.execute("SELECT count(*) FROM sqlite_master").fetchone()
                break
            except Exception as e:
                last = str(e)
                s = None
        if s is None:
            raise RuntimeError("源库无法只读打开: %s" % last)
        with d:
            s.backup(d)
    finally:
        if s is not None:
            s.close()
        d.close()
    for sfx in ("-wal", "-shm"):
        p = dst + sfx
        if os.path.exists(p):
            try:
                os.remove(p)
            except OSError:
                # 测试脚本：清理失败不影响断言结果，无需处理。
                pass
    return dst, work


def close_pooled_connections():
    """释放连接池（Windows 下不释放则临时 .db 删不掉）"""
    try:
        import db_utils as _du
        for c in list(getattr(_du.DatabaseUtils, "_connection_pool", [])):
            try:
                _du.DatabaseUtils.close_connection(c)
            except Exception:
                # 测试脚本：清理失败不影响断言结果，无需处理。
                pass
    except Exception:
        # 测试脚本：清理失败不影响断言结果，无需处理。
        pass


def assert_live_db_intact(before_size):
    """结束前自检：正式库未被本套件写坏（供套件末尾调用）"""
    size = os.path.getsize(LIVE_DB) if os.path.isfile(LIVE_DB) else 0
    if size != before_size:
        print("  [WARN] 正式库大小发生变化: %s → %s（本套件不应写入正式库！）"
              % (before_size, size))
        return False
    return True


__all__ = ["LIVE_DB", "EXIT_PASS", "EXIT_FAIL", "EXIT_SKIP", "skip_exit",
           "resolve_source_db", "copy_to_temp", "close_pooled_connections",
           "assert_live_db_intact", "candidate_sources"]
