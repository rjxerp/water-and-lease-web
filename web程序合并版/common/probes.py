# -*- coding: utf-8 -*-
"""合并版公共探测工具（由两套启动脚本中重复的就绪探测/端口检查/依赖检查逻辑收拢而来）。

被统一入口 run.py 使用；子系统内部原有的自检逻辑保持不变（行为保真）。
全部函数不抛异常，失败返回 False / 错误信息。
"""
import importlib.util
import json
import os
import socket
import sqlite3
import time
import urllib.request


def http_ok(url, timeout=3):
    """HTTP 探活：2xx/3xx 视为就绪。"""
    try:
        req = urllib.request.Request(url, method="GET")
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return 200 <= resp.status < 400
    except urllib.error.HTTPError as e:
        return 200 <= e.code < 400
    except Exception:
        return False


def health_json(url, timeout=3):
    """读取 JSON 健康接口（租赁系统 /api/health），失败返回 None。"""
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except Exception:
        return None


def port_listening(port, host="127.0.0.1"):
    """端口是否已被监听。"""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.5)
        return s.connect_ex((host, port)) == 0


def wait_http(url, timeout_seconds=60, interval=1.0):
    """轮询等待 HTTP 就绪，返回是否成功（供统一入口等待两个子系统启动）。"""
    deadline = time.time() + timeout_seconds
    while time.time() < deadline:
        if http_ok(url):
            return True
        time.sleep(interval)
    return False


def missing_modules(names):
    """返回无法导入的模块名列表（依赖预检）。"""
    missing = []
    for name in names:
        try:
            if importlib.util.find_spec(name) is None:
                missing.append(name)
        except Exception:
            missing.append(name)
    return missing


def sqlite_writable(db_path):
    """探测 SQLite 库可写性（BEGIN IMMEDIATE 申请写锁），返回 (ok, 原因)。

    两套系统各自运行时都有同类探测（水电费 app.check_db_writable /
    租赁系统启动期实连校验），此处供统一入口在拉起子进程前提前给出明确提示。
    """
    if not os.path.isfile(db_path):
        return False, "数据库文件不存在（首次启动会自动创建空库）"
    try:
        conn = sqlite3.connect(db_path, timeout=3)
        try:
            conn.execute("BEGIN IMMEDIATE")
            conn.rollback()
        finally:
            conn.close()
        return True, "ok"
    except Exception as e:
        return False, str(e)
