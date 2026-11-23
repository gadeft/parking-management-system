import logging
import os
from datetime import datetime, timezone
from logging.handlers import RotatingFileHandler
from typing import Optional

from app.core.redis_client import log_device_event
from app.database import AsyncSessionLocal
from app.models import EventLog

_file_logger = logging.getLogger("parking.events")
_file_logger.setLevel(logging.INFO)
_file_logger.propagate = False

if not _file_logger.handlers:
    try:
        os.makedirs("logs", exist_ok=True)
        handler = RotatingFileHandler(
            "logs/parking_events.log",
            maxBytes=5 * 1024 * 1024,
            backupCount=5,
            encoding="utf-8",
        )
        handler.setFormatter(
            logging.Formatter("%(asctime)s | %(levelname)s | %(message)s")
        )
        _file_logger.addHandler(handler)
    except OSError:
        # Якщо файлова система доступна лише для читання — продовжуємо роботу з БД та Redis
        pass


async def log_event(
    source: str,
    event_type: str,
    message: str,
    *,
    is_error: bool = False,
    parking_lot_id: Optional[int] = None,
    user_id: Optional[int] = None,
) -> None:
    """
    Зберігає подію одночасно в:
    1) PostgreSQL (таблиця event_log) — постійне сховище;
    2) файл logs/parking_events.log — текстовий аудит-лог;
    3) Redis — оперативний кеш останніх подій.
    """
    # 1. Запис у файл
    lot_prefix = f"lot={parking_lot_id} | " if parking_lot_id is not None else ""
    user_prefix = f"user={user_id} | " if user_id is not None else ""
    log_line = f"[{source}] {event_type} | {lot_prefix}{user_prefix}{message}"
    if is_error:
        _file_logger.error(log_line)
    else:
        _file_logger.info(log_line)

    # 2. Запис у PostgreSQL в окремій сесії (щоб лог зберігся навіть при rollback основного запиту)
    try:
        async with AsyncSessionLocal() as log_db:
            entry = EventLog(
                parking_lot_id=parking_lot_id,
                user_id=user_id,
                device=source,
                event_type=event_type,
                message=message,
                is_error=is_error,
                created_at=datetime.now(timezone.utc),
            )
            log_db.add(entry)
            await log_db.commit()
    except Exception as exc:
        _file_logger.error(f"Помилка збереження логу в БД: {exc}")

    # 3. Дублювання в оперативний список Redis
    try:
        await log_device_event(source, event_type, message, is_error=is_error)
    except Exception:
        pass