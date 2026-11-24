from datetime import datetime
from typing import Optional, List
from pydantic import BaseModel, EmailStr, Field, field_validator


# --- Авторизація та користувачі ---
class UserRegister(BaseModel):
    name: str = Field(..., min_length=2, max_length=100)
    surname: str = Field(..., min_length=2, max_length=100)
    middlename: Optional[str] = Field(None, max_length=100)
    email: EmailStr
    phone: str = Field(..., min_length=10, max_length=20)
    password: str = Field(..., min_length=6, max_length=100)


class UserLogin(BaseModel):
    login: str = Field(..., description="Email або номер телефону")
    password: str


class TokenResponse(BaseModel):
    access_token: str
    refresh_token: str
    token_type: str = "bearer"
    role: int
    user_id: int
    full_name: str


class RefreshTokenRequest(BaseModel):
    refresh_token: str


class UserOut(BaseModel):
    id: int
    name: str
    surname: str
    middlename: Optional[str]
    email: str
    phone: str
    role: int

    class Config:
        from_attributes = True


# --- Транспортні засоби ---
class VehicleCreate(BaseModel):
    plate_number: str = Field(..., min_length=3, max_length=20)
    type: Optional[str] = "sedan"
    brand: Optional[str] = None
    model: Optional[str] = None

    @field_validator("plate_number")
    @classmethod
    def normalize_plate(cls, v: str) -> str:
        return v.strip().upper().replace(" ", "")


class VehicleOut(BaseModel):
    id: int
    plate_number: str
    type: str
    brand: str
    model: str

    class Config:
        from_attributes = True


class VehicleLookupOut(BaseModel):
    found: bool
    plate_number: str
    brand: Optional[str] = None
    model: Optional[str] = None
    type: str = "sedan"
    year: Optional[int] = None
    message: Optional[str] = None


# --- Абонементи ---
class SubscriptionCheckoutRequest(BaseModel):
    plan_code: str = Field(..., description="Код плану з таблиці subscription_plans")


class SubscriptionCheckoutResponse(BaseModel):
    payment_id: int
    invoice_id: str
    plan_name: str
    amount: float
    status: str
    checkout_url: str


class SubscriptionPlanOut(BaseModel):
    id: int
    code: str
    name: str
    days: int
    price: float

    class Config:
        from_attributes = True


class SubscriptionOut(BaseModel):
    id: int
    plan_id: int
    plan_name: str
    valid_until: datetime


# --- Паркінги, місця та тарифи ---
class ParkingLotOut(BaseModel):
    id: int
    address: str
    zones: str
    floors: int
    total_slots: int = 0
    available_slots: int = 0

    class Config:
        from_attributes = True


class SlotOut(BaseModel):
    id: int
    parking_lot_id: int
    number: int
    zone: str
    floor: int
    status: int
    label: str  # Наприклад: "A1", "B3"


class SlotStatusUpdate(BaseModel):
    status: int = Field(..., ge=0, le=3)


class TariffCreate(BaseModel):
    name: str = Field(..., min_length=2, max_length=100)
    price_per_hour: float = Field(..., gt=0)


class TariffUpdate(BaseModel):
    name: Optional[str] = Field(None, min_length=2, max_length=100)
    price_per_hour: Optional[float] = Field(None, gt=0)


class TariffOut(BaseModel):
    id: int
    name: str
    price_per_hour: float

    class Config:
        from_attributes = True


# --- Бронювання ---
class ReservationCreate(BaseModel):
    vehicle_id: int = Field(..., description="ID автомобіля водія, для якого створюється бронювання")
    parking_slot_id: int
    tariff_id: Optional[int] = Field(None, description="ID обраного тарифу (якщо не вказано — стандартний)")
    start_time: datetime
    duration_hours: int = Field(..., ge=1, le=24)


class ReservationOut(BaseModel):
    id: int
    vehicle_id: int
    plate_number: str
    parking_lot_id: Optional[int] = None
    parking_lot_address: Optional[str] = None
    parking_slot_id: int
    slot_label: str
    tariff_id: Optional[int]
    tariff_name: str
    start_time: datetime
    end_time: datetime
    status: str
    qr_code_data: str


class ReservationCheckoutResponse(BaseModel):
    payment_id: int
    invoice_id: str
    slot_label: str
    tariff_name: str
    duration_hours: int
    amount: float
    status: str
    checkout_url: Optional[str] = None


# --- КПП (В'їзд / Виїзд) та Сесії ---
class GateScanRequest(BaseModel):
    plate_number: str = Field(..., min_length=4, max_length=15)
    parking_lot_id: Optional[int] = Field(None, description="ID паркінгу, на якому розташований КПП")

    @field_validator("plate_number")
    @classmethod
    def normalize_plate(cls, v: str) -> str:
        return v.strip().upper().replace(" ", "")


class GateQrRequest(BaseModel):
    qr_code_data: str = Field(..., description="Рядок із QR-коду бронювання, наприклад PARK-RES-1-USER-2-SLOT-A1")
    vehicle_id: Optional[int] = Field(None, description="ID авто водія (якщо у нього кілька авто)")
    parking_lot_id: Optional[int] = Field(None, description="ID паркінгу, на якому розташований КПП")


class ExitTerminalPayRequest(BaseModel):
    session_id: int
    method: str = Field(default="exit_terminal_nfc", description="Спосіб оплати на стійці виїзду")


class SessionOut(BaseModel):
    id: int
    plate_number: str
    parking_lot_id: Optional[int] = None
    parking_lot_address: Optional[str] = None
    slot_label: str
    tariff_name: str
    entry_time: datetime
    exit_time: Optional[datetime]
    duration_minutes: int
    calculated_amount: float
    is_paid: bool


class ActiveSessionAdminOut(BaseModel):
    id: int
    plate_number: str
    vehicle_info: str
    driver_name: str
    is_guest: bool
    parking_lot_id: Optional[int] = None
    parking_lot_address: Optional[str] = None
    slot_label: str
    floor: int
    tariff_name: str
    entry_time: datetime
    duration_minutes: int
    current_amount: float
    is_paid: bool


# --- Онлайн-оплата ---
class CheckoutResponse(BaseModel):
    payment_id: int
    invoice_id: str
    amount: float
    status: str
    checkout_url: str


class MockPaymentConfirmRequest(BaseModel):
    method: str = Field(
        default="google_pay",
        description="Спосіб оплати: google_pay | apple_pay | card",
    )
    simulate_failure: bool = Field(
        default=False,
        description="Якщо True — імітує відхилення платежу банком",
    )


class PaymentStatusOut(BaseModel):
    id: int
    invoice_id: Optional[str]
    amount: float
    method: str
    status: int
    created_at: datetime

    class Config:
        from_attributes = True


# --- Адміністрування та моніторинг ---
class DeviceEventOut(BaseModel):
    id: Optional[int] = None
    timestamp: str
    device: str
    event_type: str
    message: str
    is_error: bool
    parking_lot_id: Optional[int] = None
    parking_lot_address: Optional[str] = None
    user_id: Optional[int] = None


class AdminStatsOut(BaseModel):
    total_slots: int
    occupied_or_reserved: int
    occupancy_percent: float
    daily_revenue: float
    active_sessions: int
    recent_errors_count: int
    device_events: List[DeviceEventOut]


class ActiveReservationAdminOut(BaseModel):
    id: int
    plate_number: str
    vehicle_info: str
    driver_name: str
    parking_lot_id: Optional[int] = None
    parking_lot_address: Optional[str] = None
    slot_label: str
    floor: int
    tariff_name: str
    start_time: datetime
    end_time: datetime
    status: str