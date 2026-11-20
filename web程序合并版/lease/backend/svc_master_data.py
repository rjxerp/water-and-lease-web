"""主数据业务逻辑（从 services.py 拆出，2026-11-17）。

房屋 / 租户 / 房东 / 物业费 / 房屋类型 —— 基础档案的增删改查。
"""

from typing import List, Optional, Tuple

from db_utils import DatabaseUtils
from logger_module import log_error, log_info, log_warning, log_debug
# 2026-11-20：业务字段长度 / 数值上限校验（只依赖标准库，模块级导入不会成环）。
from svc_validation import (
    validate_house, validate_tenant, validate_landlord, validate_utility_fee,
)

# ================================================================ 基础资料
def list_houses(search: str = "") -> List[dict]:
    # 延迟导入：避免与 services 的循环依赖（services 又再导出本模块）。
    from services import _rows
    conn = None
    try:
        conn = DatabaseUtils.get_connection()
        if not conn:
            return []
        sql = "SELECT id, house_no, house_type, house_location, house_area, usage FROM houses"
        params = []
        if search:
            like = f"%{search}%"
            sql += " WHERE house_no LIKE ? OR house_type LIKE ? OR house_location LIKE ? OR usage LIKE ?"
            params = [like] * 4
        sql += " ORDER BY house_no"
        cursor = DatabaseUtils.execute_query(conn, sql, params)
        rows = _rows(cursor)
        keys = ["id", "house_no", "house_type", "house_location", "house_area", "usage"]
        return [dict(zip(keys, list(r) + [None] * (len(keys) - len(r)))) for r in rows]
    finally:
        if conn:
            DatabaseUtils.close_connection(conn)

def add_house(data: dict, username: str) -> Tuple[bool, str]:
    # 延迟导入：避免与 services 的循环依赖（services 又再导出本模块）。
    from services import _log_op
    house_no = (data.get("house_no") or "").strip()
    if not house_no:
        return False, "房屋编号不能为空"
    # 2026-11-20：字段长度 / 数值上限（此处原先只有「不能为空」）。
    err = validate_house(data)
    if err:
        return False, err
    conn = None
    try:
        conn = DatabaseUtils.get_connection()
        if not conn:
            return False, "无法获取数据库连接"
        cursor = conn.cursor()
        cursor.execute("SELECT id FROM houses WHERE house_no = ?", (house_no,))
        if cursor.fetchone():
            return False, "房屋编号已存在，请使用其他编号"
        usage = data.get("usage") or "商用"
        if usage == "全部":
            usage = "商用"
        cur = DatabaseUtils.execute_query(conn, "INSERT INTO houses (house_no, house_type, house_location, house_area, usage) VALUES (?, ?, ?, ?, ?)",
            (house_no, data.get("house_type"), data.get("house_location"), data.get("house_area"), usage))
        if cur is None:
            return False, "房屋编号已存在或数据不合法"
        conn.commit()
        _log_op(username, "基础资料", "添加房屋", "成功", f"编号: {house_no}")
        return True, "房屋资料添加成功"
    except Exception as e:
        return False, f"保存失败: {str(e)}"
    finally:
        if conn:
            DatabaseUtils.close_connection(conn)

def update_house(house_id: int, data: dict, username: str) -> Tuple[bool, str]:
    # 延迟导入：避免与 services 的循环依赖（services 又再导出本模块）。
    from services import _log_op
    house_no = (data.get("house_no") or "").strip()
    if not house_no:
        return False, "房屋编号不能为空"
    # 2026-11-20：字段长度 / 数值上限（表述见 add_house 处的说明）。
    err = validate_house(data)
    if err:
        return False, err
    conn = None
    try:
        conn = DatabaseUtils.get_connection()
        if not conn:
            return False, "无法获取数据库连接"
        cursor = conn.cursor()
        cursor.execute("SELECT id FROM houses WHERE house_no = ? AND id != ?", (house_no, house_id))
        if cursor.fetchone():
            return False, "房屋编号已存在，请使用其他编号"
        usage = data.get("usage") or "商用"
        if usage == "全部":
            usage = "商用"
        cur = DatabaseUtils.execute_query(conn, "UPDATE houses SET house_no=?, house_type=?, house_location=?, house_area=?, usage=? WHERE id=?",
            (house_no, data.get("house_type"), data.get("house_location"), data.get("house_area"), usage, house_id))
        if cur is None:
            return False, "房屋编号已存在或数据不合法"
        conn.commit()
        _log_op(username, "基础资料", "编辑房屋", "成功", f"ID: {house_id}")
        return True, "房屋资料编辑成功"
    except Exception as e:
        return False, f"保存失败: {str(e)}"
    finally:
        if conn:
            DatabaseUtils.close_connection(conn)

def delete_house(house_id: int, username: str) -> Tuple[bool, str]:
    # 延迟导入：避免与 services 的循环依赖（services 又再导出本模块）。
    from services import _log_op
    conn = None
    try:
        conn = DatabaseUtils.get_connection()
        if not conn:
            return False, "无法获取数据库连接"
        DatabaseUtils.execute_query(conn, "DELETE FROM houses WHERE id = ?", (house_id,))
        conn.commit()
        _log_op(username, "基础资料", "删除房屋", "成功", f"ID: {house_id}")
        return True, "房屋资料删除成功"
    except Exception as e:
        return False, f"删除失败: {str(e)}"
    finally:
        if conn:
            DatabaseUtils.close_connection(conn)

def list_tenants(search: str = "") -> List[dict]:
    # 延迟导入：避免与 services 的循环依赖（services 又再导出本模块）。
    from services import _rows
    conn = None
    try:
        conn = DatabaseUtils.get_connection()
        if not conn:
            return []
        sql = "SELECT id, tenant_name, contact_person, contact_id, contact_phone FROM tenants"
        params = []
        if search:
            like = f"%{search}%"
            sql += " WHERE tenant_name LIKE ? OR contact_person LIKE ? OR contact_phone LIKE ?"
            params = [like] * 3
        sql += " ORDER BY tenant_name"
        cursor = DatabaseUtils.execute_query(conn, sql, params)
        rows = _rows(cursor)
        keys = ["id", "tenant_name", "contact_person", "contact_id", "contact_phone"]
        return [dict(zip(keys, r)) for r in rows]
    finally:
        if conn:
            DatabaseUtils.close_connection(conn)

def add_tenant(data: dict, username: str) -> Tuple[bool, str]:
    # 延迟导入：避免与 services 的循环依赖（services 又再导出本模块）。
    from services import _log_op
    name = (data.get("tenant_name") or "").strip()
    if not name:
        return False, "承租人名称不能为空"
    # 2026-11-20：字段长度 / 数值上限。
    err = validate_tenant(data)
    if err:
        return False, err
    conn = None
    try:
        conn = DatabaseUtils.get_connection()
        if not conn:
            return False, "无法获取数据库连接"
        cursor = conn.cursor()
        cursor.execute("SELECT id FROM tenants WHERE tenant_name = ?", (name,))
        if cursor.fetchone():
            return False, "承租人名称已存在，请使用其他名称"
        cur = DatabaseUtils.execute_query(conn, "INSERT INTO tenants (tenant_name, contact_person, contact_id, contact_phone) VALUES (?, ?, ?, ?)",
            (name, data.get("contact_person"), data.get("contact_id"), data.get("contact_phone")))
        if cur is None:
            return False, "承租人名称已存在或数据不合法"
        conn.commit()
        _log_op(username, "基础资料", "添加承租人", "成功", f"名称: {name}")
        return True, "承租人资料添加成功"
    except Exception as e:
        return False, f"保存失败: {str(e)}"
    finally:
        if conn:
            DatabaseUtils.close_connection(conn)

def update_tenant(tenant_id: int, data: dict, username: str) -> Tuple[bool, str]:
    # 延迟导入：避免与 services 的循环依赖（services 又再导出本模块）。
    from services import _log_op
    name = (data.get("tenant_name") or "").strip()
    if not name:
        return False, "承租人名称不能为空"
    # 2026-11-20：字段长度 / 数值上限。
    err = validate_tenant(data)
    if err:
        return False, err
    conn = None
    try:
        conn = DatabaseUtils.get_connection()
        if not conn:
            return False, "无法获取数据库连接"
        cursor = conn.cursor()
        cursor.execute("SELECT id FROM tenants WHERE tenant_name = ? AND id != ?", (name, tenant_id))
        if cursor.fetchone():
            return False, "承租人名称已存在，请使用其他名称"
        cur = DatabaseUtils.execute_query(conn, "UPDATE tenants SET tenant_name=?, contact_person=?, contact_id=?, contact_phone=? WHERE id=?",
            (name, data.get("contact_person"), data.get("contact_id"), data.get("contact_phone"), tenant_id))
        if cur is None:
            return False, "承租人名称已存在或数据不合法"
        conn.commit()
        _log_op(username, "基础资料", "编辑承租人", "成功", f"ID: {tenant_id}")
        return True, "承租人资料编辑成功"
    except Exception as e:
        return False, f"保存失败: {str(e)}"
    finally:
        if conn:
            DatabaseUtils.close_connection(conn)

def delete_tenant(tenant_id: int, username: str) -> Tuple[bool, str]:
    # 延迟导入：避免与 services 的循环依赖（services 又再导出本模块）。
    from services import _log_op
    conn = None
    try:
        conn = DatabaseUtils.get_connection()
        if not conn:
            return False, "无法获取数据库连接"
        DatabaseUtils.execute_query(conn, "DELETE FROM tenants WHERE id = ?", (tenant_id,))
        conn.commit()
        _log_op(username, "基础资料", "删除承租人", "成功", f"ID: {tenant_id}")
        return True, "承租人资料删除成功"
    except Exception as e:
        return False, f"删除失败: {str(e)}"
    finally:
        if conn:
            DatabaseUtils.close_connection(conn)

def list_landlords() -> List[dict]:
    # 延迟导入：避免与 services 的循环依赖（services 又再导出本模块）。
    from services import _rows
    conn = None
    try:
        conn = DatabaseUtils.get_connection()
        if not conn:
            return []
        cursor = DatabaseUtils.execute_query(conn, "SELECT id, landlord_name, legal_representative, person_in_charge, contact_phone, is_default FROM landlords ORDER BY id")
        rows = _rows(cursor)
        keys = ["id", "landlord_name", "legal_representative", "person_in_charge", "contact_phone", "is_default"]
        return [dict(zip(keys, r)) for r in rows]
    finally:
        if conn:
            DatabaseUtils.close_connection(conn)

def add_landlord(data: dict, username: str) -> Tuple[bool, str]:
    # 延迟导入：避免与 services 的循环依赖（services 又再导出本模块）。
    from services import _log_op
    name = (data.get("landlord_name") or "").strip()
    if not name:
        return False, "出租方（甲方）不能为空"
    # 2026-11-20：字段长度 / 数值上限。
    err = validate_landlord(data)
    if err:
        return False, err
    conn = None
    try:
        conn = DatabaseUtils.get_connection()
        if not conn:
            return False, "无法获取数据库连接"
        cursor = conn.cursor()
        cursor.execute("SELECT id FROM landlords WHERE landlord_name = ?", (name,))
        if cursor.fetchone():
            return False, "出租方名称已存在，请使用其他名称"
        is_default = 1 if data.get("is_default") else 0
        if is_default:
            cursor.execute("UPDATE landlords SET is_default = 0")
        cur = DatabaseUtils.execute_query(conn, "INSERT INTO landlords (landlord_name, legal_representative, person_in_charge, contact_phone, is_default) VALUES (?, ?, ?, ?, ?)",
            (name, data.get("legal_representative"), data.get("person_in_charge"), data.get("contact_phone"), is_default))
        if cur is None:
            return False, "出租方名称已存在或数据不合法"
        conn.commit()
        _log_op(username, "基础资料", "添加出租人", "成功", f"名称: {name}")
        return True, "出租人资料添加成功"
    except Exception as e:
        return False, f"保存失败: {str(e)}"
    finally:
        if conn:
            DatabaseUtils.close_connection(conn)

def update_landlord(landlord_id: int, data: dict, username: str) -> Tuple[bool, str]:
    # 延迟导入：避免与 services 的循环依赖（services 又再导出本模块）。
    from services import _log_op
    name = (data.get("landlord_name") or "").strip()
    if not name:
        return False, "出租方（甲方）不能为空"
    # 2026-11-20：字段长度 / 数值上限。
    err = validate_landlord(data)
    if err:
        return False, err
    conn = None
    try:
        conn = DatabaseUtils.get_connection()
        if not conn:
            return False, "无法获取数据库连接"
        cursor = conn.cursor()
        cursor.execute("SELECT id FROM landlords WHERE landlord_name = ? AND id != ?", (name, landlord_id))
        if cursor.fetchone():
            return False, "出租方名称已存在，请使用其他名称"
        is_default = 1 if data.get("is_default") else 0
        if is_default:
            cursor.execute("UPDATE landlords SET is_default = 0")
        cur = DatabaseUtils.execute_query(conn, "UPDATE landlords SET landlord_name=?, legal_representative=?, person_in_charge=?, contact_phone=?, is_default=? WHERE id=?",
            (name, data.get("legal_representative"), data.get("person_in_charge"), data.get("contact_phone"), is_default, landlord_id))
        if cur is None:
            return False, "出租方名称已存在或数据不合法"
        conn.commit()
        _log_op(username, "基础资料", "编辑出租人", "成功", f"ID: {landlord_id}")
        return True, "出租人资料编辑成功"
    except Exception as e:
        return False, f"保存失败: {str(e)}"
    finally:
        if conn:
            DatabaseUtils.close_connection(conn)

def delete_landlord(landlord_id: int, username: str) -> Tuple[bool, str]:
    # 延迟导入：避免与 services 的循环依赖（services 又再导出本模块）。
    from services import _log_op
    conn = None
    try:
        conn = DatabaseUtils.get_connection()
        if not conn:
            return False, "无法获取数据库连接"
        DatabaseUtils.execute_query(conn, "DELETE FROM landlords WHERE id = ?", (landlord_id,))
        conn.commit()
        _log_op(username, "基础资料", "删除出租人", "成功", f"ID: {landlord_id}")
        return True, "出租人资料删除成功"
    except Exception as e:
        return False, f"删除失败: {str(e)}"
    finally:
        if conn:
            DatabaseUtils.close_connection(conn)

def list_utility_fees() -> List[dict]:
    conn = None
    try:
        conn = DatabaseUtils.get_connection()
        if not conn:
            return []
        # 注意：必须用普通游标而非 execute_query（MoneyCursor 按列名跨表转换金额，
        # utility_fee 表未迁移（存元），若走 MoneyCursor 会被误 /100 显示为 0.06 等错误值。
        # 原版 basic_data_modules.py:2022 也是使用 self.conn.cursor() 普通游标读取。
        cursor = conn.cursor()
        cursor.execute("SELECT id, house_type, water_fee, electricity_fee FROM utility_fee ORDER BY house_type")
        rows = cursor.fetchall()
        keys = ["id", "house_type", "water_fee", "electricity_fee"]
        return [dict(zip(keys, r)) for r in rows]
    finally:
        if conn:
            DatabaseUtils.close_connection(conn)

def add_utility_fee(data: dict, username: str) -> Tuple[bool, str]:
    # 延迟导入：避免与 services 的循环依赖（services 又再导出本模块）。
    from services import _log_op
    house_type = (data.get("house_type") or "").strip()
    if not house_type:
        return False, "房屋类型不能为空"
    if house_type == "全部":
        return False, "不能选择'全部'作为房屋类型"
    # 2026-11-20：字段长度 / 数值上限（非负校验仍在下方，文案不改）。
    err = validate_utility_fee(data)
    if err:
        return False, err
    try:
        water_fee = float(data.get("water_fee") or 0)
        electricity_fee = float(data.get("electricity_fee") or 0)
        if water_fee < 0 or electricity_fee < 0:
            return False, "水费和电费标准不能为负数"
    except ValueError:
        return False, "水费和电费标准必须是数字"
    conn = None
    try:
        conn = DatabaseUtils.get_connection()
        if not conn:
            return False, "无法获取数据库连接"
        cursor = conn.cursor()
        cursor.execute("SELECT id FROM utility_fee WHERE house_type = ?", (house_type,))
        if cursor.fetchone():
            return False, f"{house_type}的水电费标准已存在，请使用其他房屋类型"
        cur = DatabaseUtils.execute_query(conn, "INSERT INTO utility_fee (house_type, water_fee, electricity_fee) VALUES (?, ?, ?)",
            (house_type, water_fee, electricity_fee))
        if cur is None:
            return False, "该房屋类型的水电费标准已存在"
        conn.commit()
        _log_op(username, "基础资料", "添加水电费标准", "成功", f"房屋类型: {house_type}")
        return True, "水电费标准添加成功"
    except Exception as e:
        return False, f"保存失败: {str(e)}"
    finally:
        if conn:
            DatabaseUtils.close_connection(conn)

def update_utility_fee(fee_id: int, data: dict, username: str) -> Tuple[bool, str]:
    # 延迟导入：避免与 services 的循环依赖（services 又再导出本模块）。
    from services import _log_op
    # 2026-11-20：字段长度 / 数值上限（非负校验仍在下方，文案不改）。
    err = validate_utility_fee(data)
    if err:
        return False, err
    try:
        water_fee = float(data.get("water_fee") or 0)
        electricity_fee = float(data.get("electricity_fee") or 0)
        if water_fee < 0 or electricity_fee < 0:
            return False, "水费和电费标准不能为负数"
    except ValueError:
        return False, "水费和电费标准必须是数字"
    conn = None
    try:
        conn = DatabaseUtils.get_connection()
        if not conn:
            return False, "无法获取数据库连接"
        cur = DatabaseUtils.execute_query(conn, "UPDATE utility_fee SET water_fee=?, electricity_fee=? WHERE id=?",
            (water_fee, electricity_fee, fee_id))
        if cur is None:
            return False, "水电费标准保存失败（数据不合法）"
        conn.commit()
        _log_op(username, "基础资料", "编辑水电费标准", "成功", f"ID: {fee_id}")
        return True, "水电费标准编辑成功"
    except Exception as e:
        return False, f"保存失败: {str(e)}"
    finally:
        if conn:
            DatabaseUtils.close_connection(conn)

def delete_utility_fee(fee_id: int, username: str) -> Tuple[bool, str]:
    # 延迟导入：避免与 services 的循环依赖（services 又再导出本模块）。
    from services import _log_op
    conn = None
    try:
        conn = DatabaseUtils.get_connection()
        if not conn:
            return False, "无法获取数据库连接"
        DatabaseUtils.execute_query(conn, "DELETE FROM utility_fee WHERE id = ?", (fee_id,))
        conn.commit()
        _log_op(username, "基础资料", "删除水电费标准", "成功", f"ID: {fee_id}")
        return True, "水电费标准删除成功"
    except Exception as e:
        return False, f"删除失败: {str(e)}"
    finally:
        if conn:
            DatabaseUtils.close_connection(conn)

def get_house_types() -> List[str]:
    # 延迟导入：避免与 services 的循环依赖（services 又再导出本模块）。
    from services import _rows
    conn = None
    try:
        conn = DatabaseUtils.get_connection()
        if not conn:
            return []
        cursor = DatabaseUtils.execute_query(conn, "SELECT DISTINCT house_type FROM houses WHERE house_type IS NOT NULL AND house_type != '' ORDER BY house_type")
        return [r[0] for r in _rows(cursor)]
    finally:
        if conn:
            DatabaseUtils.close_connection(conn)
