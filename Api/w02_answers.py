"""Text semantics shared by W02 and the versioned report projection."""


def normalize_newlines(value: str) -> str:
    return value.replace("\r\n", "\n").replace("\r", "\n")


def utf16_length(value: str) -> int:
    return len(value.encode("utf-16-le")) // 2
