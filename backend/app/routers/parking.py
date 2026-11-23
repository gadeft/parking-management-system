from datetime import datetime, timedelta, timezone
from typing import List, Optional
import uuid
import httpx

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import and_, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.logger import log_event
from app.core.redis_client import get_cached_slots, invalidate_slots_cache, set_cached_slots
from app.core.security import get_current_user
from app.database import get_db
from app.models import (
    ParkingLot,
    ParkingSession,
    ParkingSlot,
    PaymentStatus,
    Payment,
    Reservation,
    SlotStatus,
    Subscription,
    Tariff,
    User,
    Vehicle,
    SubscriptionPlan,
)
from app.schemas import (
    ParkingLotOut,
    ReservationCreate,
    ReservationOut,
    SessionOut,
    SlotOut,
    SubscriptionOut,
    TariffOut,
    VehicleCreate,
    VehicleOut,
    SubscriptionCheckoutRequest,
    SubscriptionCheckoutResponse,
    SubscriptionPlanOut,
    VehicleLookupOut,
)


CYRILLIC_TO_LATIN_PLATE = str.maketrans({
    "А": "A",
    "В": "B",
    "Е": "E",
    "І": "I",
    "К": "K",
    "М": "M",
    "Н": "H",
    "О": "O",
    "Р": "P",
    "С": "C",
    "Т": "T",
    "Х": "X",
})


router = APIRouter(prefix="/api/parking", tags=["Driver Parking Operations"])


async def get_default_tariff(db: AsyncSession) -> Tariff:
    tariff = await db.scalar(select(Tariff).where(Tariff.is_default.is_(True)).limit(1))
    if not tariff:
        tariff = await db.scalar(select(Tariff).order_by(Tariff.id.asc()).limit(1))
    if not tariff:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="У системі не налаштовано жодного тарифу. Зверніться до адміністратора.",
        )
    return tariff


async def sync_expired_reservations(db: AsyncSession) -> None:
    """Переводить прострочені бронювання в статус expired і звільняє місця."""
    now = datetime.now(timezone.utc)
    expired_res = (
        await db.scalars(
            select(Reservation)
            .options(selectinload(Reservation.vehicle), selectinload(Reservation.parking_slot))
            .where(and_(Reservation.status == "active", Reservation.end_time < now))
        )
    ).all()

    if expired_res:
        expired_logs = []
        for res in expired_res:
            res.status = "expired"
            slot = res.parking_slot or await db.get(ParkingSlot, res.parking_slot_id)
            if slot and slot.status == SlotStatus.RESERVED:
                slot.status = SlotStatus.AVAILABLE
            plate = res.vehicle.plate_number if res.vehicle else f"#{res.vehicle_id}"
            slot_label = f"{slot.zone}{slot.number}" if slot else f"#{res.parking_slot_id}"
            expired_logs.append(
                (
                    f"Термін бронювання #{res.id} (авто {plate}, місце {slot_label}) вичерпано — місце звільнено",
                    slot.parking_lot_id if slot else None,
                    res.user_id,
                )
            )
        await db.commit()
        await invalidate_slots_cache()
        for msg, lot_id, uid in expired_logs:
            await log_event(
                "Reservation-Service",
                "RESERVATION_EXPIRED",
                msg,
                parking_lot_id=lot_id,
                user_id=uid,
            )


@router.get("/lots", response_model=List[ParkingLotOut])
async def get_parking_lots(db: AsyncSession = Depends(get_db)):
    """Повертає список усіх паркінгів мережі з кількістю вільних місць."""
    await sync_expired_reservations(db)
    lots = (
        await db.scalars(
            select(ParkingLot)
            .options(selectinload(ParkingLot.slots))
            .order_by(ParkingLot.id.asc())
        )
    ).all()

    return [
        ParkingLotOut(
            id=lot.id,
            address=lot.address,
            zones=lot.zones,
            floors=lot.floors,
            total_slots=len(lot.slots),
            available_slots=sum(1 for s in lot.slots if s.status == SlotStatus.AVAILABLE),
        )
        for lot in lots
    ]


@router.get("/slots", response_model=List[SlotOut])
async def get_parking_slots(
    parking_lot_id: Optional[int] = None,
    db: AsyncSession = Depends(get_db),
):
    await sync_expired_reservations(db)

    cached = await get_cached_slots(parking_lot_id)
    if cached is not None:
        return cached

    stmt = select(ParkingSlot).order_by(ParkingSlot.floor, ParkingSlot.zone, ParkingSlot.number)
    if parking_lot_id is not None:
        stmt = stmt.where(ParkingSlot.parking_lot_id == parking_lot_id)

    slots = (await db.scalars(stmt)).all()

    result = [
        {
            "id": s.id,
            "parking_lot_id": s.parking_lot_id,
            "number": s.number,
            "zone": s.zone,
            "floor": s.floor,
            "status": s.status,
            "label": f"{s.zone}{s.number}",
        }
        for s in slots
    ]
    await set_cached_slots(result, parking_lot_id=parking_lot_id, ttl=30)
    return result


@router.get("/tariffs", response_model=List[TariffOut])
async def list_tariffs(db: AsyncSession = Depends(get_db)):
    return (await db.scalars(select(Tariff).order_by(Tariff.id))).all()


# --- Керування транспортними засобами ---
@router.get("/vehicles", response_model=List[VehicleOut])
async def get_my_vehicles(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    return (
        await db.scalars(select(Vehicle).where(Vehicle.user_id == current_user.id))
    ).all()


def normalize_plate_number(raw_plate: str) -> str:
    cleaned = "".join(raw_plate.strip().upper().split())
    return cleaned.translate(CYRILLIC_TO_LATIN_PLATE)


def detect_vehicle_type(raw_data: dict, model_name: str) -> str:
    fuel = str(raw_data.get("fuelType") or raw_data.get("fuel") or "").lower()
    if "electro" in fuel or "електр" in fuel or "ev" in fuel:
        return "electric"

    category = str(raw_data.get("vehicleType") or raw_data.get("category") or "").upper()
    model_lower = model_name.lower()
    suv_keywords = (
        "rav4", "tucson", "sportage", "x5", "x3", "q5", "q7",
        "tiguan", "touareg", "kodiaq", "karoq", "duster", "cr-v",
        "cx-5", "prado", "cayenne",
    )
    if category in {"B2", "SUV"} or any(kw in model_lower for kw in suv_keywords):
        return "suv"

    return "sedan"


async def fetch_vehicle_from_polis_ua(plate_number: str) -> VehicleLookupOut:
    """Отримує марку, модель та тип автомобіля за державним номером із сервісу Polis.ua."""
    plate = normalize_plate_number(plate_number)
    endpoints = [
        f"https://polis.ua/api/v1/transport/number/{plate}",
        f"https://polis.ua/service/api/v1/transport/number/{plate}",
    ]
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36",
        "Accept": "application/json, text/plain, */*",
        "Origin": "https://polis.ua",
        "Referer": "https://polis.ua/",
    }

    try:
        async with httpx.AsyncClient(timeout=8.0, follow_redirects=True) as client:
            for url in endpoints:
                response = await client.get(url, headers=headers)
                if response.status_code != 200:
                    continue

                payload = response.json()
                item = payload[0] if isinstance(payload, list) and payload else payload
                if not isinstance(item, dict):
                    continue

                raw_brand = item.get("brand") or item.get("make") or item.get("mark") or item.get("brandName")
                if isinstance(raw_brand, dict):
                    raw_brand = raw_brand.get("name") or raw_brand.get("title")

                raw_model = item.get("model") or item.get("modelName")
                if isinstance(raw_model, dict):
                    raw_model = raw_model.get("name") or raw_model.get("title")

                if raw_brand and raw_model:
                    brand_str = str(raw_brand).strip().title()
                    model_str = str(raw_model).strip().title()
                    year_val = item.get("year") or item.get("prodYear")
                    v_type = detect_vehicle_type(item, model_str)

                    return VehicleLookupOut(
                        found=True,
                        plate_number=plate,
                        brand=brand_str,
                        model=model_str,
                        type=v_type,
                        year=int(year_val) if str(year_val).isdigit() else None,
                    )
    except Exception:
        return VehicleLookupOut(
            found=False,
            plate_number=plate,
            message="Сервіс Polis.ua тимчасово недоступний. Введіть марку та модель вручну.",
        )

    return VehicleLookupOut(
        found=False,
        plate_number=plate,
        message="Автомобіль із таким номером не знайдено в базі Polis.ua. Вкажіть марку та модель вручну.",
    )


@router.get("/vehicles/lookup/{plate_number}", response_model=VehicleLookupOut)
async def lookup_vehicle_by_plate(
    plate_number: str,
    _: User = Depends(get_current_user),
):
    """Пошук характеристик автомобіля на Polis.ua за державним номером."""
    return await fetch_vehicle_from_polis_ua(plate_number)


@router.post("/vehicles", response_model=VehicleOut, status_code=status.HTTP_201_CREATED)
async def add_vehicle(
    data: VehicleCreate,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    plate = normalize_plate_number(data.plate_number)
    brand = (data.brand or "").strip()
    model = (data.model or "").strip()
    car_type = (data.type or "sedan").strip() or "sedan"

    if not brand or not model:
        lookup = await fetch_vehicle_from_polis_ua(plate)
        if not lookup.found or not lookup.brand or not lookup.model:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=lookup.message or "Не вдалося знайти авто на Polis.ua. Введіть марку та модель вручну.",
            )
        brand = lookup.brand
        model = lookup.model
        car_type = lookup.type

    existing = await db.scalar(select(Vehicle).where(Vehicle.plate_number == plate))
    if existing:
        if existing.user_id is None:
            existing.user_id = current_user.id
            existing.type = car_type
            existing.brand = brand
            existing.model = model
            await db.commit()
            await db.refresh(existing)
            await log_event(
                "Driver-Portal",
                "VEHICLE_ADDED",
                f"Водій {current_user.surname} {current_user.name} прив'язав авто {plate} ({brand} {model})",
                user_id=current_user.id,
            )
            return existing

        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Автомобіль із таким номерним знаком уже зареєстровано",
        )

    vehicle = Vehicle(
        user_id=current_user.id,
        plate_number=plate,
        type=car_type,
        brand=brand,
        model=model,
    )
    db.add(vehicle)
    await db.commit()
    await db.refresh(vehicle)
    await log_event(
        "Driver-Portal",
        "VEHICLE_ADDED",
        f"Водій {current_user.surname} {current_user.name} додав авто {plate} ({brand} {model})",
        user_id=current_user.id,
    )
    return vehicle


@router.delete("/vehicles/{vehicle_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_vehicle(
    vehicle_id: int,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    vehicle = await db.scalar(
        select(Vehicle).where(and_(Vehicle.id == vehicle_id, Vehicle.user_id == current_user.id))
    )
    if not vehicle:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Автомобіль не знайдено")

    active_session = await db.scalar(
        select(ParkingSession).where(
            and_(ParkingSession.vehicle_id == vehicle.id, ParkingSession.exit_time.is_(None))
        )
    )
    if active_session:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Неможливо видалити автомобіль, доки він перебуває на паркінгу",
        )

    active_reservations = (
        await db.scalars(
            select(Reservation).where(
                and_(Reservation.vehicle_id == vehicle.id, Reservation.status == "active")
            )
        )
    ).all()

    if active_reservations:
        for res in active_reservations:
            slot = await db.get(ParkingSlot, res.parking_slot_id)
            if slot and slot.status == SlotStatus.RESERVED:
                slot.status = SlotStatus.AVAILABLE
        await invalidate_slots_cache()

    plate_copy = vehicle.plate_number
    await db.execute(
        update(ParkingSession)
        .where(ParkingSession.vehicle_id == vehicle.id)
        .values(vehicle_id=None)
    )
    await db.delete(vehicle)
    await db.commit()
    await log_event(
        "Driver-Portal",
        "VEHICLE_DELETED",
        f"Водій {current_user.surname} {current_user.name} видалив авто {plate_copy}",
        user_id=current_user.id,
    )


# --- Абонементи ---
@router.get("/subscriptions", response_model=List[SubscriptionPlanOut])
async def list_available_subscriptions(db: AsyncSession = Depends(get_db)):
    """Повертає всі активні тарифні плани абонементів із таблиці subscription_plans."""
    return (
        await db.scalars(
            select(SubscriptionPlan)
            .where(SubscriptionPlan.is_active.is_(True))
            .order_by(SubscriptionPlan.days.asc())
        )
    ).all()


@router.get("/subscribed", response_model=List[SubscriptionOut])
async def get_my_subscriptions(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    subs = (
        await db.scalars(
            select(Subscription)
            .options(selectinload(Subscription.plan))
            .where(Subscription.user_id == current_user.id)
            .order_by(Subscription.valid_until.desc())
        )
    ).all()

    return [
        SubscriptionOut(
            id=s.id,
            plan_id=s.plan_id,
            plan_name=s.plan.name if s.plan else "Абонемент",
            valid_until=s.valid_until,
        )
        for s in subs
    ]


@router.post("/subscriptions/checkout", response_model=SubscriptionCheckoutResponse)
async def initiate_subscription_payment(
    data: SubscriptionCheckoutRequest,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    plan = await db.scalar(
        select(SubscriptionPlan).where(
            and_(
                SubscriptionPlan.code == data.plan_code,
                SubscriptionPlan.is_active.is_(True),
            )
        )
    )
    if not plan:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Обраний тарифний план абонемента не знайдено",
        )

    invoice_id = f"sub_{current_user.id}_{plan.id}_{uuid.uuid4().hex[:8]}"

    payment = Payment(
        amount=plan.price,
        method="monobank",
        status=PaymentStatus.PENDING,
        invoice_id=invoice_id,
    )
    db.add(payment)
    await db.commit()
    await db.refresh(payment)

    from app.routers.payments import create_monobank_invoice

    mono_url = await create_monobank_invoice(
        amount_uah=plan.price,
        invoice_id=invoice_id,
        destination=f"Оформлення абонемента «{plan.name}»",
    )
    checkout_url = mono_url or f"/api/payments/mock-checkout/{invoice_id}"

    await log_event(
        "Payment-Gateway",
        "SUBSCRIPTION_CHECKOUT_CREATED",
        f"Сформовано рахунок {invoice_id} на абонемент «{plan.name}» ({plan.price:.2f} грн) для {current_user.surname} {current_user.name}",
        user_id=current_user.id,
    )

    return SubscriptionCheckoutResponse(
        payment_id=payment.id,
        invoice_id=invoice_id,
        plan_name=plan.name,
        amount=plan.price,
        status="pending",
        checkout_url=checkout_url,
    )


async def activate_subscription_after_payment(
    db: AsyncSession, user_id: int, plan_id: int
) -> Optional[Subscription]:
    plan = await db.get(SubscriptionPlan, plan_id)
    if not plan:
        return None

    now = datetime.now(timezone.utc)

    latest_sub = await db.scalar(
        select(Subscription)
        .where(
            and_(
                Subscription.user_id == user_id,
                Subscription.valid_until > now,
            )
        )
        .order_by(Subscription.valid_until.desc())
        .limit(1)
    )

    if latest_sub:
        base_date = latest_sub.valid_until
        if base_date.tzinfo is None:
            base_date = base_date.replace(tzinfo=timezone.utc)
    else:
        base_date = now

    valid_until = base_date + timedelta(days=plan.days)
    new_sub = Subscription(
        user_id=user_id,
        plan_id=plan.id,
        valid_until=valid_until,
    )
    db.add(new_sub)
    await db.commit()
    await db.refresh(new_sub)

    await log_event(
        "Subscription-Service",
        "SUBSCRIPTION_ACTIVATED",
        f"Активовано абонемент «{plan.name}» (дійсний до {valid_until.strftime('%d.%m.%Y %H:%M')} UTC)",
        user_id=user_id,
    )
    return new_sub


# --- Бронювання місць ---
@router.post("/reservations", response_model=ReservationOut, status_code=status.HTTP_201_CREATED)
async def create_reservation(
    data: ReservationCreate,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    await sync_expired_reservations(db)
    now = datetime.now(timezone.utc)

    vehicle = await db.scalar(
        select(Vehicle).where(
            and_(Vehicle.id == data.vehicle_id, Vehicle.user_id == current_user.id)
        )
    )
    if not vehicle:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Автомобіль не знайдено або він не належить вашому обліковому запису",
        )

    slot = await db.get(ParkingSlot, data.parking_slot_id)
    if not slot:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Паркувальне місце не знайдено")
    if slot.status != SlotStatus.AVAILABLE:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Обране місце наразі недоступне для бронювання",
        )

    if data.tariff_id is not None:
        tariff = await db.get(Tariff, data.tariff_id)
        if not tariff:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Обраний тариф не знайдено")
    else:
        tariff = await get_default_tariff(db)

    start = data.start_time if data.start_time.tzinfo else data.start_time.replace(tzinfo=timezone.utc)
    end = start + timedelta(hours=data.duration_hours)
    if end <= now:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Час завершення бронювання не може бути в минулому",
        )

    lot = await db.get(ParkingLot, slot.parking_lot_id)

    reservation = Reservation(
        user_id=current_user.id,
        vehicle_id=vehicle.id,
        parking_slot_id=slot.id,
        tariff_id=tariff.id,
        start_time=start,
        end_time=end,
        status="active",
    )
    slot.status = SlotStatus.RESERVED

    db.add(reservation)
    await db.commit()
    await db.refresh(reservation)
    await invalidate_slots_cache()

    slot_label = f"{slot.zone}{slot.number}"
    lot_hint = f" ({lot.address})" if lot else ""
    await log_event(
        "Reservation-Service",
        "RESERVATION_CREATED",
        f"Оформлено бронювання #{reservation.id}: авто {vehicle.plate_number}, місце {slot_label}{lot_hint}, на {data.duration_hours} год (тариф «{tariff.name}»)",
        parking_lot_id=slot.parking_lot_id,
        user_id=current_user.id,
    )

    return ReservationOut(
        id=reservation.id,
        vehicle_id=vehicle.id,
        plate_number=vehicle.plate_number,
        parking_lot_id=slot.parking_lot_id,
        parking_lot_address=lot.address if lot else None,
        parking_slot_id=slot.id,
        slot_label=slot_label,
        tariff_id=tariff.id,
        tariff_name=tariff.name,
        start_time=reservation.start_time,
        end_time=reservation.end_time,
        status=reservation.status,
        qr_code_data=f"PARK-RES-{reservation.id}-USER-{current_user.id}-SLOT-{slot_label}",
    )


@router.get("/reservations", response_model=List[ReservationOut])
async def get_my_reservations(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    await sync_expired_reservations(db)
    reservations = (
        await db.scalars(
            select(Reservation)
            .options(
                selectinload(Reservation.vehicle),
                selectinload(Reservation.parking_slot).selectinload(ParkingSlot.parking_lot),
                selectinload(Reservation.tariff),
            )
            .where(Reservation.user_id == current_user.id)
            .order_by(Reservation.start_time.asc())
        )
    ).all()

    return [
        ReservationOut(
            id=r.id,
            vehicle_id=r.vehicle_id,
            plate_number=r.vehicle.plate_number,
            parking_lot_id=r.parking_slot.parking_lot_id if r.parking_slot else None,
            parking_lot_address=(
                r.parking_slot.parking_lot.address
                if r.parking_slot and r.parking_slot.parking_lot
                else None
            ),
            parking_slot_id=r.parking_slot_id,
            slot_label=f"{r.parking_slot.zone}{r.parking_slot.number}",
            tariff_id=r.tariff_id,
            tariff_name=r.tariff.name if r.tariff else "Стандартний",
            start_time=r.start_time,
            end_time=r.end_time,
            status=r.status,
            qr_code_data=f"PARK-RES-{r.id}-USER-{current_user.id}-SLOT-{r.parking_slot.zone}{r.parking_slot.number}",
        )
        for r in reservations
    ]


@router.delete("/reservations/{reservation_id}", status_code=status.HTTP_200_OK)
async def cancel_reservation(
    reservation_id: int,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    res = await db.scalar(
        select(Reservation)
        .options(selectinload(Reservation.vehicle), selectinload(Reservation.parking_slot))
        .where(and_(Reservation.id == reservation_id, Reservation.user_id == current_user.id))
    )
    if not res or res.status != "active":
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Активне бронювання не знайдено")

    res.status = "cancelled"
    slot = res.parking_slot or await db.get(ParkingSlot, res.parking_slot_id)
    if slot and slot.status == SlotStatus.RESERVED:
        slot.status = SlotStatus.AVAILABLE

    await db.commit()
    await invalidate_slots_cache()

    plate = res.vehicle.plate_number if res.vehicle else "—"
    slot_label = f"{slot.zone}{slot.number}" if slot else f"#{res.parking_slot_id}"
    await log_event(
        "Reservation-Service",
        "RESERVATION_CANCELLED",
        f"Водій скасував бронювання #{res.id} (авто {plate}, місце {slot_label})",
        parking_lot_id=slot.parking_lot_id if slot else None,
        user_id=current_user.id,
    )
    return {"message": "Бронювання скасовано"}


# --- Паркувальні сесії та історія ---
@router.get("/sessions", response_model=List[SessionOut])
async def get_my_sessions(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    user_vehicle_ids = (
        await db.scalars(select(Vehicle.id).where(Vehicle.user_id == current_user.id))
    ).all()
    if not user_vehicle_ids:
        return []

    sessions = (
        await db.scalars(
            select(ParkingSession)
            .options(
                selectinload(ParkingSession.vehicle),
                selectinload(ParkingSession.parking_slot).selectinload(ParkingSlot.parking_lot),
                selectinload(ParkingSession.tariff),
                selectinload(ParkingSession.payment),
            )
            .where(ParkingSession.vehicle_id.in_(user_vehicle_ids))
            .order_by(ParkingSession.entry_time.desc())
        )
    ).all()

    now = datetime.now(timezone.utc)
    result = []
    for s in sessions:
        end_ref = s.exit_time or now
        duration_sec = max((end_ref - s.entry_time).total_seconds(), 60)
        duration_min = int(duration_sec // 60)
        billable_hours = max(1, round(duration_sec / 3600))
        hourly_rate = s.tariff.price_per_hour if s.tariff else 40.0
        is_paid = bool(s.payment and s.payment.status == PaymentStatus.COMPLETED)
        calculated_amount = (
            float(s.payment.amount)
            if is_paid
            else round(billable_hours * hourly_rate, 2)
        )

        result.append(
            SessionOut(
                id=s.id,
                plate_number=s.vehicle.plate_number,
                parking_lot_id=s.parking_slot.parking_lot_id if s.parking_slot else None,
                parking_lot_address=(
                    s.parking_slot.parking_lot.address
                    if s.parking_slot and s.parking_slot.parking_lot
                    else None
                ),
                slot_label=f"{s.parking_slot.zone}{s.parking_slot.number}",
                tariff_name=s.tariff.name if s.tariff else "Архівний тариф",
                entry_time=s.entry_time,
                exit_time=s.exit_time,
                duration_minutes=duration_min,
                calculated_amount=calculated_amount,
                is_paid=is_paid,
            )
        )
    return result