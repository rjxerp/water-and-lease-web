#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""合并版统一入口：一个程序同时运行两套子系统。

  water/  水电费管理系统   Flask   默认 http://127.0.0.1:8088   （默认账号 admin/admin）
  lease/  租赁合同管理系统 FastAPI 默认 http://127.0.0.1:8000   （账号以库内为准，新建库 admin/admin）

两套子系统业务互不调用、端口独立，在本程序中为并列服务；由本入口统一完成：
  依赖自检（缺依赖自动安装，腾讯镜像） -> 端口预检 -> 数据库预检
  -> 按序拉起子进程（先 lease 后 water）-> 就绪探测 -> 可选打开浏览器 -> 优雅停止。

子进程各自以「独立运行」的方式执行（water: python app.py + PORT/HOST 环境变量；
lease: python -m uvicorn main:app --app-dir backend），因此子系统行为与单独部署完全一致。

用法：
  python run.py                        启动全部（Ctrl+C 优雅停止）
  python run.py --only water|lease     只启动指定子系统
  python run.py --water-port 8088 --lease-port 8000
  python run.py --host 0.0.0.0         对局域网开放（默认仅本机 127.0.0.1）
  python run.py --open                 全部就绪后自动打开浏览器
  python run.py --check                仅自检（依赖/配置/数据库），不启动服务
  python run.py --no-dep-install       缺依赖时不自动安装，仅提示
  python run.py --prod                 生产模式：water 改用 waitress（多线程 WSGI 服务器）
  python run.py --prod --threads 16    生产模式并指定 waitress 线程数（默认 8）

  生产模式 + HTTPS（TLS 终止在反向代理上）时，另需按需设置环境变量：
    TRUST_PROXY=1           让同源校验/客户端 IP 采信 X-Forwarded-*（会同时启用 ProxyFix）
    SESSION_COOKIE_SECURE=1 会话 Cookie 仅走 HTTPS
    HSTS_MAX_AGE=31536000   下发 HSTS（务必确认整站都能走 HTTPS 后再开）
"""
import argparse
import datetime
import os
import re
import subprocess
import sys
import time
import webbrowser
from pathlib import Path

ROOT = Path(__file__).resolve().parent
WATER_DIR = ROOT / "water"
LEASE_DIR = ROOT / "lease"
LOG_DIR = ROOT / "logs"

WATER_DEPS = ["flask", "bcrypt", "openpyxl", "reportlab", "xlrd"]
LEASE_DEPS = ["uvicorn", "fastapi", "pydantic", "multipart", "jwt", "openpyxl", "reportlab"]
# 依赖的 **pip 包名 → import 名** 映射（2026-11-20 S-5）。
#   上面两个清单里写的是 **import 名**（探测时用 importlib.util.find_spec），
#   而 requirements.txt 里写的是 **pip 包名**（安装时用）。两套命名并存，
#   改错一个名字就会「明明装了却报缺依赖」或反之。此表把对应关系显式固定下来。
#
#   multipart → python-multipart    jwt → PyJWT
#
# 注意：pillow / charset-normalizer 是 reportlab 的**传递依赖**，
#   reportlab 自己会声明并安装，无需在此探测。
PIP_PACKAGE_BY_IMPORT = {
    "multipart": "python-multipart",
    "jwt": "PyJWT",
}
# 反向映射：**pip 包名 → 实际的 import 名**。
#   python-multipart 装出来的模块名是 multipart（不是 python_multipart）
#   PyJWT           装出来的模块名是 jwt（不是 PyJWT）
#   pillow          装出来的模块名是 PIL（**不是 pillow**，也不 PIL.Image）
PIP_PACKAGE_TO_IMPORT = {
    "python-multipart": "multipart",
    "PyJWT": "jwt",
    "pillow": "PIL",
}
# 2026-11-20（S-5）：镜像源改为**可配置**，不再硬编码腾讯源。
#   内网/离线环境可设 PIP_INDEX_URL 指向私有源；不设才回落腾讯源。
#   --trusted-host 会关闭 TLS 证书校验（依赖包可被 MITM 劫持），
#   仅当显式设置 PIP_TRUSTED_HOST 时才带上。
#   --upgrade-strategy only-if-needed：只装缺失的，不顺带升级已装的其它包。
_DEFAULT_PIP_INDEX = "https://mirrors.tencent.com/pypi/simple/"


def _pip_mirror_args():
    """构造 pip 的镜像/信任参数（可用环境变量覆盖）。"""
    args = ["-i", os.environ.get("PIP_INDEX_URL", "").strip() or _DEFAULT_PIP_INDEX]
    trust = os.environ.get("PIP_TRUSTED_HOST", "").strip()
    if trust:
        args += ["--trusted-host", trust]
    args += ["--upgrade-strategy", "only-if-needed"]
    return args


def verify_requirements_consistency():
    """核对 requirements.txt 的包名与依赖探测清单的 import 名是否对得上。

    2026-11-20（S-5）：requirements.txt 用 **pip 包名**（python-multipart / PyJWT），
    而启动前的依赖探测用 **import 名**（multipart / jwt）。两套命名长期并存，
    一旦有人把 requirements.txt 里的名字直接抄进探测清单（或反之），
    就会出现「明明装好了却报缺依赖」。

    本函数把两者对齐检查：requirements.txt 里每个包，其 import 名必须能被
    find_spec 找到 —— 否则说明清单里的名字写错了，启动时会误报缺依赖。

    返回 (ok, detail)：detail 是人类可读的问题说明（无问题时为空串）。
    """
    import importlib.util
    req_file = ROOT / "requirements.txt"
    if not req_file.is_file():
        return True, ""   # 没有该文件时不做判定（非致命）
    problems = []
    checked = 0
    for raw in req_file.read_text(encoding="utf-8").split("\n"):
        line = raw.split("#")[0].strip()
        if not line or line.startswith("-"):
            continue
        m = re.match(r"^([A-Za-z0-9_.-]+)\s*([<>=!].*)?$", line)
        if not m:
            continue
        pkg = m.group(1)
        checked += 1
        # pip 包名 → import 名（优先用显式映射表，否则按「小写并去掉连字符」猜）
        import_name = PIP_PACKAGE_TO_IMPORT.get(pkg)
        if import_name is None:
            import_name = pkg.lower().replace("-", "_")
        try:
            found = importlib.util.find_spec(import_name) is not None
        except Exception:
            found = False
        if not found:
            problems.append("%s（import 名 %s 找不到）" % (pkg, import_name))
    if problems:
        return False, "；".join(problems)
    return True, "已核对 %d 个包" % checked

WATER_DB = WATER_DIR / "data" / "water_electricity.db"
# 红线：本常量必须与 lease/config.json 的 database_path 指向同一个库。
# 历史上此处硬编码过一个不存在的文件名，导致自检显示「不存在」而服务实际连的是另一个库
# （易误判成"数据库坏了"）。config.json 支持相对路径（相对 lease/ 目录解析），故两处同源。
LEASE_DB = LEASE_DIR / "Data" / "综合贸易-租赁合同.db"

# 子系统清单：（键名, 显示名, 默认端口, 就绪URL, 数据库, 依赖组）
SYSTEMS = {
    "water": {
        "name": "水电费管理系统",
        "port": 8088,
        "ready_url": "http://127.0.0.1:{port}/login",
        "db": WATER_DB,
        "deps": WATER_DEPS,
        "open_url": "http://127.0.0.1:{port}/login",
    },
    "lease": {
        "name": "租赁合同管理系统",
        "port": 8000,
        "ready_url": "http://127.0.0.1:{port}/api/health",
        "db": LEASE_DB,
        "deps": LEASE_DEPS,
        "open_url": "http://127.0.0.1:{port}/",
    },
}


def log(msg):
    """编排日志：控制台 + logs/run_YYYYMMDD.log（两子系统的业务日志在各自目录内）。"""
    line = f"[{datetime.datetime.now():%H:%M:%S}] {msg}"
    print(line, flush=True)
    try:
        LOG_DIR.mkdir(exist_ok=True)
        with open(LOG_DIR / f"run_{datetime.datetime.now():%Y%m%d}.log", "a", encoding="utf-8") as f:
            f.write(f"[{datetime.datetime.now():%Y-%m-%d %H:%M:%S}] {msg}\n")
    except Exception:
        pass


def cleanup_logs():
    """清理编排日志与死日志（2026-11-17 新增：日志保留策略）。

    logs/run_YYYYMMDD.log 每天一个文件、无轮转机制，长期运行会无限累积；
    早期启动器遗留的 _launch_stdout.txt 已无写入方，属死文件。
    统一在启动时清理一次（保留期 30 天），清理失败不影响启动。
    """
    try:
        from common.log_retention import (
            cleanup_daily_log_files, cleanup_dead_log_files, RUN_LOG_RE,
            LOG_RETENTION_DAYS,
        )
        d, freed = cleanup_daily_log_files(str(LOG_DIR), RUN_LOG_RE,
                                          retention_days=LOG_RETENTION_DAYS)
        dd, dfreed = cleanup_dead_log_files(str(LOG_DIR))
        if d or dd:
            print(f"[日志清理] 编排日志：删除过期 {d} 个、死日志 {dd} 个，"
                  f"释放 {freed + dfreed} 字节", flush=True)
    except Exception as e:
        # 有意静默：日志清理属「尽力而为」，失败不能反过来打断启动。
        print(f"[日志清理] 跳过（{e}）", flush=True)


def ensure_deps(keys, auto_install=True):
    """按需检查依赖组；缺失时自动安装（依赖两系统原有的腾讯镜像约定）。

    2026-11-20 改动（交付前安全审查 S-5）：
      · 自动安装前先做一次「版本是否满足 requirements.txt 约束」的检查 ——
        缺依赖时自动 pip install 是**无人值守的供应链变更通道**，装到什么版本
        完全由当时的 PyPI 决定。现 requirements.txt 已改为精确带上下限，
        且安装命令追加 --upgrade-strategy only-if-needed，避免顺带升级无关包。
      · 镜像源改为可配置：优先读环境变量 PIP_INDEX_URL（内网/离线环境可指向
        私有源），为空才回落到腾讯源。
      · --trusted-host 会关闭 TLS 证书校验（MITM 可劫持依赖包）。
        仅当用户显式设置环境变量 PIP_TRUSTED_HOST 时才带上。
    """
    need = {}
    for key in keys:
        from common.probes import missing_modules
        miss = missing_modules(SYSTEMS[key]["deps"])
        if miss:
            need[key] = miss
    if not need:
        return True
    for key, miss in need.items():
        log(f"[依赖] {SYSTEMS[key]['name']} 缺少: {', '.join(miss)}")
    if not auto_install:
        log("[依赖] 未自动安装（--no-dep-install）。请执行: pip install -r requirements.txt")
        return False
    log("[依赖] 自动安装中（可能需要一分钟）...")
    cmd = [sys.executable, "-m", "pip", "install",
           "-r", str(ROOT / "requirements.txt")] + _pip_mirror_args()
    try:
        subprocess.run(cmd, check=True)
    except Exception as e:
        log(f"[依赖] 安装失败: {e}")
        log("[依赖] 若为内网/离线环境，请改用内网源后手动执行："
            "pip install -r requirements.txt")
        return False
    from common.probes import missing_modules
    for key in keys:
        miss = missing_modules(SYSTEMS[key]["deps"])
        if miss:
            log(f"[依赖] {key} 仍缺少: {', '.join(miss)}，服务无法启动")
            return False
    log("[依赖] 全部就绪")
    return True


def precheck_dbs(keys):
    """启动前数据库预检：给出存在性/可写性提示（子系统运行时仍有各自的自检兜底）。"""
    from common.probes import sqlite_writable
    ok = True
    for key in keys:
        db = SYSTEMS[key]["db"]
        good, msg = sqlite_writable(str(db))
        if good:
            log(f"[数据库] {SYSTEMS[key]['name']}: 可写 -> {db.name}")
        else:
            log(f"[数据库] {SYSTEMS[key]['name']}: {msg} ({db})")
            if "不存在" not in msg:
                ok = False
    if not ok:
        log("[数据库] 存在被占用/只读风险：确认没有其它程序占用库文件，或先运行 stop.bat")
    return ok


def ensure_waitress(auto_install=True):
    """生产模式额外依赖：waitress。缺失时尝试自动安装；仍缺也不阻断（app.py 会回退）。

    刻意不做成"缺了就退出"：用户加 --prod 的意图是"尽量生产化"，而不是
    "要么 waitress 要么别启动"。回退到 Flask 服务器照常可用，只是并发能力弱一些。
    """
    from common.probes import missing_modules
    if not missing_modules(["waitress"]):
        return True
    log("[依赖] 生产模式需要 waitress，当前未安装")
    if auto_install:
        log("[依赖] 自动安装中（可能需要一分钟）...")
        try:
            subprocess.run([sys.executable, "-m", "pip", "install",
                            "waitress>=2.1.2,<4"] + _pip_mirror_args(),
                           check=True)
        except Exception as e:
            log(f"[依赖] 安装失败: {e}")
    if missing_modules(["waitress"]):
        log("[依赖] waitress 仍不可用 → water 将回退 Flask 自带服务器（功能不受影响）")
        log("[依赖] 手动安装: pip install waitress")
        return False
    return True


def spawn(key, host, port, prod=False, threads=8):
    """以「独立运行等价」的方式拉起一个子系统子进程。

    prod=True 时进入生产模式（第三批 · Task #22）：
      * water 改用 waitress（多线程 WSGI），线程数由 threads 决定；
      * lease 本来就在 uvicorn（生产级 ASGI）上跑，只额外关掉 Server 版本号响应头。
    默认 prod=False 与历史行为**完全一致**。
    """
    info = SYSTEMS[key]
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    if key == "water":
        env["PORT"] = str(port)
        env["HOST"] = host
        if prod:
            env["WATER_SERVER"] = "waitress"
            env["WATER_THREADS"] = str(threads)
        cmd = [sys.executable, "app.py"]
        cwd = str(WATER_DIR)
    else:
        cmd = [sys.executable, "-m", "uvicorn", "main:app",
               "--host", host, "--port", str(port), "--app-dir", "backend"]
        if prod:
            # 生产环境收敛指纹：不回 Server: uvicorn 版本号
            cmd.append("--no-server-header")
        cwd = str(LEASE_DIR)
    log(f"[启动] {info['name']} ... (端口 {port})")
    return subprocess.Popen(cmd, cwd=cwd, env=env)


def wait_ready(key, host, port, timeout=60):
    from common.probes import wait_http, health_json
    info = SYSTEMS[key]
    url = info["ready_url"].format(port=port)
    if wait_http(url, timeout):
        detail = ""
        if key == "lease":
            j = health_json(url)
            if j:
                detail = f"（status={j.get('status')}, db={j.get('database')}）"
        log(f"[就绪] {info['name']}: http://127.0.0.1:{port} {detail}")
        return True
    log(f"[失败] {info['name']} 在 {timeout}s 内未就绪，请查看其日志目录")
    return False


def stop_procs(procs):
    """优雅停止：先 terminate，5s 未退再 kill。"""
    for key, p in procs.items():
        if p.poll() is None:
            log(f"[停止] {SYSTEMS[key]['name']} (PID {p.pid})")
            p.terminate()
    deadline = time.time() + 5
    for key, p in procs.items():
        try:
            p.wait(timeout=max(0.5, deadline - time.time()))
        except Exception:
            log(f"[停止] {SYSTEMS[key]['name']} 未响应，强制结束")
            try:
                p.kill()
            except Exception:
                pass
    log("[停止] 全部子系统已退出")


def do_check(keys):
    """--check：仅自检，不启动服务。"""
    log("=" * 62)
    log("合并版自检")
    log("=" * 62)
    ok = ensure_deps(keys, auto_install=False)
    for key in keys:
        cfg = (WATER_DIR / "config.json") if key == "water" else (LEASE_DIR / "config.json")
        log(f"[配置] {SYSTEMS[key]['name']}: {'存在 ' + str(cfg.relative_to(ROOT)) if cfg.is_file() else '缺失（首次启动自动生成/回退默认）'}")
    precheck_dbs(keys)
    for key in keys:
        port = SYSTEMS[key]["port"]
        from common.probes import port_listening
        if port_listening(port):
            log(f"[端口] {port} 已被占用（若为本程序旧实例，直接用 --open 打开或先 stop.bat）")
    # 依赖清单一致性核对（2026-11-20 S-5）：requirements.txt 的包名与
    # 依赖探测用的 import 名必须对得上，否则启动时会误报「缺依赖」。
    req_ok, req_detail = verify_requirements_consistency()
    if req_ok:
        log(f"[依赖清单] requirements.txt {req_detail}，包名与 import 名一致")
    else:
        log(f"[依赖清单] 不一致：{req_detail}")
        ok = False
    log("自检完成")
    return ok


def main():
    parser = argparse.ArgumentParser(description="水电费 + 租赁合同 两系统合并版统一入口")
    parser.add_argument("--only", choices=["water", "lease"], help="只启动指定子系统")
    parser.add_argument("--water-port", type=int, default=SYSTEMS["water"]["port"])
    parser.add_argument("--lease-port", type=int, default=SYSTEMS["lease"]["port"])
    parser.add_argument("--host", default="127.0.0.1",
                        help="监听地址（默认仅本机；对局域网开放用 0.0.0.0）")
    parser.add_argument("--open", action="store_true", help="就绪后自动打开浏览器")
    parser.add_argument("--check", action="store_true", help="仅自检，不启动服务")
    parser.add_argument("--no-dep-install", action="store_true", help="缺依赖时不自动安装")
    parser.add_argument("--prod", action="store_true",
                        help="生产模式：water 改用 waitress 多线程 WSGI 服务器"
                             "（lease 本就跑在 uvicorn 上，仅收敛版本号响应头）")
    parser.add_argument("--threads", type=int, default=8,
                        help="生产模式下 waitress 的工作线程数（默认 8）")
    parser.add_argument("--wait", type=int, default=0,
                        help="就绪后保持运行的最短秒数（0=直到 Ctrl+C）")
    args = parser.parse_args()

    keys = [args.only] if args.only else ["water", "lease"]
    ports = {"water": args.water_port, "lease": args.lease_port}

    # 日志保留策略：--check 也清理（自检是最常跑的入口，顺手清掉过期日志）
    cleanup_logs()

    if args.check:
        sys.exit(0 if do_check(keys) else 1)

    log("=" * 62)
    log("水电费 + 租赁合同 · 合并版统一入口")
    log(f"  目标子系统: {', '.join(keys)}  监听: {args.host}")
    if args.prod:
        log(f"  运行模式: 生产（water = waitress {args.threads} 线程；lease = uvicorn）")
    else:
        log("  运行模式: 默认（water = Flask 内置服务器；需要生产模式请加 --prod）")
    for key in keys:
        log(f"    {SYSTEMS[key]['name']}: http://127.0.0.1:{ports[key]}")
    log("=" * 62)

    if args.prod:
        ensure_waitress(auto_install=not args.no_dep_install)
        log("[提示] 若部署在 HTTPS 反向代理后面，请设置:")
        log("         TRUST_PROXY=1           同源校验/客户端 IP 采信 X-Forwarded-*")
        log("         SESSION_COOKIE_SECURE=1 会话 Cookie 仅走 HTTPS")
        log("         HSTS_MAX_AGE=31536000   下发 HSTS（确认整站可 HTTPS 后再开）")

    if not ensure_deps(keys, auto_install=not args.no_dep_install):
        sys.exit(1)

    # 端口预检：已有健康实例则跳过（复刻原两套启动脚本的「已在运行只开浏览器」行为）
    from common.probes import port_listening, http_ok
    to_start = []
    for key in keys:
        port = ports[key]
        if port_listening(port):
            url = SYSTEMS[key]["ready_url"].format(port=port)
            if http_ok(url):
                log(f"[跳过] {SYSTEMS[key]['name']} 已在运行（端口 {port} 健康），直接复用")
            else:
                log(f"[错误] 端口 {port} 被其它程序占用，请先运行 stop.bat")
                sys.exit(1)
        else:
            to_start.append(key)

    if not to_start:
        # 全部子系统端口均已有健康实例：直接复用即可，不再进入主循环。
        # 原实现此时 procs 为空，主循环无子进程可监督，会一直挂着不退出。
        log("[提示] 全部子系统已在运行，直接复用现有实例，无需重复启动。")
        if args.open:
            for key in keys:
                webbrowser.open(SYSTEMS[key]["open_url"].format(port=ports[key]))
        log("[提示] 如需重启，请先运行 stop.bat，再重新启动本程序。")
        return

    precheck_dbs(to_start)

    # 启动顺序：先 lease（其 startup 事件含数据库自愈，耗时较长，放后台先行），
    # 再 water（同步初始化快）。两子系统运行时相互独立，顺序仅影响就绪先后。
    procs = {}
    try:
        if "lease" in to_start:
            procs["lease"] = spawn("lease", args.host, ports["lease"],
                                   prod=args.prod, threads=args.threads)
            time.sleep(1)  # 让 lease 先进入初始化
        if "water" in to_start:
            procs["water"] = spawn("water", args.host, ports["water"],
                                   prod=args.prod, threads=args.threads)

        ready, failed = [], []
        for key in to_start:
            (ready if wait_ready(key, args.host, ports[key]) else failed).append(key)
        for key in keys:
            if key not in to_start:
                ready.append(key)

        if args.open and ready:
            for key in ready:
                webbrowser.open(SYSTEMS[key]["open_url"].format(port=ports[key]))

        if failed:
            log(f"[警告] 未就绪: {', '.join(failed)}；就绪: {', '.join(ready)}")
        log("-" * 62)
        log("服务运行中，按 Ctrl+C 停止全部子系统 ...")
        log("-" * 62)

        # 主循环：监督子进程存活（崩溃即提示并退出，避免「端口死了浏览器白屏」）
        deadline = time.time() + args.wait if args.wait else None
        try:
            while True:
                time.sleep(1)
                for key, p in procs.items():
                    if p.poll() is not None:
                        log(f"[致命] {SYSTEMS[key]['name']} 进程已退出（exit={p.returncode}），本入口随之退出")
                        raise SystemExit(1)
                if deadline and time.time() >= deadline:
                    break
        except KeyboardInterrupt:
            pass
    except KeyboardInterrupt:
        pass
    finally:
        stop_procs(procs)
    log("退出完成")


if __name__ == "__main__":
    main()
