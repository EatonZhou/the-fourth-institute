"""Numeric values shared by Home status projections."""


def nonnegative_int(value: object) -> int:
    try:
        number = int(value or 0)
    except (TypeError, ValueError, OverflowError):
        return 0
    return number if number > 0 else 0
