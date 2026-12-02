# -*- coding: utf-8 -*-
"""静态反模式扫描（2026-12-02 P1 防假绿改造新增）

背景：现有防假绿机制（清单守卫/防假绿红线/O_EXCL 锁/行为探针）全部工作在
「执行/登记层」—— 判据是"用例文件在不在、跑没跑、退出码是不是 0、有没有并发
互删"。但历史上出现的三类假绿全部发生在「断言/语义层」：
  1. 恒真断言（test_money_regression.py 旧版 _LIVE 指向不存在库 → 0==0）
  2. SKIP 冒充 PASS（8 处 sys.exit(0) 被 returncode==0 判通过）
  3. 提权用例因 pwd 不匹配而"通过"（关屿问题4）
本用例补上缺失的「断言/语义层」静态守卫，用 AST 扫描源码，杜绝上述反模式复发。

全程纯静态：不连数据库、不起服务、不联网，无需 skip_exit。
"""
import ast
import os
import sys

BASE = os.path.dirname(os.path.abspath(__file__))

PASS = []
FAIL = []


def check(name, cond, extra=""):
    (PASS if cond else FAIL).append(name)
    print(("  [OK ] " if cond else "  [FAIL] ") + name + (("  " + extra) if extra else ""))


def _iter_py_files(root):
    for base, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if d not in ("__pycache__", ".venv", "node_modules")]
        for fn in files:
            if fn.endswith(".py"):
                yield os.path.join(base, fn)


def scan_conditional_exit_zero():
    """条件分支(if/elif/else/for/while/try)内的 sys.exit(0) = SKIP 冒充 PASS 的温床。
    模块/函数顶层的 sys.exit(0)（脚本正常收尾）放行。"""
    offenders = []
    for p in _iter_py_files(BASE):
        try:
            tree = ast.parse(open(p, encoding="utf-8").read())
        except Exception:
            continue
        # 收集所有"条件/循环/异常"分支节点覆盖的 sys.exit 调用
        branch_exits = set()
        for node in ast.walk(tree):
            if isinstance(node, (ast.If, ast.For, ast.AsyncFor, ast.While,
                                 ast.Try, ast.ExceptHandler)):
                for sub in ast.walk(node):
                    if (isinstance(sub, ast.Call)
                            and isinstance(sub.func, ast.Attribute)
                            and sub.func.attr == "exit"
                            and isinstance(sub.func.value, ast.Name)
                            and sub.func.value.id == "sys"
                            and sub.args
                            and isinstance(sub.args[0], ast.Constant)
                            and sub.args[0].value == 0):
                        branch_exits.add(id(sub))
        if branch_exits:
            offenders.append((os.path.basename(p), len(branch_exits)))
    return offenders


def scan_hardcoded_old_db_path():
    """os.path.join(..., 'ZHMY_Contract_SQLite_2026.db') 当路径用 = 恒真断言根因。
    test_support.py 的候选列表合法，放行。注释不是 AST 字符串节点，天然不误伤。"""
    OLD = "ZHMY_Contract_SQLite_2026.db"
    offenders = []
    for p in _iter_py_files(BASE):
        if os.path.basename(p) == "test_support.py":
            continue
        try:
            tree = ast.parse(open(p, encoding="utf-8").read())
        except Exception:
            continue
        for node in ast.walk(tree):
            if (isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Attribute)
                    and node.func.attr == "join"):
                for a in node.args:
                    if isinstance(a, ast.Constant) and OLD in str(a.value):
                        offenders.append(os.path.basename(p))
                        break
    return sorted(set(offenders))


def scan_tautological_compare():
    """两侧为相同常量的比较（0==0 / 'x'=='x'）= 恒真断言。"""
    offenders = []
    for p in _iter_py_files(BASE):
        try:
            tree = ast.parse(open(p, encoding="utf-8").read())
        except Exception:
            continue
        for node in ast.walk(tree):
            if isinstance(node, ast.Compare) and len(node.ops) == 1:
                left, right = node.left, node.comparators[0]
                if (isinstance(left, ast.Constant) and isinstance(right, ast.Constant)
                        and type(left.value) == type(right.value)
                        and left.value == right.value
                        and isinstance(node.ops[0], (ast.Eq, ast.NotEq, ast.Is, ast.IsNot))):
                    offenders.append((os.path.basename(p), node.lineno))
    return offenders


# 注：曾尝试第 4 条规则「禁止用例自行拼 Data/*.db 路径」，但静态扫描无法区分
# 「正式库定位」与「测试副本源 Test_Contract_SQLite.db / 路径策略夹具 x.db」——
# 实测误报 10 处，不具可执行性。按"不制造假红"原则移除该规则。
# 真正需要收敛的正式库路径已由上方「旧库名当路径」规则 + test_support.LIVE_DB 覆盖。


print("=" * 64)
print("静态反模式扫描（断言/语义层防假绿守卫）")
print("=" * 64)

cond_exits = scan_conditional_exit_zero()
check("无「条件分支内 sys.exit(0)」（SKIP 冒充 PASS 温床）",
      not cond_exits, str(cond_exits))

old_paths = scan_hardcoded_old_db_path()
check("无代码把不存在的旧库名当路径使用",
      not old_paths, str(old_paths))

tauto = scan_tautological_compare()
check("无恒真比较（两侧相同常量）", not tauto, str(tauto))

print("\n" + "=" * 64)
print("通过 %d / 失败 %d" % (len(PASS), len(FAIL)))
if FAIL:
    print("失败项:", FAIL)
sys.exit(1 if FAIL else 0)
