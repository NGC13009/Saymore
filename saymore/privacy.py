"""日志脱敏：是否把用户实际输入（识别原文/整理结果）写进日志。

默认保留原文，便于排查识别和整理问题；关闭后统一替换成一个 ``*``，
不按字面长度展开，避免从日志里还原出输入内容。
"""
from __future__ import annotations

_log_input = True


def configure(log_input: bool) -> None:
    """启动时按 config 里的 log_input_text 设置一次；进程内所有日志共用。"""
    global _log_input
    _log_input = bool(log_input)


def redact(text) -> str:
    """返回可直接写日志的文本；关闭记录时只剩 ``*``。"""
    return str(text) if _log_input else "*"


def redact_repr(text) -> str:
    """同 redact()，但保持 repr 的引号形态，便于区分空串和普通文本。"""
    return repr(text) if _log_input else repr("*")
