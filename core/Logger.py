"""日志设施：写入 exe 同目录的 legionring.log，按 1MB 轮转保留 2 份。"""

import logging
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path

LOG_FILE_NAME: str = "legionring.log"
LOG_MAX_BYTES: int = 1024 * 1024
LOG_BACKUP_COUNT: int = 2
LOGGER_NAME: str = "LegionRing"
LOG_FORMAT: str = "%(asctime)s [%(levelname)s] %(name)s %(message)s"


# 配置并返回 LegionRing 主日志器，目录不可写时降级为仅标准错误输出
def setupLogger(logDir: Path, isDebug: bool = False) -> logging.Logger:
    """初始化主日志器。

    Args:
        logDir: 日志目录，通常是 exe 所在目录；不存在会尝试创建。
        isDebug: 为 True 时输出 DEBUG 级别（用于排查轮询与 COM 细节）。

    Returns:
        已挂好 handler 的 Logger。重复调用会先清空旧 handler，不会重复输出。
    """
    logger = logging.getLogger(LOGGER_NAME)
    level: int = logging.DEBUG if isDebug else logging.INFO
    logger.setLevel(level)

    # 步骤 1：清空历史 handler，避免重复调用时同一条日志写多份
    for handler in list(logger.handlers):
        logger.removeHandler(handler)
        handler.close()

    formatter: logging.Formatter = logging.Formatter(LOG_FORMAT)

    # 步骤 2：文件 handler，1MB 轮转、保留 2 份备份、UTF-8 编码
    try:
        logDir.mkdir(parents=True, exist_ok=True)
        fileHandler: RotatingFileHandler = RotatingFileHandler(
            filename=str(logDir / LOG_FILE_NAME),
            maxBytes=LOG_MAX_BYTES,
            backupCount=LOG_BACKUP_COUNT,
            encoding="utf-8",
        )
        fileHandler.setFormatter(formatter)
        fileHandler.setLevel(level)
        logger.addHandler(fileHandler)
    except OSError as exc:
        logger.addHandler(logging.NullHandler())
        print(f"[{LOGGER_NAME}] 日志文件不可写，降级为无文件日志：{exc}", file=sys.stderr)

    # 步骤 3：开发期（非 frozen）补一个标准错误 handler，打包后窗口程序没有控制台
    if not getattr(sys, "frozen", False):
        streamHandler: logging.StreamHandler = logging.StreamHandler(stream=sys.stderr)
        streamHandler.setFormatter(formatter)
        streamHandler.setLevel(level)
        logger.addHandler(streamHandler)

    logger.propagate = False
    return logger
