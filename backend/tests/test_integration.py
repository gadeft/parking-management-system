import json
import os
import sys
from datetime import datetime, timedelta, timezone
from typing import AsyncGenerator

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from app.core import logger as logger_mod
from app.core import redis_client as redis_mod
from app.core import security as security_mod
from app.core.security import hash_password
from app.database import Base, get_db
from app.main import app
from app.models import ParkingLot, ParkingSlot, SlotStatus, Tariff, User, UserRole
from app.routers import parking as parking_mod
from app.routers import payments as payments_mod


class FakeRedis:
    """In-memory замінник Redis для автономних інтеграційних тестів."""

    def __init__(self):
        self.store: dict[str, str] = {}
        self.lists: dict[str, list[str]] = {}

    async def set(self, key: str, value: str, ex: int | None = None):
        self.store[key] = value

    async def get(self, key: str):
        return self.store.get(key)

    async def delete(self, *keys: str):
        for k in keys:
            self.store.pop(k, None)

    async def keys(self, pattern: str):
        prefix = pattern.rstrip("*")
        return [k for k in self.store if k.startswith(prefix)]

    async def lpush(self, key: str, value: str):
        self.lists.setdefault(key, []).insert(0, value)

    async def ltrim(self, key: str, start: int, end: int):
        if key in self.lists:
            self.lists[key] = self.lists[key][start : end + 1]

    async def lrange(self, key: str, start: int, end: int):
        return self.lists.get(key, [])[start : end + 1]


@pytest_asyncio.fixture
async def test_env(monkeypatch) -> AsyncGenerator[tuple[AsyncClient, async_sessionmaker], None]:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:", echo=False)
    SessionLocal = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    fake_redis = FakeRedis()
    monkeypatch.setattr(redis_mod, "redis_client", fake_redis)
    monkeypatch.setattr(security_mod, "redis_client", fake_redis)
    monkeypatch.setattr(logger_mod, "AsyncSessionLocal", SessionLocal)
    monkeypatch.setattr(parking_mod, "AVTOREYESTR_TOKEN", "")
    monkeypatch.setattr(payments_mod, "MONOBANK_TOKEN", "")

    async def override_get_db() -> AsyncGenerator[AsyncSession, None]:
        async with SessionLocal() as session:
            yield session

    app.dependency_overrides[get_db] = override_get_db

    # Початкове наповнення тестової БД
    async with SessionLocal() as db:
        admin = User(
            name="Олександр",
            surname="Коваленко",
            email="admin@parking.ua",
            phone="+380671112233",
            password_hash=hash_password("Admin1234!"),
            role=UserRole.ADMIN,
        )
        lot = ParkingLot(address="м. Київ, вул. Політехнічна, 14", zones="A,B", floors=1)
        tariff = Tariff(name="Стандартний денний", price_per_hour=40.0, is_default=True)
        db.add_all([admin, lot, tariff])
        await db.flush()

        slots = [
            ParkingSlot(parking_lot_id=lot.id, number=1, status=SlotStatus.AVAILABLE, zone="A", floor=1),
            ParkingSlot(parking_lot_id=lot.id, number=2, status=SlotStatus.AVAILABLE, zone="A", floor=1),
        ]
        db.add_all(slots)
        await db.commit()

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as client:
        yield client, SessionLocal

    app.dependency_overrides.clear()
    await engine.dispose()


@pytest.mark.asyncio
async def test_tc09_health_endpoint(test_env):
    client, _ = test_env
    resp = await client.get("/api/health")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "ok"
    assert "instance" in body


@pytest.mark.asyncio
async def test_full_driver_booking_payment_and_gate_lifecycle(test_env):
    client, _ = test_env

    # TC-01: Реєстрація водія
    reg_resp = await client.post(
        "/api/auth/register",
        json={
            "name": "Дмитро",
            "surname": "Ісай",
            "middlename": "Олександрович",
            "email": "driver@parking.ua",
            "phone": "+380934445566",
            "password": "Driver1234!",
        },
    )
    assert reg_resp.status_code == 201
    driver_token = reg_resp.json()["access_token"]
    driver_headers = {"Authorization": f"Bearer {driver_token}"}

    # Вхід адміністратора
    admin_login = await client.post(
        "/api/auth/login",
        json={"login": "admin@parking.ua", "password": "Admin1234!"},
    )
    assert admin_login.status_code == 200
    admin_headers = {"Authorization": f"Bearer {admin_login.json()['access_token']}"}

    # TC-02: Додавання автомобіля
    veh_resp = await client.post(
        "/api/parking/vehicles",
        headers=driver_headers,
        json={
            "plate_number": "аа 4589 кв",
            "brand": "Volkswagen",
            "model": "Passat B8",
            "type": "sedan",
        },
    )
    assert veh_resp.status_code == 201
    vehicle = veh_resp.json()
    assert vehicle["plate_number"] == "AA4589KB"

    # Отримання вільних місць
    slots = (await client.get("/api/parking/slots")).json()
    slot_a1 = slots[0]

    # TC-03: Створення рахунку на бронювання та підтвердження оплати через підписаний webhook
    start_iso = (datetime.now(timezone.utc) + timedelta(minutes=5)).isoformat()
    checkout_resp = await client.post(
        "/api/parking/reservations/checkout",
        headers=driver_headers,
        json={
            "vehicle_id": vehicle["id"],
            "parking_slot_id": slot_a1["id"],
            "duration_hours": 2,
            "start_time": start_iso,
        },
    )
    assert checkout_resp.status_code == 201
    checkout = checkout_resp.json()
    assert checkout["amount"] == 80.0
    invoice_id = checkout["invoice_id"]

    # TC-10 (негативний): Відхилення webhook з підробленим підписом
    bad_wh = await client.post(
        "/api/payments/webhook",
        json={"invoiceId": invoice_id, "status": "success", "method": "google_pay"},
        headers={"X-Internal-Sign": "invalid_hmac_signature"},
    )
    assert bad_wh.status_code == 403

    # Підтвердження оплати валідним HMAC-підписом
    valid_sign = payments_mod.generate_internal_signature(invoice_id, "success")
    ok_wh = await client.post(
        "/api/payments/webhook",
        json={"invoiceId": invoice_id, "status": "success", "method": "google_pay"},
        headers={"X-Internal-Sign": valid_sign},
    )
    assert ok_wh.status_code == 200
    assert ok_wh.json()["payment_status"] == "completed"

    # Перевірка QR-коду бронювання
    my_res = (await client.get("/api/parking/reservations", headers=driver_headers)).json()
    assert len(my_res) == 1
    qr_data = my_res[0]["qr_code_data"]
    assert qr_data.startswith("PARK-RES-")

    # TC-04: В’їзд на паркінг за QR-перепусткою
    qr_entry = await client.post(
        "/api/gate/entry-qr",
        headers=admin_headers,
        json={"qr_code_data": qr_data, "parking_lot_id": 1},
    )
    assert qr_entry.status_code == 200
    assert qr_entry.json()["action"] == "OPEN_ENTRY_BARRIER"
    assert qr_entry.json()["assigned_slot"] == "A1"

    # TC-06: Виїзд після попередньо оплаченого бронювання
    exit_paid = await client.post(
        "/api/gate/exit",
        headers=admin_headers,
        json={"plate_number": "AA4589KB", "parking_lot_id": 1},
    )
    assert exit_paid.status_code == 200
    assert exit_paid.json()["action"] == "OPEN_EXIT_BARRIER"
    assert exit_paid.json()["payment_status"] == "covered_by_reservation"


@pytest.mark.asyncio
async def test_guest_entry_unpaid_exit_block_and_device_fault(test_env):
    client, _ = test_env

    admin_login = await client.post(
        "/api/auth/login",
        json={"login": "admin@parking.ua", "password": "Admin1234!"},
    )
    admin_headers = {"Authorization": f"Bearer {admin_login.json()['access_token']}"}

    # TC-05: Гостьовий в’їзд без бронювання
    guest_entry = await client.post(
        "/api/gate/entry",
        headers=admin_headers,
        json={"plate_number": "BC1122CX", "parking_lot_id": 1},
    )
    assert guest_entry.status_code == 200
    entry_data = guest_entry.json()
    assert entry_data["action"] == "OPEN_ENTRY_BARRIER"
    assert entry_data["is_guest"] is True

    # TC-07: Спроба виїзду без оплати -> блокування шлагбаума
    blocked_exit = await client.post(
        "/api/gate/exit",
        headers=admin_headers,
        json={"plate_number": "BC1122CX", "parking_lot_id": 1},
    )
    assert blocked_exit.status_code == 200
    exit_data = blocked_exit.json()
    assert exit_data["action"] == "BLOCK_EXIT_PAYMENT_REQUIRED"
    assert exit_data["amount_due"] == 40.0

    # Оплата на POS-терміналі виїзду та відкриття шлагбаума
    term_pay = await client.post(
        "/api/gate/exit-terminal/pay",
        headers=admin_headers,
        json={"session_id": exit_data["session_id"], "method": "exit_terminal_nfc"},
    )
    assert term_pay.status_code == 200
    assert term_pay.json()["action"] == "OPEN_EXIT_BARRIER"

    # TC-08: Відмова пристрою та фіксація події для адміністратора
    fault_resp = await client.post(
        "/api/admin/devices/simulate-fault",
        headers=admin_headers,
        params={"device_name": "ANPR-Camera-02", "parking_lot_id": 1},
    )
    assert fault_resp.status_code == 200

    stats = (await client.get("/api/admin/stats", headers=admin_headers)).json()
    assert stats["recent_errors_count"] >= 1
    assert any(ev["event_type"] == "DEVICE_OFFLINE" for ev in stats["device_events"])