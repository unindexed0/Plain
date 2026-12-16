"""Trusted authored functions for the local worker example."""
_count = 0


def square_plus(value):
    return value * value + 1


def squares_plus(values):
    return [square_plus(value) for value in values]


def next_count(_):
    global _count
    _count += 1
    return _count


def close_worker(_):
    raise SystemExit(23)


def wait_too_long(_):
    import time
    time.sleep(6)
    return 99
