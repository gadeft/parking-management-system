from datetime import datetime, timedelta, timezone
from typing import List, Optional
import uuid
import math
import httpx
import os

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import and_, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.logger import log_event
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
    ReservationCheckoutResponse,
    ReservationCreate,
    ReservationOut,
    SessionOut,
    SlotOut,
    SubscriptionCheckoutRequest,
    SubscriptionCheckoutResponse,
    SubscriptionOut,
    SubscriptionPlanOut,
    TariffOut,
    VehicleCreate,
    VehicleLookupOut,
    VehicleOut,
)
from app.core.redis_client import (
    delete_pending_reservation,
    get_cached_slots,
    get_pending_reservation,
    invalidate_slots_cache,
    set_cached_slots,
    set_pending_reservation,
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


AVTOREYESTR_TOKEN = os.getenv("AVTOREYESTR_TOKEN", "").strip()


async def activate_reservation_after_payment(
    db: AsyncSession, invoice_id: str
) -> Optional[Reservation]:
    """Створює бронювання та резервує місце лише після підтвердження оплати."""
    pending = await get_pending_reservation(invoice_id)
    if not pending:
        await log_event(
            "Reservation-Service",
            "RESERVATION_CHECKOUT_EXPIRED",
            f"Не знайдено даних очікуваного бронювання для рахунку {invoice_id}",
            is_error=True,
        )
        return None

    await sync_expired_reservations(db)

    user_id = int(pending["user_id"])
    vehicle_id = int(pending["vehicle_id"])
    slot_id = int(pending["parking_slot_id"])
    tariff_id = int(pending["tariff_id"])
    start = datetime.fromisoformat(pending["start_time"])
    end = datetime.fromisoformat(pending["end_time"])
    duration_hours = int(pending["duration_hours"])

    slot = await db.get(ParkingSlot, slot_id)
    vehicle = await db.get(Vehicle, vehicle_id)
    tariff = await db.get(Tariff, tariff_id)

    if not slot or not vehicle:
        await delete_pending_reservation(invoice_id)
        return None

    slot_label = f"{slot.zone}{slot.number}"
    if slot.status != SlotStatus.AVAILABLE:
        await delete_pending_reservation(invoice_id)
        await log_event(
            "Reservation-Service",
            "RESERVATION_SLOT_TAKEN_AFTER_PAYMENT",
            f"Місце {slot_label} вже зайняте на момент підтвердження оплати {invoice_id} (авто {vehicle.plate_number})",
            is_error=True,
            parking_lot_id=slot.parking_lot_id,
            user_id=user_id,
        )
        return None

    now = datetime.now(timezone.utc)
    conflict_res = await find_vehicle_overlapping_reservation(db, vehicle.id, start, end, now)
    if conflict_res:
        await delete_pending_reservation(invoice_id)
        await log_event(
            "Reservation-Service",
            "RESERVATION_VEHICLE_CONFLICT_AFTER_PAYMENT",
            f"Для авто {vehicle.plate_number} уже існує активне бронювання #{conflict_res.id} на цей час (рахунок {invoice_id})",
            is_error=True,
            parking_lot_id=slot.parking_lot_id,
            user_id=user_id,
        )
        return None

    lot = await db.get(ParkingLot, slot.parking_lot_id)

    reservation = Reservation(
        user_id=user_id,
        vehicle_id=vehicle.id,
        parking_slot_id=slot.id,
        tariff_id=tariff.id if tariff else None,
        start_time=start,
        end_time=end,
        status="active",
    )
    slot.status = SlotStatus.RESERVED

    db.add(reservation)
    await db.commit()
    await db.refresh(reservation)
    await delete_pending_reservation(invoice_id)
    await invalidate_slots_cache()

    lot_hint = f" ({lot.address})" if lot else ""
    tariff_name = tariff.name if tariff else "Стандартний"
    await log_event(
        "Reservation-Service",
        "RESERVATION_CREATED",
        f"Оплачено та оформлено бронювання #{reservation.id}: авто {vehicle.plate_number}, місце {slot_label}{lot_hint}, на {duration_hours} год (тариф «{tariff_name}»)",
        parking_lot_id=slot.parking_lot_id,
        user_id=user_id,
    )
    return reservation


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
    fuel = str(raw_data.get("fuel") or raw_data.get("fuelType") or "").lower()
    # Чистий електромобіль (відрізняємо від гібридів на кшталт «БЕНЗИН, ГАЗ АБО ЕЛЕКТРО»)
    if ("electro" in fuel or "електро" in fuel) and not any(
        x in fuel for x in ("бензин", "дизель", "газ")
    ):
        return "electric"

    body = str(raw_data.get("body") or "").lower()
    category = str(raw_data.get("vehicleType") or raw_data.get("category") or "").upper()
    model_lower = model_name.lower()
    suv_keywords = (
        "rav4", "tucson", "sportage", "x5", "x3", "q5", "q7",
        "tiguan", "touareg", "kodiaq", "karoq", "duster", "cr-v",
        "cx-5", "prado", "cayenne",
    )
    if (
        "кросовер" in body
        or "позашляховик" in body
        or "suv" in body
        or category in {"B2", "SUV"}
        or any(kw in model_lower for kw in suv_keywords)
    ):
        return "suv"

    return "sedan"


async def fetch_vehicle_from_registry(plate_number: str) -> VehicleLookupOut:
    """Отримує марку, модель, рік та тип ТЗ за держномером із Єдиного реєстру ТЗ."""
    plate = normalize_plate_number(plate_number)

    if not AVTOREYESTR_TOKEN:
        return VehicleLookupOut(
            found=False,
            plate_number=plate,
            message="Не налаштовано токен AVTOREYESTR_TOKEN. Введіть марку та модель вручну.",
        )

    auth_header = (
        AVTOREYESTR_TOKEN
        if AVTOREYESTR_TOKEN.startswith("ApiKey ")
        else f"ApiKey {AVTOREYESTR_TOKEN}"
    )

    url = f"https://api.avtoreyestr.com/partner/v1/vehicles/search-by-number/{plate}"
    headers = {
        "Authorization": auth_header,
        "Accept": "application/json",
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36",
    }

    try:
        async with httpx.AsyncClient(timeout=8.0, follow_redirects=True) as client:
            response = await client.get(url, headers=headers)

            if response.status_code == 404:
                return VehicleLookupOut(
                    found=False,
                    plate_number=plate,
                    message="Автомобіль із таким номером не знайдено в Єдиному реєстрі ТЗ. Вкажіть марку та модель вручну.",
                )

            if response.status_code in {401, 403}:
                return VehicleLookupOut(
                    found=False,
                    plate_number=plate,
                    message="Помилка авторизації в сервісі Єдиного реєстру ТЗ. Введіть марку та модель вручну.",
                )

            if response.status_code != 200:
                return VehicleLookupOut(
                    found=False,
                    plate_number=plate,
                    message="Сервіс Єдиного реєстру ТЗ тимчасово недоступний. Введіть марку та модель вручну.",
                )

            payload = response.json()
            item = payload[0] if isinstance(payload, list) and payload else payload
            if not isinstance(item, dict):
                return VehicleLookupOut(
                    found=False,
                    plate_number=plate,
                    message="Некоректна відповідь від Єдиного реєстру ТЗ. Введіть дані вручну.",
                )

            raw_brand = item.get("brand")
            raw_model = item.get("model")

            if raw_brand and raw_model:
                brand_str = str(raw_brand).strip().title()
                model_str = str(raw_model).strip().title()
                year_val = item.get("make_year") or item.get("year")
                v_type = detect_vehicle_type(item, model_str)

                return VehicleLookupOut(
                    found=True,
                    plate_number=plate,
                    brand=brand_str,
                    model=model_str,
                    type=v_type,
                    year=int(year_val) if str(year_val).isdigit() else None,
                )
    except httpx.HTTPError:
        return VehicleLookupOut(
            found=False,
            plate_number=plate,
            message="Сервіс Єдиного реєстру ТЗ тимчасово недоступний. Введіть марку та модель вручну.",
        )

    return VehicleLookupOut(
        found=False,
        plate_number=plate,
        message="Автомобіль із таким номером не знайдено в Єдиному реєстрі ТЗ. Вкажіть марку та модель вручну.",
    )


@router.get("/vehicles/lookup/{plate_number}", response_model=VehicleLookupOut)
async def lookup_vehicle_by_plate(
    plate_number: str,
    _: User = Depends(get_current_user),
):
    """Пошук характеристик автомобіля в Єдиному реєстрі ТЗ за державним номером."""
    return await fetch_vehicle_from_registry(plate_number)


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
        lookup = await fetch_vehicle_from_registry(plate)
        if not lookup.found or not lookup.brand or not lookup.model:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=lookup.message or "Не вдалося знайти авто в Єдиному реєстрі ТЗ. Введіть марку та модель вручну.",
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
async def get_active_user_subscription(
    db: AsyncSession, user_id: int, now: datetime
) -> Optional[Subscription]:
    """Повертає чинний абонемент користувача, якщо він активний."""
    return await db.scalar(
        select(Subscription)
        .options(selectinload(Subscription.plan))
        .where(
            and_(
                Subscription.user_id == user_id,
                Subscription.valid_until >= now,
            )
        )
        .order_by(Subscription.valid_until.desc())
        .limit(1)
    )


async def find_vehicle_overlapping_reservation(
    db: AsyncSession,
    vehicle_id: int,
    start: datetime,
    end: datetime,
    now: datetime,
) -> Optional[Reservation]:
    """Перевіряє, чи має автомобіль активне бронювання, що перетинається із заданим часом."""
    return await db.scalar(
        select(Reservation)
        .options(selectinload(Reservation.parking_slot))
        .where(
            and_(
                Reservation.vehicle_id == vehicle_id,
                Reservation.status == "active",
                Reservation.end_time > now,
                Reservation.start_time < end,
                Reservation.end_time > start,
            )
        )
        .order_by(Reservation.end_time.desc())
        .limit(1)
    )


@router.post(
    "/reservations/checkout",
    response_model=ReservationCheckoutResponse,
    status_code=status.HTTP_201_CREATED,
)
async def initiate_reservation_payment(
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
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Паркувальне місце не знайдено",
        )
    if slot.status != SlotStatus.AVAILABLE:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Обране місце наразі недоступне для бронювання",
        )

    if data.tariff_id is not None:
        tariff = await db.get(Tariff, data.tariff_id)
        if not tariff:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Обраний тариф не знайдено",
            )
    else:
        tariff = await get_default_tariff(db)

    start = data.start_time if data.start_time.tzinfo else data.start_time.replace(tzinfo=timezone.utc)
    end = start + timedelta(hours=data.duration_hours)
    if end <= now:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Час завершення бронювання не може бути в минулому",
        )

    # Заборона бронювання тим самим автомобілем на час, що перетинається з активним бронюванням
    conflict_res = await find_vehicle_overlapping_reservation(db, vehicle.id, start, end, now)
    if conflict_res:
        conflict_end_str = conflict_res.end_time.strftime("%d.%m.%Y %H:%M")
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                f"Автомобіль {vehicle.plate_number} уже має активне бронювання до "
                f"{conflict_end_str} UTC. Нове бронювання можна оформити лише після завершення попереднього."
            ),
        )

    slot_label = f"{slot.zone}{slot.number}"
    active_sub = await get_active_user_subscription(db, current_user.id, now)

    # Якщо є активний абонемент — бронювання оформлюється одразу без оплати
    if active_sub:
        invoice_id = f"res_sub_{current_user.id}_{slot.id}_{uuid.uuid4().hex[:8]}"
        payment = Payment(
            amount=0.0,
            method="subscription",
            status=PaymentStatus.COMPLETED,
            invoice_id=invoice_id,
        )
        db.add(payment)
        await db.flush()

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

        lot = await db.get(ParkingLot, slot.parking_lot_id)
        lot_hint = f" ({lot.address})" if lot else ""
        plan_name = active_sub.plan.name if active_sub.plan else "Абонемент"
        await log_event(
            "Reservation-Service",
            "RESERVATION_CREATED",
            f"Оформлено безкоштовне бронювання #{reservation.id} за абонементом «{plan_name}»: "
            f"авто {vehicle.plate_number}, місце {slot_label}{lot_hint}, на {data.duration_hours} год",
            parking_lot_id=slot.parking_lot_id,
            user_id=current_user.id,
        )

        return ReservationCheckoutResponse(
            payment_id=payment.id,
            invoice_id=invoice_id,
            slot_label=slot_label,
            tariff_name=tariff.name,
            duration_hours=data.duration_hours,
            amount=0.0,
            status="completed",
            checkout_url=None,
        )

    # Якщо активного абонемента немає — формуємо рахунок на оплату
    amount = round(tariff.price_per_hour * data.duration_hours, 2)
    invoice_id = f"res_{current_user.id}_{slot.id}_{uuid.uuid4().hex[:8]}"

    payment = Payment(
        amount=amount,
        method="monobank",
        status=PaymentStatus.PENDING,
        invoice_id=invoice_id,
    )
    db.add(payment)
    await db.commit()
    await db.refresh(payment)

    await set_pending_reservation(
        invoice_id,
        {
            "user_id": current_user.id,
            "vehicle_id": vehicle.id,
            "parking_slot_id": slot.id,
            "tariff_id": tariff.id,
            "start_time": start.isoformat(),
            "end_time": end.isoformat(),
            "duration_hours": data.duration_hours,
        },
        ttl=3600,
    )

    from app.routers.payments import create_monobank_invoice

    mono_url = await create_monobank_invoice(
        amount_uah=amount,
        invoice_id=invoice_id,
        destination=f"Бронювання місця {slot_label} на {data.duration_hours} год (авто {vehicle.plate_number})",
    )
    checkout_url = mono_url or f"/api/payments/mock-checkout/{invoice_id}"

    await log_event(
        "Payment-Gateway",
        "RESERVATION_CHECKOUT_CREATED",
        f"Сформовано рахунок {invoice_id} на бронювання місця {slot_label} ({amount:.2f} грн) для {vehicle.plate_number}",
        parking_lot_id=slot.parking_lot_id,
        user_id=current_user.id,
    )

    return ReservationCheckoutResponse(
        payment_id=payment.id,
        invoice_id=invoice_id,
        slot_label=slot_label,
        tariff_name=tariff.name,
        duration_hours=data.duration_hours,
        amount=amount,
        status="pending",
        checkout_url=checkout_url,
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
async def find_session_reservation(
    db: AsyncSession, session: ParkingSession
) -> Optional[Reservation]:
    """Знаходить оплачене бронювання, за яким автомобіль заїхав у межах цієї сесії."""
    if session.vehicle_id is None:
        return None

    reservation = await db.scalar(
        select(Reservation)
        .where(
            and_(
                Reservation.vehicle_id == session.vehicle_id,
                Reservation.parking_slot_id == session.parking_slot_id,
                Reservation.status == "completed",
                Reservation.end_time >= session.entry_time,
            )
        )
        .order_by(Reservation.end_time.desc(), Reservation.id.desc())
        .limit(1)
    )
    if not reservation:
        return None

    # Переконуємося, що це бронювання ще не було використане для попередньої сесії цього авто
    earlier_session = await db.scalar(
        select(ParkingSession.id)
        .where(
            and_(
                ParkingSession.vehicle_id == session.vehicle_id,
                ParkingSession.parking_slot_id == session.parking_slot_id,
                ParkingSession.id < session.id,
                ParkingSession.entry_time >= reservation.start_time - timedelta(hours=2),
            )
        )
        .limit(1)
    )
    if earlier_session is not None:
        return None

    return reservation


async def calculate_session_billing(
    db: AsyncSession,
    session: ParkingSession,
    ref_time: Optional[datetime] = None,
) -> tuple[float, int, Optional[Reservation]]:
    """
    Розраховує суму до сплати за сесію з урахуванням оплаченого бронювання.
    Повертає (amount_due, billable_hours, matched_reservation).
    """
    end_ref = session.exit_time or ref_time or datetime.now(timezone.utc)
    hourly_rate = session.tariff.price_per_hour if session.tariff else 40.0
    reservation = await find_session_reservation(db, session)

    if reservation:
        res_start = (
            reservation.start_time
            if reservation.start_time.tzinfo
            else reservation.start_time.replace(tzinfo=timezone.utc)
        )
        res_end = (
            reservation.end_time
            if reservation.end_time.tzinfo
            else reservation.end_time.replace(tzinfo=timezone.utc)
        )
        entry_dt = (
            session.entry_time
            if session.entry_time.tzinfo
            else session.entry_time.replace(tzinfo=timezone.utc)
        )

        # Допускаємо до 15 хв раннього заїзду без доплати; час після res_end тарифікується погодинно
        overstay_after_sec = max((end_ref - res_end).total_seconds(), 0)
        early_before_sec = max((res_start - entry_dt).total_seconds() - 900, 0)
        extra_sec = overstay_after_sec + early_before_sec

        if extra_sec <= 0:
            return 0.0, 0, reservation

        extra_hours = max(1, math.ceil(extra_sec / 3600))
        return round(extra_hours * hourly_rate, 2), extra_hours, reservation

    duration_sec = max((end_ref - session.entry_time).total_seconds(), 60)
    billable_hours = max(1, math.ceil(duration_sec / 3600))
    return round(billable_hours * hourly_rate, 2), billable_hours, None


@router.get("/sessions", response_model=List[SessionOut])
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

        if s.payment and s.payment.status == PaymentStatus.COMPLETED:
            is_paid = True
            calculated_amount = float(s.payment.amount)
        else:
            amount_due, _, reservation = await calculate_session_billing(db, s, now)
            is_paid = bool(reservation is not None and amount_due == 0.0)
            calculated_amount = amount_due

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