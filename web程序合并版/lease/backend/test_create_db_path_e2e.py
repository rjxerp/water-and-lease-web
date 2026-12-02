# -*- coding: utf-8 -*-
r"""「创建数据库」路径策略 + 账号延续 端到端验收（2026-09-18）

背景：修复两处缺陷
  1) 旧版把「新库只能建在 PROJECT_DIR 内」写死。多副本部署下 PROJECT_DIR 只是
     服务自己那一份，用户想建到另一份副本或 D:\ 备份盘会被无差别拒绝；
  2) 建库后自动切库，而新库只有默认 admin（id=1、默认哈希），当前登录账号的
     id 与密码哈希都对不上 → auth.get_current_user 抛 401，用户被强制登出，
     旧 token 失效后连切回原库都做不到。

本脚本打真实 HTTP（免代理），覆盖：
  A. 位置策略：兄弟副本目录 / 自身副本 / D:\ 普通目录 → 200
                C:\Windows、C:\ProgramData、C:\ 根 → 400
                UNC 网络路径 → 400
                已存在文件 → 400 且不覆盖
  B. 账号延续：建库后同一 token 仍可用（非 401）；新库账号 id 与原库一致；
                密码哈希逐字节相同（保证 pwd 签名不误判「密码已变更」）

⚠️ 安全设计：脚本只在结尾切换一次并立刻切回；所有断言（含路径策略）都通过
   「实际建库 + 自动切回」的成对调用完成，不会把会话留在测试库上。
   为防前次失败遗留，脚本启动时先做一次自愈：若当前库不是正式库则先切回。

用法：D:/Python310/python.exe backend/test_create_db_path_e2e.py
前置：8000 端口服务已启动。
"""
import json
import os
import sqlite3
import sys
import urllib.error
import urllib.request

BASE = "http://127.0.0.1:8000"
HERE = os.path.dirname(os.path.abspath(__file__))
PROJECT = os.path.dirname(HERE)
SIBLING = os.path.join(os.path.dirname(PROJECT), "租赁合同管理系统_Web_v2.3.2-20260915-2330")
# 2026-12-02 P1：正式库路径不再硬编码不存在的文件名，统一走 test_support 动态定位。
# 旧值 'ZHMY_Contract_SQLite_2026.db' 磁盘上不存在 → 切库/账号延续断言全部失效。
if HERE not in sys.path:
    sys.path.insert(0, HERE)
from test_support import LIVE_DB  # noqa: E402
if not os.path.isfile(LIVE_DB) or os.path.getsize(LIVE_DB) <= 0:
    print("  [SKIP] 正式库不存在或为 0 字节，无法执行建库路径 E2E: %s" % LIVE_DB)
    sys.exit(5)  # EXIT_SKIP：需 8000 端口服务 + 有效正式库，前置不满足则跳过

_passed = 0
_failed = []
_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def check(name, cond, extra=""):
    global _passed
    if cond:
        _passed += 1
        print(f"  [PASS] {name}")
    else:
        _failed.append(name)
        print(f"  [FAIL] {name}  {extra}")


def req(method, path, body=None, token=None):
    headers = {"Content-Type": "application/json"}
    data = json.dumps(body).encode("utf-8") if body is not None else None
    if token:
        headers["Authorization"] = "Bearer " + token
    r = urllib.request.Request(BASE + path, data=data, headers=headers, method=method)
    try:
        with _opener.open(r, timeout=30) as resp:
            raw = resp.read().decode("utf-8", "replace")
            return resp.status, (json.loads(raw) if raw.strip() else {})
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", "replace")
        try:
            return e.code, json.loads(raw)
        except Exception:
            return e.code, {"raw": raw}
    except Exception as e:
        return 0, {"raw": str(e)}


def rm_db(path):
    """删库三件套：跨平台安全删除。
    2026-12-02 P1：优先 os.remove（纯 cmd/PowerShell 环境也可用），
    仅当 os.remove 失败时回退外部 rm（沙箱会把 unlink 转 trash 的场景）。
    """
    import subprocess
    for suf in ("", "-wal", "-shm"):
        f = path + suf
        if not os.path.exists(f):
            continue
        try:
            os.remove(f)
        except OSError:
            subprocess.run(["rm", "-f", f], capture_output=True)


def users_of(db_path):
    c = sqlite3.connect(db_path)
    try:
        return c.execute("SELECT id, username, password, role FROM users ORDER BY id").fetchall()
    finally:
        c.close()


def create_db(token, target):
    """建库（会自动切到 target）"""
    rm_db(target)
    return req("POST", "/api/settings/create-database", {"db_path": target}, token)


def switch_back(token):
    return req("POST", "/api/settings/switch-database", {"db_path": LIVE_DB}, token)


def main():
    print("=" * 70)
    print("创建数据库 · 路径策略与账号延续 E2E")
    print("=" * 70)
    print(f"服务项目目录: {PROJECT}")

    # Task #21：本用例需要 8000 端口在线服务；服务未启动时明确跳过而非报错退出
    import socket
    try:
        socket.create_connection(("127.0.0.1", 8000), timeout=2).close()
    except OSError:
        print("  [SKIP] 8000 端口服务未启动，本 E2E 用例跳过（启动 lease 后再跑）")
        return 0

    # ---------- 登录 ----------
    st, pl = req("POST", "/api/auth/login", {"username": "admin", "password": "admin"})
    token = pl.get("token")
    if not token:
        print(f"!! 登录失败: {st} {pl}")
        return 2
    print("\n[0] admin 登录成功")

    # ---------- 自愈：若上次残留在新库，先切回 ----------
    st, pl = req("GET", "/api/settings/backup-settings", token=token)
    cur = pl.get("db_path") or ""
    if cur and os.path.abspath(cur) != os.path.abspath(LIVE_DB):
        print(f"    检测到当前库不在正式库（{cur}），先切回")
        switch_back(token)
        st, pl = req("POST", "/api/auth/login", {"username": "admin", "password": "admin"})
        token = pl.get("token")
        if not token:
            print("!! 自愈后重新登录失败，终止")
            return 2
    print(f"    正式库: {LIVE_DB}")

    src_users = users_of(LIVE_DB)
    src_map = {r[1]: r for r in src_users}
    print(f"    正式库账号: {[(r[0], r[1], r[3]) for r in src_users]}")

    created = []

    # ================= A. 位置策略 =================
    print("\n[A1] 兄弟副本目录 → 应放行")
    if os.path.isdir(SIBLING):
        t = os.path.join(SIBLING, "Data", "e2e_sib.db")
        st, pl = create_db(token, t)
        check("兄弟副本目录建库 200", st == 200, f"实际 {st} {str(pl)[:140]}")
        if st == 200:
            created.append(t)
            switch_back(token)
    else:
        print(f"    (跳过，目录不存在: {SIBLING})")

    print("\n[A2] 服务自身副本 Data 下 → 应放行")
    t_same = os.path.join(PROJECT, "Data", "e2e_same.db")
    st, pl = create_db(token, t_same)
    check("本副本 Data 下建库 200", st == 200, f"实际 {st} {str(pl)[:140]}")
    if st == 200:
        created.append(t_same)

    # ================= B. 账号延续（关键回归）=================
    print("\n[B] 建库切换后，原 token 是否仍有效（账号已带入新库，id/hash 均一致）")
    st, pl = req("GET", "/api/contracts", token=token)
    check("原 token 未 401", st != 401, f"实际 {st} {str(pl)[:120]}")
    check("合同列表可访问 200", st == 200, f"实际 {st} {str(pl)[:120]}")
    detail = str(pl.get("detail", "")) if isinstance(pl, dict) else ""
    check("无「密码已变更」误报", "密码已变更" not in detail, detail)
    check("无「账号不存在」误报", "账号不存在" not in detail, detail)

    if st == 200:
        data = pl.get("data") if isinstance(pl, dict) else None
        n = len(data) if isinstance(data, list) else pl.get("total")
        check("新库合同数为 0（确为新库）", n == 0, f"实际 {n}")

    # 新库账号 id / hash 必须与原库逐字节一致
    if os.path.exists(t_same):
        got = {r[1]: r for r in users_of(t_same)}
        same_ids = all(got.get(u) and got[u][0] == src_map[u][0] for u in src_map)
        same_pwd = all(got.get(u) and got[u][2] == src_map[u][2] for u in src_map)
        check("新库账号 id 与原库一致", same_ids,
              f"新={[(r[0], r[1]) for r in got.values()]} 原={[(r[0], r[1]) for r in src_map.values()]}")
        check("新库密码哈希逐字节一致（pwd 签名不误判）", same_pwd)
        check("新库账号数与原库一致", len(got) == len(src_map), f"新 {len(got)} / 原 {len(src_map)}")
        print(f"    新库账号: {[(r[0], r[1], r[3]) for r in got.values()]}")

    # ================= A3. D:\ 普通目录 =================
    print("\n[A3] D:\\ 普通目录 → 应放行")
    if os.path.isdir("D:/"):
        os.makedirs("D:/LeaseDbE2E", exist_ok=True)
        t_d = "D:/LeaseDbE2E/e2e_d.db"
        st, pl = create_db(token, t_d)
        check("D 盘普通目录建库 200", st == 200, f"实际 {st} {str(pl)[:140]}")
        if st == 200:
            created.append(t_d)
            switch_back(token)
    else:
        print("    (跳过，D 盘不可用)")

    # ================= A4. 系统目录拒绝 =================
    print("\n[A4] 系统目录 → 应拒绝 400")
    for bad, label in [
        (r"C:\Windows\System32\e2e_bad.db", "C:\\Windows\\System32"),
        (r"C:\ProgramData\e2e_bad.db", "C:\\ProgramData"),
        (r"C:\e2e_bad.db", "C:\\ 根目录"),
    ]:
        st, pl = req("POST", "/api/settings/create-database", {"db_path": bad}, token)
        d = pl.get("detail", pl) if isinstance(pl, dict) else pl
        check(f"{label} 被拒绝 400", st == 400, f"实际 {st} {d}")
        check(f"{label} 未落盘", not os.path.exists(bad))

    print("\n[A5] UNC 网络路径 → 应拒绝 400")
    st, pl = req("POST", "/api/settings/create-database",
                 {"db_path": r"\\server\share\e2e_unc.db"}, token)
    check("UNC 路径被拒绝 400", st == 400, f"实际 {st} {pl}")

    print("\n[A6] 已存在文件 → 应拒绝 400 且不覆盖")
    if created:
        rm_db(created[0]) if False else None
        # created[0] 已存在（前面刚建过）
        st, pl = req("POST", "/api/settings/create-database", {"db_path": created[0]}, token)
        d = pl.get("detail", pl) if isinstance(pl, dict) else pl
        check("已存在文件被拒绝 400", st == 400, f"实际 {st} {d}")
        check("提示含「已存在」", "已存在" in str(d), f"实际 {d}")

    # ================= 收尾 =================
    print("\n[Z] 收尾：切回正式库 + 清理测试文件")
    st, pl = switch_back(token)
    check("切回正式库 200", st == 200, f"实际 {st} {pl}")

    st, pl = req("GET", "/api/contracts", token=token)
    n = None
    if st == 200:
        data = pl.get("data") if isinstance(pl, dict) else None
        n = len(data) if isinstance(data, list) else pl.get("total")
    check("正式库可访问且合同数 > 0", st == 200 and (n or 0) > 0, f"实际 {st} n={n}")
    print(f"    正式库合同数: {n}")

    st, pl = req("GET", "/api/settings/backup-settings", token=token)
    check("config 已指回正式库",
          os.path.abspath(pl.get("db_path") or "") == os.path.abspath(LIVE_DB),
          f"实际 {pl.get('db_path')}")

    for t in created:
        rm_db(t)
    try:
        os.rmdir("D:/LeaseDbE2E")
    except Exception:
        # 测试脚本：清理失败不影响断言结果，无需处理。
        pass
    print("    已清理测试库文件")

    print("\n" + "=" * 70)
    print(f"结果: {_passed} PASS, {len(_failed)} FAIL")
    for f in _failed:
        print(f"  - FAIL: {f}")
    print("=" * 70)
    return 1 if _failed else 0


if __name__ == "__main__":
    sys.exit(main())
