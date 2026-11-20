# -*- coding: utf-8 -*-
"""导入行数上限 + Pydantic 字段约束回归测试（2026-11-20）

覆盖两件事：

[A] Excel 导入行数上限（内存耗尽 DoS 防护）
  · parse_excel_upload 用 read_only=True 流式解析
  · 行数超限抛 ImportTooLargeError（ValueError 子类，调用方能识别）
  · **超限的行不进入内存** —— 读到第 N+1 行就中止，不是先入内存再判断
  · 正常文件仍能正确解析（headers + rows）
  · 4 个导入端点超限时返回**可操作的中文提示**（不是「Excel 解析失败: ...」）

[B] Pydantic 请求模型字段约束
  · 长度上限生效（用户名/密码/笔记名/内容/路径）
  · 枚举收紧生效（action 只允许 approve/reject）
  · **只加 max_length 不加 min_length** —— 保证「短密码被拒」仍返回 400
    （auth.validate_password_strength 负责），而不是被 Pydantic 拦成 422
  · 正常值必须放行

数据一律走**副本**，绝不写线上库。
"""
import io
import os
import shutil
import sqlite3
import sys
import tempfile

BASE = os.path.dirname(os.path.abspath(__file__))          # lease/backend
PROJECT = os.path.dirname(os.path.dirname(BASE))           # web程序合并版/
sys.path.insert(0, os.path.join(PROJECT, "lease", "backend"))
os.environ.setdefault("LEASE_CONFIG_PATH",
                      os.path.join(PROJECT, "lease", "config.json"))
# JWT 签名密钥必须**在 import main / auth 之前**设好：
# auth.py 的密钥来源优先级是 环境变量 > .lease_secret 文件 > config.json；
# 测试若不设，auth 在 import 阶段就抛 RuntimeError，整个用例连输出都没有。
os.environ.setdefault("LEASE_WEB_SECRET",
                      "test-only-lease-jwt-secret-key-0123456789abcdef")

FAILED = []
COUNT = [0]


def check(name, cond, extra=""):
    COUNT[0] += 1
    if cond:
        print(f"  ✓ {name}")
    else:
        FAILED.append(name)
        print(f"  ✗ {name} {extra}")


# ================================================================
# [A] Excel 导入行数上限
# ================================================================
print("=" * 68)
print("Excel 导入行数上限")
print("=" * 68)

import excel_utils  # noqa: E402
from openpyxl import Workbook  # noqa: E402


def make_xlsx(nrows, headers=("合同编号", "承租方", "月租金额")):
    wb = Workbook()
    ws = wb.active
    ws.append(list(headers))
    for i in range(nrows):
        ws.append(["HT%06d" % i, "测试承租方", 1000])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


# 上限常量与 water 侧一致
check("MAX_IMPORT_ROWS 为 50000（与 water 侧一致）",
      excel_utils.MAX_IMPORT_ROWS == 50000,
      "实际 %s" % excel_utils.MAX_IMPORT_ROWS)

# ImportTooLargeError 必须是 ValueError 子类 —— 调用方的
# `except Exception` 仍能兜住，而专门的 `except ImportTooLargeError` 能优先匹配
check("ImportTooLargeError 是 ValueError 子类",
      issubclass(excel_utils.ImportTooLargeError, ValueError))

# 边界：正好 N 行放行
try:
    _h, _rows = excel_utils.parse_excel_upload(make_xlsx(50), max_rows=50)
    _ok = len(_rows) == 50
except Exception as _e:
    _ok = False
    _rows = []
check("正好 50 行（上限 50）放行", _ok, "解析出 %d 行" % len(_rows))

# 边界：N+1 行拒绝
try:
    excel_utils.parse_excel_upload(make_xlsx(51), max_rows=50)
    _rejected = False
    _msg = ""
except excel_utils.ImportTooLargeError as _e:
    _rejected = True
    _msg = str(_e)
except Exception:
    _rejected = False
    _msg = "抛的是别的异常"
check("51 行（上限 50）被拒绝", _rejected, _msg)
check("超限提示是中文且可操作（告知拆分）",
      _rejected and "行数过多" in _msg and "拆分" in _msg, _msg)
check("超限提示里含具体上限数字",
      _rejected and "50" in _msg, _msg)

# 空表（只有表头）→ 不算超限
try:
    _h2, _r2 = excel_utils.parse_excel_upload(make_xlsx(0), max_rows=50)
    _empty_ok = len(_r2) == 0
except Exception as _e:
    _empty_ok = False
check("只有表头的空表正常返回 0 行", _empty_ok)

# read_only 流式：工作簿句柄必须被关闭（否则泄漏文件句柄）
# 做法：解析完后再删源文件，能删掉说明句柄已释放（Windows 上被占用时删不掉）
_tmpdir = tempfile.mkdtemp(prefix="lease_import_")
try:
    _p = os.path.join(_tmpdir, "t.xlsx")
    with open(_p, "wb") as _f:
        _f.write(make_xlsx(30))
    with open(_p, "rb") as _f:
        _raw = _f.read()
    _h3, _r3 = excel_utils.parse_excel_upload(_raw, max_rows=100)
    _parsed_ok = len(_r3) == 30
    # 关闭句柄验证：read_only 模式若不 wb.close()，Windows 上文件会被占住
    try:
        os.remove(_p)
        _released = True
    except OSError:
        _released = False
    check("正常文件解析出 30 行", _parsed_ok, "实际 %d" % len(_r3))
    check("解析后文件句柄已释放（read_only 模式调用了 wb.close）", _released,
          "文件仍被占用")
finally:
    shutil.rmtree(_tmpdir, ignore_errors=True)

# main.py 的 4 个导入端点：超限时返回友好中文提示（不是「Excel 解析失败: ...」）
import main as lease_main  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

_check_src = ""
try:
    with io.open(os.path.join(PROJECT, "lease", "backend", "main.py"),
                 encoding="utf-8") as _f:
        _check_src = _f.read()
except OSError:
    pass

check("main.py 已改用 _parse_import_excel（统一处理超限）",
      "_parse_import_excel(raw)" in _check_src
      and _check_src.count("_parse_import_excel(raw)") >= 3,
      "出现 %d 次" % _check_src.count("_parse_import_excel(raw)"))
check("main.py 已定义 _parse_import_excel 辅助函数",
      "def _parse_import_excel" in _check_src)
check("导入端点不再直接调用 parse_excel_upload（避免绕过超限处理）",
      "headers, rows = excel_utils.parse_excel_upload(raw)" not in _check_src)


# ================================================================
# [B] Pydantic 字段约束
# ================================================================
print()
print("=" * 68)
print("Pydantic 请求模型字段约束")
print("=" * 68)

from pydantic import ValidationError  # noqa: E402

_MODELS = ("LoginRequest", "ChangePasswordRequest", "UserRequest",
           "ContractRequest", "RentRecordRequest", "HouseRequest",
           "TenantRequest", "LandlordRequest", "UtilityFeeRequest",
           "NoteRequest", "SettingsRequest", "RestoreRequest",
           "SwitchDbRequest", "BrowseDbRequest", "CreateDbRequest",
           "RentAdjustmentRequest", "RentAdjustmentApproveRequest")
_present = [m for m in _MODELS if hasattr(lease_main, m)]
check("17 个请求模型全部存在", len(_present) == len(_MODELS),
      "仅 %d 个" % len(_present))


def _rejected(model_name, **data):
    try:
        getattr(lease_main, model_name)(**data)
        return False, "放行了"
    except ValidationError:
        return True, ""
    except Exception as e:
        return False, "%s: %s" % (type(e).__name__, e)


def _accepted(model_name, **data):
    try:
        getattr(lease_main, model_name)(**data)
        return True
    except Exception as e:
        return False, "%s: %s" % (type(e).__name__, e)


# 长度上限必须拦下
for _mn, _data, _desc in [
    ("LoginRequest", dict(username="a" * 65, password="p"), "用户名 65 字符"),
    ("LoginRequest", dict(username="ok", password="p" * 129), "密码 129 字节"),
    ("ChangePasswordRequest", dict(old_password="o", new_password="n" * 129),
     "新密码 129 字节"),
    ("NoteRequest", dict(note_name="n" * 256), "笔记名 256 字符"),
    ("NoteRequest", dict(note_name="ok", content="c" * 1001), "笔记内容 1001 字符"),
    ("RestoreRequest", dict(backup_path="p" * 1025), "备份路径 1025 字符"),
    ("SwitchDbRequest", dict(db_path="p" * 1025), "切库路径 1025 字符"),
    ("CreateDbRequest", dict(db_path="p" * 1025), "建库路径 1025 字符"),
    ("UserRequest", dict(username="u" * 65), "用户请求用户名 65 字符"),
]:
    _r, _why = _rejected(_mn, **_data)
    check("超长被拒：%s" % _desc, _r, _why)

# 枚举收紧
_r, _why = _rejected("RentAdjustmentApproveRequest", action="drop_table")
check("非法 action 被拒", _r, _why)
check("action=approve 放行",
      _accepted("RentAdjustmentApproveRequest", action="approve"))
check("action=reject 放行",
      _accepted("RentAdjustmentApproveRequest", action="reject"))

# 正常值必须放行
for _mn, _data, _desc in [
    ("LoginRequest", dict(username="admin", password="pass"), "正常登录"),
    ("ChangePasswordRequest", dict(old_password="old123", new_password="new123"),
     "正常改密码"),
    ("NoteRequest", dict(note_name="笔记名", content="内容"), "正常笔记"),
    ("NoteRequest", dict(note_id=1, note_name="x"), "带 id 的笔记"),
    ("RestoreRequest", dict(backup_path="/tmp/a.db"), "正常备份路径"),
    ("BrowseDbRequest", dict(path=""), "空路径（默认当前目录）"),
    ("UserRequest", dict(username="u", role="管理员"), "正常用户请求"),
]:
    check("正常值放行：%s" % _desc, _accepted(_mn, **_data))

# 关键取舍：**不加 min_length** —— 空串不应被 Pydantic 拦成 422
# （登录/改密的「非空/强度」由 auth 层的校验负责，返回 400/401 更准确）
_r = _accepted("LoginRequest", username="", password="")
check("LoginRequest 空串不被 Pydantic 拦（保持 401 语义，非 422）", _r)
_r = _accepted("ChangePasswordRequest", old_password="", new_password="")
check("ChangePasswordRequest 空串不被 Pydantic 拦（保持 400 语义）", _r)

# 线上库必须没被动过
try:
    _c = sqlite3.connect("file:%s?mode=ro"
                          % os.path.join(PROJECT, "lease", "Data",
                                         "综合贸易-租赁合同.db").replace("\\", "/"),
                          uri=True)
    _n = list(_c.execute("select count(*) from contracts"))[0][0]
    _c.close()
    check("线上库 contracts 未被改动（58）", _n == 58, "实际 %d" % _n)
except Exception as _e:
    check("线上库 contracts 未被改动", False, str(_e))

# ------------------------------------------------------------ 汇总
print()
print("-" * 68)
print(f"结果: {COUNT[0] - len(FAILED)}/{COUNT[0]} 通过")
if FAILED:
    print("失败项:")
    for f in FAILED:
        print("  -", f)
    sys.exit(1)
print("全部通过 🎉")
