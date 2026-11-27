from datetime import datetime, timezone
from enum import IntEnum
from typing import List, Optional

from sqlalchemy import DateTime, Float, ForeignKey, Integer, String, func, Boolean, TypeDecorator
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base


class SlotStatus(IntEnum):
    AVAILABLE = 0       # Вільне
    RESERVED = 1        # Заброньоване
    OCCUPIED = 2        # Зайняте
    OUT_OF_SERVICE = 3  # Технічне обслуговування / недоступне


class PaymentStatus(IntEnum):
    PENDING = 0         # Очікує оплати
    COMPLETED = 1       # Оплачено успішно
    FAILED = 2          # Помилка оплати


class UserRole(IntEnum):
    DRIVER = 0          # Водій
    ADMIN = 1           # Адміністратор


class TZDateTime(TypeDecorator):
    impl = DateTime
    cache_ok = True

    def process_bind_param(self, value: datetime | None, dialect):
        if value is not None:
            if value.tzinfo is None:
                value = value.replace(tzinfo=timezone.utc)
            else:
                value = value.astimezone(timezone.utc)
            # Для SQLite зберігаємо як naive UTC, щоб уникнути проблем із порівнянням рядків
            if dialect.name == "sqlite":
                return value.replace(tzinfo=None)
        return value

    def process_result_value(self, value: datetime | None, dialect):
        if value is not None and value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value


class User(Base):
    __tablename__ = "user"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    surname: Mapped[str] = mapped_column(String(100), nullable=False)
    middlename: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    email: Mapped[str] = mapped_column(String(255), unique=True, index=True, nullable=False)
    phone: Mapped[str] = mapped_column(String(20), unique=True, index=True, nullable=False)
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    role: Mapped[int] = mapped_column(
        Integer, default=UserRole.DRIVER, nullable=False
    )

    vehicles: Mapped[List["Vehicle"]] = relationship(
        back_populates="owner", cascade="all, delete-orphan"
    )
    subscriptions: Mapped[List["Subscription"]] = relationship(
        back_populates="owner", cascade="all, delete-orphan"
    )
    reservations: Mapped[List["Reservation"]] = relationship(
        back_populates="owner", cascade="all, delete-orphan"
    )


class Vehicle(Base):
    __tablename__ = "vehicle"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    user_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("user.id", ondelete="CASCADE"), nullable=True
    )
    plate_number: Mapped[str] = mapped_column(String(20), unique=True, index=True, nullable=False)
    type: Mapped[str] = mapped_column(String(50), nullable=False)
    brand: Mapped[str] = mapped_column(String(100), nullable=False)
    model: Mapped[str] = mapped_column(String(100), nullable=False)

    owner: Mapped[Optional["User"]] = relationship(back_populates="vehicles")
    sessions: Mapped[List["ParkingSession"]] = relationship(back_populates="vehicle")
    reservations: Mapped[List["Reservation"]] = relationship(
        back_populates="vehicle", cascade="all, delete-orphan"
    )


class SubscriptionPlan(Base):
    __tablename__ = "subscription_plans"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    code: Mapped[str] = mapped_column(String(50), unique=True, index=True, nullable=False)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    days: Mapped[int] = mapped_column(Integer, nullable=False)
    price: Mapped[float] = mapped_column(Float, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)

    subscriptions: Mapped[List["Subscription"]] = relationship(back_populates="plan")


class Subscription(Base):
    __tablename__ = "subscription"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("user.id", ondelete="CASCADE"), nullable=False)
    plan_id: Mapped[int] = mapped_column(ForeignKey("subscription_plans.id"), nullable=False)
    valid_until: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    owner: Mapped["User"] = relationship(back_populates="subscriptions")
    plan: Mapped["SubscriptionPlan"] = relationship(back_populates="subscriptions")


class ParkingLot(Base):
    __tablename__ = "parking_lot"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    address: Mapped[str] = mapped_column(String(255), nullable=False)
    zones: Mapped[str] = mapped_column(String(100), nullable=False)
    floors: Mapped[int] = mapped_column(Integer, default=1, nullable=False)

    slots: Mapped[List["ParkingSlot"]] = relationship(
        back_populates="parking_lot", cascade="all, delete-orphan"
    )


class ParkingSlot(Base):
    __tablename__ = "parking_slot"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    parking_lot_id: Mapped[int] = mapped_column(
        ForeignKey("parking_lot.id", ondelete="CASCADE"), nullable=False
    )
    number: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[int] = mapped_column(
        Integer, default=SlotStatus.AVAILABLE, nullable=False
    )
    zone: Mapped[str] = mapped_column(String(20), nullable=False)
    floor: Mapped[int] = mapped_column(Integer, default=1, nullable=False)

    parking_lot: Mapped["ParkingLot"] = relationship(back_populates="slots")
    reservations: Mapped[List["Reservation"]] = relationship(back_populates="parking_slot")
    sessions: Mapped[List["ParkingSession"]] = relationship(back_populates="parking_slot")


class Tariff(Base):
    __tablename__ = "tariff"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    price_per_hour: Mapped[float] = mapped_column(Float, nullable=False)
    is_default: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)

    sessions: Mapped[List["ParkingSession"]] = relationship(back_populates="tariff")


class Reservation(Base):
    __tablename__ = "reservation"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("user.id", ondelete="CASCADE"), nullable=False)
    vehicle_id: Mapped[int] = mapped_column(ForeignKey("vehicle.id", ondelete="CASCADE"), nullable=False)
    parking_slot_id: Mapped[int] = mapped_column(
        ForeignKey("parking_slot.id", ondelete="CASCADE"), nullable=False
    )
    tariff_id: Mapped[Optional[int]] = mapped_column(ForeignKey("tariff.id"), nullable=True)
    start_time: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    end_time: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    status: Mapped[str] = mapped_column(String(20), default="active", nullable=False)

    owner: Mapped["User"] = relationship(back_populates="reservations")
    vehicle: Mapped["Vehicle"] = relationship(back_populates="reservations")
    parking_slot: Mapped["ParkingSlot"] = relationship(back_populates="reservations")
    tariff: Mapped[Optional["Tariff"]] = relationship()


class Payment(Base):
    __tablename__ = "payment"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    amount: Mapped[float] = mapped_column(Float, nullable=False)
    method: Mapped[str] = mapped_column(String(50), nullable=False)
    status: Mapped[int] = mapped_column(
        Integer, default=PaymentStatus.PENDING, nullable=False
    )
    invoice_id: Mapped[Optional[str]] = mapped_column(String(120), unique=True, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    session: Mapped[Optional["ParkingSession"]] = relationship(back_populates="payment")


class ParkingSession(Base):
    __tablename__ = "parking_session"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    vehicle_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("vehicle.id", ondelete="SET NULL"), nullable=True
    )
    parking_slot_id: Mapped[int] = mapped_column(ForeignKey("parking_slot.id"), nullable=False)
    tariff_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("tariff.id", ondelete="SET NULL"), nullable=True
    )
    payment_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("payment.id"), nullable=True
    )
    entry_time: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    exit_time: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)

    vehicle: Mapped[Optional["Vehicle"]] = relationship(back_populates="sessions")
    parking_slot: Mapped["ParkingSlot"] = relationship(back_populates="sessions")
    tariff: Mapped[Optional["Tariff"]] = relationship(back_populates="sessions")
    payment: Mapped[Optional["Payment"]] = relationship(back_populates="session")


class EventLog(Base):
    __tablename__ = "event_log"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    parking_lot_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("parking_lot.id", ondelete="SET NULL"), nullable=True, index=True
    )
    user_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("user.id", ondelete="SET NULL"), nullable=True
    )
    device: Mapped[str] = mapped_column(String(100), nullable=False)
    event_type: Mapped[str] = mapped_column(String(100), nullable=False, index=True)
    message: Mapped[str] = mapped_column(String(500), nullable=False)
    is_error: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False, index=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False, index=True
    )

    parking_lot: Mapped[Optional["ParkingLot"]] = relationship()