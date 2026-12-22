from __future__ import annotations

import re

# 中文输入法下打出来的是全角逗号、冒号、分号，按半角的分隔符对待
_FULLWIDTH_SEPARATORS = str.maketrans("，：；", ",:;")


def parse_payload(text: str, data_format: str) -> bytes:
    if data_format == "UTF-8 文本":
        return text.encode("utf-8")
    if data_format != "十六进制":
        raise ValueError("不支持的数据格式")
    compact = text.strip().translate(_FULLWIDTH_SEPARATORS)
    if not compact:
        return b""
    if re.search(r"[,;:\-\s]", compact):
        parts = [part for part in re.split(r"[,;:\-\s]+", compact) if part]
        normalized = []
        for part in parts:
            if part[:2].lower() == "0x":
                part = part[2:]
            if not re.fullmatch(r"[0-9a-fA-F]{2}", part):
                raise ValueError("每个字节需要两个十六进制字符，例如：AA BB CC")
            normalized.append(part)
        return bytes.fromhex("".join(normalized))
    if compact[:2].lower() == "0x":
        compact = compact[2:]
    if not compact:
        return b""
    if len(compact) % 2:
        raise ValueError("十六进制字符数必须为偶数")
    if not re.fullmatch(r"[0-9a-fA-F]+", compact):
        raise ValueError("请输入有效的十六进制数据")
    return bytes.fromhex(compact)


def bytes_to_hex(data: bytes) -> str:
    return data.hex(" ").upper()


DISPLAY_HEX = "十六进制"
DISPLAY_TEXT = "UTF-8 文本"
DISPLAY_BOTH = "十六进制 + 文本"
DISPLAY_FORMATS = (DISPLAY_HEX, DISPLAY_TEXT, DISPLAY_BOTH)


def _visible_text(data: bytes) -> str:
    """解出来的文字里，看不见的控制字符写成转义形式。

    监视器按 HTML 渲染，原始的换行、制表符会丢失或被折叠；写成 \\r \\n \\t 之后，收到的是回车换行还是空格一眼能看出来。
    """
    decoded = data.decode("utf-8", errors="backslashreplace")
    if decoded.isprintable():
        return decoded
    return "".join(
        char if char.isprintable() else char.encode("unicode_escape").decode("ascii") for char in decoded
    )


def format_payload(data: bytes, display_format: str) -> str:
    if display_format == DISPLAY_TEXT:
        return _visible_text(data) or "(空)"
    text = f"{bytes_to_hex(data) or '(空)'}  ({len(data)} 字节)"
    if display_format == DISPLAY_BOTH:
        decoded = data.decode("utf-8", errors="backslashreplace")
        printable = "".join(char if char.isprintable() or char == " " else "." for char in decoded)
        text += f"  |  {printable}"
    return text


def bytes_to_preview(data: bytes, limit: int = 80) -> str:
    hex_text = bytes_to_hex(data)
    if len(hex_text) > limit:
        hex_text = hex_text[: limit - 3] + "..."
    printable = "".join(chr(byte) if 32 <= byte <= 126 else "." for byte in data[:32])
    return f"{hex_text or '(空)'}  |  {printable}"
