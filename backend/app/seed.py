import asyncio
from datetime import datetime, timedelta, timezone

import bcrypt
from sqlalchemy import select, text

from app.database import AsyncSessionLocal, Base, engine
from app.models import (
    ParkingLot,
    ParkingSession,
    ParkingSlot,
    Payment,
    PaymentStatus,
    SlotStatus,
    Subscription,
    Tariff,
    User,
    UserRole,
    Vehicle,
    SubscriptionPlan,
)


def hash_password(plain_password: str) -> str:
    salt = bcrypt.gensalt()
    return bcrypt.hashpw(plain_password.encode("utf-8"), salt).decode("utf-8")


async def seed_database() -> None:
    async with engine.begin() as conn:
        await conn.execute(text("SELECT pg_advisory_xact_lock(1001)"))
        await conn.run_sync(Base.metadata.create_all)

    async with AsyncSessionLocal() as session:
        existing_user = await session.scalar(select(User).limit(1))
        if existing_user:
            print("База даних уже містить початкові дані. Пропуск ініціалізації.")
            return

        # 1. Користувачі (Адміністратор та Водій)
        admin = User(
            name="Олександр",
            surname="Коваленко",
            middlename="Ігорович",
            email="admin@parking.ua",
            phone="+380671112233",
            password_hash=hash_password("Admin1234!"),
            role=UserRole.ADMIN,
        )
        driver = User(
            name="Дмитро",
            surname="Ісай",
            middlename="Олександрович",
            email="driver@parking.ua",
            phone="+380934445566",
            password_hash=hash_password("Driver1234!"),
            role=UserRole.DRIVER,
        )
        session.add_all([admin, driver])
        await session.flush()

        # 2. Транспортні засоби водія
        car_1 = Vehicle(
            user_id=driver.id,
            plate_number="AA4589KB",
            type="sedan",
            brand="Volkswagen",
            model="Passat B8",
        )
        car_2 = Vehicle(
            user_id=driver.id,
            plate_number="KA9012EI",
            type="electric",
            brand="Hyundai",
            model="Ioniq 5",
        )
        session.add_all([car_1, car_2])
        await session.flush()

        # 3. Спільні плани абонементів та активний абонемент водія
        now = datetime.now(timezone.utc)
        monthly_plan = SubscriptionPlan(
            code="monthly",
            name="Місячний безліміт",
            days=30,
            price=1200.0,
            is_active=True,
        )
        quarterly_plan = SubscriptionPlan(
            code="quarterly",
            name="Квартальний безліміт",
            days=90,
            price=3200.0,
            is_active=True,
        )
        session.add_all([monthly_plan, quarterly_plan])
        await session.flush()

        subscription = Subscription(
            user_id=driver.id,
            plan_id=monthly_plan.id,
            valid_until=now + timedelta(days=monthly_plan.days),
        )
        session.add(subscription)

        # 4. Мережа паркінгів та їхні місця
        lot_1 = ParkingLot(
            address="м. Київ, вул. Політехнічна, 14",
            zones="A,B,C",
            floors=2,
        )
        lot_2 = ParkingLot(
            address="м. Київ, просп. Берестейський, 37 (ТРЦ Smart Plaza)",
            zones="A,B",
            floors=2,
        )
        lot_3 = ParkingLot(
            address="м. Київ, вул. Хрещатик, 22 (Підземний паркінг)",
            zones="A,B,C",
            floors=1,
        )
        session.add_all([lot_1, lot_2, lot_3])
        await session.flush()

        slots: list[ParkingSlot] = []

        # Паркінг №1: 150 місць (зони A, B, C по 50 місць)
        for zone_name, floor_num in [("A", 1), ("B", 1), ("C", 2)]:
            for num in range(1, 51):
                slot_status = (
                    SlotStatus.OUT_OF_SERVICE
                    if zone_name == "B" and num == 2
                    else SlotStatus.AVAILABLE
                )
                slots.append(
                    ParkingSlot(
                        parking_lot_id=lot_1.id,
                        number=num,
                        status=slot_status,
                        zone=zone_name,
                        floor=floor_num,
                    )
                )

        # Паркінг №2: 24 місця (зони A, B по 12 місць на 2 поверхах)
        for zone_name, floor_num in [("A", 1), ("B", 2)]:
            for num in range(1, 13):
                slots.append(
                    ParkingSlot(
                        parking_lot_id=lot_2.id,
                        number=num,
                        status=SlotStatus.AVAILABLE,
                        zone=zone_name,
                        floor=floor_num,
                    )
                )

        # Паркінг №3: 18 місць (зони A, B, C по 6 місць на 1 поверсі)
        for zone_name, floor_num in [("A", 1), ("B", 1), ("C", 1)]:
            for num in range(1, 7):
                slots.append(
                    ParkingSlot(
                        parking_lot_id=lot_3.id,
                        number=num,
                        status=SlotStatus.AVAILABLE,
                        zone=zone_name,
                        floor=floor_num,
                    )
                )

        session.add_all(slots)
        await session.flush()

        # 5. Спільні тарифи
        standard_tariff = Tariff(name="Стандартний денний", price_per_hour=40.0, is_default=True)
        ev_tariff = Tariff(name="Електромобіль (із зарядкою)", price_per_hour=55.0)
        session.add_all([standard_tariff, ev_tariff])
        await session.flush()

        # 6. Завершена тестова сесія та оплата
        demo_payment = Payment(
            amount=80.0,
            method="monobank",
            status=PaymentStatus.COMPLETED,
            invoice_id="mono_test_inv_0001",
        )
        session.add(demo_payment)
        await session.flush()

        demo_session = ParkingSession(
            vehicle_id=car_1.id,
            parking_slot_id=slots[0].id,
            tariff_id=standard_tariff.id,
            payment_id=demo_payment.id,
            entry_time=now - timedelta(hours=3),
            exit_time=now - timedelta(hours=1),
        )
        session.add(demo_session)

        await session.commit()
        print("Базу даних успішно заповнено тестовими даними!")


if __name__ == "__main__":
    asyncio.run(seed_database())