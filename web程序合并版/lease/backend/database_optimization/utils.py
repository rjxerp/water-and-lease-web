"""
数据库优化器工具模块

目前仅保留日志器工厂 `get_logger`——core.py 唯一实际使用的工具函数。
2026-11-24 清理：原先随模块一起搬入的 8 个通用工具函数
（safe_execute_query / get_database_size / format_size / check_database_integrity /
 get_database_info / ensure_directory_exists / get_db_path_from_connection /
 create_backup_before_optimization）在生产代码、模板、脚本与测试中均无任何调用，
已删除，避免"看着像能力、实际没人用"的维护负担。
"""

import os
import sys
import logging
from typing import Optional


def get_logger(name: str,
               log_level: int = logging.INFO,
               log_file: Optional[str] = None
               ) -> logging.Logger:
    """
    获取或创建日志记录器

    Args:
        name: 日志记录器名称
        log_level: 日志级别，默认为INFO
        log_file: 可选的日志文件路径

    Returns:
        配置好的日志记录器
    """
    # 创建标准日志记录器（原 logging_integration 适配分支已移除：该模块不存在，try 永远走不到）
    logger = logging.getLogger(name)

    # 如果logger已经配置过，则直接返回
    if logger.handlers:
        return logger

    # 设置日志级别
    logger.setLevel(log_level)

    # 创建控制台处理器
    console_handler = logging.StreamHandler(sys.stdout)
    console_handler.setLevel(log_level)

    # 创建格式化器
    formatter = logging.Formatter(
        '%(asctime)s - %(name)s - %(levelname)s - %(message)s'
    )
    console_handler.setFormatter(formatter)

    # 添加处理器到logger
    logger.addHandler(console_handler)

    # 如果指定了日志文件，则添加文件处理器
    if log_file:
        try:
            os.makedirs(os.path.dirname(os.path.abspath(log_file)), exist_ok=True)
            file_handler = logging.FileHandler(log_file, encoding='utf-8')
            file_handler.setLevel(log_level)
            file_handler.setFormatter(formatter)
            logger.addHandler(file_handler)
        except Exception as e:
            logger.warning(f"无法创建日志文件处理器: {str(e)}")

    return logger
