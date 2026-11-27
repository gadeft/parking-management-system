import math
import uuid
from datetime import datetime, timezone
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import and_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.logger import log_event
from app.core.redis_client import invalidate_slots_cache
from app.core.security import require_admin
from app.database import get_db
from app.models import (
    ParkingLot,
    ParkingSession,
    ParkingSlot,
    Payment,
    PaymentStatus,
    Reservation,
    SlotStatus,
    Subscription,
    Tariff,
    User,
    Vehicle,
)
from app.routers.parking import (
    calculate_session_billing,
    get_default_tariff,
    sync_expired_reservations,
)
from app.schemas import GateScanRequest, GateQrRequest, ExitTerminalPayRequest

router = APIRouter(prefix="/api/gate", tags=["Gate Terminal & ANPR Simulator"])


async def has_valid_subscription(db: AsyncSession, user_id: int, now: datetime) -> Optional[Subscription]:
    return await db.scalar(
        select(Subscription)
        .options(selectinload(Subscription.plan))
        .where(and_(Subscription.user_id == user_id, Subscription.valid_until >= now))
        .order_by(Subscription.valid_until.desc())
        .limit(1)
    )


async def resolve_session_tariff(db: AsyncSession, reservation: Optional[Reservation]) -> Tariff:
    if reservation and reservation.tariff_id:
        reserved_tariff = await db.get(Tariff, reservation.tariff_id)
        if reserved_tariff:
            return reserved_tariff
    return await get_default_tariff(db)


@router.post("/entry")
async def simulate_vehicle_entry(
    data: GateScanRequest,
    _: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    await sync_expired_reservations(db)
    plate = data.plate_number
    now = datetime.now(timezone.utc)

    target_lot: Optional[ParkingLot] = None
    if data.parking_lot_id is not None:
        target_lot = await db.get(ParkingLot, data.parking_lot_id)
        if not target_lot:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Обраний паркінг не знайдено",
            )

    lot_id = target_lot.id if target_lot else None
    lot_tag = f" [Паркінг #{lot_id}]" if lot_id else ""
    await log_event(
        "ANPR-Entry-01",
        "PLATE_SCANNED",
        f"Розпізнано номерний знак на в'їзді{lot_tag}: {plate}",
        parking_lot_id=lot_id,
    )

    vehicle = await db.scalar(select(Vehicle).where(Vehicle.plate_number == plate))
    is_guest = False

    if not vehicle:
        vehicle = Vehicle(
            user_id=None,
            plate_number=plate,
            type="guest",
            brand="Гість",
            model="Без реєстрації",
        )
        db.add(vehicle)
        await db.flush()
        is_guest = True
        await log_event(
            "Gate-Entry-01",
            "GUEST_VEHICLE_CREATED",
            f"Зафіксовано гостьовий в'їзд{lot_tag} для незареєстрованого авто {plate}",
            parking_lot_id=lot_id,
        )

    active_session = await db.scalar(
        select(ParkingSession).where(
            and_(ParkingSession.vehicle_id == vehicle.id, ParkingSession.exit_time.is_(None))
        )
    )
    if active_session:
        await log_event(
            "Gate-Entry-01",
            "DUPLICATE_ENTRY_BLOCKED",
            f"Повторний в'їзд відхилено{lot_tag}: авто {plate} уже має активну сесію #{active_session.id}",
            is_error=True,
            parking_lot_id=lot_id,
            user_id=vehicle.user_id,
        )
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Автомобіль {plate} уже має активну паркувальну сесію",
        )

    reservation = None
    if vehicle.user_id is not None:
        res_stmt = select(Reservation).where(
            and_(
                Reservation.vehicle_id == vehicle.id,
                Reservation.status == "active",
                Reservation.end_time >= now,
            )
        )
        if data.parking_lot_id is not None:
            res_stmt = res_stmt.join(
                ParkingSlot, Reservation.parking_slot_id == ParkingSlot.id
            ).where(ParkingSlot.parking_lot_id == data.parking_lot_id)

        reservation = await db.scalar(
            res_stmt.order_by(Reservation.start_time.asc()).limit(1)
        )

    if reservation:
        assigned_slot = await db.get(ParkingSlot, reservation.parking_slot_id)
        reservation.status = "completed"
    else:
        slot_conditions = [ParkingSlot.status == SlotStatus.AVAILABLE]
        if data.parking_lot_id is not None:
            slot_conditions.append(ParkingSlot.parking_lot_id == data.parking_lot_id)

        assigned_slot = await db.scalar(
            select(ParkingSlot)
            .where(and_(*slot_conditions))
            .order_by(ParkingSlot.floor, ParkingSlot.zone, ParkingSlot.number)
            .limit(1)
        )

    if not assigned_slot:
        await log_event(
            "Gate-Entry-01",
            "NO_FREE_SLOTS",
            f"Відмова у в'їзді{lot_tag} для {plate}: немає вільних місць",
            is_error=True,
            parking_lot_id=lot_id,
            user_id=vehicle.user_id,
        )
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Вільних місць на обраному паркінгу немає",
        )

    tariff = await resolve_session_tariff(db, reservation)
    active_sub = (
        await has_valid_subscription(db, vehicle.user_id, now)
        if vehicle.user_id is not None
        else None
    )

    sub_payment = None
    if active_sub:
        sub_payment = Payment(
            amount=0.0,
            method="subscription",
            status=PaymentStatus.COMPLETED,
        )
        db.add(sub_payment)
        await db.flush()

    assigned_slot.status = SlotStatus.OCCUPIED
    new_session = ParkingSession(
        vehicle_id=vehicle.id,
        parking_slot_id=assigned_slot.id,
        tariff_id=tariff.id,
        payment_id=sub_payment.id if sub_payment else None,
    )
    db.add(new_session)
    await db.commit()
    await db.refresh(new_session)
    await invalidate_slots_cache()

    slot_label = f"{assigned_slot.zone}{assigned_slot.number}"
    note = (
        f" (покрито абонементом «{active_sub.plan.name}»)"
        if active_sub
        else (" (гостьовий режим, оплата на виїзді)" if is_guest else "")
    )
    await log_event(
        "Barrier-Entry-01",
        "BARRIER_OPENED",
        f"Шлагбаум відкрито{lot_tag} для {plate}{note}. Місце {slot_label}, тариф «{tariff.name}»",
        parking_lot_id=assigned_slot.parking_lot_id,
        user_id=vehicle.user_id,
    )

    return {
        "action": "OPEN_ENTRY_BARRIER",
        "session_id": new_session.id,
        "plate_number": plate,
        "assigned_slot": slot_label,
        "floor": assigned_slot.floor,
        "tariff": tariff.name,
        "price_per_hour": tariff.price_per_hour,
        "is_guest": is_guest,
        "by_reservation": bool(reservation),
        "covered_by_subscription": bool(active_sub),
        "message": f"В'їзд дозволено{note}. Прямуйте на місце {slot_label} (поверх {assigned_slot.floor}).",
    }


@router.post("/entry-qr")
async def simulate_qr_entry(
    data: GateQrRequest,
    _: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    await sync_expired_reservations(db)
    now = datetime.now(timezone.utc)

    parts = data.qr_code_data.strip().split("-")
    if len(parts) < 3 or parts[0] != "PARK" or parts[1] != "RES" or not parts[2].isdigit():
        await log_event(
            "Gate-Entry-01",
            "INVALID_QR",
            "Зчитано некоректний QR-код",
            is_error=True,
            parking_lot_id=data.parking_lot_id,
        )
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Невірний формат QR-коду")

    reservation_id = int(parts[2])
    reservation = await db.get(Reservation, reservation_id)
    end_time = (
        reservation.end_time
        if reservation and reservation.end_time.tzinfo
        else reservation.end_time.replace(tzinfo=timezone.utc)
        if reservation
        else None
    )
    if not reservation or reservation.status != "active" or end_time < now:
        await log_event(
            "Gate-Entry-01",
            "EXPIRED_OR_INVALID_QR_RESERVATION",
            f"Спроба заїзду за неактивним або простроченим QR-кодом #{reservation_id}",
            is_error=True,
            parking_lot_id=data.parking_lot_id,
        )
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Активне бронювання за цим QR-кодом не знайдено або термін його дії вичерпано",
        )

    assigned_slot = await db.get(ParkingSlot, reservation.parking_slot_id)
    if not assigned_slot:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Паркувальне місце для цього бронювання не знайдено",
        )

    if data.parking_lot_id is not None and assigned_slot.parking_lot_id != data.parking_lot_id:
        res_lot = await db.get(ParkingLot, assigned_slot.parking_lot_id)
        lot_hint = f" ({res_lot.address})" if res_lot else ""
        await log_event(
            "Gate-Entry-01",
            "QR_WRONG_PARKING_LOT",
            f"Відмова за QR #{reservation.id}: бронювання оформлено на інший паркінг{lot_hint}",
            is_error=True,
            parking_lot_id=data.parking_lot_id,
            user_id=reservation.user_id,
        )
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Це бронювання оформлено на інший паркінг{lot_hint}",
        )

    vehicle = await db.get(Vehicle, reservation.vehicle_id)
    if not vehicle:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Прив'язаний до бронювання автомобіль не знайдено",
        )

    tariff = await resolve_session_tariff(db, reservation)
    active_sub = (
        await has_valid_subscription(db, reservation.user_id, now)
        if reservation.user_id is not None
        else None
    )

    sub_payment = None
    if active_sub:
        sub_payment = Payment(
            amount=0.0,
            method="subscription",
            status=PaymentStatus.COMPLETED,
        )
        db.add(sub_payment)
        await db.flush()

    reservation.status = "completed"
    assigned_slot.status = SlotStatus.OCCUPIED
    new_session = ParkingSession(
        vehicle_id=vehicle.id,
        parking_slot_id=assigned_slot.id,
        tariff_id=tariff.id,
        payment_id=sub_payment.id if sub_payment else None,
    )
    db.add(new_session)
    await db.commit()
    await db.refresh(new_session)
    await invalidate_slots_cache()

    slot_label = f"{assigned_slot.zone}{assigned_slot.number}"
    sub_note = f" (покрито абонементом «{active_sub.plan.name}»)" if active_sub else ""
    await log_event(
        "Gate-Entry-01",
        "QR_VERIFIED_BARRIER_OPENED",
        f"Підтверджено QR-код #{reservation.id}. Відкрито шлагбаум для {vehicle.plate_number} -> {slot_label}",
        parking_lot_id=assigned_slot.parking_lot_id,
        user_id=reservation.user_id,
    )

    return {
        "action": "OPEN_ENTRY_BARRIER",
        "session_id": new_session.id,
        "plate_number": vehicle.plate_number,
        "assigned_slot": slot_label,
        "floor": assigned_slot.floor,
        "tariff": tariff.name,
        "price_per_hour": tariff.price_per_hour,
        "covered_by_subscription": bool(active_sub),
        "message": f"QR-код підтверджено{sub_note}. Заїжджайте на місце {slot_label}.",
    }


@router.post("/exit")
async def simulate_vehicle_exit(
    data: GateScanRequest,
    _: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    plate = data.plate_number
    now = datetime.now(timezone.utc)

    await log_event(
        "ANPR-Exit-01",
        "PLATE_SCANNED",
        f"Розпізнано номерний знак на виїзді: {plate}",
        parking_lot_id=data.parking_lot_id,
    )

    vehicle = await db.scalar(select(Vehicle).where(Vehicle.plate_number == plate))
    if not vehicle:
        await log_event(
            "Barrier-Exit-01",
            "INCIDENT_UNKNOWN_VEHICLE_EXIT",
            f"Інцидент на виїзді: невідоме авто {plate}. Шлагбаум відкрито в аварійному режимі.",
            is_error=True,
            parking_lot_id=data.parking_lot_id,
        )
        return {
            "action": "OPEN_EXIT_BARRIER",
            "session_id": None,
            "plate_number": plate,
            "payment_status": "incident_unknown_vehicle",
            "message": "Автомобіль не знайдено в базі. Виїзд дозволено в аварійному режимі, інцидент зафіксовано.",
        }

    session = await db.scalar(
        select(ParkingSession)
        .options(
            selectinload(ParkingSession.parking_slot).selectinload(ParkingSlot.parking_lot),
            selectinload(ParkingSession.tariff),
            selectinload(ParkingSession.payment),
        )
        .where(and_(ParkingSession.vehicle_id == vehicle.id, ParkingSession.exit_time.is_(None)))
    )
    if not session:
        await log_event(
            "Barrier-Exit-01",
            "INCIDENT_EXIT_NO_SESSION",
            f"Інцидент на виїзді: для авто {plate} відсутня активна сесія. Шлагбаум відкрито в аварійному режимі.",
            is_error=True,
            parking_lot_id=data.parking_lot_id,
            user_id=vehicle.user_id,
        )
        return {
            "action": "OPEN_EXIT_BARRIER",
            "session_id": None,
            "plate_number": plate,
            "payment_status": "incident_no_session",
            "message": "Активну паркувальну сесію не знайдено. Виїзд дозволено в аварійному режимі.",
        }

    lot_id = session.parking_slot.parking_lot_id
    if data.parking_lot_id is not None and lot_id != data.parking_lot_id:
        actual_lot = session.parking_slot.parking_lot
        lot_hint = f" ({actual_lot.address})" if actual_lot else ""
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Активна сесія цього авто відкрита на іншому паркінгу{lot_hint}",
        )

    if session.payment and session.payment.status == PaymentStatus.COMPLETED:
        is_sub_payment = session.payment.method == "subscription"
        session.exit_time = now
        session.parking_slot.status = SlotStatus.AVAILABLE
        await db.commit()
        await invalidate_slots_cache()
        await log_event(
            "Barrier-Exit-01",
            "BARRIER_OPENED",
            f"Виїзд дозволено ({'абонемент' if is_sub_payment else 'оплачено'}): {plate}",
            parking_lot_id=lot_id,
            user_id=vehicle.user_id,
        )
        return {
            "action": "OPEN_EXIT_BARRIER",
            "session_id": session.id,
            "plate_number": plate,
            "payment_status": "covered_by_subscription" if is_sub_payment else "paid",
            "message": (
                "Виїзд дозволено за активним абонементом. Щасливої дороги!"
                if is_sub_payment
                else "Оплату підтверджено. Щасливої дороги!"
            ),
        }

    if vehicle.user_id is not None:
        active_sub = await has_valid_subscription(db, vehicle.user_id, now)
        if active_sub:
            sub_payment = Payment(
                amount=0.0,
                method="subscription",
                status=PaymentStatus.COMPLETED,
            )
            db.add(sub_payment)
            await db.flush()

            session.payment_id = sub_payment.id
            session.exit_time = now
            session.parking_slot.status = SlotStatus.AVAILABLE
            await db.commit()
            await invalidate_slots_cache()
            await log_event(
                "Barrier-Exit-01",
                "BARRIER_OPENED",
                f"Виїзд за абонементом «{active_sub.plan.name}»: {plate}",
                parking_lot_id=lot_id,
                user_id=vehicle.user_id,
            )
            return {
                "action": "OPEN_EXIT_BARRIER",
                "session_id": session.id,
                "plate_number": plate,
                "payment_status": "covered_by_subscription",
                "message": f"Виїзд дозволено за абонементом «{active_sub.plan.name}».",
            }

    hourly_rate = session.tariff.price_per_hour if session.tariff else 40.0
    tariff_name = session.tariff.name if session.tariff else "Стандартний"
    amount, billable_hours, reservation = await calculate_session_billing(db, session, now)

    if reservation is not None and amount == 0.0:
        res_payment = Payment(
            amount=0.0,
            method="reservation",
            status=PaymentStatus.COMPLETED,
        )
        db.add(res_payment)
        await db.flush()

        session.payment_id = res_payment.id
        session.exit_time = now
        session.parking_slot.status = SlotStatus.AVAILABLE
        await db.commit()
        await invalidate_slots_cache()
        await log_event(
            "Barrier-Exit-01",
            "BARRIER_OPENED",
            f"Виїзд дозволено за оплаченим бронюванням #{reservation.id}: {plate}",
            parking_lot_id=lot_id,
            user_id=vehicle.user_id,
        )
        return {
            "action": "OPEN_EXIT_BARRIER",
            "session_id": session.id,
            "plate_number": plate,
            "payment_status": "covered_by_reservation",
            "message": "Виїзд дозволено за оплаченим бронюванням. Щасливої дороги!",
        }

    if reservation is not None:
        log_msg = (
            f"Виїзд заблоковано для {plate}: перевищено час бронювання #{reservation.id} "
            f"на {billable_hours} год, доплата {amount:.2f} грн (тариф «{tariff_name}»)"
        )
        user_msg = (
            f"Виїзд заблоковано. Час бронювання вичерпано — сплатіть {amount:.2f} грн "
            f"за {billable_hours} додатк. год на терміналі виїзду."
        )
    else:
        log_msg = (
            f"Виїзд заблоковано для {plate}: очікується оплата {amount:.2f} грн "
            f"(тариф «{tariff_name}»)"
        )
        user_msg = f"Виїзд заблоковано. Сплатіть {amount:.2f} грн на терміналі виїзду."

    await log_event(
        "Barrier-Exit-01",
        "EXIT_BLOCKED_UNPAID",
        log_msg,
        is_error=True,
        parking_lot_id=lot_id,
        user_id=vehicle.user_id,
    )

    return {
        "action": "BLOCK_EXIT_PAYMENT_REQUIRED",
        "session_id": session.id,
        "plate_number": plate,
        "tariff": tariff_name,
        "amount_due": amount,
        "billable_hours": billable_hours,
        "message": user_msg,
    }


@router.post("/exit-terminal/pay")
async def pay_at_exit_terminal(
    data: ExitTerminalPayRequest,
    _: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    """Обробляє безконтактну оплату через POS-термінал біля виїзного шлагбаума та відкриває виїзд."""
    now = datetime.now(timezone.utc)

    session = await db.scalar(
        select(ParkingSession)
        .options(
            selectinload(ParkingSession.vehicle),
            selectinload(ParkingSession.parking_slot),
            selectinload(ParkingSession.tariff),
            selectinload(ParkingSession.payment),
        )
        .where(and_(ParkingSession.id == data.session_id, ParkingSession.exit_time.is_(None)))
    )
    if not session:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Активну паркувальну сесію для оплати не знайдено",
        )

    amount, billable_hours, reservation = await calculate_session_billing(db, session, now)

    invoice_id = f"term_{session.id}_{uuid.uuid4().hex[:8]}"
    if session.payment:
        payment = session.payment
        payment.amount = amount
        payment.method = data.method
        payment.status = PaymentStatus.COMPLETED
        payment.invoice_id = invoice_id
    else:
        payment = Payment(
            amount=amount,
            method=data.method,
            status=PaymentStatus.COMPLETED,
            invoice_id=invoice_id,
        )
        db.add(payment)
        await db.flush()
        session.payment_id = payment.id

    session.exit_time = now
    session.parking_slot.status = SlotStatus.AVAILABLE
    await db.commit()
    await invalidate_slots_cache()

    plate = session.vehicle.plate_number if session.vehicle else "Невідомо"
    overstay_note = (
        f" (доплата за {billable_hours} год понад бронювання #{reservation.id})"
        if reservation
        else ""
    )
    await log_event(
        "POS-Terminal-Exit-01",
        "TERMINAL_PAYMENT_BARRIER_OPENED",
        f"Оплачено {amount:.2f} грн на терміналі виїзду для {plate}{overstay_note}. Шлагбаум відкрито.",
        parking_lot_id=session.parking_slot.parking_lot_id,
        user_id=session.vehicle.user_id if session.vehicle else None,
    )

    return {
        "action": "OPEN_EXIT_BARRIER",
        "session_id": session.id,
        "plate_number": plate,
        "amount_paid": amount,
        "message": f"Оплату {amount:.2f} грн на терміналі підтверджено. Шлагбаум відкрито.",
    }