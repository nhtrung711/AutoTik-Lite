"""Optional cross-host exclusion. Only share a task's lock and next allowed time."""
import hashlib
import math
import secrets
from contextlib import asynccontextmanager

# A single TTL key changes from a unique owner token to a cooldown marker.
# A stale owner cannot shorten a newer lock. TTL is measured on Redis.
_RESERVE = """
local ttl = redis.call('pttl', KEYS[1])
if ttl == -2 then
    redis.call('set', KEYS[1], ARGV[1], 'EX', ARGV[2])
    return 0
end
if redis.call('get', KEYS[1]) == 'wait' then
    return math.max(1, math.ceil(ttl / 1000))
end
return 30
"""
_PROTECT = """
if redis.call('get', KEYS[1]) ~= ARGV[1] then return 0 end
if redis.call('ttl', KEYS[1]) < tonumber(ARGV[2]) then
    redis.call('expire', KEYS[1], ARGV[2])
end
return 1
"""
_WAIT = """
if redis.call('get', KEYS[1]) ~= ARGV[1] then return 0 end
redis.call('set', KEYS[1], 'wait', 'EX', ARGV[2])
return 1
"""


class Schedule:
    def __init__(self, client):
        self.client = client

    async def reserve(self, job, seconds):
        target = job["target"].lower() if job["service"] == "follow" else job["target"].split("/")[-1]
        digest = hashlib.sha256(target.encode()).hexdigest()
        key = "autotik:v1:" + job["key"] + ":" + digest
        token = secrets.token_hex(16)
        wait = await self.client.eval(_RESERVE, 1, key, token, seconds)
        return wait, (key, token)

    async def protect(self, lease, seconds):
        """Retain a long observed deadline even if the browser dies before cleanup."""
        key, token = lease
        if not await self.client.eval(_PROTECT, 1, key, token, math.ceil(seconds)):
            raise RuntimeError("Đã mất khóa lịch chung")

    async def cooldown(self, lease, seconds):
        key, token = lease
        if not await self.client.eval(_WAIT, 1, key, token, max(1, math.ceil(seconds))):
            raise RuntimeError("Đã mất khóa lịch chung")


@asynccontextmanager
async def connect(url):
    if not url:
        yield None
        return
    from redis.asyncio import Redis
    try:
        client = Redis.from_url(url, socket_timeout=5, socket_connect_timeout=5)
        await client.ping()
    except Exception:
        raise RuntimeError("Không kết nối được lịch chung, dừng để tránh chạy trùng") from None
    try:
        yield Schedule(client)
    finally:
        await client.aclose()
