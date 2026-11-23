from datetime import datetime, timezone
from typing import List, Optional
import math

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import and_, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from pydantic import BaseModel
from sqlalchemy.orm import selectinload

from app.core.redis_client import get_device_events, invalidate_slots_cache, log_device_event
from app.core.security import require_admin
from app.database import get_db
from app.models import (
    ParkingSession,
    ParkingSlot,
    Payment,
    PaymentStatus,
    SlotStatus,
    Vehicle,
    Tariff,
    Reservation,
    User,
)
from app.schemas import SlotStatusUpdate, TariffCreate, TariffOut, TariffUpdate, ActiveSessionAdminOut, AdminStatsOut, ActiveReservationAdminOut
from app.core.redis_client import get_device_events
from app.routers.parking import sync_expired_reservations

router = APIRouter(prefix="/api/admin", tags=["Admin Panel & Analytics"])


@router.get("/sessions/active", response_model=List[ActiveSessionAdminOut])
async def get_active_parking_sessions(
    _: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    """Повертає список усіх автомобілів, які зараз перебувають на території паркінгу."""
    now = datetime.now(timezone.utc)
    sessions = (
        await db.scalars(
            select(ParkingSession)
            .options(
                selectinload(ParkingSession.vehicle).selectinload(Vehicle.owner),
                selectinload(ParkingSession.parking_slot),
                selectinload(ParkingSession.tariff),
                selectinload(ParkingSession.payment),
            )
            .where(ParkingSession.exit_time.is_(None))
            .order_by(ParkingSession.entry_time.desc())
        )
    ).all()

    result: List[ActiveSessionAdminOut] = []
    for s in sessions:
        duration_sec = max((now - s.entry_time).total_seconds(), 0)
        duration_minutes = int(duration_sec // 60)
        billable_hours = max(1, round(max(duration_sec, 60) / 3600)) # TODO: Was math.ceil, now round
        hourly_rate = s.tariff.price_per_hour if s.tariff else 40.0
        current_amount = round(billable_hours * hourly_rate, 2)

        is_paid = bool(s.payment and s.payment.status == PaymentStatus.COMPLETED)
        is_guest = s.vehicle is None or s.vehicle.user_id is None

        if s.vehicle and s.vehicle.owner:
            driver_name = f"{s.vehicle.owner.surname} {s.vehicle.owner.name}"
        else:
            driver_name = "Гість (без реєстрації)"

        result.append(
            ActiveSessionAdminOut(
                id=s.id,
                plate_number=s.vehicle.plate_number if s.vehicle else "Невідомо",
                vehicle_info=(
                    f"{s.vehicle.brand} {s.vehicle.model}"
                    if s.vehicle and not is_guest
                    else "Гостьове авто"
                ),
                driver_name=driver_name,
                is_guest=is_guest,
                slot_label=f"{s.parking_slot.zone}{s.parking_slot.number}",
                floor=s.parking_slot.floor,
                tariff_name=s.tariff.name if s.tariff else "Стандартний",
                entry_time=s.entry_time,
                duration_minutes=duration_minutes,
                current_amount=0.0 if is_paid and s.payment and s.payment.amount == 0 else current_amount,
                is_paid=is_paid,
            )
        )

    return result


@router.get("/reservations/active", response_model=List[ActiveReservationAdminOut])
async def get_active_reservations(
    _: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    """Повертає список усіх активних бронювань для адміністратора (без QR-кодів)."""
    await sync_expired_reservations(db)
    now = datetime.now(timezone.utc)

    rows = (
        await db.execute(
            select(Reservation, Vehicle, User, ParkingSlot, Tariff)
            .join(Vehicle, Reservation.vehicle_id == Vehicle.id)
            .outerjoin(User, Reservation.user_id == User.id)
            .join(ParkingSlot, Reservation.parking_slot_id == ParkingSlot.id)
            .outerjoin(Tariff, Reservation.tariff_id == Tariff.id)
            .where(
                and_(
                    Reservation.status == "active",
                    Reservation.end_time >= now,
                )
            )
            .order_by(Reservation.start_time.asc())
        )
    ).all()

    return [
        ActiveReservationAdminOut(
            id=res.id,
            plate_number=veh.plate_number,
            vehicle_info=f"{veh.brand} {veh.model}",
            driver_name=f"{usr.surname} {usr.name}" if usr else "Невідомо",
            slot_label=f"{slot.zone}{slot.number}",
            floor=slot.floor,
            tariff_name=tar.name if tar else "Стандартний",
            start_time=res.start_time,
            end_time=res.end_time,
            status=res.status,
        )
        for res, veh, usr, slot, tar in rows
    ]


@router.get("/stats", response_model=AdminStatsOut)
async def get_admin_stats(
    _: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    today_start = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)

    total_slots = await db.scalar(select(func.count(ParkingSlot.id))) or 0
    occupied_or_reserved = (
        await db.scalar(
            select(func.count(ParkingSlot.id)).where(
                ParkingSlot.status.in_([SlotStatus.RESERVED, SlotStatus.OCCUPIED])
            )
        )
        or 0
    )
    occupancy_percent = (
        round((occupied_or_reserved / total_slots) * 100, 1) if total_slots > 0 else 0.0
    )

    # Прибуток рахується ЛИШЕ за фактично сплаченими рахунками (status == COMPLETED) за сьогодні
    daily_revenue = await db.scalar(
        select(func.coalesce(func.sum(Payment.amount), 0.0)).where(
            and_(
                Payment.status == PaymentStatus.COMPLETED,
                Payment.created_at >= today_start,
            )
        )
    )

    active_sessions = (
        await db.scalar(
            select(func.count(ParkingSession.id)).where(ParkingSession.exit_time.is_(None))
        )
        or 0
    )

    device_events = await get_device_events(limit=30)
    recent_errors_count = sum(1 for ev in device_events if ev.get("is_error"))

    return AdminStatsOut(
        total_slots=total_slots,
        occupied_or_reserved=occupied_or_reserved,
        occupancy_percent=occupancy_percent,
        daily_revenue=round(float(daily_revenue or 0.0), 2),
        active_sessions=active_sessions,
        recent_errors_count=recent_errors_count,
        device_events=device_events,
    )


@router.post("/tariffs", response_model=TariffOut, status_code=status.HTTP_201_CREATED)
async def create_tariff(
    data: TariffCreate,
    _: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    tariff = Tariff(name=data.name, price_per_hour=data.price_per_hour)
    db.add(tariff)
    await db.commit()
    await db.refresh(tariff)
    return tariff


@router.patch("/tariffs/{tariff_id}", response_model=TariffOut)
async def update_tariff(
    tariff_id: int,
    data: TariffUpdate,
    _: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    tariff = await db.get(Tariff, tariff_id)
    if not tariff:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Тариф не знайдено")

    if data.name is not None:
        tariff.name = data.name
    if data.price_per_hour is not None:
        tariff.price_per_hour = data.price_per_hour

    await db.commit()
    await db.refresh(tariff)
    return tariff


@router.delete("/tariffs/{tariff_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_tariff(
    tariff_id: int,
    _: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    tariff = await db.get(Tariff, tariff_id)
    if not tariff:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Тариф не знайдено",
        )

    if tariff.is_default:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Неможливо видалити стандартний тариф за замовчуванням",
        )

    total_tariffs = await db.scalar(select(func.count(Tariff.id)))
    if (total_tariffs or 0) <= 1:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="У системі має залишатися хоча б один тариф",
        )

    active_session = await db.scalar(
        select(ParkingSession)
        .where(
            and_(
                ParkingSession.tariff_id == tariff_id,
                ParkingSession.exit_time.is_(None),
            )
        )
        .limit(1)
    )
    if active_session:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Неможливо видалити тариф, оскільки він використовується в активних паркувальних сесіях",
        )

    # Відв'язуємо тариф від завершених сесій та бронювань перед видаленням
    await db.execute(
        update(ParkingSession)
        .where(ParkingSession.tariff_id == tariff_id)
        .values(tariff_id=None)
    )
    await db.execute(
        update(Reservation)
        .where(Reservation.tariff_id == tariff_id)
        .values(tariff_id=None)
    )

    await db.delete(tariff)
    await db.commit()


@router.patch("/slots/{slot_id}/status")
async def change_slot_status(
    slot_id: int,
    data: SlotStatusUpdate,
    _: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    slot = await db.get(ParkingSlot, slot_id)
    if not slot:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Місце не знайдено")

    slot.status = data.status
    await db.commit()
    await invalidate_slots_cache()
    await log_device_event(
        "Admin-Console",
        "SLOT_STATUS_CHANGED",
        f"Адміністратор змінив статус місця {slot.zone}{slot.number} на код {data.status}",
    )
    return {"id": slot.id, "label": f"{slot.zone}{slot.number}", "status": slot.status}


@router.post("/devices/simulate-fault") # TODO: How does it work?
async def simulate_device_fault(
    device_name: str = "ANPR-Camera-02",
    _: User = Depends(require_admin),
):
    """Тестовий ендпоінт для перевірки тест-кейсу №8 (відмова камери/сенсора)."""
    await log_device_event(
        device_name,
        "DEVICE_OFFLINE",
        f"Втрачено зв'язок із пристроєм {device_name}. Потрібна технічна перевірка!",
        is_error=True,
    )
    return {"status": "logged", "device": device_name}