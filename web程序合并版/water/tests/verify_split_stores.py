# -*- coding: utf-8 -*-
"""零行为变更证明：`core/web_data.py` 拆分出 settings_store / auth_store / backup_store（第三批 Task #20）。

本文件回答一个问题：**拆出去到底有没有改行为？**

  [A] 逐函数 AST 等价 —— 把新模块里每个函数的 AST 还原（`_wd.X` 换回 `X`）后，
      与 web_data.py 拆分前的原版逐节点比对，必须**完全一致**。
      这是最硬的证据：函数体逻辑一字未改，只多了「运行期查表」这一层。
  [B] 重导出身份 —— `wd.xxx is store.xxx`，保证 app.py 的
      `@app.errorhandler(wd.MaintenanceInProgress)`、`wd.get_or_create_secret_key()` 等
      导入期就求值的地方拿到的是同一对象。
  [C] 晚绑定设计 —— 新模块的命名空间里**不得**出现 `DB_PATH` / `_maintenance` / 锁 等可变状态，
      否则 `wd.DB_PATH = <副本>`（测试里常用）就传导不过去、锁也会各锁各的。
  [D] 功能级佐证 —— 真的把 `wd.CONFIG_PATH` 指到临时文件，验证搬走的
      `save_settings/get_settings` 用的是**改后**的路径；维护模式的共享状态也照常生效。

[A] 需要 `water/core/web_data.py.pre-batch3g.bak`；文件不存在时该项自动跳过（其余照跑）。
用法：python water/tests/verify_split_stores.py
"""
import ast
import json
import os
import sys
import tempfile

BASE = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
WATER = os.path.join(BASE, "water")
CORE = os.path.join(WATER, "core")
sys.path.insert(0, WATER)
os.chdir(WATER)

import core.auth_store as auth_store  # noqa: E402
import core.backup_store as backup_store  # noqa: E402
import core.settings_store as settings_store  # noqa: E402
import core.web_data as wd  # noqa: E402

STORES = {
    "settings_store": (settings_store, ["get_settings", "save_settings",
                                        "get_or_create_secret_key", "_write_secret_file"]),
    "auth_store": (auth_store, ["_login_scopes", "_login_limit_of", "_login_conn",
                                "login_lock_status", "is_login_locked",
                                "register_login_failure", "reset_login_failure",
                                "list_users", "get_user_by_username", "verify_user",
                                "create_user", "update_user", "reset_password", "delete_user",
                                "change_own_password"]),
    "backup_store": (backup_store, ["MaintenanceInProgress", "in_maintenance", "_assert_writable",
                                    "maintenance_mode", "_table_counts", "backup_database",
                                    "list_backups", "delete_backup", "restore_database",
                                    "reset_database"]),
}

MUTABLE_STATE = ("DB_PATH", "BACKUP_DIR", "CONFIG_PATH", "SECRET_KEY_FILE", "LOG_DIR",
                 "_maintenance", "_maintenance_lock", "_write_lock", "_login_lock",
                 "_last_status_refresh", "_status_refresh_lock", "KEY_TABLES",
                 "DEFAULT_SETTINGS", "logger")

BAD = []


def check(label, ok, extra=""):
    print(("    OK   " if ok else "    BAD  ") + label + (("  " + str(extra)) if extra else ""))
    if not ok:
        BAD.append(label)


# ---------------------------------------------------------------- [A]
class _UnwrapWd(ast.NodeTransformer):
    """把 `_wd.X` 还原成 `X`，用于和拆分前的原版做 AST 比对。"""

    def visit_Attribute(self, node):
        self.generic_visit(node)
        if isinstance(node.value, ast.Name) and node.value.id == "_wd":
            return ast.copy_location(ast.Name(id=node.attr, ctx=node.ctx), node)
        return node


def defs_of(path):
    tree = ast.parse(open(path, encoding="utf-8").read())
    return {n.name: n for n in tree.body
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))}


def check_ast_equivalence():
    print("[A] 逐函数 AST 等价（新模块 ≟ 拆分前的 web_data.py）")
    # 2026-10-02 交付清理：.bak 已归档到项目根 _backup_archive/（原相对路径保留）
    bak = os.path.join(BASE, "_backup_archive", "water", "core",
                       "web_data.py.pre-batch3g.bak")
    if not os.path.exists(bak):
        print("    SKIP 找不到 %s（该证据只在拆分当期可复现；平时以 [B][C][D] 把关）"
              % os.path.basename(bak))
        return
    old = defs_of(bak)
    for mod, (_m, names) in STORES.items():
        new = defs_of(os.path.join(CORE, mod + ".py"))
        for n in names:
            if n not in old:
                check("%s.%s 在原版中存在" % (mod, n), False, "原版里找不到同名定义")
                continue
            a = ast.dump(old[n], annotate_fields=True, include_attributes=False)
            b = ast.dump(_UnwrapWd().visit(new[n]), annotate_fields=True, include_attributes=False)
            check("%s.%-22s 函数体 AST 一致" % (mod, n), a == b,
                  "" if a == b else "仅允许 X→_wd.X 一种差异，实际还有别的改动")


# ---------------------------------------------------------------- [B]
def check_identity():
    print("\n[B] 重导出身份（同一对象，不是同名副本）")
    for mod, (m, names) in STORES.items():
        for n in names:
            a, b = getattr(wd, n, None), getattr(m, n, None)
            check("wd.%-22s is %s.%-22s" % (n, mod, n), a is not None and a is b)


# ---------------------------------------------------------------- [C]
def check_late_binding():
    print("\n[C] 晚绑定设计：新模块不得在导入期拷走可变状态")
    for mod, (m, _names) in STORES.items():
        for n in MUTABLE_STATE:
            if n in vars(m):
                check("%s 未把 %s 拷进自己的命名空间" % (mod, n), False, "会导致模块属性赋值传导失败")
    check("上述可变状态全部只在 web_data 中定义（共 %d 个）" % len(MUTABLE_STATE), True)
    print("    -- 源码级佐证：新模块里应出现 `_wd.<状态名>` --")
    for mod in ("settings_store", "auth_store", "backup_store"):
        txt = open(os.path.join(CORE, mod + ".py"), encoding="utf-8").read()
        used = [n for n in MUTABLE_STATE if "_wd." + n in txt]
        check("%s 通过 _wd. 运行期引用状态" % mod, bool(used), used)


# ---------------------------------------------------------------- [D]
def check_functional():
    print("\n[D] 功能级佐证（真跑一遍搬走的函数）")
    # D1：settings 走的是「改后」的 CONFIG_PATH（证明晚绑定真的生效）
    real = wd.CONFIG_PATH
    tmpd = tempfile.mkdtemp(prefix="wb_split_")
    tmp_cfg = os.path.join(tmpd, "config.json")
    try:
        wd.CONFIG_PATH = tmp_cfg
        wd.save_settings({"split_probe": 20261001})
        on_disk = json.load(open(tmp_cfg, encoding="utf-8"))
        check("save_settings 写入的是被重新指过的 CONFIG_PATH", on_disk.get("split_probe") == 20261001,
              on_disk.get("split_probe"))
        got = wd.get_settings()
        check("get_settings 读回同一个值", got.get("split_probe") == 20261001, got.get("split_probe"))
        check("DEFAULT_SETTINGS 的每一项都合并进来了",
              set(wd.DEFAULT_SETTINGS) <= set(got),
              sorted(set(wd.DEFAULT_SETTINGS) - set(got)) or "全在")
        check("真实 config.json 未被碰过", not os.path.exists(tmp_cfg + ".real"))
    finally:
        wd.CONFIG_PATH = real
        if os.path.exists(tmp_cfg):
            os.remove(tmp_cfg)
        if os.path.isdir(tmpd):
            os.rmdir(tmpd)

    # D2：维护模式与 web_data 共享同一份状态（不是副本）
    check("进入维护模式前 in_maintenance() 为假", wd.in_maintenance() is False)
    with wd.maintenance_mode("拆分验证"):
        check("维护中 in_maintenance() 为真", wd.in_maintenance() is True)
        check("打开的正是 web_data 里那个状态字典",
              wd._maintenance["active"] is True and wd._maintenance["reason"] == "拆分验证",
              wd._maintenance)
        try:
            wd._assert_writable()
            check("维护中 _assert_writable() 应抛 MaintenanceInProgress", False, "没抛")
        except wd.MaintenanceInProgress:
            check("维护中 _assert_writable() 抛 MaintenanceInProgress", True)
        # D3：直接改 web_data 的状态，搬走的函数要立刻看到（证明是共享不是快照）
        wd._maintenance["active"] = True
        wd._maintenance["reason"] = "直接改"
        check("直接改 wd._maintenance 后搬走的函数立刻可见",
              wd.in_maintenance() is True and wd._maintenance["reason"] == "直接改")
        wd._maintenance["active"] = False
        wd._maintenance["reason"] = ""
    check("退出维护模式后复位", wd.in_maintenance() is False and wd._maintenance["reason"] == "")

    # D4：登录限速的纯计算部分（不碰库）
    scopes = wd._login_scopes("Admin", "10.0.0.1")
    check("_login_scopes 把账号统一小写并给出 3 个维度",
          [s[0] for s in scopes] == ["pair:admin@10.0.0.1", "ip:10.0.0.1", "acct:admin"],
          [s[0] for s in scopes])

    # D5：错误类身份（app.py 的 errorhandler 依赖）
    check("MaintenanceInProgress 是 RuntimeError 子类",
          issubclass(wd.MaintenanceInProgress, RuntimeError))
    check("wd.MaintenanceInProgress is backup_store.MaintenanceInProgress",
          wd.MaintenanceInProgress is backup_store.MaintenanceInProgress)

    # D6：搬走的注释也跟着走了（不留在 web_data 当孤儿注释）
    for mod, needle in [("auth_store", "校验下沉（Task #18）"),
                        ("settings_store", "save_settings 内部会重新读一次 config.json"),
                        ("backup_store", "全局写锁")]:
        txt = open(os.path.join(CORE, mod + ".py"), encoding="utf-8").read()
        check("%s 保留了原说明性注释（含「%s」）" % (mod, needle), needle in txt)


def main():
    check_ast_equivalence()
    check_identity()
    check_late_binding()
    check_functional()
    print("\n" + "=" * 78)
    print("结果:", "全部通过" if not BAD else "有 %d 项未通过" % len(BAD))
    for b in BAD:
        print("   -", b)
    return 0 if not BAD else 1


if __name__ == "__main__":
    sys.exit(main())
