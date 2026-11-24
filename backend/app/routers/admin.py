import csv
import io
from datetime import datetime, timezone
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Response, status
from sqlalchemy import and_, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.logger import log_event
from app.core.redis_client import invalidate_slots_cache
from app.core.security import require_admin
from app.database import get_db
from app.models import (
    EventLog,
    ParkingLot,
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
from app.schemas import (
    DeviceEventOut,
    SlotStatusUpdate,
    TariffCreate,
    TariffOut,
    TariffUpdate,
    ActiveSessionAdminOut,
    AdminStatsOut,
    ActiveReservationAdminOut,
)
from app.routers.parking import calculate_session_billing, sync_expired_reservations

router = APIRouter(prefix="/api/admin", tags=["Admin Panel & Analytics"])


def _serialize_event_log(ev: EventLog) -> DeviceEventOut:
    return DeviceEventOut(
        id=ev.id,
        timestamp=ev.created_at.isoformat(),
        device=ev.device,
        event_type=ev.event_type,
        message=ev.message,
        is_error=ev.is_error,
        parking_lot_id=ev.parking_lot_id,
        parking_lot_address=ev.parking_lot.address if ev.parking_lot else None,
        user_id=ev.user_id,
    )


@router.get("/logs", response_model=List[DeviceEventOut])
async def get_system_logs(
    parking_lot_id: Optional[int] = None,
    only_errors: bool = False,
    limit: int = 100,
    _: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    """Повертає збережений журнал подій із бази даних з фільтрацією."""
    stmt = (
        select(EventLog)
        .options(selectinload(EventLog.parking_lot))
        .order_by(EventLog.created_at.desc(), EventLog.id.desc())
        .limit(min(max(limit, 1), 500))
    )
    if parking_lot_id is not None:
        stmt = stmt.where(
            or_(EventLog.parking_lot_id == parking_lot_id, EventLog.parking_lot_id.is_(None))
        )
    if only_errors:
        stmt = stmt.where(EventLog.is_error.is_(True))

    rows = (await db.scalars(stmt)).all()
    return [_serialize_event_log(ev) for ev in rows]


@router.get("/logs/export")
async def export_system_logs_csv(
    parking_lot_id: Optional[int] = None,
    only_errors: bool = False,
    _: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    """Експортує постійний журнал подій у CSV-файл для збереження."""
    stmt = (
        select(EventLog)
        .options(selectinload(EventLog.parking_lot))
        .order_by(EventLog.created_at.desc(), EventLog.id.desc())
        .limit(5000)
    )
    if parking_lot_id is not None:
        stmt = stmt.where(
            or_(EventLog.parking_lot_id == parking_lot_id, EventLog.parking_lot_id.is_(None))
        )
    if only_errors:
        stmt = stmt.where(EventLog.is_error.is_(True))

    rows = (await db.scalars(stmt)).all()

    buffer = io.StringIO()
    buffer.write("\ufeff")  # UTF-8 BOM для коректного відкриття кирилиці в Excel
    writer = csv.writer(buffer, delimiter=";")
    writer.writerow(["ID", "Час (UTC)", "Джерело", "Тип події", "Паркінг", "Помилка", "Повідомлення"])

    for ev in rows:
        writer.writerow([
            ev.id,
            ev.created_at.strftime("%Y-%m-%d %H:%M:%S"),
            ev.device,
            ev.event_type,
            ev.parking_lot.address if ev.parking_lot else "Загальносистемна подія",
            "Так" if ev.is_error else "Ні",
            ev.message,
        ])

    filename = f"parking_logs_{datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S')}.csv"
    return Response(
        content=buffer.getvalue(),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get("/sessions/active", response_model=List[ActiveSessionAdminOut])
async def get_active_parking_sessions(
    parking_lot_id: Optional[int] = None,
    _: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    """Повертає список усіх автомобілів, які зараз перебувають на території паркінгу."""
    now = datetime.now(timezone.utc)
    stmt = (
        select(ParkingSession)
        .join(ParkingSlot, ParkingSession.parking_slot_id == ParkingSlot.id)
        .options(
            selectinload(ParkingSession.vehicle).selectinload(Vehicle.owner),
            selectinload(ParkingSession.parking_slot).selectinload(ParkingSlot.parking_lot),
            selectinload(ParkingSession.tariff),
            selectinload(ParkingSession.payment),
        )
        .where(ParkingSession.exit_time.is_(None))
        .order_by(ParkingSession.entry_time.desc())
    )
    if parking_lot_id is not None:
        stmt = stmt.where(ParkingSlot.parking_lot_id == parking_lot_id)

    sessions = (await db.scalars(stmt)).all()

    result: List[ActiveSessionAdminOut] = []
    for s in sessions:
        duration_sec = max((now - s.entry_time).total_seconds(), 0)
        duration_minutes = int(duration_sec // 60)
        billable_hours = max(1, round(max(duration_sec, 60) / 3600))
        hourly_rate = s.tariff.price_per_hour if s.tariff else 40.0
        duration_sec = max((now - s.entry_time).total_seconds(), 0)
        duration_minutes = int(duration_sec // 60)

        if s.payment and s.payment.status == PaymentStatus.COMPLETED:
            is_paid = True
            current_amount = float(s.payment.amount)
        else:
            amount_due, _, reservation = await calculate_session_billing(db, s, now)
            is_paid = bool(reservation is not None and amount_due == 0.0)
            current_amount = amount_due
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
                parking_lot_id=s.parking_slot.parking_lot_id,
                parking_lot_address=(
                    s.parking_slot.parking_lot.address
                    if s.parking_slot.parking_lot
                    else None
                ),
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
    parking_lot_id: Optional[int] = None,
    _: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    """Повертає список усіх активних бронювань для адміністратора."""
    await sync_expired_reservations(db)
    now = datetime.now(timezone.utc)

    conditions = [
        Reservation.status == "active",
        Reservation.end_time >= now,
    ]
    if parking_lot_id is not None:
        conditions.append(ParkingSlot.parking_lot_id == parking_lot_id)

    rows = (
        await db.execute(
            select(Reservation, Vehicle, User, ParkingSlot, Tariff, ParkingLot)
            .join(Vehicle, Reservation.vehicle_id == Vehicle.id)
            .outerjoin(User, Reservation.user_id == User.id)
            .join(ParkingSlot, Reservation.parking_slot_id == ParkingSlot.id)
            .outerjoin(ParkingLot, ParkingSlot.parking_lot_id == ParkingLot.id)
            .outerjoin(Tariff, Reservation.tariff_id == Tariff.id)
            .where(and_(*conditions))
            .order_by(Reservation.start_time.asc())
        )
    ).all()

    return [
        ActiveReservationAdminOut(
            id=res.id,
            plate_number=veh.plate_number,
            vehicle_info=f"{veh.brand} {veh.model}",
            driver_name=f"{usr.surname} {usr.name}" if usr else "Невідомо",
            parking_lot_id=slot.parking_lot_id,
            parking_lot_address=lot.address if lot else None,
            slot_label=f"{slot.zone}{slot.number}",
            floor=slot.floor,
            tariff_name=tar.name if tar else "Стандартний",
            start_time=res.start_time,
            end_time=res.end_time,
            status=res.status,
        )
        for res, veh, usr, slot, tar, lot in rows
    ]


@router.get("/stats", response_model=AdminStatsOut)
async def get_admin_stats(
    parking_lot_id: Optional[int] = None,
    _: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    today_start = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
    slot_filter = [ParkingSlot.parking_lot_id == parking_lot_id] if parking_lot_id is not None else []

    total_slots = await db.scalar(select(func.count(ParkingSlot.id)).where(*slot_filter)) or 0
    occupied_or_reserved = (
        await db.scalar(
            select(func.count(ParkingSlot.id)).where(
                ParkingSlot.status.in_([SlotStatus.RESERVED, SlotStatus.OCCUPIED]),
                *slot_filter,
            )
        )
        or 0
    )
    occupancy_percent = (
        round((occupied_or_reserved / total_slots) * 100, 1) if total_slots > 0 else 0.0
    )

    if parking_lot_id is not None:
        daily_revenue = await db.scalar(
            select(func.coalesce(func.sum(Payment.amount), 0.0))
            .join(ParkingSession, ParkingSession.payment_id == Payment.id)
            .join(ParkingSlot, ParkingSession.parking_slot_id == ParkingSlot.id)
            .where(
                and_(
                    Payment.status == PaymentStatus.COMPLETED,
                    Payment.created_at >= today_start,
                    ParkingSlot.parking_lot_id == parking_lot_id,
                )
            )
        )
        active_sessions = (
            await db.scalar(
                select(func.count(ParkingSession.id))
                .join(ParkingSlot, ParkingSession.parking_slot_id == ParkingSlot.id)
                .where(
                    and_(
                        ParkingSession.exit_time.is_(None),
                        ParkingSlot.parking_lot_id == parking_lot_id,
                    )
                )
            )
            or 0
        )
    else:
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

    logs_stmt = (
        select(EventLog)
        .options(selectinload(EventLog.parking_lot))
        .order_by(EventLog.created_at.desc(), EventLog.id.desc())
        .limit(50)
    )
    if parking_lot_id is not None:
        logs_stmt = logs_stmt.where(
            or_(EventLog.parking_lot_id == parking_lot_id, EventLog.parking_lot_id.is_(None))
        )

    db_events = (await db.scalars(logs_stmt)).all()
    device_events = [_serialize_event_log(ev) for ev in db_events]
    recent_errors_count = sum(1 for ev in db_events if ev.is_error)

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
    current_user: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    tariff = Tariff(name=data.name, price_per_hour=data.price_per_hour)
    db.add(tariff)
    await db.commit()
    await db.refresh(tariff)

    await log_event(
        "Admin-Console",
        "TARIFF_CREATED",
        f"Адміністратор створив тариф «{tariff.name}» ({tariff.price_per_hour:.2f} грн/год)",
        user_id=current_user.id,
    )
    return tariff


@router.patch("/tariffs/{tariff_id}", response_model=TariffOut)
async def update_tariff(
    tariff_id: int,
    data: TariffUpdate,
    current_user: User = Depends(require_admin),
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

    await log_event(
        "Admin-Console",
        "TARIFF_UPDATED",
        f"Адміністратор оновив тариф #{tariff.id}: «{tariff.name}» ({tariff.price_per_hour:.2f} грн/год)",
        user_id=current_user.id,
    )
    return tariff


@router.delete("/tariffs/{tariff_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_tariff(
    tariff_id: int,
    current_user: User = Depends(require_admin),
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

    tariff_name = tariff.name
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

    await log_event(
        "Admin-Console",
        "TARIFF_DELETED",
        f"Адміністратор видалив тариф «{tariff_name}»",
        user_id=current_user.id,
    )


@router.patch("/slots/{slot_id}/status")
async def change_slot_status(
    slot_id: int,
    data: SlotStatusUpdate,
    current_user: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    slot = await db.get(ParkingSlot, slot_id)
    if not slot:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Місце не знайдено")

    slot.status = data.status
    await db.commit()
    await invalidate_slots_cache()
    await log_event(
        "Admin-Console",
        "SLOT_STATUS_CHANGED",
        f"Адміністратор змінив статус місця {slot.zone}{slot.number} на код {data.status}",
        parking_lot_id=slot.parking_lot_id,
        user_id=current_user.id,
    )
    return {"id": slot.id, "label": f"{slot.zone}{slot.number}", "status": slot.status}


@router.post("/devices/simulate-fault")
async def simulate_device_fault(
    device_name: str = "ANPR-Camera-02",
    parking_lot_id: Optional[int] = None,
    current_user: User = Depends(require_admin),
):
    """Тестовий ендпоінт для перевірки відмови камери/сенсора."""
    await log_event(
        device_name,
        "DEVICE_OFFLINE",
        f"Втрачено зв'язок із пристроєм {device_name}. Потрібна технічна перевірка!",
        is_error=True,
        parking_lot_id=parking_lot_id,
        user_id=current_user.id,
    )
    return {"status": "logged", "device": device_name}