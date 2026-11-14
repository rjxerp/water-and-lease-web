# -*- coding: utf-8 -*-
"""设置读写与会话密钥存储

第三批 · Task #20：从 `core/web_data.py` **零行为变更**抽取（纯搬运，函数体逻辑一字未改）。

设置读写与会话密钥存储 —— config.json 的读写、Flask SECRET_KEY 的生成与落盘。

抽取约定（改动前必读，否则会静默改变行为）：
  1. 函数体逐字搬运，只把「仍留在 web_data.py 里的名字」写成 `_wd.<name>`，**运行期**才查表。
     这样 `wd.DB_PATH = <副本>` 这类在测试里对 web_data **模块属性**的重新赋值依然生效
     （若在导入期把值拷进来，后续赋值就传导不到本模块）。
  2. 共享可变状态（`_login_lock` / `_maintenance` / `_write_lock` / `_last_status_refresh`
     / `DB_PATH` / `BACKUP_DIR` 等）**一律留在 web_data.py**，本模块只引用 ——
     尤其锁对象必须全局唯一，否则 `with lock:` 会各锁各的、完全失效。
  3. 公共入口由 web_data.py 末尾统一 re-export，
     `from core import web_data as wd; wd.xxx(...)` 的调用方式与导入路径保持不变。
  4. `from core import web_data as _wd` 绑定放在**文件末尾**（见文末注释）：
     这样无论先 import web_data 还是先 import 本模块，环状导入都不会撞上
     「半初始化模块缺属性」。
"""
import os

def get_settings() -> dict:
    """读取设置（config.json），缺失项用默认值"""
    settings = dict(_wd.DEFAULT_SETTINGS)
    if os.path.exists(_wd.CONFIG_PATH):
        try:
            import json
            with open(_wd.CONFIG_PATH, "r", encoding="utf-8") as f:
                saved = json.load(f)
            settings.update(saved)
        except Exception as e:
            # 2026-10-01（P2 静默异常清理）：读配置失败不再无声吞掉，
            # 否则「设置改了却不生效」这类问题没有任何线索。
            _wd.logger.warning("读取配置文件失败，本次使用默认设置: %s", e)
    return settings


def save_settings(new_settings: dict, drop_keys=()):
    """保存设置到 config.json。

    drop_keys：需要**显式移除**的键（2026-10-01 P2 密钥治理用）。
    本函数会先 get_settings() 把磁盘上的旧配置读回来再 update，所以「不传某个键」
    并不能把它删掉 —— 必须先 pop 掉再落盘。
    """
    import json
    settings = get_settings()
    settings.update(new_settings)
    for k in drop_keys:
        settings.pop(k, None)
    with open(_wd.CONFIG_PATH, "w", encoding="utf-8") as f:
        json.dump(settings, f, ensure_ascii=False, indent=2)


def get_or_create_secret_key():
    """读取/生成并持久化 Flask 会话密钥（安全加固 S1 + 2026-10-01 P2 密钥治理）。

    取值优先级：
      1. 环境变量 SECRET_KEY —— 部署时最推荐（不进任何文件）
      2. 独立密钥文件 <BASE_DIR>/.secret_key（尽力收紧到 600 权限）
      3. 历史遗留的 config.json["secret_key"] —— 读到后**自动迁移**到独立文件，
         并从 config.json 中删除，避免它继续随配置读写到处流转

    改造前后密钥值不变，因此**现有登录会话不会失效**。
    手动轮换：删除 .secret_key 后重启（所有会话失效需重新登录，属预期）；
    或直接设置环境变量 SECRET_KEY（优先级最高，连文件都不需要）。
    """
    import secrets
    env_key = os.environ.get("SECRET_KEY")
    if env_key:
        return env_key

    # 2) 独立密钥文件（首选）
    key = None
    try:
        if os.path.exists(_wd.SECRET_KEY_FILE):
            with open(_wd.SECRET_KEY_FILE, "r", encoding="utf-8") as f:
                key = f.read().strip() or None
    except Exception as e:
        _wd.logger.warning("读取密钥文件失败，将重新生成: %s", e)

    # 3) 全新生成，或从历史 config.json 迁移（迁移时沿用旧值 → 现有会话不失效）
    if not key:
        legacy = get_settings().get("secret_key")
        key = legacy or secrets.token_hex(32)
        _write_secret_file(key)
        if legacy:
            _wd.logger.info("已将 config.json 中的会话密钥迁移到独立文件 .secret_key")

    # 4) 兜底清理（2026-10-01 第二批补丁）：**与密钥来源无关**——
    #    只要密钥已经独立存放（env 除外），config.json 里就不该再出现 secret_key。
    #    覆盖的场景：上一次迁移写 .secret_key 成功、但改写 config.json 那一步因
    #    文件被占用/权限不足而失败，之后每次启动都会从第 2 步直接 return，
    #    历史密钥就永久留在配置文件里，密钥治理等于没做干净。
    if get_settings().get("secret_key"):
        try:
            # save_settings 内部会重新读一次 config.json，单纯「不传 secret_key」删不掉它，
            # 必须用 drop_keys 显式移除。
            save_settings({}, drop_keys=("secret_key",))
            _wd.logger.info("已从 config.json 中移除历史遗留的会话密钥")
        except Exception as e:
            _wd.logger.warning("移除 config.json 中遗留的会话密钥失败（会话不受影响，建议手工清理）: %s", e)
    return key


def _write_secret_file(key):
    """把会话密钥写入独立文件，并尽力收紧权限（Windows 上 chmod 语义有限，失败仅告警）。"""
    try:
        with open(_wd.SECRET_KEY_FILE, "w", encoding="utf-8") as f:
            f.write(key)
        try:
            os.chmod(_wd.SECRET_KEY_FILE, 0o600)
        except Exception as e:
            _wd.logger.warning("收紧密钥文件权限失败（不影响使用）: %s", e)
    except Exception as e:
        _wd.logger.error("写入密钥文件失败，本次将使用内存中的临时密钥: %s", e)


# ---- 环状导入的绑定位置（见文件头「抽取约定」第 4 条）：必须在所有定义之后 ----
from core import web_data as _wd  # noqa: E402
