# -*- coding: utf-8 -*-
"""业务字段长度 / 数值上限校验（2026-11-20 新增）。

背景
----
Pydantic 请求模型只挡住了请求体**顶层**的几个字段（用户名 / 密码 / 笔记名 /
内容 / 路径），而 lease 的业务写入接口几乎全是 `data: dict`（合同 / 房屋 /
承租人 / 出租人 / 水电费标准 / 租金记录），里面 25+ 个字段此前**零校验**：
任意长度文本、任意大小金额都会被原样写进 SQLite。典型放大点：

  · contracts.remarks / house_location / usage   —— 单行可写几 MB
  · notes.content                                 —— 可当写放大入口
  · rent_records.description / account            —— 同上
  · monthly_rent / deposit / amount               —— 只校验了「非负」，没有上限，
                                                     1000000000000 也能入库

本模块把这些硬上限收口到一处，各 svc 入口只需一行：

    err = validate_contract(data)
    if err:
        return False, err

设计取舍（改前先想清楚）
------------------------
① **只做硬拒绝**：太长 / 太离谱才拒；空的、短的不在这里管 ——
   「不能为空」「密码强度」仍由各自的业务校验负责，报错文案与状态码维持原样。
② **不改返回值契约**：校验函数返回 `None`（通过）或中文字符串（原因），
   调用方 `return False, err` 即可，与既有的 `(bool, str)` 契约一致。
③ **不改数据类型、不做换算**：只检查不转换。金额的元→分换算仍由
   db_money_layer 负责，这里不碰，避免出现「两处都换算」的双重错误。
   非数字（'abc' / bool）**不在这里拒**，交给 normalize_amount 给中文提示。
④ **不校验跨字段业务规则**（如起租 ≤ 到期）：那属于业务语义，
   改变了会动到既有用例的预期，本次只做长度与数值上限。
⑤ 上限口径与 water 侧对齐：文本 255 / 长文本 1000 / 路径 1024；
   电话 32；编号类 64；金额单笔上限 1 亿元。
"""
import datetime

from typing import Optional

# ---------------------------------------------------------------- 上限常量
MAX_TEXT = 255          # 单行文本（地址、名称、用途…）
MAX_LONG_TEXT = 1000    # 备注 / 说明类长文本
MAX_PATH = 1024         # 文件路径
MAX_PHONE = 32          # 电话 / 手机
MAX_ID = 64             # 证件号
MAX_CODE = 64           # 合同编号 / 房屋编号
MAX_SHORT = 64          # 状态 / 付款方式 / 房屋类型
MAX_AREA = 1000000.0    # 面积上限（平方米）
MAX_AMOUNT = 100000000.0  # 单笔金额上限（元，1 亿）


def limits() -> dict:
    """返回全部上限 —— 供测试与文档核对，避免常量在别处再抄一遍。"""
    return {
        "text": MAX_TEXT,
        "long_text": MAX_LONG_TEXT,
        "path": MAX_PATH,
        "phone": MAX_PHONE,
        "id": MAX_ID,
        "code": MAX_CODE,
        "short": MAX_SHORT,
        "area": MAX_AREA,
        "amount": MAX_AMOUNT,
    }


# ---------------------------------------------------------------- 单字段校验
def _value_of(data, field):
    """安全取值：data 不是 dict 时按缺失处理（不抛异常）。"""
    if not isinstance(data, dict):
        return None
    return data.get(field)


def _len_of(value) -> int:
    """把值当文本估长度；str() 失败时按 0 计（不因脏值崩掉整个请求）。"""
    try:
        return len(str(value))
    except Exception:
        return 0


def check_text(data, field: str, label: str, max_len: int = MAX_TEXT) -> Optional[str]:
    """文本字段长度上限。空值 / 缺失放行（必填由业务层判断）。"""
    value = _value_of(data, field)
    if value is None:
        return None
    if isinstance(value, (list, tuple, set, dict)):
        return "%s格式不合法（不支持列表 / 对象）" % label
    if _len_of(value) > max_len:
        return "%s过长（不能超过 %d 个字符）" % (label, max_len)
    return None


def check_number(data, field: str, label: str,
                 max_value: float = MAX_AMOUNT) -> Optional[str]:
    """数值字段上限。

    非数字、bool、负数**一律放行** —— 这些情况的文案归 normalize_amount /
    业务层的「不能为负数」负责，这里只挡「数值大到不合理」。
    """
    value = _value_of(data, field)
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        return None
    try:
        num = float(value)
    except (TypeError, ValueError):
        try:
            num = float(str(value).strip())
        except (TypeError, ValueError):
            return None          # 非数字：把中文提示留给业务层
    if num != num:                # NaN
        return None
    if num > max_value:
        return "%s超出上限（不能超过 %s）" % (label, format(max_value, ",.0f"))
    return None


def check_date(data, field: str, label: str) -> Optional[str]:
    """日期格式校验（YYYY-MM-DD）。空值放行。

    允许带时间后缀（'2026-11-20 00:00:00'）—— 只校验前 10 个字符，
    避免把历史数据里的时间戳格式误判为非法。
    """
    value = _value_of(data, field)
    if value is None or value == "":
        return None
    if isinstance(value, (list, tuple, set, dict)):
        return "%s格式应为 YYYY-MM-DD" % label
    s = str(value).strip()
    if not s:
        return None
    if len(s) < 10:
        return "%s格式应为 YYYY-MM-DD" % label
    try:
        datetime.datetime.strptime(s[:10], "%Y-%m-%d")
    except ValueError:
        return "%s格式应为 YYYY-MM-DD" % label
    return None


# ---------------------------------------------------------------- 组合校验
def _run(data, checks) -> Optional[str]:
    """按 (类型, 字段, 标签, 上限) 列表依次校验，返回第一个错误。"""
    for item in checks:
        kind = item[0]
        if kind == "text":
            err = check_text(data, item[1], item[2], item[3])
        elif kind == "num":
            err = check_number(data, item[1], item[2], item[3])
        elif kind == "date":
            err = check_date(data, item[1], item[2])
        else:
            err = None
        if err:
            return err
    return None


def validate_contract(data) -> Optional[str]:
    """合同新增 / 编辑的字段上限校验。"""
    return _run(data, (
        ("text", "contract_no", "合同编号", MAX_CODE),
        ("date", "sign_date", "签约日期"),
        ("date", "start_date", "起租日期"),
        ("date", "end_date", "到期日期"),
        ("text", "house_no", "房屋编号", MAX_CODE),
        ("text", "house_location", "房屋地址", MAX_TEXT),
        ("num", "house_area", "房屋面积", MAX_AREA),
        ("text", "lessor", "出租方（甲方）", MAX_TEXT),
        ("text", "legal_representative", "法定代表人", MAX_TEXT),
        ("text", "person_in_charge", "负责人", MAX_TEXT),
        ("text", "contact_phone", "联系电话", MAX_PHONE),
        ("text", "lessee", "承租方（乙方）", MAX_TEXT),
        ("text", "tenant", "承租人", MAX_TEXT),
        ("text", "tenant_id", "承租人证件号", MAX_ID),
        ("text", "tenant_phone", "承租人电话", MAX_PHONE),
        ("text", "status", "合同状态", MAX_SHORT),
        ("text", "payment_method", "付款方式", MAX_SHORT),
        ("text", "usage", "房屋用途", MAX_TEXT),
        ("text", "utility_method", "水电费承担方式", MAX_TEXT),
        ("text", "remarks", "备注", MAX_LONG_TEXT),
        ("text", "house_type", "房屋类型", MAX_SHORT),
        ("text", "attachment_path", "合同附件路径", MAX_PATH),
        ("text", "renewed_from", "续签来源合同编号", MAX_CODE),
        ("num", "monthly_rent", "月租金", MAX_AMOUNT),
        ("num", "quarterly_rent", "季租金", MAX_AMOUNT),
        ("num", "deposit", "押金", MAX_AMOUNT),
        ("num", "water_fee", "水费", MAX_AMOUNT),
        ("num", "electricity_fee", "电费", MAX_AMOUNT),
    ))


def validate_house(data) -> Optional[str]:
    """房屋档案的字段上限校验。"""
    return _run(data, (
        ("text", "house_no", "房屋编号", MAX_CODE),
        ("text", "house_type", "房屋类型", MAX_SHORT),
        ("text", "house_location", "房屋地址", MAX_TEXT),
        ("num", "house_area", "房屋面积", MAX_AREA),
        ("text", "usage", "房屋用途", MAX_SHORT),
        ("text", "status", "房屋状态", MAX_SHORT),
    ))


def validate_tenant(data) -> Optional[str]:
    """承租人档案的字段上限校验。"""
    return _run(data, (
        ("text", "tenant_name", "承租人名称", MAX_TEXT),
        ("text", "contact_person", "联系人", MAX_TEXT),
        ("text", "contact_id", "证件号", MAX_ID),
        ("text", "contact_phone", "联系电话", MAX_PHONE),
    ))


def validate_landlord(data) -> Optional[str]:
    """出租方档案的字段上限校验。"""
    return _run(data, (
        ("text", "landlord_name", "出租方（甲方）", MAX_TEXT),
        ("text", "legal_representative", "法定代表人", MAX_TEXT),
        ("text", "person_in_charge", "负责人", MAX_TEXT),
        ("text", "contact_phone", "联系电话", MAX_PHONE),
        ("text", "address", "地址", MAX_TEXT),
    ))


def validate_utility_fee(data) -> Optional[str]:
    """水电费标准的字段上限校验（非负校验仍在 svc 层）。"""
    return _run(data, (
        ("text", "house_type", "房屋类型", MAX_SHORT),
        ("num", "water_fee", "水费标准", MAX_AMOUNT),
        ("num", "electricity_fee", "电费标准", MAX_AMOUNT),
    ))


def validate_note(note_name, content) -> Optional[str]:
    """便签字段上限校验。"""
    err = check_text({"note_name": note_name}, "note_name", "笔记名称", MAX_TEXT)
    if err:
        return err
    return check_text({"content": content}, "content", "笔记内容", MAX_LONG_TEXT)


def validate_rent_record(data) -> Optional[str]:
    """租金记录的字段上限校验。"""
    return _run(data, (
        ("text", "contract_no", "合同编号", MAX_CODE),
        ("text", "lessee", "承租方（乙方）", MAX_TEXT),
        ("text", "tenant", "承租人", MAX_TEXT),
        ("date", "receipt_date", "收款日期"),
        ("date", "period_start", "费用起始日期"),
        ("date", "period_end", "费用截止日期"),
        ("date", "invoice_date", "开票日期"),
        ("text", "account", "收款账户", MAX_TEXT),
        ("text", "description", "收款说明", MAX_LONG_TEXT),
        ("text", "house_no", "房屋编号", MAX_CODE),
        ("text", "payment_method", "付款方式", MAX_SHORT),
        ("text", "monthly_rent", "月租金（文本列）", MAX_SHORT),
        ("num", "amount", "收款金额", MAX_AMOUNT),
    ))
