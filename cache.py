#cache.py
import time

_cache = {}
_ts = {}

async def get_cached(key, ttl=300):
    if key in _cache and time.time() - _ts[key] < ttl:
        return _cache[key]
    return None

async def set_cached(key, value):
    _cache[key] = value
    _ts[key] = time.time()

async def clear_cache():
    _cache.clear()
    _ts.clear()
