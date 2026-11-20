"""便签与软件信息（从 services.py 拆出，2026-11-17）。
"""

from typing import List, Optional, Tuple

from db_utils import DatabaseUtils
from logger_module import log_error, log_info, log_warning, log_debug
# 2026-11-20：便签字段长度上限（notes.content 曾是写放大入口）。
from svc_validation import validate_note

# ================================================================ 笔记
def list_notes() -> List[dict]:
    # 延迟导入：避免与 services 的循环依赖（services 又再导出本模块）。
    from services import _rows
    conn = None
    try:
        conn = DatabaseUtils.get_connection()
        if not conn:
            return []
        cursor = DatabaseUtils.execute_query(conn, "SELECT id, note_name, content, created_at, updated_at FROM notes ORDER BY updated_at DESC")
        rows = _rows(cursor)
        keys = ["id", "note_name", "content", "created_at", "updated_at"]
        return [dict(zip(keys, r)) for r in rows]
    finally:
        if conn:
            DatabaseUtils.close_connection(conn)

def get_note(note_id: int) -> Optional[dict]:
    conn = None
    try:
        conn = DatabaseUtils.get_connection()
        if not conn:
            return None
        cursor = DatabaseUtils.execute_query(conn, "SELECT id, note_name, content, created_at, updated_at FROM notes WHERE id = ?", (note_id,))
        row = cursor.fetchone() if cursor else None
        if row is None:
            return None
        keys = ["id", "note_name", "content", "created_at", "updated_at"]
        return dict(zip(keys, row))
    finally:
        if conn:
            DatabaseUtils.close_connection(conn)

def save_note(note_id: Optional[int], note_name: str, content: str, username: str) -> Tuple[bool, str, Optional[int]]:
    # 延迟导入：避免与 services 的循环依赖（services 又再导出本模块）。
    from services import _log_op, _now_str
    note_name = (note_name or "").strip()
    if not note_name:
        return False, "笔记名称不能为空", None
    # 2026-11-20：笔记名 255 / 内容 1000 的硬上限（Pydantic 只挡请求体顶层，
    # 但内部调用与将来的入口仍需这一层）。
    err = validate_note(note_name, content)
    if err:
        return False, err, None
    now = _now_str()
    conn = None
    try:
        conn = DatabaseUtils.get_connection()
        if not conn:
            return False, "无法获取数据库连接", None
        if note_id:
            cur = DatabaseUtils.execute_query(conn, "UPDATE notes SET note_name=?, content=?, updated_at=? WHERE id=?",
                (note_name, content, now, note_id))
            if cur is None:
                return False, "笔记保存失败（名称可能已存在）", None
            conn.commit()
            _log_op(username, "笔记", "保存笔记", "成功", f"笔记: {note_name}")
            return True, "笔记保存成功", note_id
        else:
            cursor = conn.cursor()
            cursor.execute("SELECT id FROM notes WHERE note_name = ?", (note_name,))
            if cursor.fetchone():
                return False, "笔记名称已存在", None
            cur = DatabaseUtils.execute_query(conn, "INSERT INTO notes (note_name, content, created_at, updated_at) VALUES (?, ?, ?, ?)",
                (note_name, content, now, now))
            if cur is None:
                return False, "笔记创建失败", None
            conn.commit()
            try:
                new_id = cur.lastrowid
            except Exception:
                new_id = conn.cursor().lastrowid
            _log_op(username, "笔记", "新建笔记", "成功", f"笔记: {note_name}")
            return True, "笔记创建成功", new_id
    except Exception as e:
        return False, f"保存失败: {str(e)}", None
    finally:
        if conn:
            DatabaseUtils.close_connection(conn)

def delete_note(note_id: int, username: str) -> Tuple[bool, str]:
    # 延迟导入：避免与 services 的循环依赖（services 又再导出本模块）。
    from services import _log_op
    conn = None
    try:
        conn = DatabaseUtils.get_connection()
        if not conn:
            return False, "无法获取数据库连接"
        DatabaseUtils.execute_query(conn, "DELETE FROM notes WHERE id = ?", (note_id,))
        conn.commit()
        _log_op(username, "笔记", "删除笔记", "成功", f"ID: {note_id}")
        return True, "笔记删除成功"
    except Exception as e:
        return False, f"删除失败: {str(e)}"
    finally:
        if conn:
            DatabaseUtils.close_connection(conn)

# ================================================================ 系统设置
def get_software_info() -> dict:
    # 延迟导入：避免与 services 的循环依赖（services 又再导出本模块）。
    from services import _rows
    # 版本号兜底值取自**单一源** version.py，不再硬编码字符串 ——
    # 2026-11-19 修正：此处原硬编码 "v2.2.6"，而单一源已是 v2.3.6，
    # 数据库一旦缺 version 键，界面就会退回一个远旧版本号（老毛病）。
    from version import APP_VERSION as _APP_VERSION
    conn = None
    try:
        conn = DatabaseUtils.get_connection()
        if not conn:
            return {}
        cursor = DatabaseUtils.execute_query(conn, "SELECT key, value FROM system_params")
        rows = _rows(cursor)
        d = {r[0]: r[1] for r in rows}
        return {
            "brand": d.get("brand", "综合贸易"),
            "software_name": d.get("software_name", "门面租赁管理系统"),
            "version": d.get("version", _APP_VERSION),
            "dev_time": d.get("dev_time", "2026-08-12 11:46"),
        }
    finally:
        if conn:
            DatabaseUtils.close_connection(conn)

def save_software_info(info: dict, username: str) -> Tuple[bool, str]:
    # 延迟导入：避免与 services 的循环依赖（services 又再导出本模块）。
    from services import _log_op
    conn = None
    try:
        conn = DatabaseUtils.get_connection()
        if not conn:
            return False, "无法获取数据库连接"
        for key in ("brand", "software_name", "version", "dev_time"):
            val = info.get(key)
            if val is not None:
                cur = DatabaseUtils.execute_query(conn, "INSERT OR REPLACE INTO system_params (key, value) VALUES (?, ?)", (key, str(val)))
                if cur is None:
                    return False, "保存软件信息失败"
        conn.commit()
        _log_op(username, "系统设置", "保存软件信息", "成功")
        return True, "软件信息保存成功"
    except Exception as e:
        return False, f"保存失败: {str(e)}"
    finally:
        if conn:
            DatabaseUtils.close_connection(conn)
