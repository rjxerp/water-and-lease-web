# -*- coding: utf-8 -*-
"""业务字段长度 / 数值上限校验回归（2026-11-20）

覆盖两件事：

[A] 校验函数本身的边界
  · 正好上限放行、上限 + 1 拒绝
  · 空值 / 缺失 / 非数字 / bool / 负数 **不在这里拒** ——
    这些文案归 normalize_amount 与业务层的「不能为空 / 不能为负」，
    校验层抢走会改变既有中文提示与状态码语义
  · 金额的元→分换算不在这里做（由 db_money_layer 负责，避免双重换算）
  · 日期允许带时间后缀（历史数据有 'YYYY-MM-DD 00:00:00'）

[B] 各 svc 入口确实接上了校验
  · 用 **AST 结构断言**（找函数体内对 validate_* 的调用），
    不匹配源码字面文本 —— 字符串常是拼接的，字面断言会恒假红

本用例是**纯函数校验**，不连库、不写库。
"""
import ast
import io
import os
import sys

BASE = os.path.dirname(os.path.abspath(__file__))          # lease/backend
sys.path.insert(0, BASE)

import svc_validation as V  # noqa: E402

FAILED = []
COUNT = [0]


def check(name, cond, extra=""):
    COUNT[0] += 1
    if cond:
        print("  ✓ %s" % name)
    else:
        FAILED.append(name)
        print("  ✗ %s %s" % (name, extra))


def expect_ok(name, err):
    check(name, err is None, "实际: %r" % (err,))


def expect_err(name, err, must_contain=""):
    ok = isinstance(err, str) and err != ""
    if ok and must_contain:
        ok = must_contain in err
    check(name, ok, "实际: %r" % (err,))


# ================================================================
# [A] 校验函数边界
# ================================================================
print("=" * 68)
print("[A] 校验函数边界")
print("=" * 68)

# ---- 上限常量与 water 侧口径一致
_L = V.limits()
check("文本上限 255（与 water 一致）", _L["text"] == 255, _L["text"])
check("长文本上限 1000（与 water 一致）", _L["long_text"] == 1000, _L["long_text"])
check("路径上限 1024", _L["path"] == 1024, _L["path"])
check("单笔金额上限 1 亿", _L["amount"] == 100000000.0, _L["amount"])

# ---- 文本
expect_ok("255 字符文本放行", V.check_text({"x": "字" * 255}, "x", "房屋地址"))
expect_err("256 字符文本被拒", V.check_text({"x": "字" * 256}, "x", "房屋地址"), "255")
expect_ok("空串不在这里拒（必填由业务层判断）",
          V.check_text({"x": ""}, "x", "房屋地址"))
expect_ok("None 不在这里拒", V.check_text({"x": None}, "x", "房屋地址"))
expect_ok("字段缺失不在这里拒", V.check_text({}, "x", "房屋地址"))
expect_ok("数字型值按文本长度计（不误拒）",
          V.check_text({"x": 12345}, "x", "房屋地址"))
expect_ok("data 不是 dict 不抛异常", V.check_text(None, "x", "房屋地址"))
expect_err("列表值被拒（类型不合法）",
           V.check_text({"x": ["a"]}, "x", "房屋地址"), "格式")
expect_err("超长提示含具体上限", V.check_text({"x": "a" * 300}, "x", "房屋地址"),
           "不能超过 255")

# ---- 长文本 / 路径 / 电话
check("1000 字符长文本放行",
      V.check_text({"x": "c" * 1000}, "x", "备注", V.MAX_LONG_TEXT) is None)
expect_err("1001 字符长文本被拒",
           V.check_text({"x": "c" * 1001}, "x", "备注", V.MAX_LONG_TEXT), "1000")
check("1024 字符路径放行",
      V.check_text({"x": "p" * 1024}, "x", "附件路径", V.MAX_PATH) is None)
expect_err("1025 字符路径被拒",
           V.check_text({"x": "p" * 1025}, "x", "附件路径", V.MAX_PATH), "1024")
check("32 字符电话放行",
      V.check_text({"x": "1" * 32}, "x", "联系电话", V.MAX_PHONE) is None)
expect_err("33 字符电话被拒",
           V.check_text({"x": "1" * 33}, "x", "联系电话", V.MAX_PHONE), "32")

# ---- 数值上限
check("金额正好 1 亿放行",
      V.check_number({"x": 100000000}, "x", "月租金", V.MAX_AMOUNT) is None)
expect_err("金额超过 1 亿被拒",
           V.check_number({"x": 100000001}, "x", "月租金", V.MAX_AMOUNT), "上限")
check("字符串金额 '5000' 放行（换算交给 db_money_layer）",
      V.check_number({"x": "5000"}, "x", "月租金", V.MAX_AMOUNT) is None)
expect_err("字符串金额 '100000001' 同样被拒",
           V.check_number({"x": "100000001"}, "x", "月租金", V.MAX_AMOUNT), "上限")
check("非数字 'abc' 不在这里拒（文案归 normalize_amount）",
      V.check_number({"x": "abc"}, "x", "月租金", V.MAX_AMOUNT) is None)
check("bool 不在这里拒（归 normalize_amount）",
      V.check_number({"x": True}, "x", "月租金", V.MAX_AMOUNT) is None)
check("负数不在这里拒（非负校验在业务层）",
      V.check_number({"x": -5}, "x", "月租金", V.MAX_AMOUNT) is None)
check("空串金额不在这里拒",
      V.check_number({"x": ""}, "x", "月租金", V.MAX_AMOUNT) is None)
check("面积 1000000 放行",
      V.check_number({"x": 1000000}, "x", "房屋面积", V.MAX_AREA) is None)
expect_err("面积 1000001 被拒",
           V.check_number({"x": 1000001}, "x", "房屋面积", V.MAX_AREA), "上限")

# ---- 日期
check("YYYY-MM-DD 日期放行", V.check_date({"x": "2026-11-20"}, "x", "收款日期") is None)
check("带时间后缀的日期放行",
      V.check_date({"x": "2026-11-20 00:00:00"}, "x", "收款日期") is None)
expect_err("斜杠格式日期被拒", V.check_date({"x": "2026/11/20"}, "x", "收款日期"),
           "YYYY-MM-DD")
expect_err("不存在的日期被拒", V.check_date({"x": "2026-13-01"}, "x", "收款日期"),
           "YYYY-MM-DD")
expect_err("过短日期被拒", V.check_date({"x": "2026-1"}, "x", "收款日期"),
           "YYYY-MM-DD")
check("空日期不在这里拒（可选字段）",
      V.check_date({"x": ""}, "x", "开票日期") is None)
check("None 日期不在这里拒", V.check_date({"x": None}, "x", "开票日期") is None)

# ---- 组合校验：正常数据必须全部放行（不误伤现有业务）
_CONTRACT = dict(
    contract_no="HT2026001", sign_date="2026-01-01", start_date="2026-01-01",
    end_date="2026-12-31", house_no="A-101", house_location="某路 1 号",
    house_area=120.5, lessor="邵阳市综合贸易总公司", lessee="经纬通讯",
    tenant="张三", tenant_id="430500199001011234", tenant_phone="13800000000",
    status="执行中", payment_method="月付", monthly_rent=5000,
    quarterly_rent=15000, deposit=10000, annual_rent=60000, total_rent=60000,
    usage="商用", utility_method="租户自付", water_fee=5, electricity_fee=1.2,
    remarks="备注", house_type="门面", attachment_path="Data/attach/a.pdf",
    renewed_from=None, payment_status="未结清",
)
expect_ok("正常合同数据放行", V.validate_contract(dict(_CONTRACT)))
expect_err("合同备注超 1000 字被拒",
           V.validate_contract(dict(_CONTRACT, remarks="备" * 1001)), "备注")
expect_err("合同房屋地址超 255 字被拒",
           V.validate_contract(dict(_CONTRACT, house_location="地" * 256)), "房屋地址")
expect_err("合同附件路径超 1024 被拒",
           V.validate_contract(dict(_CONTRACT, attachment_path="p" * 1025)), "附件路径")
expect_err("合同起租日期格式错误被拒",
           V.validate_contract(dict(_CONTRACT, start_date="2026/01/01")), "YYYY-MM-DD")
expect_err("合同月租金超 1 亿被拒",
           V.validate_contract(dict(_CONTRACT, monthly_rent=100000001)), "上限")
expect_err("合同联系电话超 32 被拒",
           V.validate_contract(dict(_CONTRACT, contact_phone="1" * 33)), "联系电话")

_HOUSE = dict(house_no="A-101", house_type="门面", house_location="某路 1 号",
              house_area=120.5, usage="商用")
expect_ok("正常房屋数据放行", V.validate_house(dict(_HOUSE)))
expect_err("房屋地址超 255 被拒",
           V.validate_house(dict(_HOUSE, house_location="地" * 256)), "房屋地址")
expect_err("房屋面积超上限被拒",
           V.validate_house(dict(_HOUSE, house_area=1000001)), "面积")

_TENANT = dict(tenant_name="张三", contact_person="张三",
               contact_id="430500199001011234", contact_phone="13800000000")
expect_ok("正常承租人数据放行", V.validate_tenant(dict(_TENANT)))
expect_err("承租人名称超 255 被拒",
           V.validate_tenant(dict(_TENANT, tenant_name="名" * 256)), "承租人名称")
expect_err("承租人电话超 32 被拒",
           V.validate_tenant(dict(_TENANT, contact_phone="1" * 33)), "联系电话")

_LANDLORD = dict(landlord_name="邵阳市综合贸易总公司", legal_representative="李四",
                 person_in_charge="王五", contact_phone="0739-1234567")
expect_ok("正常出租方数据放行", V.validate_landlord(dict(_LANDLORD)))
expect_err("出租方名称超 255 被拒",
           V.validate_landlord(dict(_LANDLORD, landlord_name="公" * 256)), "出租方")

_FEE = dict(house_type="门面", water_fee=5, electricity_fee=1.2)
expect_ok("正常水电费标准放行", V.validate_utility_fee(dict(_FEE)))
expect_err("水电费标准超 1 亿被拒",
           V.validate_utility_fee(dict(_FEE, water_fee=100000001)), "水费标准")

expect_ok("正常笔记放行", V.validate_note("工作记录", "内容"))
expect_err("笔记名称超 255 被拒", V.validate_note("名" * 256, "内容"), "笔记名称")
expect_err("笔记内容超 1000 被拒", V.validate_note("工作记录", "c" * 1001), "笔记内容")

_RENT = dict(contract_no="HT2026001", lessee="经纬通讯", tenant="张三",
             receipt_date="2026-02-01", amount=5000, period_start="2026-01-01",
             period_end="2026-01-31", account="建行 6222", invoice_date="2026-02-05",
             description="1 月租金", house_no="A-101", payment_method="转账",
             monthly_rent="5000")
expect_ok("正常租金记录放行", V.validate_rent_record(dict(_RENT)))
expect_err("收款说明超 1000 被拒",
           V.validate_rent_record(dict(_RENT, description="说" * 1001)), "收款说明")
expect_err("收款金额超 1 亿被拒",
           V.validate_rent_record(dict(_RENT, amount=100000001)), "收款金额")
expect_err("收款日期格式错误被拒",
           V.validate_rent_record(dict(_RENT, receipt_date="2026.02.01")), "YYYY-MM-DD")


# ================================================================
# [B] 各 svc 入口确实接上了校验（AST 结构断言）
# ================================================================
print()
print("=" * 68)
print("[B] svc 入口接线（AST）")
print("=" * 68)


def _calls_of(file_name, func_name):
    """返回该函数体内所有 `xxx(...)` 形式的被调函数名集合。"""
    path = os.path.join(BASE, file_name)
    try:
        with io.open(path, encoding="utf-8") as f:
            tree = ast.parse(f.read())
    except (OSError, SyntaxError) as e:
        return set(), str(e)
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == func_name:
            names = set()
            for sub in ast.walk(node):
                if isinstance(sub, ast.Call) and isinstance(sub.func, ast.Name):
                    names.add(sub.func.id)
            return names, ""
    return set(), "函数不存在"


_WIRING = (
    ("svc_contracts.py", "add_contract", "validate_contract"),
    ("svc_contracts.py", "update_contract", "validate_contract"),
    ("svc_master_data.py", "add_house", "validate_house"),
    ("svc_master_data.py", "update_house", "validate_house"),
    ("svc_master_data.py", "add_tenant", "validate_tenant"),
    ("svc_master_data.py", "update_tenant", "validate_tenant"),
    ("svc_master_data.py", "add_landlord", "validate_landlord"),
    ("svc_master_data.py", "update_landlord", "validate_landlord"),
    ("svc_master_data.py", "add_utility_fee", "validate_utility_fee"),
    ("svc_master_data.py", "update_utility_fee", "validate_utility_fee"),
    ("svc_notes.py", "save_note", "validate_note"),
    ("svc_rents.py", "add_rent_record", "validate_rent_record"),
    ("svc_rents.py", "update_rent_record", "validate_rent_record"),
)

for _f, _fn, _target in _WIRING:
    _names, _why = _calls_of(_f, _fn)
    check("%s.%s 调用了 %s" % (_f, _fn, _target),
          _target in _names, _why or "函数体内未见该调用")

# 反向守卫：校验层不得 import services（会成环）
try:
    with io.open(os.path.join(BASE, "svc_validation.py"), encoding="utf-8") as _vf:
        _vtree = ast.parse(_vf.read())
except (OSError, SyntaxError) as _e:
    _vtree = None
    check("svc_validation.py 可解析", False, str(_e))

if _vtree is not None:
    _imported = set()
    for _node in ast.walk(_vtree):
        if isinstance(_node, ast.Import):
            for _a in _node.names:
                _imported.add(_a.name.split(".")[0])
        elif isinstance(_node, ast.ImportFrom):
            if _node.module:
                _imported.add(_node.module.split(".")[0])
    check("校验模块只依赖标准库（不 import services / db_utils）",
          not ({"services", "db_utils", "svc_contracts", "svc_rents"} & _imported),
          "实际 import: %s" % sorted(_imported))


# ------------------------------------------------------------ 汇总
print()
print("-" * 68)
print("结果: %d/%d 通过" % (COUNT[0] - len(FAILED), COUNT[0]))
if FAILED:
    print("失败项:")
    for _f in FAILED:
        print("  -", _f)
    sys.exit(1)
print("全部通过 🎉")
