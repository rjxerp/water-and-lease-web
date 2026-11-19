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
    from test_support import resolve_source_db, copy_to_temp, live_db_path
    src = resolve_source_db()          # 返回可用源库路径；None 表示应跳过
    if not src:
        sys.exit(0)
    tmp = copy_to_temp(src, "mycase.db")   # 拿到隔离副本
"""
import os
import shutil
import sqlite3
import tempfile

BASE = os.path.dirname(os.path.abspath(__file__))
PROJECT = os.path.dirname(BASE)
DATA_DIR = os.path.join(PROJECT, "Data")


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
    for sub in ("backup", "auto_backup"):
        d = os.path.join(PROJECT, sub)
        if os.path.isdir(d):
            files = sorted((f for f in os.listdir(d) if _is_db_like(f)), reverse=True)
            out.extend(os.path.join(d, f) for f in files)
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


__all__ = ["LIVE_DB", "live_db_path", "resolve_source_db", "copy_to_temp",
           "close_pooled_connections", "assert_live_db_intact", "candidate_sources"]
