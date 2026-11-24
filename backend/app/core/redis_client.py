import json
import os
from datetime import datetime, timezone
from typing import Any, List, Optional

import redis.asyncio as aioredis

REDIS_URL = os.getenv("REDIS_URL", "redis://localhost:6379/0")
redis_client = aioredis.from_url(REDIS_URL, decode_responses=True)

SLOTS_CACHE_PREFIX = "parking:slots_map"
EVENTS_LOG_KEY = "parking:device_events"
PENDING_RESERVATION_PREFIX = "parking:pending_reservation"


async def set_pending_reservation(
    invoice_id: str, payload: dict[str, Any], ttl: int = 3600
) -> None:
    await redis_client.set(
        f"{PENDING_RESERVATION_PREFIX}:{invoice_id}",
        json.dumps(payload),
        ex=ttl,
    )


async def get_pending_reservation(invoice_id: str) -> Optional[dict[str, Any]]:
    raw = await redis_client.get(f"{PENDING_RESERVATION_PREFIX}:{invoice_id}")
    return json.loads(raw) if raw else None


async def delete_pending_reservation(invoice_id: str) -> None:
    await redis_client.delete(f"{PENDING_RESERVATION_PREFIX}:{invoice_id}")


def _slots_cache_key(parking_lot_id: Optional[int] = None) -> str:
    suffix = str(parking_lot_id) if parking_lot_id is not None else "all"
    return f"{SLOTS_CACHE_PREFIX}:{suffix}"


async def get_cached_slots(parking_lot_id: Optional[int] = None) -> Optional[List[dict[str, Any]]]:
    data = await redis_client.get(_slots_cache_key(parking_lot_id))
    return json.loads(data) if data else None


async def set_cached_slots(
    slots_data: List[dict[str, Any]],
    parking_lot_id: Optional[int] = None,
    ttl: int = 30,
) -> None:
    await redis_client.set(_slots_cache_key(parking_lot_id), json.dumps(slots_data), ex=ttl)


async def invalidate_slots_cache() -> None:
    keys = await redis_client.keys(f"{SLOTS_CACHE_PREFIX}*")
    if keys:
        await redis_client.delete(*keys)


async def log_device_event(device: str, event_type: str, message: str, is_error: bool = False) -> None:
    event = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "device": device,
        "event_type": event_type,
        "message": message,
        "is_error": is_error,
    }
    await redis_client.lpush(EVENTS_LOG_KEY, json.dumps(event, ensure_ascii=False))
    await redis_client.ltrim(EVENTS_LOG_KEY, 0, 49)


async def get_device_events(limit: int = 20) -> List[dict[str, Any]]:
    raw_events = await redis_client.lrange(EVENTS_LOG_KEY, 0, limit - 1)
    return [json.loads(item) for item in raw_events]