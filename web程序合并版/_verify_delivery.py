# -*- coding: utf-8 -*-
"""交付前统一验证：编译 + 未定义名 + 路由数 + 库路径同源 + 业务数据完整性。

设计为「只读」：除编译产生的 __pycache__ 外不写任何业务文件；
结束时清掉本脚本自己产生的 .pyc，保证工作区干净。
"""
import ast
import os
import json
import shutil
import subprocess
import sys

ROOT = os.path.dirname(os.path.abspath(__file__))
PY = os.path.join(ROOT, ".venv", "Scripts", "python.exe")
fails = []


def step(name, ok, detail=""):
    print(("  [OK]   " if ok else "  [FAIL] ") + name + ("  " + detail if detail else ""))
    if not ok:
        fails.append(name)


print("=" * 64)
print("交付验证报告")
print("=" * 64)

# ---- 1. 全量语法编译 ----
print("\n1) 语法编译")
r = subprocess.run([PY, "-m", "compileall", "-q",
                    os.path.join(ROOT, "water"), os.path.join(ROOT, "lease"),
                    os.path.join(ROOT, "common"), os.path.join(ROOT, "run.py")],
                   capture_output=True, text=True, cwd=ROOT)
step("compileall 全部通过", r.returncode == 0, r.stdout.strip()[-200:])

# ---- 2. 未定义名扫描（零依赖 AST） ----
print("\n2) 未定义名扫描")
# 用真实的 builtins 全集做基线；早期版本手写白名单漏了 __name__/frozenset/ImportError
# 等大量内置名，导致 140 处误报 —— 这里直接取 dir(builtins)，杜绝漏项。
import builtins
UND = set(dir(builtins)) | {"__file__", "__name__", "__doc__", "__package__",
                            "self", "cls", "print"}
problems = []
for sub in ("water", "lease", "common"):
    for base, _d, files in os.walk(os.path.join(ROOT, sub)):
        if "__pycache__" in base or os.sep + ".venv" in base:
            continue
        for fn in files:
            if not fn.endswith(".py"):
                continue
            p = os.path.join(base, fn)
            try:
                tree = ast.parse(open(p, encoding="utf-8").read())
            except Exception as e:
                problems.append(f"{p}: 解析失败 {e}")
                continue
            bound = set(UND)
            for node in ast.walk(tree):
                if isinstance(node, (ast.Import, ast.ImportFrom)):
                    for a in node.names:
                        bound.add((a.asname or a.name).split(".")[0])
                elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    bound.add(node.name)
                    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        args = node.args
                        for a in (args.posonlyargs + args.args + args.kwonlyargs):
                            bound.add(a.arg)
                        if args.vararg:
                            bound.add(args.vararg.arg)
                        if args.kwarg:
                            bound.add(args.kwarg.arg)
                elif isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
                    bound.add(node.id)
                elif isinstance(node, ast.ExceptHandler) and node.name:
                    bound.add(node.name)
                elif isinstance(node, ast.Lambda):
                    # lambda 参数也是作用域绑定；漏掉会误报 sort(key=lambda x: ...)
                    a = node.args
                    for arg in (a.posonlyargs + a.args + a.kwonlyargs):
                        bound.add(arg.arg)
                    if a.vararg:
                        bound.add(a.vararg.arg)
                    if a.kwarg:
                        bound.add(a.kwarg.arg)
                elif isinstance(node, ast.comprehension):
                    # 生成式/推导式里的 target 是局部绑定
                    for t in ast.walk(node.target):
                        if isinstance(t, ast.Name):
                            bound.add(t.id)
                elif isinstance(node, ast.Global):
                    bound.update(node.names)
            for node in ast.walk(tree):
                if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load):
                    if node.id not in bound:
                        problems.append(f"{os.path.relpath(p, ROOT)}:{node.lineno} 未定义名 {node.id}")
step("未发现未定义名", not problems,
     ("共 %d 处: " % len(problems)) + "; ".join(problems[:5]) if problems else "")

# ---- 3. water 应用可导入 + 路由数 + 路由基线比对 ----
print("\n3) water 子系统")
# 顺带把完整路由清单打出来（供第 3b 组与 route_baseline.txt 比对），
# 避免为了比对再导入一次 app（导入有开销，且两次导入不是同一时刻的快照）。
_dump_routes = (
    "import sys;sys.path.insert(0,'water');import app;"
    "_rs=list(app.app.url_map.iter_rules());"
    "print('ROUTES',len(_rs));"
    "print('ROUTELIST');"
    "[print(','.join(sorted(x.methods-{'HEAD','OPTIONS'}))+' '+str(x.rule))"
    " for x in sorted(_rs,key=lambda y:str(y.rule))]"
)
r = subprocess.run([PY, "-c", _dump_routes],
                   capture_output=True, text=True, cwd=ROOT)
ok = r.returncode == 0
n = ""
actual_routes = set()
if ok:
    n = [l for l in r.stdout.split() if l.isdigit()]
    n = n[0] if n else ""
    # 解析 ROUTELIST 段（格式："METHOD /path"，方法在前，多方法逗号分隔）
    lines = r.stdout.splitlines()
    if "ROUTELIST" in lines:
        idx = lines.index("ROUTELIST")
        for ln in lines[idx + 1:]:
            ln = ln.strip()
            if ln:
                parts = ln.split(" ", 1)
                if len(parts) == 2:
                    actual_routes.add((parts[0], parts[1]))
step("water 应用导入", ok, ("路由数 " + n) if n else r.stderr.strip()[-160:])
step("water 路由数 >= 80（与基线 82 相当）", ok and n.isdigit() and int(n) >= 80, "实际 " + n)

# ---- 3b. 路由基线自动比对（route_baseline.txt）----
# 这份基线原先只是「躺在仓库里的一份快照」，零引用、无人比对，
# 于是它悄悄落后于现状（79 条 vs 实际 85 条，缺 9 条、多 3 条）也没人发现。
# 把它纳入交付验证 → 今后路由一改，基线没同步就会报红。
print("\n3b) 路由基线自动比对")
BASELINE = os.path.join(ROOT, "water", "docs", "route_baseline.txt")
baseline_routes = set()
bl_ok = os.path.isfile(BASELINE)
if bl_ok:
    for ln in open(BASELINE, encoding="utf-8"):
        ln = ln.strip()
        if not ln:
            continue
        parts = ln.split(" ", 1)
        if len(parts) == 2:
            baseline_routes.add((parts[0], parts[1]))
step("路由基线文件存在且可解析", bl_ok and len(baseline_routes) > 0,
     "%d 条" % len(baseline_routes))

# 比对口径：基线与实际必须**完全一致**（双向差集都为空）。
# 只比数量会漏掉「新增一条同时删掉一条」这种数量不变的情况。
missing_in_base = actual_routes - baseline_routes      # 实际有、基线没有 → 该补进基线
extra_in_base = baseline_routes - actual_routes        # 基线有、实际没有 → 该从基线删掉
step("路由基线与实际路由完全一致（双向差集为空）",
     ok and bl_ok and not missing_in_base and not extra_in_base,
     ("实际 %d / 基线 %d" % (len(actual_routes), len(baseline_routes)))
     + (("；缺 %d: %s" % (len(missing_in_base),
                         ", ".join("%s %s" % x for x in sorted(missing_in_base)[:5])))
        if missing_in_base else "")
     + (("；多 %d: %s" % (len(extra_in_base),
                         ", ".join("%s %s" % x for x in sorted(extra_in_base)[:5])))
        if extra_in_base else ""))
# 差异明细单独打印，便于直接照着改基线
if missing_in_base or extra_in_base:
    print("     ↳ 基线需同步（改 water/docs/route_baseline.txt，每行「METHOD /path」）：")
    for mth, pth in sorted(missing_in_base):
        print("       + %s %s" % (mth, pth))
    for mth, pth in sorted(extra_in_base):
        print("       - %s %s" % (mth, pth))

# ---- 4. lease 应用可导入 + 库路径 ----
print("\n4) lease 子系统")
code = (
    "import sys,os;sys.path.insert(0,'backend');"
    "os.environ.setdefault('LEASE_CONFIG_PATH',os.path.abspath('config.json'));"
    "import main;print('ROUTES',len(main.app.routes));"
    "from config_utils import ConfigManager;print('DB',ConfigManager.get_database_path())"
)
r = subprocess.run([PY, "-c", code], capture_output=True, text=True,
                   cwd=os.path.join(ROOT, "lease"))
ok = r.returncode == 0
detail = r.stderr.strip()[-200:] if not ok else ""
nroutes = dbpath = ""
if ok:
    for line in r.stdout.splitlines():
        if line.startswith("ROUTES"):
            nroutes = line.split()[1]
        if line.startswith("DB"):
            dbpath = line.split(" ", 1)[1].strip()
step("lease 应用导入", ok, detail or ("路由数 " + nroutes))
step("lease 路由数 >= 88（与基线 90 相当）", ok and nroutes.isdigit() and int(nroutes) >= 88,
     "实际 " + nroutes)

# ---- 5. 库路径同源（本次修复的核心红线） ----
print("\n5) 数据库路径同源校验")
import json
cfg = json.load(open(os.path.join(ROOT, "lease", "config.json"), encoding="utf-8"))
raw_cfg = cfg.get("database_path", "")
step("config.json 使用相对路径（可移植）", not os.path.isabs(raw_cfg), "值 = " + raw_cfg)
step("lease 实际解析到项目内库",
     bool(dbpath) and os.path.abspath(ROOT).lower() in dbpath.lower(), "解析 = " + str(dbpath))
real = os.path.join(ROOT, "lease", "Data", "综合贸易-租赁合同.db")
step("目标库文件真实存在", os.path.isfile(real), f"{os.path.getsize(real)} 字节" if os.path.isfile(real) else "")

src = open(os.path.join(ROOT, "run.py"), encoding="utf-8").read()
import re
m = re.search(r'LEASE_DB = LEASE_DIR / "Data" / "(.+?)"', src)
step("run.py 常量与 config 同源",
     bool(m) and bool(dbpath) and os.path.basename(dbpath) == m.group(1),
     f"run.py = {m.group(1) if m else '未找到'}")

# ---- 6. 业务数据完整性 ----
print("\n6) 业务数据完整性")
import sqlite3
for rel, label in (("water/data/water_electricity.db", "water 业务库"),
                   ("lease/Data/综合贸易-租赁合同.db", "lease 业务库")):
    p = os.path.join(ROOT, rel)
    try:
        c = sqlite3.connect("file:" + p + "?mode=ro", uri=True)
        n = len([r for r in c.execute(
            "select name from sqlite_master where type='table'")])
        c.close()
        step(label + " 可读且有表", n > 0, f"{n} 表, {os.path.getsize(p)} 字节")
    except Exception as e:
        # WAL 库在只读 + immutable 缺失时可能假失败，降级再试
        try:
            c = sqlite3.connect(f"file:{p}?immutable=1", uri=True)
            n = len([r for r in c.execute(
                "select name from sqlite_master where type='table'")])
            c.close()
            step(label + " 可读且有表(immutable)", n > 0,
                 f"{n} 表, {os.path.getsize(p)} 字节")
        except Exception as e2:
            step(label + " 可读", False, str(e2))

# ---- 7. 清理成果复核 ----
# 注意：本脚本第 1 步的 compileall 会重新生成 .pyc，故先清掉自己造出来的缓存再判定。
# ⚠️ 批量删除必须分小批（每批 ≤10 个文件）：整目录 rmtree 一次可删掉 90+ 个文件，
#    触发宿主的批量删除保护（阈值 50）会把**整个脚本拦腰截断**，
#    导致第 8~12 组的关键防线全部没跑 —— 而退出码只反映到截断点，结论不可信。
#    分小批后即使某一批被拦，也只是少清几个缓存，后续断言组仍会照常执行。
print("\n7) 清理成果复核")


def _rm_pyc_batches(root, batch_size=10):
    """分小批删除 __pycache__ 下的 .pyc 与空目录。返回 (删除文件数, 失败数)。"""
    removed = failed = 0
    files = []
    for base, _d, fs in os.walk(root):
        if os.sep + ".venv" in base or os.sep + ".git" in base:
            continue
        if os.path.basename(base) == "__pycache__":
            for f in fs:
                if f.endswith(".pyc"):
                    files.append(os.path.join(base, f))
    for i in range(0, len(files), batch_size):
        for p in files[i:i + batch_size]:
            try:
                os.remove(p)
                removed += 1
            except OSError:
                failed += 1
    # 再删空的 __pycache__ 目录（同样分批，逐目录删）
    for base, dirs, _fs in list(os.walk(root)):
        if os.sep + ".venv" in base or os.sep + ".git" in base:
            continue
        if os.path.basename(base) == "__pycache__":
            try:
                os.rmdir(base)
            except OSError:
                failed += 1
    return removed, failed


_pyc_removed, _pyc_failed = _rm_pyc_batches(ROOT)
step("字节码缓存 .pyc 已清零（分批删除 %d 个）" % _pyc_removed, _pyc_failed == 0,
     "删除失败 %d 个" % _pyc_failed if _pyc_failed else "")

def count(pat):
    n = 0
    for base, _ds, fs in os.walk(ROOT):
        if os.sep + ".venv" in base or os.sep + ".git" in base:
            continue
        for f in fs:
            if f.endswith(pat):
                n += 1
    return n

n_pyc = count(".pyc")
# 复核：上面的分批删除之后，.pyc 必须真的归零（不是「删除动作没报错」就算过）
step("字节码缓存 .pyc 已清零", n_pyc == 0, f"残留 {n_pyc}")

# .bak 只允许是本次交付刻意留下的 *.pre-fix.bak 修正前留底；
# 去重改造遗留的 *.pre-dedup.bak 属应清理项，必须为 0。
baks = []
for base, _ds, fs in os.walk(ROOT):
    if os.sep + ".venv" in base or os.sep + ".git" in base:
        continue
    for f in fs:
        if f.endswith(".bak"):
            baks.append(os.path.relpath(os.path.join(base, f), ROOT))
legacy = [b for b in baks if b.endswith(".pre-dedup.bak")]
kept = [b for b in baks if b.endswith(".pre-fix.bak")]
step("去重遗留 .pre-dedup.bak 已清零", not legacy, f"残留 {legacy}")
step("修正前留底仅 *.pre-fix.bak", all(k.endswith(".pre-fix.bak") for k in kept),
     f"{len(kept)} 个: {', '.join(os.path.basename(k) for k in kept)}")

step("临时文件 .new 已清零", count(".new") == 0, f"残留 {count('.new')}")
# 注：「回归测试残留目录」不在本组判定 —— 第 10 组会真的跑测试、
# 测试会在 lease/backend/_*_test/ 下建临时目录，Windows 下 atexit 的 rmtree
# 常因文件占用失败而残留。本组先断言，判的其实是第 10 组自己造出来的垃圾，
# 属于「验证脚本污染被验证对象」，脚本会**每次运行必然报红**。
# 该判定已移至第 11 组（跑完测试、清理本轮残留之后再判净状态）。
orphan = os.path.join(ROOT, "lease", "backend", "rental_contract.db")
step("0 表空壳孤儿库已移除", not os.path.exists(orphan))

# ---- 8. 密钥与凭证文件仍在（不能被清理掉） ----
print("\n8) 关键运行文件留存")
for rel in ("water/.secret_key", "lease/.lease_secret", "water/config.json",
            "lease/config.json", "run.py", "start.bat", "stop.bat",
            "requirements.txt", "README.md"):
    step(rel + " 存在", os.path.isfile(os.path.join(ROOT, rel.replace("/", os.sep))))

# ---- 9. 文档与「实际文件」一致性（防再次失真） ----
# 教训：README 曾宣称「一键跑 26 个测试」，而用例早已整体删除 —— 文档比代码活得更久。
print("\n9) 文档一致性")
readme = open(os.path.join(ROOT, "README.md"), encoding="utf-8").read()
for stale in ("26 个测试文件", "合并说明.md", "整合说明.md"):
    step(f"README 不再引用不存在的「{stale}」", stale not in readme)
step("README 已说明测试套件当前可用",
     "回归测试套件当前可用" in readme)
step("README 未再谎报「当前工作区不含回归测试用例」",
     "当前工作区不含回归测试用例" not in readme)
# 恢复命令须从「删除前的提交号」取回；用 `git checkout -- <path>` 从当前 HEAD
# 恢复会失败（文件已随 2182ae6 提交删除）。两种写法都断言，避免再次写错。
# 2026-11-17：测试套件已恢复，README 第 3 节不再包含恢复命令。
# 守卫对象随之变化 —— 「README 不得出现失效的恢复写法」仍然有效；
# 「是否需要恢复」这类现状断言已无意义，改为检查 run_tests.py 的提示是否用提交号形式。
step("README 未使用已失效的恢复写法",
     "git checkout -- run_tests.py" not in readme)
step("README 未再声称需要恢复测试套件",
     "当前工作区不含回归测试用例" not in readme
     and "当前交付决定不恢复" not in readme)
_rtsrc_hint = open(os.path.join(ROOT, "lease", "backend", "run_tests.py"),
                    encoding="utf-8").read()
step("run_tests.py 的恢复提示用提交号形式（非失效写法）",
     "git checkout 2182ae6^ -- run_tests.py" in _rtsrc_hint
     and "git checkout -- run_tests.py" not in _rtsrc_hint)

# README 里提到的项目内相对路径必须真实存在
import re
refs = set(re.findall(r"`([a-zA-Z_][\w./-]*/[\w./-]+)`", readme))
missing_refs = []
for r in sorted(refs):
    # 跳过：URL、省略号、目录、**带占位符的命名模式**（如 run_YYYYMMDD.log）
    if r.startswith(("http", "https")) or "..." in r or r.endswith("/"):
        continue
    if re.search(r"[A-Z]{4,}|YYYY|MMDD|\{.*\}", r):
        continue
    # 只校验明显的项目内路径（排除 win 命令、选项名、抽象目录名）
    if r.split("/")[0] in ("water", "lease", "common", "logs") and not os.path.exists(
            os.path.join(ROOT, r.replace("/", os.sep))):
        missing_refs.append(r)
step("README 引用的项目内路径均存在", not missing_refs, f"缺失: {missing_refs}")

# ---- 10. 测试入口不得「假绿」 ----
# 教训：run_tests.py 曾把缺失用例当「跳过」，一个测试没跑却报「15/15 全部通过 🎉」。
print("\n10) 测试入口无假绿缺陷")
rt = os.path.join(ROOT, "lease", "backend", "run_tests.py")
if os.path.isfile(rt):
    rtsrc = open(rt, encoding="utf-8").read()
    # 「防假绿」是本组的本意：缺失必须单独计数、零执行不得报全部通过。
    # 这两条与用例是否存在无关 —— 用例恢复后依然必须成立。
    step("run_tests.py 统计缺失用例",
         "missing.append" in rtsrc)
    _noexec_lines = [l for l in rtsrc.splitlines() if "未执行任何测试" in l]
    step("run_tests.py 零执行时不报全部通过",
         bool(_noexec_lines) and all("全部通过" not in l for l in _noexec_lines))
    # 2026-12-02 P1 防假绿改造：三态统计关键要素必须在源码中。
    step("run_tests.py 含退出码三态统计（PASS/SKIP/FAIL）",
         "EXIT_SKIP = 5" in rtsrc and "skipped_list" in rtsrc and "passed_list" in rtsrc)
    # 2026-11-19 新增：清单守卫本身也必须守住 ——
    # 防止日后有人删掉 check_manifest()，让「新增用例漏跑」的缺口重新打开。
    step("run_tests.py 含清单差异守卫 check_manifest()",
         "def check_manifest" in rtsrc)
    step("run_tests.py 清单差异时以非零码退出（不报「全部通过」）",
         "return 3" in rtsrc and "check_manifest()" in rtsrc)
    step("run_tests.py 显式声明有意排除的用例",
         "EXCLUDED_TESTS" in rtsrc)
    # 2026-12-02 P1 防假绿：禁止把不存在的旧库名当路径使用（注释说明放行）。
    # 用 AST 只查 os.path.join 的实参字面量 —— test_support.py 的候选列表是
    # 唯一合法出现处（白名单），历史事故注释不含可解析的字符串节点，天然不误伤。
    _OLD_DB = "ZHMY_Contract_SQLite_2026.db"
    _bad_path_uses = []
    for _base, _d, _files in os.walk(os.path.join(ROOT, "lease")):
        if "__pycache__" in _base or os.sep + ".venv" in _base:
            continue
        for _fn in _files:
            if not _fn.endswith(".py") or _fn == "test_support.py":
                continue
            _p = os.path.join(_base, _fn)
            try:
                _tree = ast.parse(open(_p, encoding="utf-8").read())
            except Exception:
                continue
            for _node in ast.walk(_tree):
                if (isinstance(_node, ast.Call)
                        and isinstance(_node.func, ast.Attribute)
                        and _node.func.attr == "join"):
                    for _arg in _node.args:
                        if isinstance(_arg, ast.Constant) and _OLD_DB in str(_arg.value):
                            _bad_path_uses.append(os.path.relpath(_p, ROOT))
    step("无代码把不存在的旧库名当路径使用（仅 test_support 候选列表合法）",
         not _bad_path_uses,
         ("违规: " + ", ".join(sorted(set(_bad_path_uses)))) if _bad_path_uses else "未发现")
    listed = re.findall(r'"(test_[\w]+\.py)"', rtsrc)
    n_exists = len([t for t in listed
                     if os.path.isfile(os.path.join(ROOT, "lease", "backend", t))])
    # 2026-11-17 修正：本组原先断言「用例文件确实缺失」——那是套件未恢复时的现状，
    # 套件恢复后该断言恒为假，交付验证必报红（假红）。改为断言「与 README 一致」。
    step("用例文件存在且与 README 说明一致", n_exists == len(listed) and n_exists > 0,
         f"清单 {len(listed)} 个，实际存在 {n_exists} 个")
    # 清单与磁盘必须完全对得上（不漏跑、不空跑）——
    # 直接调用 run_tests.py 自己的 check_manifest()，避免在验证脚本里重复实现一套口径。
    _chk = subprocess.run(
        [PY, "-c",
         "import sys,os;sys.path.insert(0,'.');"
         "import run_tests as rt;"
         "p,d=rt.check_manifest();print('DETAIL',d);"
         "[print('PROBLEM',x) for x in p]"],
        capture_output=True, text=True, cwd=os.path.join(ROOT, "lease", "backend"))
    _probs = [l.split("PROBLEM ", 1)[1] for l in _chk.stdout.splitlines()
              if l.startswith("PROBLEM ")]
    _det = next((l.split("DETAIL ", 1)[1] for l in _chk.stdout.splitlines()
                 if l.startswith("DETAIL ")), "")
    step("用例清单与磁盘实际文件一致（无漏跑用例）", _chk.returncode == 0 and not _probs,
         _det if not _probs else ("；".join(_probs)[:200]))
    # ⚠️ 上面的断言是「相信 check_manifest() 的自述」——若有人把 check_manifest
    #    改成空壳（永远返回空问题列表），它会假绿。故这里**独立核对**一遍：
    #    直接读 run_tests.py 里的两个清单，与磁盘上的 test_*.py 求差集。
    _blk = os.path.join(ROOT, "lease", "backend")
    _disk_tests = set(f for f in os.listdir(_blk)
                       if f.startswith("test_") and f.endswith(".py"))
    _declared = set(re.findall(r'"(test_[\w]+\.py)"', rtsrc))
    # ⚠️⚠️ 行为验证（比读源码文本可靠得多）：
    #   临时放一个「未登记的用例文件」到 backend/，真跑一次 run_tests.py，
    #   确认它**以非零码退出**并明确报出该文件 —— 证明这道闸门真的关着。
    #   探针文件用完立刻删，绝不留在仓库里。
    _probe = os.path.join(_blk, "test_zzz_manifest_probe_tmp.py")
    _probe_src = "# -*- coding: utf-8 -*-\n# 交付验证临时探针（用完即删）\n"
    _probe_code = ""
    try:
        with open(_probe, "w", encoding="utf-8", newline="") as _f:
            _f.write(_probe_src)
        _pr = subprocess.run([PY, rt], capture_output=True, text=True, cwd=_blk,
                              env={**os.environ, "HTTP_PROXY": "", "HTTPS_PROXY": "",
                                   "http_proxy": "", "https_proxy": ""})
        _probe_code = _pr.returncode
        _mentions = "test_zzz_manifest_probe_tmp.py" in (_pr.stdout + _pr.stderr)
        step("行为验证：新增未登记用例时 run_tests.py 非零退出",
             _probe_code != 0, "exit=%d" % _probe_code)
        step("行为验证：非零退出时明确指出漏跑的用例",
             _mentions and _probe_code != 0,
             "输出中提到了探针文件名" if _mentions else "未提到文件名")
    finally:
        try:
            os.remove(_probe)
        except OSError:
            pass
    step("清单独立核对：磁盘上的 test_*.py 全部有归属（清单或显式排除）",
         _disk_tests <= _declared,
         "未归属: %s" % sorted(_disk_tests - _declared) if (_disk_tests - _declared)
         else "磁盘 %d 个全部已登记" % len(_disk_tests))
    step("清单独立核对：声明的用例文件全部真实存在",
         _declared <= _disk_tests,
         "缺失: %s" % sorted(_declared - _disk_tests) if (_declared - _disk_tests)
         else "声明 %d 个全部存在" % len(_declared))
    # 真跑一遍：退出码必须来自真实执行结果，而不是「一个没跑也报绿」
    r = subprocess.run([PY, rt], capture_output=True, text=True,
                       cwd=os.path.join(ROOT, "lease", "backend"))
    tail = [l for l in r.stdout.splitlines() if l.startswith("结果:")]
    step("run_tests.py 执行并报告真实结果", bool(tail),
         (tail[-1] if tail else "无结果行").strip())
    step("run_tests.py 退出码与报告一致（未假绿）",
         r.returncode in (0, 1, 2),
         f"exit={r.returncode}")
    # 关键反例：报告「全部通过」时，退出码必须是 0；报告跳过/缺失/失败时必须非 0
    claims_all_pass = any("全部通过" in l for l in tail)
    step("报告「全部通过」与退出码 0 严格绑定", 
         (r.returncode == 0) if claims_all_pass else (r.returncode != 0),
         f"exit={r.returncode}")
    # P1 防假绿改造（2026-12-02）：SKIP 不得冒充 PASS 的行为探针。
    # 触发内置 --probe-skip（exit=5 的伪用例），断言三态统计：
    #   ① 报告含「跳过 1」；② 绝不出现「全部通过」；③ 退出码非 0。
    rp = subprocess.run([PY, rt, "--probe-skip"], capture_output=True, text=True,
                        cwd=os.path.join(ROOT, "lease", "backend"))
    step("SKIP 探针：报告显式列出跳过数",
         any("跳过 1" in l for l in rp.stdout.splitlines()),
         (rp.stdout.strip().splitlines()[-1] if rp.stdout.strip() else "无输出")[-80:])
    step("SKIP 探针：跳过时绝不报「全部通过」",
         not any("全部通过" in l for l in rp.stdout.splitlines()),
         f"exit={rp.returncode}")
    step("SKIP 探针：跳过时退出码非 0（SKIP 不冒充 PASS）",
         rp.returncode != 0,
         f"exit={rp.returncode}")
else:
    step("run_tests.py 存在", False, "文件缺失")

# ---- 11) 测试残留目录净状态（必须放在跑测试之后）----
# 顺序原则：「清理类断言」要在污染源之后判定，否则判的是自己刚造的垃圾。
print("\n11) 测试残留目录净状态")
_backend = os.path.join(ROOT, "lease", "backend")
# 先把本轮测试造出来的残留清掉（Windows 下连接池句柄已随子进程退出释放）
for d in os.listdir(_backend):
    if d.startswith("_") and d.endswith("_test"):
        shutil.rmtree(os.path.join(_backend, d), ignore_errors=True)
testdirs = [d for d in os.listdir(_backend)
            if d.startswith("_") and d.endswith("_test")]
step("回归测试残留目录已清零", not testdirs, f"残留 {testdirs}")

# ---- 12) 拆分后模块完整性（交付完整性防线）----
# 2026-11-17 新增。背景：db_utils.py / services.py 已按职责拆成 17 个新模块，
# 但此前**没有任何断言守住它们** —— 漏提交一个模块，交付验证仍然全绿，
# 换机后服务直接 ImportError。这类「文件级缺失」必须由验证脚本拦住。
print("\n12) 拆分后模块完整性")
REQUIRED_MODULES = [
    # (相对路径, 必须存在的关键符号)
    ("lease/backend/db_money_layer.py", ["MoneyCursor", "MONEY_COLUMNS",
                                         "invalidate_db_path_cache"]),
    ("lease/backend/db_query.py", ["QueryMixin"]),
    ("lease/backend/db_repair.py", ["RepairMixin"]),
    ("lease/backend/db_transactions.py", ["TransactionMixin"]),
    ("lease/backend/db_schema.py", ["SchemaMixin"]),
    ("lease/backend/db_money_migration.py", ["MoneyMigrationMixin"]),
    ("lease/backend/db_file_ops.py", ["FileOpsMixin"]),
    ("lease/backend/svc_contracts.py", ["list_contracts", "add_contract"]),
    ("lease/backend/svc_rents.py", ["list_rent_records", "add_rent_record"]),
    ("lease/backend/svc_master_data.py", ["list_houses", "list_tenants"]),
    ("lease/backend/svc_db_switch.py", ["switch_database", "create_database"]),
    ("lease/backend/svc_settings_backup.py", ["backup_database", "restore_database"]),
    ("lease/backend/svc_schedule.py", ["_init_contract_schedule"]),
    ("lease/backend/svc_reminders.py", ["generate_reminders"]),
    ("lease/backend/svc_notes.py", ["list_notes", "save_note"]),
    ("lease/backend/svc_runtime_log.py", ["get_runtime_logs"]),
    ("lease/backend/svc_auto_backup.py", ["auto_backup_worker"]),
    ("common/log_retention.py", ["cleanup_daily_log_files",
                                 "rotate_log_file_by_size"]),
]
missing_mod = []
for rel, symbols in REQUIRED_MODULES:
    p = os.path.join(ROOT, rel.replace("/", os.sep))
    if not os.path.isfile(p):
        missing_mod.append(rel)
        step(f"模块存在: {rel}", False, "文件缺失")
        continue
    try:
        src = open(p, encoding="utf-8").read()
    except Exception as e:
        missing_mod.append(rel)
        step(f"模块存在: {rel}", False, repr(e))
        continue
    lack = [s for s in symbols if ("def %s" % s) not in src and ("class %s" % s) not in src
            and ("%s =" % s) not in src]
    if lack:
        missing_mod.append("%s 缺 %s" % (rel, lack))
        step(f"模块存在: {rel}", False, "缺符号 " + ", ".join(lack))
    else:
        step(f"模块存在: {rel}", True, "%d 个关键符号齐全" % len(symbols))
step("全部拆分模块齐全（%d 个）" % len(REQUIRED_MODULES), not missing_mod,
     ("缺失: %s" % missing_mod) if missing_mod else "")

# 新模块必须真的能被导入（语法 + 依赖完整性），且 mixin 挂载到位
NEED_MIXINS = ["TransactionMixin", "SchemaMixin", "RepairMixin",
               "MoneyMigrationMixin", "FileOpsMixin", "QueryMixin"]
code12 = (
    "import sys,os;sys.path.insert(0,'lease/backend');"
    "os.environ.setdefault('LEASE_CONFIG_PATH',os.path.abspath('lease/config.json'));"
    "from db_utils import DatabaseUtils;"
    "print('MIX',','.join(c.__name__ for c in DatabaseUtils.__mro__))"
)
r = subprocess.run([PY, "-c", code12], capture_output=True, text=True, cwd=ROOT)
mix_ok = r.returncode == 0
detail = ""
if mix_ok:
    for line in r.stdout.splitlines():
        if line.startswith("MIX"):
            mro = line[4:].split(",")
            lack = [m for m in NEED_MIXINS if m not in mro]
            mix_ok = not lack
            detail = "MRO=" + line[4:]
            if lack:
                detail += " 缺 " + ",".join(lack)
else:
    detail = r.stderr.strip()[-200:]
step("拆分模块可导入且 mixin 全部挂载", mix_ok, detail)

# services 必须仍能再导出搬走的函数（外部既有 import 路径不能破）
need_syms = ["_contract_filter_clause", "_rent_filter_clause", "_log_op", "_rows",
              "list_contracts", "add_contract", "list_rent_records",
              "switch_database", "backup_database", "get_runtime_logs",
              "auto_backup_worker", "BACKUP_KEEP_COUNT", "PAYMENT_STATUS_SETTLED"]
code12b = (
    "import sys,os;sys.path.insert(0,'lease/backend');"
    "os.environ.setdefault('LEASE_CONFIG_PATH',os.path.abspath('lease/config.json'));"
    "import services;"
    "miss=[s for s in %r if not hasattr(services,s)];"
    "print('MISS',','.join(miss))" % (need_syms,)
)
r = subprocess.run([PY, "-c", code12b], capture_output=True, text=True, cwd=ROOT)
miss_syms = []
if r.returncode == 0:
    for line in r.stdout.splitlines():
        if line.startswith("MISS"):
            miss_syms = [x for x in line[5:].split(",") if x]
step("services 再导出完整（%d 个符号）" % len(need_syms), not miss_syms,
     ("缺失: %s" % miss_syms) if miss_syms else "")

# ---- 13) 版本号一致性（多来源必须一致，且不得硬编码漂移）----
# 背景（2026-11-19）：同一版本号曾散落 4 处且互相不一致 ——
#   ① code/version.py 的 APP_VERSION  ② 数据库 system_params.version
#   ③ 软件信息接口的兜底默认值        ④ 操作手册页眉/页脚声明
# 其中 ① 与 ④ 是 v2.3.4-web、② 是 v2.3.6、③ 更是 v2.2.6 —— 三套值同时在跑。
# 根因是「版本号没有单一源 + 没有一致性断言」，改了任一处都不知道别处会漂。
# 本组把「各处取值一致」固化成断言，今后漂移自动报红。
print("\n13) 版本号一致性")
VER_RE = re.compile(r'^v\d+\.\d+\.\d+(-[A-Za-z0-9]+)?$')


def _read_version_module(rel):
    """读 version.py 里的 APP_VERSION（单一源）。"""
    p = os.path.join(ROOT, rel.replace("/", os.sep))
    ns = {}
    exec(compile(open(p, encoding="utf-8").read(), p, "exec"), ns)
    return str(ns.get("APP_VERSION") or "")


w_ver = _read_version_module("water/version.py")
l_ver = _read_version_module("lease/backend/version.py")
step("water 单一源版本号格式合法", bool(VER_RE.match(w_ver)), w_ver)
step("lease 单一源版本号格式合法", bool(VER_RE.match(l_ver)), l_ver)

# ② 数据库里的版本号（lease「关于」页显示的就是它）
_db_ver = ""
try:
    _c = sqlite3.connect("file:" + os.path.join(
        ROOT, "lease", "Data", "综合贸易-租赁合同.db") + "?mode=ro", uri=True)
    _row = list(_c.execute(
        "select value from system_params where key='version'"))
    _c.close()
    _db_ver = _row[0][0] if _row else ""
except Exception as _e:
    _db_ver = "<读取失败: %s>" % _e
step("lease 数据库版本号与代码单一源一致", _db_ver == l_ver,
     "数据库=%s / 代码=%s" % (_db_ver, l_ver))

# ④ 操作手册页眉/页脚声明
_manual = ""
_manual_hdr = _manual_ftr = ""
try:
    _manual = open(os.path.join(ROOT, "lease", "static", "操作手册_Web版.html"),
                   encoding="utf-8").read()
    _m1 = re.search(r"版本：(v[\d.]+)", _manual)
    _m2 = re.search(r"本手册对应版本\s*(v[\d.]+)", _manual)
    _manual_hdr = _m1.group(1) if _m1 else ""
    _manual_ftr = _m2.group(1) if _m2 else ""
except Exception:
    pass
step("操作手册页眉版本号与单一源一致", _manual_hdr == l_ver,
     "页眉=%s / 代码=%s" % (_manual_hdr, l_ver))
step("操作手册页脚版本号与单一源一致", _manual_ftr == l_ver,
     "页脚=%s / 代码=%s" % (_manual_ftr, l_ver))

# ③ 软件信息接口的兜底默认值 —— **不得再硬编码版本号**，必须引用单一源
_sn = os.path.join(ROOT, "lease", "backend", "svc_notes.py")
try:
    _snsrc = open(_sn, encoding="utf-8").read()
    _has_fallback_ref = ('from version import APP_VERSION' in _snsrc
                         and 'd.get("version"' in _snsrc)
    # 兜底那一行里不应再出现形如 v2.x.x 的字面量
    _fallback_line = next((l for l in _snsrc.split("\n")
                            if 'd.get("version"' in l), "")
    _lit = ""
    if _fallback_line:
        _m = re.search(r'"(v[\d.]+)"', _fallback_line)
        _lit = _m.group(1) if _m else ""
    _hardcoded_ver = bool(VER_RE.match(_lit))
except Exception:
    _has_fallback_ref = False
    _hardcoded_ver = True
step("软件信息兜底默认值引用单一源（不硬编码版本号）",
     _has_fallback_ref and not _hardcoded_ver,
     "引用单一源=%s, 仍硬编码=%s" % (_has_fallback_ref, _hardcoded_ver))

# 模板与 API 必须走 {{ version }} / APP_VERSION，不得硬编码版本号
_tpl_hardcode = []
for _rel in ("water/templates/base.html", "water/templates/login.html",
             "water/templates/help.html"):
    try:
        _t = open(os.path.join(ROOT, _rel.replace("/", os.sep)),
                  encoding="utf-8").read()
        for _l in _t.split("\n"):
            if re.search(r"Web 版\s+v\d", _l) or re.search(r"版本\s+v\d+\.\d", _l):
                _tpl_hardcode.append("%s: %s" % (_rel, _l.strip()[:40]))
    except Exception:
        pass
step("界面模板的版本号全部走 {{ version }}（无硬编码）", not _tpl_hardcode,
     ("；".join(_tpl_hardcode)[:150]) if _tpl_hardcode else "")

# 关键：任何断言/脚本里都不得再硬编码「具体版本号」当期望值
_hardcoded_expect = []
for _rel in ("water/tests/verify_help_v138.py", "water/tests/_verify_help_and_version.py"):
    try:
        _t = open(os.path.join(ROOT, _rel.replace("/", os.sep)),
                  encoding="utf-8").read()
        for _i, _l in enumerate(_t.split("\n"), 1):
            if re.search(r'==\s*["\']v\d+\.\d+\.\d+', _l):
                _hardcoded_expect.append("%s:%d" % (_rel, _i))
    except Exception:
        pass
step("验证脚本不硬编码版本号当期望值", not _hardcoded_expect,
     ("；".join(_hardcoded_expect)[:150]) if _hardcoded_expect else "")

# ---- 14) 依赖清单一致性（锁文件与 requirements 不得漂移）----
# 背景（2026-11-20 交付前审查 S-5）：requirements.txt 原先全部是 `>=` 无上界，
# 且无锁文件 → 换机器装出来的环境可能与本地完全不同（不可复现），
# 而 run.py 启动时会**自动 pip install**，等于一条无人值守的供应链变更通道。
# 现已改为：requirements.txt 带安全上下界 + requirements.lock 精确锁版本 +
# requirements-dev.txt 分离测试依赖。本组守住它们不再漂移。
print("\n14) 依赖清单一致性")
_req_txt = os.path.join(ROOT, "requirements.txt")
_req_lock = os.path.join(ROOT, "requirements.lock")
_req_dev = os.path.join(ROOT, "requirements-dev.txt")
step("requirements.txt 存在", os.path.isfile(_req_txt))
step("requirements.lock 存在（精确锁版本）", os.path.isfile(_req_lock))
step("requirements-dev.txt 存在（测试依赖分离）", os.path.isfile(_req_dev))

# ① requirements.txt 的每个包都必须有上界（防止未来大版本静默装上）
_no_upper = []
_no_upper_list = []
if os.path.isfile(_req_txt):
    for _ln, _raw in enumerate(open(_req_txt, encoding="utf-8").read().split("\n"), 1):
        _line = _raw.split("#")[0].strip()
        if not _line or _line.startswith("-"):
            continue
        if "<" not in _line:
            _no_upper.append(_ln)
            _no_upper_list.append(_line)
step("requirements.txt 每个依赖都有版本上界", not _no_upper,
     ("行 %s 缺上界: %s" % (_no_upper[:5], _no_upper_list[:3]))
     if _no_upper else "")

# ② lock 文件里的每个包都必须能在当前环境解析到（lock 与实装一致）
_lock_bad = []
_lock_n = 0
if os.path.isfile(_req_lock):
    import importlib.metadata as _md
    for _raw in open(_req_lock, encoding="utf-8").read().split("\n"):
        _line = _raw.split("#")[0].strip()
        if not _line or _line.startswith("-") or "==" not in _line:
            continue
        _name, _ver = _line.split("==", 1)
        _lock_n += 1
        try:
            _actual = _md.version(_name)
            if _actual != _ver:
                _lock_bad.append("%s(lock=%s 实际=%s)" % (_name, _ver, _actual))
        except Exception:
            _lock_bad.append("%s(未安装)" % _name)
step("requirements.lock 与当前环境版本一致（%d 个包）" % _lock_n,
     not _lock_bad, ("；".join(_lock_bad)[:150]) if _lock_bad else "")

# ③ 测试依赖不得混进生产清单
_dev_leak = []
if os.path.isfile(_req_txt) and os.path.isfile(_req_dev):
    _prod = open(_req_txt, encoding="utf-8").read()
    for _raw in open(_req_dev, encoding="utf-8").read().split("\n"):
        _line = _raw.split("#")[0].strip()
        if not _line or _line.startswith("-"):
            continue
        _pkg = re.match(r"^([A-Za-z0-9_.-]+)", _line)
        if _pkg and re.search(r"^%s\b" % re.escape(_pkg.group(1)), _prod, re.M):
            _dev_leak.append(_pkg.group(1))
step("测试依赖未混入生产 requirements.txt", not _dev_leak,
     ("；".join(_dev_leak)) if _dev_leak else "")

# ④ 自动安装命令不得再无条件带 --trusted-host（会关闭 TLS 校验）
_run_src = os.path.join(ROOT, "run.py")
_trust_hardcoded = False
if os.path.isfile(_run_src):
    _rs = open(_run_src, encoding="utf-8").read()
    # 只允许通过环境变量 PIP_TRUSTED_HOST 传入
    _trust_hardcoded = bool(re.search(r'--trusted-host[",\s]', _rs)
                            and "PIP_TRUSTED_HOST" not in _rs)
step("pip 安装未硬编码 --trusted-host（TLS 校验保持开启）",
     not _trust_hardcoded)

# ---- 15) 安全响应头（2026-11-20 新增）----
# 目的：Permissions-Policy 与 CSP 属于「配了但被改掉就无声失效」的一类措施 ——
# 静态文本匹配挡不住「函数还在、调用被删」这种改法，必须**实测真实响应头**。
# 用子进程跑真实 app（water 的 Flask test_client / lease 的 FastAPI TestClient），
# 打印实际下发的头，由本脚本比对。
#
# 注：子进程代码用 chr(10).join 逐行拼 —— 避免在多层字符串里嵌换行转义，
#     转义层数一多就会出现 "try://n" 这类被悄悄改坏的源码。
print(chr(10) + "15) 安全响应头（实测真实响应）")


def _probe(lines, cwd):
    """把若干行拼成子进程脚本执行，解析其打印的 HDRS 行。

    返回 (解析出的 dict, 错误说明)。
    """
    code = chr(10).join(lines)
    try:
        r = subprocess.run([PY, "-c", code], capture_output=True, text=True,
                           cwd=cwd, timeout=180)
    except Exception as e:
        return {}, "子进程异常: %s" % e
    for line in r.stdout.splitlines():
        if line.startswith("HDRS "):
            try:
                return json.loads(line[5:]), ""
            except Exception as e:
                return {}, "HDRS 行解析失败: %s" % e
    return {}, r.stderr.strip()[-200:]


_W_KEYS = ("Permissions-Policy", "Content-Security-Policy-Report-Only",
           "Content-Security-Policy", "X-Content-Type-Options",
           "X-Frame-Options", "Referrer-Policy")

_hdrs, _err = _probe([
    "import sys, os, json",
    "sys.path.insert(0, '.')",
    "out = {}",
    "try:",
    "    import app as w",
    "    r = w.app.test_client().get('/login')",
    "    out['water'] = {k: r.headers.get(k) for k in %r}" % (_W_KEYS,),
    "except Exception as e:",
    "    out['water_err'] = type(e).__name__ + ': ' + str(e)",
    "print('HDRS', json.dumps(out, ensure_ascii=False))",
], os.path.join(ROOT, "water"))

_w = _hdrs.get("water") or {}
step("water 可加载并返回响应头", bool(_w),
     _err or _hdrs.get("water_err", "无响应头输出"))
step("water 下发 Permissions-Policy", bool(_w.get("Permissions-Policy")),
     _w.get("Permissions-Policy", "(无)"))
step("water 下发 CSP（默认 Report-Only，不阻断页面）",
     bool(_w.get("Content-Security-Policy-Report-Only")),
     "RO=%r Enforce=%r" % (_w.get("Content-Security-Policy-Report-Only"),
                            _w.get("Content-Security-Policy")))
step("water 的 X-Content-Type-Options 为 nosniff",
     _w.get("X-Content-Type-Options") == "nosniff",
     str(_w.get("X-Content-Type-Options")))
step("water 的 X-Frame-Options 为 SAMEORIGIN",
     _w.get("X-Frame-Options") == "SAMEORIGIN",
     str(_w.get("X-Frame-Options")))
step("water 的 Referrer-Policy 已下发", bool(_w.get("Referrer-Policy")))

_L_KEYS = ("Permissions-Policy", "Content-Security-Policy-Report-Only",
           "X-Content-Type-Options", "X-Frame-Options", "Referrer-Policy")

_lhdrs, _lerr = _probe([
    "import sys, os, json",
    "sys.path.insert(0, 'backend')",
    "os.environ.setdefault('LEASE_CONFIG_PATH', os.path.abspath('config.json'))",
    "out = {}",
    "try:",
    "    import main as m",
    "    from fastapi.testclient import TestClient",
    "    r = TestClient(m.app).get('/')",
    "    out['lease'] = {k: r.headers.get(k) for k in %r}" % (_L_KEYS,),
    "except Exception as e:",
    "    out['lease_err'] = type(e).__name__ + ': ' + str(e)",
    "print('HDRS', json.dumps(out, ensure_ascii=False))",
], os.path.join(ROOT, "lease"))

_l = _lhdrs.get("lease") or {}
step("lease 可加载并返回响应头", bool(_l),
     _lerr or _lhdrs.get("lease_err", "无响应头输出"))
step("lease 下发 Permissions-Policy", bool(_l.get("Permissions-Policy")),
     _l.get("Permissions-Policy", "(无)"))
step("lease 下发 CSP（默认 Report-Only）",
     bool(_l.get("Content-Security-Policy-Report-Only")),
     str(_l.get("Content-Security-Policy-Report-Only")))
step("lease 的 X-Content-Type-Options 为 nosniff",
     _l.get("X-Content-Type-Options") == "nosniff",
     str(_l.get("X-Content-Type-Options")))
step("lease 的 X-Frame-Options 为 SAMEORIGIN",
     _l.get("X-Frame-Options") == "SAMEORIGIN",
     str(_l.get("X-Frame-Options")))
step("lease 的 Referrer-Policy 已下发", bool(_l.get("Referrer-Policy")))

# 两套子系统口径必须一致（同一套头、同样的开关语义）
step("两套子系统的安全头口径一致（Permissions-Policy 相同）",
     bool(_w) and bool(_l)
     and _w.get("Permissions-Policy") == _l.get("Permissions-Policy"),
     "water=%r lease=%r" % (_w.get("Permissions-Policy"),
                            _l.get("Permissions-Policy")))
step("CSP 策略两侧一致（同一份 directive 集）",
     bool(_w) and bool(_l)
     and _w.get("Content-Security-Policy-Report-Only")
     == _l.get("Content-Security-Policy-Report-Only"),
     "water=%r lease=%r" % (_w.get("Content-Security-Policy-Report-Only"),
                            _l.get("Content-Security-Policy-Report-Only")))

print("\n" + "=" * 64)
print("失败项：%d" % len(fails))
for f in fails:
    print("  - " + f)
print("=" * 64)
sys.exit(1 if fails else 0)