import os
import sys
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import jwt
import pytest

# Додаємо корінь backend у PYTHONPATH
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from app.core.security import (
    ALGORITHM,
    SECRET_KEY,
    create_access_token,
    hash_password,
    verify_password,
)
from app.routers.parking import (
    calculate_session_billing,
    detect_vehicle_type,
    normalize_plate_number,
)
from app.routers.payments import generate_internal_signature


def test_password_hashing_and_verification():
    raw = "Driver1234!"
    hashed = hash_password(raw)
    assert hashed != raw
    assert hashed.startswith("$2b$")
    assert verify_password(raw, hashed) is True
    assert verify_password("WrongPassword!", hashed) is False


def test_create_access_token_payload():
    token = create_access_token(user_id=42, role=1)
    decoded = jwt.decode(token, SECRET_KEY, algorithms=[ALGORITHM])
    assert decoded["sub"] == "42"
    assert decoded["role"] == 1
    assert decoded["type"] == "access"
    assert "exp" in decoded


def test_internal_webhook_hmac_signature():
    sig_ok = generate_internal_signature("res_1_5_abcd1234", "success")
    sig_other = generate_internal_signature("res_1_5_abcd1234", "failure")
    assert len(sig_ok) == 64
    assert sig_ok != sig_other
    assert sig_ok == generate_internal_signature("res_1_5_abcd1234", "success")


@pytest.mark.parametrize(
    "raw_plate,expected",
    [
        ("аа 4589 кв", "AA4589KB"),
        ("  ка9012еі ", "KA9012EI"),
        ("ВС 1234 ХМ", "BC1234XM"),
        ("AA4589KB", "AA4589KB"),
    ],
)
def test_normalize_plate_number(raw_plate: str, expected: str):
    assert normalize_plate_number(raw_plate) == expected


def test_detect_vehicle_type():
    assert detect_vehicle_type({"fuel": "ЕЛЕКТРО"}, "Ioniq 5") == "electric"
    # Гібрид не повинен класифікуватися як чистий електрокар
    assert detect_vehicle_type({"fuel": "БЕНЗИН, ГАЗ АБО ЕЛЕКТРО"}, "Camry") == "sedan"
    assert detect_vehicle_type({"body": "Кросовер"}, "Tucson") == "suv"
    assert detect_vehicle_type({"fuel": "Бензин"}, "Toyota RAV4") == "suv"
    assert detect_vehicle_type({"fuel": "Дизель", "body": "Седан"}, "Passat B8") == "sedan"


@pytest.mark.asyncio
async def test_calculate_session_billing_standard_hourly():
    now = datetime(2026, 11, 24, 14, 0, tzinfo=timezone.utc)
    session = SimpleNamespace(
        id=10,
        vehicle_id=1,
        parking_slot_id=1,
        entry_time=now - timedelta(hours=2, minutes=15),
        exit_time=now,
        tariff=SimpleNamespace(price_per_hour=40.0),
    )
    with patch("app.routers.parking.find_session_reservation", new=AsyncMock(return_value=None)):
        amount, hours, res = await calculate_session_billing(AsyncMock(), session, now)

    assert res is None
    assert hours == 3  # 2 год 15 хв округлюються вгору до 3 год
    assert amount == 120.0


@pytest.mark.asyncio
async def test_calculate_session_billing_covered_by_reservation_with_grace():
    now = datetime(2026, 11, 24, 14, 0, tzinfo=timezone.utc)
    reservation = SimpleNamespace(
        id=5,
        start_time=now - timedelta(hours=2),
        end_time=now,
    )
    # Заїзд на 10 хв раніше (у межах 15-хвилинного буфера) та виїзд вчасно
    session = SimpleNamespace(
        id=11,
        vehicle_id=1,
        parking_slot_id=1,
        entry_time=now - timedelta(hours=2, minutes=10),
        exit_time=now,
        tariff=SimpleNamespace(price_per_hour=40.0),
    )
    with patch("app.routers.parking.find_session_reservation", new=AsyncMock(return_value=reservation)):
        amount, hours, res = await calculate_session_billing(AsyncMock(), session, now)

    assert res is reservation
    assert hours == 0
    assert amount == 0.0


@pytest.mark.asyncio
async def test_calculate_session_billing_reservation_overstay():
    now = datetime(2026, 11, 24, 15, 20, tzinfo=timezone.utc)
    reservation = SimpleNamespace(
        id=5,
        start_time=now - timedelta(hours=3, minutes=20),
        end_time=now - timedelta(hours=1, minutes=20),  # перевищення на 1 год 20 хв -> 2 год
    )
    session = SimpleNamespace(
        id=12,
        vehicle_id=1,
        parking_slot_id=1,
        entry_time=now - timedelta(hours=3, minutes=20),
        exit_time=now,
        tariff=SimpleNamespace(price_per_hour=40.0),
    )
    with patch("app.routers.parking.find_session_reservation", new=AsyncMock(return_value=reservation)):
        amount, hours, res = await calculate_session_billing(AsyncMock(), session, now)

    assert res is reservation
    assert hours == 2
    assert amount == 80.0