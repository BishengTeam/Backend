"""题目反馈工单内容协议解析。

协议与小程序的练习页 / Admin 端解析保持一致：
【题目反馈】开头，下一类字段行里包含「题目ID：xxx」。
"""

from __future__ import annotations

import re

QUIZ_FEEDBACK_MARKER = "【题目反馈】"
_QUESTION_ID_LINE = re.compile(r"^题目ID[：:]\s*(\d+)\s*$", re.MULTILINE)
_IMAGE_LINE = re.compile(r"^图片[：:]\s*.+$", re.MULTILINE)
_WHITESPACE = re.compile(r"\s+")


def parse_quiz_feedback_question_id(content: str | None) -> int | None:
    """题目反馈工单返回题目的 ID；其它工单返回 None。"""

    if not content or QUIZ_FEEDBACK_MARKER not in content:
        return None
    matched = _QUESTION_ID_LINE.search(content)
    if matched is None:
        return None
    question_id = int(matched.group(1))
    return question_id if question_id > 0 else None


def ticket_summary(content: str | None, *, limit: int = 120) -> str:
    """通知里展示的单行摘要：去掉图片协议行，压缩空白并截断。"""

    text = _IMAGE_LINE.sub("", content or "")
    text = text.replace(QUIZ_FEEDBACK_MARKER, " ")
    text = _WHITESPACE.sub(" ", text).strip()
    return text[:limit]
