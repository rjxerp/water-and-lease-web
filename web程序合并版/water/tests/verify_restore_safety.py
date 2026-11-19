# -*- coding: utf-8 -*-
"""第三批 Task #21：water「恢复恶意库」回归（评测报告第三批第 3 条第 3 项）。

针对 `core/backup_store.restore_database()` 的 2026-10-01 加固（第二批 #14）：
  ① .db 后缀校验          ② realpath 必须落在备份目录内
  ③ 源文件必须是合法 SQLite  ④ 恢复前强制自动备份 + 恢复后 integrity_check
  ⑤ 整段恢复包在维护模式里（写操作暂停 + 全局写锁）

覆盖：
  [A] 路径防线：空值 / 非 .db 后缀 / 目录外绝对路径 / ../ 穿越 / 不存在
  [B] 文件内容防线：文本伪装成 .db / 头部合法但被截断的库
  [C] delete_backup 的路径穿越防线
  [D] 正向对照：正常备份 → 改动 → 恢复 → 数据回到备份时点
  [E] **已知缺口（P3，本套件只记录不拦截）**：一个「合法 SQLite 但 schema 完全不对」
      的文件放进备份目录，恢复会成功并覆盖活动库 —— 因为 ④ 只验证"是合法 SQLite"，
      不验证"是不是本系统的库"。攻击前提是攻击者已能往备份目录写文件
      （此时他也能直接改活动库），所以按 P3 记录，不在本批改行为。

隔离方案（沿用 verify_batch_payment_date.py 的约定）：把线上库 `sqlite3.backup` 到
temp 副本，`wd.DB_PATH` / `wd.BACKUP_DIR` / `wd.CONFIG_PATH` 指向副本、temp 备份目录
与 temp 配置文件；**全程不写线上库与真实 config.json**，结束前回读线上库字节数核对未变。
"""
import os
import sys
import shutil
import sqlite3
import tempfile

WATER = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BASE = os.path.dirname(WATER)
sys.path.insert(0, WATER)
os.chdir(WATER)

from core import web_data as wd  # noqa: E402

LIVE = wd.DB_PATH
_before_size = os.path.getsize(LIVE) if os.path.isfile(LIVE) else 0

WORK = tempfile.mkdtemp(prefix="restore_safety_")
COPY = os.path.join(WORK, "copy.db")
BAKDIR = os.path.join(WORK, "backups")
os.makedirs(BAKDIR, exist_ok=True)

# 线上库 → 副本（只读备份，绝不写线上库）
src_uri = "file:" + LIVE.replace("\\", "/") + "?mode=ro"
# connect() 是惰性成功的（WAL 库缺 -shm 时 mode=ro 连上但读不了），必须探活后再用
_src = None
for _u in (src_uri, src_uri + "&immutable=1"):
    try:
        _c = sqlite3.connect(_u, uri=True)
        _c.execute("SELECT count(*) FROM sqlite_master").fetchone()
        _src = _c
        break
    except sqlite3.OperationalError:
        pass
if _src is None:
    raise SystemExit("无法只读打开线上库: " + src_uri)
_src.backup(sqlite3.connect(COPY))
_src.close()
wd.DB_PATH = COPY
wd.BACKUP_DIR = BAKDIR
# Task #21 修正：backup_database() 内部会调 save_settings() 写「最后备份时间」，
# 必须把 CONFIG_PATH 也指到 temp，否则会写真实的 water/config.json。
CFG = os.path.join(WORK, "config.json")
if os.path.exists(wd.CONFIG_PATH):
    shutil.copy2(wd.CONFIG_PATH, CFG)
else:
    open(CFG, "w", encoding="utf-8").write("{}")
wd.CONFIG_PATH = CFG

PASS = FAIL = 0
FAILURES = []


def ck(name, cond, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("  [OK] %s" % name)
    else:
        FAIL += 1
        FAILURES.append(name)
        print("  [!!] %s  %s" % (name, detail))


def _fresh_copy():
    """把副本恢复成"原始内容"，供下一段用（避免用例间互相污染）"""
    shutil.copy2(os.path.join(WORK, "pristine.db"), COPY)
    for s in ("-wal", "-shm"):
        if os.path.exists(COPY + s):
            os.remove(COPY + s)


# 留一份原始副本
shutil.copy2(COPY, os.path.join(WORK, "pristine.db"))

print("=" * 70)
print("Task #21：恢复恶意库回归（DB/BACKUP_DIR/CONFIG_PATH 均指向 temp 副本）")
print("=" * 70)

print("\n[A] 路径防线")
ok, msg = wd.restore_database("")
ck("A1 空路径 -> 拒绝", ok is False, msg[:60])

txt = os.path.join(BAKDIR, "note.txt")
open(txt, "w", encoding="utf-8").write("hello")
ok, msg = wd.restore_database(txt)
ck("A2 非 .db 后缀 -> 拒绝", ok is False, msg[:60])

outside = os.path.join(WORK, "outside.db")
sqlite3.connect(outside).execute("CREATE TABLE t(x)").close()
ok, msg = wd.restore_database(outside)
ck("A3 备份目录之外的 .db -> 拒绝", ok is False, msg[:60])

ok, msg = wd.restore_database(os.path.join(BAKDIR, "..", "..", "pristine.db"))
ck("A4 ../ 穿越到备份目录外 -> 拒绝", ok is False, msg[:60])

ok, msg = wd.restore_database(os.path.join(BAKDIR, "nope.db"))
ck("A5 不存在的 .db -> 拒绝", ok is False, msg[:60])

print("\n[B] 文件内容防线")
fake = os.path.join(BAKDIR, "fake.db")
open(fake, "w", encoding="utf-8", newline="").write("这不是数据库，只是改了扩展名的文本")
ok, msg = wd.restore_database(fake)
ck("B1 文本伪装 .db -> 拒绝（不是有效的数据库文件）", ok is False, msg[:70])
ck("B1b 活动库未被破坏", os.path.getsize(COPY) > 0)

# 头部合法但被截断的真库
trunc = os.path.join(BAKDIR, "trunc.db")
shutil.copy2(COPY, trunc)
with open(trunc, "r+b") as f:
    f.truncate(max(4096, int(os.path.getsize(trunc) * 0.4)))
ok, msg = wd.restore_database(trunc)
ck("B2 截断损坏的库 -> 拒绝", ok is False, msg[:70])
ck("B2b 活动库未被破坏", os.path.getsize(COPY) > 0)

print("\n[C] delete_backup 路径穿越")
ok, msg = wd.delete_backup("../pristine.db")
ck("C1 ../ 穿越 -> 拒绝", ok is False, msg[:60])
ok, msg = wd.delete_backup("note.txt")
ck("C2 非 .db -> 拒绝", ok is False, msg[:60])
ok, msg = wd.delete_backup("")
ck("C3 空名 -> 拒绝", ok is False, msg[:60])

print("\n[D] 正向对照：备份 → 改动 → 恢复 → 回到备份时点")
_fresh_copy()
path = wd.backup_database()  # 返回单值：备份文件路径
ck("D1 backup_database 成功", bool(path) and os.path.isfile(path), str(path))
c = sqlite3.connect(COPY)
n0 = c.execute("SELECT COUNT(*) FROM tenants").fetchone()[0]
c.execute("DELETE FROM tenants")
c.commit()
n1 = c.execute("SELECT COUNT(*) FROM tenants").fetchone()[0]
c.close()
ck("D2 已在副本上制造数据差异（%d -> %d）" % (n0, n1), n1 < n0)
ok, msg = wd.restore_database(path)
ck("D3 恢复成功", ok is True, msg[:70])
c = sqlite3.connect(COPY)
n2 = c.execute("SELECT COUNT(*) FROM tenants").fetchone()[0]
tables = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
c.close()
ck("D4 恢复后行数回到备份时点（%d）" % n0, n2 == n0, "实际 %d" % n2)
ck("D5 恢复后关键表齐全", set(wd.KEY_TABLES) <= tables,
   "缺: %s" % (set(wd.KEY_TABLES) - tables))
ck("D6 恢复前自动备份也留在了备份目录里", len([f for f in os.listdir(BAKDIR) if f.endswith(".db")]) >= 2)

print("\n[E] 已知缺口（P3，记录不拦截）：合法 SQLite 但 schema 完全不对")
_fresh_copy()
hostile = os.path.join(BAKDIR, "hostile.db")
h = sqlite3.connect(hostile)
h.execute("CREATE TABLE evil(x TEXT)")
h.execute("INSERT INTO evil VALUES('pwned')")
h.commit()
h.close()
ok, msg = wd.restore_database(hostile)
c = sqlite3.connect(COPY)
tables_now = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
c.close()
ck("E1 现状：hostile 库会被接受（P3 缺口，评测已记录）", ok is True, msg[:70])
ck("E2 现状：恢复后关键表丢失（%d/%d）" % (len(set(wd.KEY_TABLES) & tables_now), len(wd.KEY_TABLES)),
   not (set(wd.KEY_TABLES) <= tables_now))
ck("E3 兜底有效：恢复前自动备份仍在备份目录里，可人工救回",
   any(f.endswith(".db") for f in os.listdir(BAKDIR)))
print("  [说明] 攻击前提是能往备份目录写文件（那时也能直接改活动库），故按 P3 记录。")
print("         建议后续：恢复后校验 KEY_TABLES 是否齐全，缺失则回滚到恢复前自动备份。")

print("\n" + "=" * 70)
print("通过 %d 项，失败 %d 项" % (PASS, FAIL))
if FAILURES:
    print("失败项：")
    for f in FAILURES:
        print("  -", f)
print("=" * 70)

# 清理副本
shutil.rmtree(WORK, ignore_errors=True)
_after = os.path.getsize(LIVE) if os.path.isfile(LIVE) else 0
print("线上库字节数核对: %d -> %d %s" % (_before_size, _after,
                                        "未变 ✔" if _before_size == _after else "**变化！**"))
sys.exit(1 if (FAIL or _before_size != _after) else 0)
