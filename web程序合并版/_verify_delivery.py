# -*- coding: utf-8 -*-
"""交付前统一验证：编译 + 未定义名 + 路由数 + 库路径同源 + 业务数据完整性。

设计为「只读」：除编译产生的 __pycache__ 外不写任何业务文件；
结束时清掉本脚本自己产生的 .pyc，保证工作区干净。
"""
import ast
import os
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

# ---- 3. water 应用可导入 + 路由数 ----
print("\n3) water 子系统")
r = subprocess.run([PY, "-c",
                    "import sys;sys.path.insert(0,'water');import app;"
                    "print('ROUTES',len(list(app.app.url_map.iter_rules())))"],
                   capture_output=True, text=True, cwd=ROOT)
ok = r.returncode == 0
n = ""
if ok:
    n = [l for l in r.stdout.split() if l.isdigit()]
    n = n[0] if n else ""
step("water 应用导入", ok, ("路由数 " + n) if n else r.stderr.strip()[-160:])
step("water 路由数 >= 80（与基线 82 相当）", ok and n.isdigit() and int(n) >= 80, "实际 " + n)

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
print("\n7) 清理成果复核")
for base, dirs, _files in os.walk(ROOT):
    if os.sep + ".venv" in base or os.sep + ".git" in base:
        continue
    if os.path.basename(base) == "__pycache__":
        shutil.rmtree(base, ignore_errors=True)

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
testdirs = [d for d in os.listdir(os.path.join(ROOT, "lease", "backend"))
            if d.startswith("_") and d.endswith("_test")]
step("回归测试残留目录已清零", not testdirs, f"残留 {testdirs}")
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
step("README 已说明测试套件当前不可用", "未执行任何测试" in readme)
# 恢复命令须从「删除前的提交号」取回；用 `git checkout -- <path>` 从当前 HEAD
# 恢复会失败（文件已随 2182ae6 提交删除）。两种写法都断言，避免再次写错。
step("README 恢复命令已改为提交号形式",
     "git checkout 2182ae6^ -- run_tests.py" in readme)
step("README 未使用已失效的恢复写法",
     "git checkout -- run_tests.py" not in readme)
step("README 标注当前交付决定不恢复",
     "当前交付决定不恢复" in readme)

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
    step("run_tests.py 统计缺失用例",
         "missing.append" in rtsrc)
    step("run_tests.py 零执行时不报全部通过",
         "用例文件均不存在，未执行任何测试" in rtsrc)
    r = subprocess.run([PY, rt], capture_output=True, text=True,
                       cwd=os.path.join(ROOT, "lease", "backend"))
    step("run_tests.py 当前退出码非 0（未假绿）", r.returncode != 0,
         f"exit={r.returncode}")
    n_exists = len([t for t in re.findall(r'"(test_[\w]+\.py)"', rtsrc)
                     if os.path.isfile(os.path.join(ROOT, "lease", "backend", t))])
    step("用例文件确实缺失（与 README 说明一致）", n_exists == 0,
         f"实际存在 {n_exists} 个")
else:
    step("run_tests.py 存在", False, "文件缺失")

print("\n" + "=" * 64)
print("失败项：%d" % len(fails))
for f in fails:
    print("  - " + f)
print("=" * 64)
sys.exit(1 if fails else 0)