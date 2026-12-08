import time

def now_ms() -> float:
    """
    Return the current Unix timestamp in milliseconds,
    preserving fractional milliseconds for temporal calculations.
    """
    return time.time_ns() / 1_000_000

def truncate_ms(timestamp_ms: float) -> int:
    """
    Convert a Unix timestamp to integer milliseconds.

    RedisPulse truncates fractional milliseconds instead of
    rounding to the nearest integer, preventing events from
    being rounded into the next temporal bucket.

    Apply this conversion after completing temporal calculations.
    """
    return int(timestamp_ms)

def redis_time_ms(conn) -> int:
    """
    Return the Redis server's Unix timestamp in integer milliseconds.

    Fractional milliseconds are truncated using integer arithmetic,
    following the RedisPulse timestamp convention.

    Use this clock for operations based on auto-generated Redis
    Stream IDs.
    """
    seconds, micros = conn.time()

    return int(seconds) * 1000 + int(micros) // 1000