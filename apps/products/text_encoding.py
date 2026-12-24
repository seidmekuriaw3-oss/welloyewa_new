"""Conservative repair for product text decoded from UTF-8 as CP437."""


_ETHIOPIC_RANGES = (
    (0x1200, 0x137F),
    (0x1380, 0x139F),
    (0x2D80, 0x2DDF),
    (0xAB00, 0xAB2F),
)


def _contains_ethiopic(value: str) -> bool:
    return any(
        start <= ord(character) <= end
        for character in value
        for start, end in _ETHIOPIC_RANGES
    )


def repair_cp437_mojibake(value: str | None) -> str | None:
    """Reverse only a strict CP437 decode of UTF-8 that yields Ethiopic text."""
    if value is None or _contains_ethiopic(value):
        return value

    try:
        repaired = value.encode("cp437").decode("utf-8")
    except (UnicodeDecodeError, UnicodeEncodeError):
        return value

    if not _contains_ethiopic(repaired):
        return value

    return repaired if repaired.encode("utf-8").decode("cp437") == value else value


__all__ = ["repair_cp437_mojibake"]
