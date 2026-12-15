# 水电费 + 租赁合同 · 合并版程序

两套独立业务系统合并为**一个程序、一个入口**：双击 `start.bat` 弹出中文菜单（[1]水电费 [2]租赁合同 [3]全部启动 [4]生产模式启动 [0]退出），或直接执行 `python run.py` 同时运行两套服务，`Ctrl+C` 一键全部停止。全部功能与单独部署时完全一致。

> 本目录由「web程序合并-完整版」进一步合并生成；原始项目与完整版目录均未修改。
> 合并后的目录结构与两子系统职责边界见下方「目录结构」「执行顺序与调用关系」两节。

## 子系统清单

| 子系统 | 目录 | 技术栈 | 默认地址 | 默认账号 |
|---|---|---|---|---|
| 水电费管理系统 | `water/` | Flask 2 + SQLite | http://127.0.0.1:8088 | admin / admin |
| 租赁合同管理系统 | `lease/` | FastAPI + uvicorn + SQLite（JWT） | http://127.0.0.1:8000 | admin（密码以库内为准） |

两子系统**业务互不调用、端口独立、数据库各自独立**，属于并列服务；统一入口只负责"编排"（依赖自检、端口预检、按序拉起、就绪探测、优雅停止），不介入业务逻辑。

## 快速启动

```bat
start.bat                          :: 双击即用：中文菜单选系统启动（命令可改，见脚本顶部配置区）；Ctrl+C 停止
python run.py                      :: 等价命令行形式（跳过菜单，直接启动全部）
python run.py --only water         :: 只启动水电费子系统
python run.py --only lease         :: 只启动租赁合同子系统
python run.py --water-port 8088 --lease-port 8000
python run.py --host 0.0.0.0       :: 对局域网开放（默认仅本机）
python run.py --check              :: 仅自检（依赖/配置/数据库/端口），不启动
python run.py --prod               :: 生产模式：水电费子系统改用 waitress 多线程服务器（适配多人同时使用）
python run.py --prod --threads 16  :: 生产模式并指定并发线程数（默认 8）
stop.bat                           :: 强制释放 8088 与 8000 端口（处理残留进程）
```

Linux/云端：`sh run_cloud.sh`（绑 0.0.0.0，端口可用 `PORT_ARGS="--water-port .. --lease-port .."` 覆盖）；生产模式用 `PROD=1 sh run_cloud.sh`（并发线程数可用 `THREADS=16` 覆盖）。

生产模式 + HTTPS 反向代理部署时，按需额外设置环境变量：`TRUST_PROXY=1`（来源校验与客户端 IP 采信代理转发的信息）、`SESSION_COOKIE_SECURE=1`（会话 Cookie 仅经 HTTPS 传输）、`HSTS_MAX_AGE=31536000`（下发 HSTS 强制 HTTPS，需先确认整站都能用 HTTPS 访问）。三者均不设置时，行为与默认启动方式完全一致。

依赖只需一份 `requirements.txt`（两组子系统的并集）；缺依赖时 `run.py` 会用腾讯镜像自动安装。

## 目录结构

```text
web程序合并版/
├── run.py                统一入口：参数处理 + 进程编排 + 就绪探测 + 优雅停止
├── common/               公共库（probes.py 探测 / log_retention.py 日志保留策略）
├── start.bat / stop.bat  统一启停脚本（Windows 双击用）
├── run_cloud.sh          Linux/云端启动
├── requirements.txt      合并后的统一依赖清单
├── logs/                 run.py 自身的编排日志（按天分文件，保留 30 天）
├── water/                水电费子系统（Flask；结构同完整版，自含 data/config/docs/exports/backups/logs）
└── lease/                租赁合同子系统（FastAPI；backend/ + static/ + Data/ + config.json 自包含）
```

### lease/backend 的模块划分（2026-11-17 起）

两个历史大文件已按职责拆分，**外部调用路径完全不变**
（`DatabaseUtils.xxx` 与 `services.xxx` 照旧可用）：

| 原文件 | 拆分后 | 承载职责 |
|---|---|---|
| `db_utils.py`（4737 → 2510 行） | `db_money_layer.py` | 金额/日期换算层（`MoneyCursor`、分↔元） |
| | `db_query.py` | `execute_query` / `execute_batch` |
| | `db_repair.py` | 库状态三态判定 + 修复熔断 |
| | `db_transactions.py` | 事务 begin/commit/rollback |
| | `db_schema.py` | 缺列补齐 + 索引补齐 + 关键表校验 |
| | `db_money_migration.py` | 金额迁移标记管理 |
| | `db_file_ops.py` | 文件占用检测 + 安全删除 |
| `services.py`（3191 → 787 行） | `svc_contracts.py` / `svc_rents.py` | 合同、租金业务 |
| | `svc_master_data.py` | 房屋/租户/房东/物业费 |
| | `svc_db_switch.py` | 选库/切库/建库 |
| | `svc_settings_backup.py` | 设置、备份与恢复 |
| | `svc_schedule.py` / `svc_reminders.py` | 租金计划表、到期提醒 |
| | `svc_notes.py` / `svc_runtime_log.py` / `svc_auto_backup.py` | 便签、日志、自动备份 |

> ⚠️ 改动这两个目录下的模块后，**必须跑** `lease/backend/run_tests.py`（24 个用例）。
> 新模块之间**不得**在模块级互相 import —— 跨模块依赖一律用**函数体内延迟 import**
> （`from services import _log_op`），否则会成环。

## 日志保留策略

| 日志 | 位置 | 策略 |
|---|---|---|
| lease 业务日志 | `lease/logs/app_YYYYMM.log` | 按月分文件，保留 **6 个月**；目录总量上限 **50 MB**（超出按 mtime 从旧到新删，永远保留最新一份）。**目录位置固定**（2026-11-17 起不再随启动目录漂移） |
| water 控制台日志 | `water/logs/server.log` | 单文件追加写，超过 **5 MB** 自动归档为 `server.log.1` |
| 编排日志 | `logs/run_YYYYMMDD.log` | 每天一个文件，保留 **30 天**（启动时清理） |
| 死日志 | `logs/` 下的 `_launch_stdout.*` | 早期启动器遗留，已无写入方，**启动时一次性清理**（现已删除） |

统一实现在 `common/log_retention.py`。所有清理都在**启动时**执行，
删不掉不报错（文件可能被占用），只统计不影响启动。

## 安全响应头

两套子系统都下发以下响应头（口径一致）：

| 头 | 值 | 说明 |
|---|---|---|
| `X-Content-Type-Options` | `nosniff` | 禁 MIME 嗅探 |
| `X-Frame-Options` | `SAMEORIGIN` | 禁被跨站 iframe 嵌入 |
| `Referrer-Policy` | `same-origin` | 跨站跳转不带 Referer |
| `Permissions-Policy` | `geolocation=(), camera=(), microphone=(), payment=(), usb=(), midi=()` | 内部管理台用不到这些高权限 API，一律显式禁用 |
| `Content-Security-Policy-Report-Only` | 见下 | CSP，**默认只报告不阻断** |
| `Strict-Transport-Security` | `max-age=<HSTS_MAX_AGE>` | **仅当 `HSTS_MAX_AGE > 0` 才下发**（明文 HTTP 上发 HSTS 会把浏览器永久锁到 https） |

### CSP 的默认策略是「只报告」，这是刻意的

当前前端模板含 **15 处内联 `<script>`、119 处 `on*` 事件属性、104 处 `style` 属性**，
直接上强制 CSP 会让页面当场失效。因此 CSP 默认走 **Report-Only**：
浏览器把违规写进控制台（**不拦截**页面），用于摸清需要改造的点；
待内联脚本改为外链或加 nonce 后，再切到强制模式。

策略里 `script-src 'self'` **刻意不含 `'unsafe-inline'`** ——
带上了就等于允许一切内联脚本，Report-Only 将毫无价值；
不含才能精确报告出「哪些内联脚本需要改造」。

切换方式（环境变量，两侧通用）：

```bat
set CSP_MODE=report     :: 默认 —— 只报告不阻断
set CSP_MODE=enforce    :: 强制拦截（改完内联脚本后再切）
set CSP_MODE=off        :: 不下发 CSP（Permissions-Policy 不受影响，是独立开关）
```

实现位置：water 在 `water/app.py` 的 `_security_headers`；
lease 在 `lease/backend/security_headers.py`（策略独立成模块，`main.py` 的中间件只调一行）。
回归测试：`water/tests/verify_security_headers.py`（29 项断言，含 CSP 三种模式与降级/禁用场景）。

## 执行顺序与调用关系

```text
start.bat / run.py
   ├─ ① 依赖自检（缺→自动安装）
   ├─ ② 端口预检（已有健康实例→跳过并复用；被占→报错提示 stop.bat）
   ├─ ③ 数据库预检（water/data/... 与 lease/Data/... 可写性）
   ├─ ④ 先拉起 lease（FastAPI startup 事件含建库自愈，耗时较长，放后台先行）
   ├─ ⑤ 再拉起 water（Flask 初始化快）
   ├─ ⑥ 就绪探测（lease: /api/health；water: /login），可 --open 打开浏览器
   └─ ⑦ 主循环监督子进程存活；Ctrl+C 时逆序优雅终止（terminate → 5s → kill）
```

两子系统运行时**零相互调用**：water 的 Flask 进程与 lease 的 uvicorn 进程各自独立监听、独立读写各自的 SQLite 库、独立写各自的日志（`water/logs/`、`lease/logs/`），run.py 仅做进程级编排与状态汇总（`logs/run_YYYYMMDD.log`）。

## 版本维护（2026-12-15）

lease 是唯一同步源，库里的 `system_params.version` 一旦更新，water 会自动同步，**无需人工改版本号**：

- 设置页保存软件信息 → `svc_notes.save_software_info()` 落库后立即触发联动；
- 恢复库 / 切换库 / 新建库 / 服务启动 → `main.py` 对应入口同样触发；
- `water/version.py` 导入时直接读 lease 库覆盖 `APP_VERSION`，即使文件尚未落盘也能立即显示新版本；
- 联动实现在 `common/version_link.py`：**只读** lease 库、**只写** water 文件，写入前比对版本（幂等），water 绝不回写 lease，因此无循环同步。

发布前核对：`python sync_version.py --check`（有漂移返回码 1）；
`python _verify_delivery.py` 第 13 组会拦截版本漂移及联动入口缺失。
`sync_version.py`（不带 `--check`）只在需要同步操作手册页眉/页脚与 `release/` 发布包副本时使用。

## 交付自检

### 1. 启动自检（日常使用）

```bat
python run.py --check     :: 依赖/配置/数据库/端口自检，不启动服务
```

### 2. 回归测试套件

✅ **回归测试套件当前可用**，共两类：

| 位置 | 内容 | 入口 |
|---|---|---|
| `lease/backend/test_*.py` | 26 个 Python 用例（其中 24 个纳入统一入口，2 个有意排除） | `lease/backend/run_tests.py` |
| `water/tests/verify_*.py` | 12 个独立校验脚本 | 逐个 `python water/tests/verify_xxx.py` |
| `verify_rent_period_link.py` | 「添加租金记录」窗口**所属期间字段联动**行为断言（39 项） | `python verify_rent_period_link.py` |

跑 lease 全量回归（每个用例独立子进程、只读或副本隔离、**不打线上库**）：

```bat
.venv\Scripts\python.exe lease\backend\run_tests.py
```

当前实测结果：**24/24 全部通过**，退出码 0。

> 「防假绿」机制仍然生效：用例文件缺失时会被单独计数，
> 一个用例都没真正跑过时如实报告 `0/N —— 用例文件均不存在，未执行任何测试` 并以退出码 2 结束，
> 绝不会报「全部通过 🎉」。

**用例清单守卫（2026-11-19 新增）**：跑用例前先比对「`ALL_TESTS` + `EXCLUDED_TESTS`」
与「磁盘上实际的 `test_*.py`」。有差异就**以退出码 3 结束、一个用例都不跑** ——
清单不全时，「全部通过」不代表真的跑到了该跑的用例。
（`test_jwt_and_attachment.py` 曾长期漏在清单外、整条 JWT 安全防线静默失效，
就是这道守卫要防的事。）新增用例时请一并登记到 `ALL_TESTS` 或 `EXCLUDED_TESTS`。

**所属期间联动防线（2026-12-15 新增）**：`verify_rent_period_link.py` 从 `lease/static/js/rents.js`
**原文抽取**真实代码段（日期工具 / `updateDescription` / 联动函数 / 事件绑定），在 Node 中以桩件驱动，
断言「改『收取第』『月/季』『所属期间开始』→ 所属期间截止是否立即重算」，并锁定「收取第」期数参与推算的口径（第 N 期 = 第 N−1 期结束后接着排；「全年」「1」行为不变）。
断言经由**事件绑定**链路触发（不是直接调内部函数），因此绑定被拆也会报红。
需 Node；未装 Node 时以退出码 5 跳过（不误报失败）。

**并发执行锁（2026-11-20 新增）**：`run_tests.py` 用 O_EXCL 独占锁串行化执行
（锁文件带持有者 PID，进程异常退出后残留锁会被自动判定失效并清理；已加入 `.gitignore`）。
`run_tests.py` 会在 `lease/backup/` 造/删副产物，并发跑两份会互相删除导致随机假红；
加锁后第二个进程会自动排队等待。

用例约定：

- 每个用例以独立子进程运行；数据一律走**副本**，直接操作线上库属红线；
- **用例的临时目录必须用 `tempfile.mkdtemp()`（系统临时目录），不要放在仓库内**
  （如 `backend/_xxx_test/`）—— 仓库内目录删除会走安全删除中间件（转回收站），
  文件被占用时删不掉且常被 `ignore_errors=True` 静默吞掉 → 残留的旧副本带着
  上轮的测试数据被下一轮沿用 → 撞 UNIQUE 约束 → **同一个用例时红时绿**。
  这是 2026-11-20 定位到的随机红根因之一，改用 mkdtemp 后彻底消除；
- JWT 用例依赖 `httpx2`（已拆到 `requirements-dev.txt`，仅测试环境需要）；
  建库路径用例需要 8000 端口服务在线（未启动时自动 SKIP）；
- 有意不纳入统一入口的两个文件（写进 `run_tests.py` 的 `EXCLUDED_TESTS`，附原因）：
  `test_support.py`（公共工具模块，被其他用例 import）、
  `test_create_db_path_e2e.py`（需 8000 端口在线，否则只能 SKIP）；
- 用例会在 `lease/backend/_*_test/` 下建临时目录，正常结束自动清理，
  中途中断会残留 —— 属可再生产物，交付前清掉即可。
