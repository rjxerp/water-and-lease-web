# -*- coding: utf-8 -*-
"""统一日志保留策略 —— 为三处**无轮转**的日志补上清理机制。

背景（2026-11-17 审查发现）：
  - lease/backend/logger_module.py 已有 RotatingFileHandler + `_cleanup_old_logs`（保留 6 个月），
    按月分的 app_YYYYMM.log 会自动清理 —— **这块不用动**。
  - 但以下三处**没有**任何保留期机制，会无限增长：
      ① 根 logs/run_YYYYMMDD.log   （run.py 编排日志，每天一个文件）
      ② water/logs/server.log      （water/app.py 的 stdout/stderr 重定向，追加写、只增不减）
      ③ logs/_launch_stdout.txt    （早期启动器遗留，已无写入方，属死文件）

本模块提供：
  - `cleanup_log_files(...)`：按「保留天数 + 单文件上限」双策略清理
  - `LOG_RETENTION_DAYS` / `LOG_MAX_BYTES`：默认保留 30 天 / 单文件上限 5 MB
  - 三个子系统各自的接入点：
      · run.py        → 启动时清理 logs/run_*.log
      · water/app.py  → 启动时对 server.log 做「按大小截断 + 按天归档」
      · 根 logs/      → 一次性清掉 _launch_stdout.txt 这类死文件

安全约束：
  - 只删**自己认得出来的**日志文件（按名字模式），不扫目录不猜；
  - 路径必须在指定日志目录内，越界直接放弃；
  - 删不掉不抛异常（文件可能正被占用），只统计不报错。
"""
import os
import re
import shutil
import time

# ===== 可调参数 =====
LOG_RETENTION_DAYS = 30        # 按天分文件的日志保留天数
LOG_MAX_BYTES = 5 * 1024 * 1024  # 单个日志文件上限（超出则归档并重新开始）
LOG_ARCHIVE_SUFFIX = ".1"       # 归档后缀（与 RotatingFileHandler 风格一致）

# 根 logs/ 下的编排日志：run_YYYYMMDD.log
RUN_LOG_RE = re.compile(r"^run_(\d{8})\.log$")
# 早期启动器遗留的死文件（已无写入方）
DEAD_LOG_NAMES = ("_launch_stdout.txt",)


def _safe_mtime(path):
    try:
        return os.path.getmtime(path)
    except OSError:
        return None


def _within(path, directory):
    """路径必须位于 directory 之内（越界防护）。"""
    try:
        d = os.path.realpath(directory)
        p = os.path.realpath(path)
        return os.path.commonpath([p, d]) == d
    except (ValueError, OSError):
        return False


def cleanup_daily_log_files(directory, pattern_re, retention_days=LOG_RETENTION_DAYS,
                            verbose=False):
    """清理按天分文件的日志：删除早于保留期的文件。

    Args:
        directory: 日志目录
        pattern_re: 文件名匹配正则（须含一个日期捕获组）
        retention_days: 保留天数
    Returns:
        (删除文件数, 释放字节数)
    """
    deleted = freed = 0
    if not os.path.isdir(directory):
        return 0, 0
    now = time.time()
    for name in os.listdir(directory):
        m = pattern_re.match(name)
        if not m:
            continue
        path = os.path.join(directory, name)
        if not os.path.isfile(path) or not _within(path, directory):
            continue
        mt = _safe_mtime(path)
        if mt is None:
            continue
        age_days = (now - mt) / 86400.0
        if age_days <= retention_days:
            continue
        try:
            size = os.path.getsize(path)
            os.remove(path)
        except OSError:
            continue      # 文件正被占用：留到下次启动再清
        deleted += 1
        freed += size
        if verbose:
            print(f"[日志清理] 删除过期日志 {name}（{age_days:.0f} 天前，{size} 字节）")
    return deleted, freed


def rotate_log_file_by_size(path, max_bytes=LOG_MAX_BYTES, verbose=False):
    """单文件追加写日志的按大小归档：超过上限则改名归档，重新开一个。

    与 RotatingFileHandler 的区别：后者按文件名轮转（app_202611.log.1/.2），
    本函数用于「只有一个固定文件名、持续追加」的 server.log 场景。

    Returns:
        (是否已归档, 归档前的字节数)
    """
    if not os.path.isfile(path):
        return False, 0
    try:
        size = os.path.getsize(path)
    except OSError:
        return False, 0
    if size <= max_bytes:
        return False, size
    # 归档为 path.1（覆盖上一份），原文件清空后继续写
    archive = path + LOG_ARCHIVE_SUFFIX
    try:
        if os.path.exists(archive):
            os.remove(archive)
        os.replace(path, archive)
        # 立刻重建一个空文件，保证后续追加写不会因文件不存在而报错
        open(path, "w", encoding="utf-8").close()
    except OSError:
        return False, size
    if verbose:
        print(f"[日志清理] {os.path.basename(path)} 超过 {max_bytes} 字节，已归档为 "
              f"{os.path.basename(archive)}")
    return True, size


def cleanup_dead_log_files(directory, names=DEAD_LOG_NAMES, verbose=False):
    """删除已无写入方的死日志文件（逐个写死，不用通配符）。"""
    deleted = freed = 0
    for name in names:
        path = os.path.join(directory, name)
        if not os.path.isfile(path) or not _within(path, directory):
            continue
        try:
            size = os.path.getsize(path)
            os.remove(path)
        except OSError:
            continue
        deleted += 1
        freed += size
        if verbose:
            print(f"[日志清理] 删除死日志 {name}（{size} 字节）")
    return deleted, freed

