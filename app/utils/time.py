import time

def now_ms() -> int: 
    """
    Helper function to get the current timestamp in milliseconds
    """
    return time.time_ns() // 1_000_000 # returns an integer to avoid floating point precision issues with large timestamps 