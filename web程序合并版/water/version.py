# -*- coding: utf-8 -*-
"""版本号单一源（对齐 lease/backend/version.py 的做法）

此前 water 的版本号 `v1.3.5` 硬编码在 6 处，极易改漏导致「同一系统多处版本不一致」：
  app.py（inject_user） / blueprints/views.py（help_page） / core/web_data.py（get_system_overview）
  templates/base.html（侧边栏） / templates/login.html（登录页） / templates/help.html（Hero + changelog + 关于）
现统一由本文件定义：
  - Python 侧：`from version import APP_NAME, APP_VERSION`
  - 模板侧：`app.py` 的 inject_user() 上下文处理器注入 `version`，模板直接写 `{{ version }}`

改版本号只需改本文件的 APP_VERSION 一处。

注意：以下位置**不**引用本文件，改动时不要顺手改掉
  - core/web_data.py 里的 `水电费管理系统 v1.3.5-202608172016` —— 那是历史数据库目录名（迁移来源路径）
  - water/docs/ 下的 md 与 index.html —— 是各期打包快照，记录当时版本
"""
APP_NAME = "水电费管理系统（Web 版）"
APP_VERSION = "v1.4.0"
RELEASE_DATE = "2026-10-15"
