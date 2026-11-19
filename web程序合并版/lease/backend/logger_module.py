import os
import logging
import traceback
import re as _re
from datetime import datetime
import sys


# 日志目录锚点：lease/backend/logger_module.py -> 项目根（lease/）。
# ⚠️ 必须用**固定锚点**而非 CWD：log_dir 在 config.json 里是相对路径
#    （'logs'），若按 CWD 解析，从不同目录启动服务会把日志写到
#    logs/ 、lease/logs/ 、lease/backend/logs/ 三个不同地方 ——
#    既让保留期清理策略形同虚设，也让「清空运行日志」清错文件。
PROJECT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
from logging.handlers import RotatingFileHandler

# 全局日志记录器
logger = None

# 日志级别映射
LOG_LEVEL_MAP = {
    'DEBUG': logging.DEBUG,
    'INFO': logging.INFO,
    'WARNING': logging.WARNING,
    'ERROR': logging.ERROR,
    'CRITICAL': logging.CRITICAL
}

# 从配置获取日志设置
def get_logging_config():
    """从配置文件获取日志设置"""
    try:
        from config_utils import ConfigManager
        return ConfigManager.get_logging_config()
    except Exception:
            # 出错时使用默认配置
            # 使用基础异常处理而非打印
            return {
            'log_dir': 'logs',
            'log_level': 'INFO',
            'max_log_size': 10 * 1024 * 1024,
            'backup_count': 5,
            'max_log_months': 6,
            'enable_console': True
        }

# 确保日志目录存在
def _ensure_log_dir(log_dir):
    """确保日志目录存在
    
    Args:
        log_dir (str): 日志目录路径
    """
    if not os.path.exists(log_dir):
        try:
            os.makedirs(log_dir, exist_ok=True)
        except Exception:
            # 有意静默：本模块就是日志系统本身，此处目录尚未建立，写日志无处可去；
            # 失败后由 logging 自身回退到控制台/默认路径，不会中断服务。
            pass

# 清理超期日志文件（按月分文件的 app_YYYYMM.log 永不轮转，需手动清理）
def _cleanup_old_logs(log_dir, keep_months=6, max_total_bytes=None):
    """删除超过保留月份的旧日志文件

    RotatingFileHandler 只轮转同一文件名（app_YYYYMM.log.1/.2...），
    但每月切换新文件后旧月份文件不会被自动清理，长期运行会累积磁盘占用。
    此函数在日志初始化时调用，删除 keep_months 个月前的 app_YYYYMM.log*。

    2026-11-17 新增 max_total_bytes：**单目录总量上限**。
    原实现只按「月份」维度清理 —— 若某个月日志异常膨胀（如大量重复告警），
    即使还在保留期内也能把磁盘撑满。此参数按「从旧到新」顺序删到总量达标，
    永远保留最新的一份（当前月正在写的文件绝不删）。

    Args:
        log_dir (str): 日志目录路径
        keep_months (int): 保留最近多少个月的日志，默认 6
        max_total_bytes (int): 目录内日志总量上限（字节）；None/<=0 表示不限制
    """
    if keep_months <= 0:
        keep_months = 6
    try:
        if not os.path.isdir(log_dir):
            return
        now = datetime.now()
        log_files = []
        for fname in os.listdir(log_dir):
            m = _re.match(r'app_(\d{6})\.log', fname)
            if not m:
                continue
            try:
                file_month = datetime.strptime(m.group(1), '%Y%m')
            except ValueError:
                continue
            months_diff = (now.year - file_month.year) * 12 + (now.month - file_month.month)
            fpath = os.path.join(log_dir, fname)
            if months_diff > keep_months:
                try:
                    os.remove(fpath)
                except OSError:
                    # 有意静默：删不掉只是旧日志多留一会儿，不影响日志系统初始化；
                    # 且此处正处在日志初始化路径上，记日志会递归。
                    pass
            else:
                try:
                    log_files.append((os.path.getmtime(fpath), fpath))
                except OSError:
                    pass

        # 总量上限：按 mtime 从旧到新删，保留最新的一份
        if max_total_bytes and max_total_bytes > 0:
            total = 0
            sizes = []
            for _mt, fpath in log_files:
                try:
                    sz = os.path.getsize(fpath)
                except OSError:
                    continue
                total += sz
                sizes.append((_mt, fpath, sz))
            if total > max_total_bytes:
                # 最新的一份永远保留 —— 它是当前正在写的文件
                sizes.sort(key=lambda x: x[0])
                for _mt, fpath, sz in sizes[:-1]:
                    if total <= max_total_bytes:
                        break
                    try:
                        os.remove(fpath)
                        total -= sz
                    except OSError:
                        pass
    except Exception:
        # 有意静默：同上，日志轮转清理属"尽力而为"，失败不能反过来打断日志系统初始化。
        pass

# 自定义格式化器，支持消息截断
class TruncatedFormatter(logging.Formatter):
    """支持日志消息截断的格式化器"""
    
    def __init__(self, fmt=None, datefmt=None, max_message_length=5000):
        """
        初始化格式化器
        
        Args:
            fmt: 日志格式
            datefmt: 日期格式
            max_message_length: 最大消息长度，超过将被截断
        """
        super().__init__(fmt, datefmt)
        self.max_message_length = max_message_length
    
    def formatMessage(self, record):
        """格式化日志消息，超过长度限制时截断"""
        # 调用父类方法获取格式化后的消息
        formatted_message = super().formatMessage(record)
        
        # 检查消息长度
        if len(formatted_message) > self.max_message_length:
            # 计算截断位置，保留消息开头和结尾的重要信息
            truncate_at = self.max_message_length - 100  # 预留100个字符显示截断提示
            truncated_message = formatted_message[:truncate_at]
            # 添加截断提示
            truncated_message += f"... [日志消息过长，已截断，原始长度: {len(formatted_message)} 字符]"
            return truncated_message
        
        return formatted_message

# 获取格式化器
def _get_formatter():
    """获取日志格式化器"""
    return TruncatedFormatter(
        '%(asctime)s - %(levelname)s - %(filename)s:%(lineno)d - %(message)s',
        datefmt='%Y-%m-%d %H:%M:%S',
        max_message_length=5000  # 限制单条日志消息最大长度为5000字符
    )

# 初始化日志记录器
def init_logger():
    """初始化全局日志记录器"""
    global logger
    
    if logger is not None:
        return logger
    
    try:
        # 从配置获取日志设置
        logging_config = get_logging_config()
        log_dir = logging_config.get('log_dir', 'logs')
        # 相对路径按**项目根**解析（不按 CWD）—— 保证日志恒定落在
        # lease/logs/，与 svc_runtime_log._runtime_log_file() 的解析口径一致。
        if not os.path.isabs(log_dir):
            log_dir = os.path.join(PROJECT_DIR, log_dir)
        log_level_str = logging_config.get('log_level', 'INFO')
        max_log_size = logging_config.get('max_log_size', 10 * 1024 * 1024)
        backup_count = logging_config.get('backup_count', 5)
        max_log_months = logging_config.get('max_log_months', 6)
        enable_console = logging_config.get('enable_console', True)
        
        # 转换日志级别
        log_level = LOG_LEVEL_MAP.get(log_level_str.upper(), logging.INFO)
        
        # 确保日志目录存在
        _ensure_log_dir(log_dir)
        
        # 清理超过保留月份的旧日志文件（防止按月分文件长期累积）
        # 2026-11-17：新增目录总量上限 max_log_total_bytes（默认 50 MB），
        # 防止某个月日志异常膨胀时把磁盘撑满。
        _cleanup_old_logs(log_dir, keep_months=max_log_months,
                          max_total_bytes=logging_config.get(
                              'max_log_total_bytes', 50 * 1024 * 1024))
        
        # 创建日志文件路径
        log_file = os.path.join(log_dir, f'app_{datetime.now().strftime("%Y%m")}.log')
        
        # 创建日志记录器
        logger = logging.getLogger('RentalContractSystem')
        logger.setLevel(log_level)
        
        # 避免重复添加处理器
        if not logger.handlers:
            # 创建文件处理器（带轮转）
            file_handler = RotatingFileHandler(
                log_file,
                maxBytes=max_log_size,
                backupCount=backup_count,
                encoding='utf-8'
            )
            file_handler.setFormatter(_get_formatter())
            logger.addHandler(file_handler)
            
            # 创建控制台处理器（如果启用）
            if enable_console:
                # 使用优化的控制台处理器，避免输出缓冲区溢出
                console_handler = OptimizedStreamHandler(sys.stdout)
                console_handler.setFormatter(_get_formatter())
                logger.addHandler(console_handler)
            
            # 日志系统初始化完成 - 静默处理，避免递归依赖
    except Exception:
        # 初始化日志系统失败 - 静默处理，使用后备方案
        # 创建一个最小化的控制台日志记录器作为后备
        fallback_logger = logging.getLogger('FallbackLogger')
        fallback_logger.setLevel(logging.INFO)
        fallback_console = logging.StreamHandler(sys.stdout)
        fallback_logger.addHandler(fallback_console)
        logger = fallback_logger
    
    return logger

# 重新加载日志配置
def reload_logger_config():
    """重新加载日志配置"""
    global logger
    
    # 移除所有处理器
    if logger:
        for handler in logger.handlers[:]:
            handler.close()
            logger.removeHandler(handler)
        logger = None
    
    # 重新初始化
    return init_logger()

# 优化控制台输出的日志处理器
class OptimizedStreamHandler(logging.StreamHandler):
    """优化的控制台日志处理器，避免输出缓冲区溢出"""
    
    def emit(self, record):
        """重写emit方法，确保日志消息不会导致控制台缓冲区溢出"""
        try:
            # 限制发送到控制台的消息长度
            if len(record.getMessage()) > 1000:
                # 对于控制台输出，进一步限制长度
                record.msg = record.getMessage()[:1000] + "... [日志过长，完整内容请查看日志文件]"
                record.args = ()  # 清除参数，避免格式化错误
            
            super().emit(record)
        except Exception:
            # 发生错误时静默处理，避免影响程序运行
            self.handleError(record)

# 日志级别相关函数
def _append_kwargs(message, kwargs):
    """把附加关键字参数拼入日志消息（兼容历史调用点传 kwargs 的写法）"""
    if kwargs:
        extra = ", ".join(f"{k}={v}" for k, v in kwargs.items())
        return f"{message} | {extra}"
    return message

def log_debug(message, *args, **kwargs):
    """记录调试级别日志"""
    if not logger:
        init_logger()
    if kwargs:
        message = _append_kwargs(message, kwargs)
    logger.debug(message)  # 保持函数结构，但实际输出由日志系统控制

def log_info(message, *args, **kwargs):
    """记录信息级别日志"""
    if not logger:
        init_logger()
    if kwargs:
        message = _append_kwargs(message, kwargs)
    logger.info(message)

def log_warning(message, *args, **kwargs):
    """记录警告级别日志"""
    if not logger:
        init_logger()
    if kwargs:
        message = _append_kwargs(message, kwargs)
    logger.warning(message)

def log_error(message, *args, **kwargs):
    """记录错误级别日志"""
    if not logger:
        init_logger()
    if kwargs:
        message = _append_kwargs(message, kwargs)
    logger.error(message)

def log_critical(message, *args, **kwargs):
    """记录严重错误级别日志"""
    if not logger:
        init_logger()
    if kwargs:
        message = _append_kwargs(message, kwargs)
    logger.critical(message)

# 优化的异常日志记录
def log_exception(exception, additional_info=""):
    """
    记录异常信息（优化版本，避免日志过长）
    
    Args:
        exception: 异常对象
        additional_info: 额外的上下文信息
    """
    if not logger:
        init_logger()
    
    # 获取异常的基本信息
    exc_type = type(exception).__name__
    exc_message = str(exception)
    
    # 限制异常消息长度
    if len(exc_message) > 500:
        exc_message = exc_message[:500] + "... [消息过长已截断]"
    
    # 优化堆栈信息记录，避免过长
    traceback_lines = traceback.format_exc().split('\n')
    # 只记录最近的10层调用堆栈，避免过长
    if len(traceback_lines) > 15:
        traceback_str = '\n'.join(traceback_lines[:5])  # 保留异常类型和前几行
        traceback_str += '\n... [中间堆栈已省略]\n'
        traceback_str += '\n'.join(traceback_lines[-10:])  # 保留最近的调用信息
    else:
        traceback_str = '\n'.join(traceback_lines)
    
    # 构建优化的错误信息
    error_info = f"异常: {exc_type}\n信息: {exc_message}\n"
    if additional_info:
        # 限制附加信息长度
        if len(additional_info) > 200:
            additional_info = additional_info[:200] + "... [信息过长已截断]"
        error_info += f"上下文: {additional_info}\n"
    error_info += f"堆栈: {traceback_str}"
    
    logger.error(error_info)
    return error_info

# 异常处理装饰器
def log_exceptions(func):
    """函数异常处理装饰器，捕获并记录函数执行过程中的异常"""
    def wrapper(*args, **kwargs):
        try:
            # 执行原始函数
            return func(*args, **kwargs)
        except Exception as e:
            # 获取调用信息
            func_name = func.__name__
            module_name = func.__module__
            
            # 记录异常信息
            log_error(f"函数 '{module_name}.{func_name}' 执行异常")
            log_exception(e, f"调用参数: args={args}, kwargs={kwargs}")
            
            # 重新抛出异常以便调用者处理
            raise
    
    # 保留原函数的元数据
    wrapper.__name__ = func.__name__
    wrapper.__doc__ = func.__doc__
    wrapper.__module__ = func.__module__
    
    return wrapper

# 性能监控装饰器
def log_performance(func):
    """函数性能监控装饰器，记录函数执行时间"""
    def wrapper(*args, **kwargs):
        start_time = datetime.now()
        try:
            result = func(*args, **kwargs)
            return result
        finally:
            end_time = datetime.now()
            execution_time = (end_time - start_time).total_seconds()
            
            # 只记录执行时间超过1秒的函数
            if execution_time > 1.0:
                log_info(f"函数 '{func.__name__}' 执行时间: {execution_time:.2f} 秒")
    
    # 保留原函数的元数据
    wrapper.__name__ = func.__name__
    wrapper.__doc__ = func.__doc__
    wrapper.__module__ = func.__module__
    
    return wrapper

# 确保在模块导入时初始化日志系统
init_logger()