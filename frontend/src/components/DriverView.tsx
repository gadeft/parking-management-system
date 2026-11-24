import React, { useCallback, useEffect, useState } from 'react';
import {
  CalendarClock,
  Car,
  CheckCircle2,
  Clock,
  CreditCard,
  MapPin,
  Plus,
  RefreshCw,
  Search,
  ShieldCheck,
  Trash2,
  Wrench,
  XCircle,
} from 'lucide-react';
import { QRCodeSVG } from 'qrcode.react';
import {
  apiRequest,
  ParkingSessionItem,
  Reservation,
  ReservationCheckoutResponse,
  Slot,
  SubscriptionPlan,
  Tariff,
  UserSubscription,
  Vehicle,
} from '../api';

type ReservationSortMode = 'active_first' | 'newest' | 'oldest';

interface DriverViewProps {
  selectedLotId: number | null;
  onLotsChanged?: () => void;
}

export const DriverView: React.FC<DriverViewProps> = ({ selectedLotId, onLotsChanged }) => {
  const [slots, setSlots] = useState<Slot[]>([]);
  const [tariffs, setTariffs] = useState<Tariff[]>([]);
  const [vehicles, setVehicles] = useState<Vehicle[]>([]);
  const [reservations, setReservations] = useState<Reservation[]>([]);
  const [sessions, setSessions] = useState<ParkingSessionItem[]>([]);
  const [plans, setPlans] = useState<SubscriptionPlan[]>([]);
  const [subscribed, setSubscribed] = useState<UserSubscription[]>([]);

  const [selectedFloor, setSelectedFloor] = useState<number | 'all'>('all');
  const [reservationSort, setReservationSort] = useState<ReservationSortMode>('active_first');
  const [bookingSlot, setBookingSlot] = useState<Slot | null>(null);
  const [selectedVehicleId, setSelectedVehicleId] = useState<number>(0);
  const [selectedTariffId, setSelectedTariffId] = useState<number>(0);
  const [startTime, setStartTime] = useState<string>(() => {
    const now = new Date(Date.now() + 5 * 60000);
    now.setMinutes(now.getMinutes() - now.getTimezoneOffset());
    return now.toISOString().slice(0, 16);
  });
  const [durationHours, setDurationHours] = useState<number>(2);

  // Форма додавання авто (пошук за номером у Єдиному реєстрі ТЗ)
  const [plate, setPlate] = useState('');
  const [brand, setBrand] = useState('');
  const [model, setModel] = useState('');
  const [carType, setCarType] = useState('sedan');
  const [lookingUpPlate, setLookingUpPlate] = useState(false);

  const [notice, setNotice] = useState<{ type: 'ok' | 'err'; text: string } | null>(null);
  const [loading, setLoading] = useState(false);

  const loadAllData = useCallback(async () => {
    try {
      const slotsQuery =
        selectedLotId !== null
          ? `/api/parking/slots?parking_lot_id=${selectedLotId}`
          : '/api/parking/slots';

      const [slotsData, tariffsData, vehiclesData, resData, sesData, plansData, subData] =
        await Promise.all([
          apiRequest<Slot[]>(slotsQuery),
          apiRequest<Tariff[]>('/api/parking/tariffs'),
          apiRequest<Vehicle[]>('/api/parking/vehicles'),
          apiRequest<Reservation[]>('/api/parking/reservations'),
          apiRequest<ParkingSessionItem[]>('/api/parking/sessions'),
          apiRequest<SubscriptionPlan[]>('/api/parking/subscriptions'),
          apiRequest<UserSubscription[]>('/api/parking/subscribed'),
        ]);
      setSlots(slotsData);
      setTariffs(tariffsData);
      setVehicles(vehiclesData);
      setReservations(resData);
      setSessions(sesData);
      setPlans(plansData);
      setSubscribed(subData);

      if (vehiclesData.length > 0 && !selectedVehicleId) {
        setSelectedVehicleId(vehiclesData[0].id);
      }
      if (tariffsData.length > 0 && !selectedTariffId) {
        setSelectedTariffId(tariffsData[0].id);
      }
    } catch (err: any) {
      setNotice({ type: 'err', text: err.message });
    }
  }, [selectedLotId, selectedVehicleId, selectedTariffId]);

  useEffect(() => {
    setSelectedFloor('all');
    setBookingSlot(null);
  }, [selectedLotId]);

  useEffect(() => {
    loadAllData();
    const timer = setInterval(loadAllData, 15000);
    const handleFocus = () => {
      loadAllData();
      onLotsChanged?.();
    };
    window.addEventListener('focus', handleFocus);
    return () => {
      clearInterval(timer);
      window.removeEventListener('focus', handleFocus);
    };
  }, [loadAllData, onLotsChanged]);

  const handleCreateReservation = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!bookingSlot || !selectedVehicleId) return;
    setLoading(true);
    setNotice(null);

    try {
      const res = await apiRequest<ReservationCheckoutResponse>(
        '/api/parking/reservations/checkout',
        {
          method: 'POST',
          body: JSON.stringify({
            vehicle_id: selectedVehicleId,
            parking_slot_id: bookingSlot.id,
            tariff_id: selectedTariffId || null,
            start_time: new Date(startTime).toISOString(),
            duration_hours: durationHours,
          }),
        }
      );
      const slotLabel = bookingSlot.label;
      setBookingSlot(null);

      if (res.status === 'completed' || !res.checkout_url) {
        setNotice({
          type: 'ok',
          text: `Місце ${slotLabel} успішно заброньовано безкоштовно за активним абонементом!`,
        });
        await loadAllData();
        onLotsChanged?.();
      } else {
        window.open(res.checkout_url, '_blank');
        setNotice({
          type: 'ok',
          text: `Сформовано рахунок на ${res.amount.toFixed(2)} ₴ за місце ${slotLabel}. Після оплати бронювання та QR-перепустка з’являться у списку.`,
        });
      }
    } catch (err: any) {
      setNotice({ type: 'err', text: err.message });
    } finally {
      setLoading(false);
    }
  };

  const handleCancelReservation = async (id: number) => {
    try {
      await apiRequest(`/api/parking/reservations/${id}`, { method: 'DELETE' });
      setNotice({ type: 'ok', text: 'Бронювання скасовано' });
      await loadAllData();
      onLotsChanged?.();
    } catch (err: any) {
      setNotice({ type: 'err', text: err.message });
    }
  };

  const handleLookupPlate = async () => {
    const cleaned = plate.trim();
    if (cleaned.length < 3) {
      setNotice({ type: 'err', text: 'Введіть державний номер автомобіля для пошуку' });
      return;
    }

    setLookingUpPlate(true);
    setNotice(null);
    try {
      const res = await apiRequest<{
        found: boolean;
        plate_number: string;
        brand?: string;
        model?: string;
        type: string;
        year?: number;
        message?: string;
      }>(`/api/parking/vehicles/lookup/${encodeURIComponent(cleaned)}`);

      setPlate(res.plate_number);
      if (res.found && res.brand && res.model) {
        setBrand(res.brand);
        setModel(res.model);
        setCarType(res.type || 'sedan');
        setNotice({
          type: 'ok',
          text: `Знайдено в Єдиному реєстрі ТЗ: ${res.brand} ${res.model}${res.year ? ` (${res.year} р.)` : ''}`,
        });
      } else {
        setNotice({
          type: 'err',
          text: res.message || 'Авто не знайдено в Єдиному реєстрі ТЗ. Введіть марку та модель вручну.',
        });
      }
    } catch (err: any) {
      setNotice({ type: 'err', text: err.message });
    } finally {
      setLookingUpPlate(false);
    }
  };

  const handleAddVehicle = async (e: React.FormEvent) => {
    e.preventDefault();
    setNotice(null);
    setLookingUpPlate(true);
    try {
      await apiRequest('/api/parking/vehicles', {
        method: 'POST',
        body: JSON.stringify({
          plate_number: plate,
          brand: brand.trim() || null,
          model: model.trim() || null,
          type: carType,
        }),
      });
      setPlate('');
      setBrand('');
      setModel('');
      setCarType('sedan');
      setNotice({ type: 'ok', text: 'Автомобіль успішно додано до профілю' });
      await loadAllData();
    } catch (err: any) {
      setNotice({ type: 'err', text: err.message });
    } finally {
      setLookingUpPlate(false);
    }
  };

  const handleDeleteVehicle = async (id: number) => {
    try {
      await apiRequest(`/api/parking/vehicles/${id}`, { method: 'DELETE' });
      await loadAllData();
      onLotsChanged?.();
    } catch (err: any) {
      setNotice({ type: 'err', text: err.message });
    }
  };

  const handleBuySubscription = async (planCode: string) => {
    try {
      const res = await apiRequest<{ checkout_url: string }>(
        '/api/parking/subscriptions/checkout',
        {
          method: 'POST',
          body: JSON.stringify({ plan_code: planCode }),
        }
      );
      window.open(res.checkout_url, '_blank');
      setNotice({
        type: 'ok',
        text: 'Перейдіть на сторінку еквайрингу для завершення оплати абонемента.',
      });
    } catch (err: any) {
      setNotice({ type: 'err', text: err.message });
    }
  };

  const freeCount = slots.filter((s) => s.status === 0).length;
  const availableFloors = Array.from(new Set(slots.map((s) => s.floor))).sort((a, b) => a - b);
  const visibleSlots =
    selectedFloor === 'all' ? slots : slots.filter((s) => s.floor === selectedFloor);

  const sortedReservations = [...reservations].sort((a, b) => {
    if (reservationSort === 'active_first') {
      const aActive = a.status === 'active' ? 0 : 1;
      const bActive = b.status === 'active' ? 0 : 1;
      if (aActive !== bActive) return aActive - bActive;
      return new Date(b.start_time).getTime() - new Date(a.start_time).getTime();
    }
    if (reservationSort === 'oldest') {
      return new Date(a.start_time).getTime() - new Date(b.start_time).getTime();
    }
    return new Date(b.start_time).getTime() - new Date(a.start_time).getTime();
  });

  const isDense = visibleSlots.length > 24;
  const isCompact = visibleSlots.length > 12 && !isDense;

  const slotGridClass = isDense
    ? 'grid-cols-4 sm:grid-cols-6 md:grid-cols-8 lg:grid-cols-10 gap-1.5'
    : isCompact
    ? 'grid-cols-3 sm:grid-cols-5 md:grid-cols-6 gap-2'
    : 'grid-cols-2 sm:grid-cols-4 gap-3';

  const slotCardSizeClass = isDense
    ? 'p-2 rounded-lg border min-h-[58px]'
    : isCompact
    ? 'p-2.5 rounded-xl border-2 min-h-[72px]'
    : 'p-4 rounded-xl border-2 min-h-[96px]';

  const renderSlotMeta = (status: number) => {
    const iconSize = isDense
      ? 'w-3 h-3 shrink-0'
      : isCompact
      ? 'w-3.5 h-3.5 shrink-0'
      : 'w-4 h-4 shrink-0';
    switch (status) {
      case 0:
        return {
          style: 'bg-emerald-50 border-emerald-400 text-emerald-900 hover:bg-emerald-100 cursor-pointer',
          badge: 'Вільне',
          icon: <CheckCircle2 className={`${iconSize} text-emerald-600`} />,
        };
      case 1:
        return {
          style: 'bg-amber-50 border-amber-400 text-amber-900 cursor-not-allowed',
          badge: 'Бронь',
          icon: <Clock className={`${iconSize} text-amber-600`} />,
        };
      case 2:
        return {
          style: 'bg-rose-50 border-rose-400 text-rose-900 cursor-not-allowed',
          badge: 'Зайнято',
          icon: <Car className={`${iconSize} text-rose-600`} />,
        };
      default:
        return {
          style: 'bg-slate-100 border-slate-300 text-slate-500 cursor-not-allowed',
          badge: 'Ремонт',
          icon: <Wrench className={`${iconSize} text-slate-500`} />,
        };
    }
  };

  return (
    <div className="space-y-6">
      {notice && (
        <div
          className={`p-3.5 rounded-xl border text-sm flex items-center justify-between ${
            notice.type === 'ok'
              ? 'bg-emerald-50 border-emerald-200 text-emerald-800'
              : 'bg-red-50 border-red-200 text-red-700'
          }`}
        >
          <span>{notice.text}</span>
          <button onClick={() => setNotice(null)} className="font-bold ml-4">
            ×
          </button>
        </div>
      )}

      {/* Верхня панель зведення */}
      <div className="grid grid-cols-1 sm:grid-cols-3 gap-4">
        <div className="bg-white p-4 rounded-2xl border border-slate-200 shadow-sm">
          <div className="text-xs font-medium text-slate-500 uppercase">Вільні місця (паркінг)</div>
          <div className="text-2xl font-bold text-emerald-600 mt-1">
            {freeCount} <span className="text-sm font-normal text-slate-400">/ {slots.length}</span>
          </div>
        </div>
        <div className="bg-white p-4 rounded-2xl border border-slate-200 shadow-sm">
          <div className="text-xs font-medium text-slate-500 uppercase">Активні бронювання</div>
          <div className="text-2xl font-bold text-blue-600 mt-1">
            {reservations.filter((r) => r.status === 'active').length}
          </div>
        </div>
        <div className="bg-white p-4 rounded-2xl border border-slate-200 shadow-sm">
          <div className="text-xs font-medium text-slate-500 uppercase">Статус абонемента</div>
          <div className="text-sm font-semibold text-slate-800 mt-2">
            {subscribed.length > 0 && new Date(subscribed[0].valid_until) > new Date()
              ? `${subscribed[0].plan_name} (до ${new Date(subscribed[0].valid_until).toLocaleDateString('uk-UA')})`
              : 'Активний абонемент відсутній'}
          </div>
        </div>
      </div>

      {/* Інтерактивна карта паркувальних місць із прокруткою */}
      <div className="bg-white p-5 rounded-2xl border border-slate-200 shadow-sm">
        <div className="flex flex-wrap items-center justify-between gap-3 mb-4">
          <div>
            <h2 className="text-lg font-bold text-slate-900">
              Карта паркувальних місць ({visibleSlots.length})
            </h2>
            <p className="text-xs text-slate-500">Натисніть на вільне місце, щоб оформити бронювання</p>
          </div>
          <div className="flex items-center gap-2">
            <select
              value={selectedFloor}
              onChange={(e) =>
                setSelectedFloor(e.target.value === 'all' ? 'all' : Number(e.target.value))
              }
              className="text-sm border border-slate-300 rounded-xl px-3 py-1.5 bg-white"
            >
              <option value="all">Усі поверхи</option>
              {availableFloors.map((floor) => (
                <option key={floor} value={floor}>
                  Поверх {floor}
                </option>
              ))}
            </select>
            <button
              onClick={() => {
                loadAllData();
                onLotsChanged?.();
              }}
              title="Оновити карту"
              className="p-2 rounded-xl border border-slate-300 hover:bg-slate-50"
            >
              <RefreshCw className="w-4 h-4 text-slate-600" />
            </button>
          </div>
        </div>

        <div className="max-h-[420px] overflow-y-auto pr-1">
          <div className={`grid ${slotGridClass}`}>
            {visibleSlots.map((slot) => {
              const meta = renderSlotMeta(slot.status);
              return (
                <button
                  key={slot.id}
                  type="button"
                  disabled={slot.status !== 0}
                  onClick={() => {
                    if (vehicles.length === 0) {
                      setNotice({
                        type: 'err',
                        text: 'Спочатку додайте автомобіль у блоці «Мої транспортні засоби» нижче.',
                      });
                      return;
                    }
                    setBookingSlot(slot);
                  }}
                  className={`${slotCardSizeClass} text-left transition flex flex-col justify-between ${meta.style}`}
                >
                  <div className="flex items-center justify-between w-full gap-1">
                    <span
                      className={`font-extrabold leading-tight ${
                        isDense ? 'text-sm' : isCompact ? 'text-base' : 'text-lg'
                      }`}
                    >
                      {slot.label}
                    </span>
                    {meta.icon}
                  </div>
                  <div
                    className={`flex items-center justify-between font-semibold ${
                      isDense
                        ? 'mt-1 text-[10px]'
                        : isCompact
                        ? 'mt-1.5 text-[11px]'
                        : 'mt-2 text-xs'
                    }`}
                  >
                    <span className="truncate">{meta.badge}</span>
                    {!isDense && <span className="opacity-75 shrink-0">Пов. {slot.floor}</span>}
                  </div>
                </button>
              );
            })}
          </div>
        </div>
      </div>

      {/* Модальне вікно створення бронювання */}
      {bookingSlot && (
        <div className="fixed inset-0 bg-black/50 flex items-center justify-center p-4 z-50">
          <div className="bg-white rounded-2xl max-w-md w-full p-6 shadow-xl">
            <h3 className="text-lg font-bold text-slate-900 mb-1">
              Бронювання місця {bookingSlot.label}
            </h3>
            <p className="text-xs text-slate-500 mb-4">
              Поверх {bookingSlot.floor}, зона {bookingSlot.zone}
            </p>

            <form onSubmit={handleCreateReservation} className="space-y-4">
              <div>
                <label className="block text-sm font-medium text-slate-700 mb-1">Автомобіль</label>
                <select
                  value={selectedVehicleId}
                  onChange={(e) => setSelectedVehicleId(Number(e.target.value))}
                  className="w-full border border-slate-300 rounded-xl px-3 py-2"
                >
                  {vehicles.map((v) => (
                    <option key={v.id} value={v.id}>
                      {v.plate_number} — {v.brand} {v.model}
                    </option>
                  ))}
                </select>
              </div>

              <div>
                <label className="block text-sm font-medium text-slate-700 mb-1">Тариф</label>
                <select
                  value={selectedTariffId}
                  onChange={(e) => setSelectedTariffId(Number(e.target.value))}
                  className="w-full border border-slate-300 rounded-xl px-3 py-2"
                >
                  {tariffs.map((t) => (
                    <option key={t.id} value={t.id}>
                      {t.name} ({t.price_per_hour} ₴/год)
                    </option>
                  ))}
                </select>
              </div>

              <div className="grid grid-cols-2 gap-3">
                <div>
                  <label className="block text-sm font-medium text-slate-700 mb-1">Час заїзду</label>
                  <input
                    type="datetime-local"
                    required
                    value={startTime}
                    onChange={(e) => setStartTime(e.target.value)}
                    className="w-full border border-slate-300 rounded-xl px-3 py-2 text-sm"
                  />
                </div>
                <div>
                  <label className="block text-sm font-medium text-slate-700 mb-1">
                    Тривалість (год)
                  </label>
                  <input
                    type="number"
                    min={1}
                    max={24}
                    required
                    value={durationHours}
                    onChange={(e) => setDurationHours(Number(e.target.value))}
                    className="w-full border border-slate-300 rounded-xl px-3 py-2 text-sm"
                  />
                </div>
              </div>

              {(() => {
                const activeSub = subscribed.find(
                  (s) => new Date(s.valid_until) > new Date()
                );
                const activeTariff =
                  tariffs.find((t) => t.id === selectedTariffId) || tariffs[0];
                const totalCost = activeTariff
                  ? activeTariff.price_per_hour * durationHours
                  : 0;

                return (
                  <>
                    {activeSub ? (
                      <div className="p-3 rounded-xl bg-emerald-50 border border-emerald-200 flex items-center justify-between text-sm">
                        <span className="text-emerald-900 font-medium">
                          Абонемент «{activeSub.plan_name}»:
                        </span>
                        <span className="text-base font-bold text-emerald-700">
                          0.00 ₴ (Безкоштовно)
                        </span>
                      </div>
                    ) : (
                      <div className="p-3 rounded-xl bg-blue-50 border border-blue-200 flex items-center justify-between text-sm">
                        <span className="text-slate-700 font-medium">
                          До сплати за бронювання:
                        </span>
                        <span className="text-base font-bold text-blue-700">
                          {totalCost.toFixed(2)} ₴
                        </span>
                      </div>
                    )}

                    <div className="flex gap-3 pt-2">
                      <button
                        type="button"
                        onClick={() => setBookingSlot(null)}
                        className="flex-1 py-2 border border-slate-300 rounded-xl font-medium text-slate-700"
                      >
                        Скасувати
                      </button>
                      <button
                        type="submit"
                        disabled={loading}
                        className="flex-1 py-2 bg-blue-600 hover:bg-blue-700 text-white rounded-xl font-semibold"
                      >
                        {loading
                          ? activeSub
                            ? 'Бронювання...'
                            : 'Перехід до оплати...'
                          : activeSub
                          ? 'Забронювати безкоштовно'
                          : 'Оплатити та забронювати'}
                      </button>
                    </div>
                  </>
                );
              })()}
            </form>
          </div>
        </div>
      )}

      {/* Паркувальні сесії (оплата лише на терміналі при виїзді) */}
      <div className="bg-white p-5 rounded-2xl border border-slate-200 shadow-sm">
        <h2 className="text-lg font-bold text-slate-900 mb-3 flex items-center gap-2">
          <CreditCard className="w-5 h-5 text-blue-600" /> Мої паркувальні сесії ({sessions.length})
        </h2>
        {sessions.length === 0 ? (
          <p className="text-sm text-slate-500">У вас ще немає зафіксованих паркувальних сесій.</p>
        ) : (
          <div className="max-h-[340px] overflow-y-auto pr-1 space-y-3">
            {sessions.map((s) => (
              <div
                key={s.id}
                className="p-4 rounded-xl border border-slate-200 flex flex-wrap items-center justify-between gap-4"
              >
                <div>
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="font-bold text-slate-900">{s.plate_number}</span>
                    <span className="text-xs px-2 py-0.5 rounded-full bg-slate-100 text-slate-700">
                      Місце {s.slot_label}
                    </span>
                    {!s.exit_time && (
                      <span className="text-xs px-2 py-0.5 rounded-full bg-blue-100 text-blue-700 font-medium">
                        Активна сесія
                      </span>
                    )}
                  </div>
                  {s.parking_lot_address && (
                    <div className="text-xs text-slate-600 flex items-center gap-1 mt-1">
                      <MapPin className="w-3 h-3 text-slate-400 shrink-0" />
                      <span>{s.parking_lot_address}</span>
                    </div>
                  )}
                  <div className="text-xs text-slate-500 mt-1">
                    Тариф: {s.tariff_name} • Тривалість: {s.duration_minutes} хв • В’їзд:{' '}
                    {new Date(s.entry_time).toLocaleString('uk-UA')}
                  </div>
                </div>

                <div className="text-right">
                  <div className="text-base font-bold text-slate-900">
                    {s.calculated_amount.toFixed(2)} ₴
                  </div>
                  <div
                    className={`text-xs font-medium ${
                      s.is_paid ? 'text-emerald-600' : 'text-amber-600'
                    }`}
                  >
                    {s.is_paid ? 'Оплачено' : 'Оплата при виїзді'}
                  </div>
                </div>
              </div>
            ))}
          </div>
        )}
      </div>

      {/* Бронювання з QR-кодами та вибором порядку сортування */}
      <div className="bg-white p-5 rounded-2xl border border-slate-200 shadow-sm">
        <div className="flex flex-wrap items-center justify-between gap-2 mb-3">
          <h2 className="text-lg font-bold text-slate-900 flex items-center gap-2">
            <CalendarClock className="w-5 h-5 text-blue-600" /> Мої бронювання та QR-перепустки (
            {reservations.length})
          </h2>
          {reservations.length > 0 && (
            <select
              value={reservationSort}
              onChange={(e) => setReservationSort(e.target.value as ReservationSortMode)}
              className="text-xs sm:text-sm border border-slate-300 rounded-xl px-3 py-1.5 bg-white text-slate-700"
            >
              <option value="active_first">Спочатку активні</option>
              <option value="newest">Спочатку новіші</option>
              <option value="oldest">Спочатку старіші</option>
            </select>
          )}
        </div>

        {reservations.length === 0 ? (
          <p className="text-sm text-slate-500">Бронювань поки немає.</p>
        ) : (
          <div className="max-h-[360px] overflow-y-auto pr-1 grid grid-cols-1 md:grid-cols-2 gap-4">
            {sortedReservations.map((r) => (
              <div
                key={r.id}
                className="p-4 rounded-xl border border-slate-200 flex items-center justify-between gap-4"
              >
                <div className="space-y-1">
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="font-bold text-slate-900">Місце {r.slot_label}</span>
                    <span className="text-xs font-mono bg-slate-100 px-2 py-0.5 rounded">
                      {r.plate_number}
                    </span>
                    <span
                      className={`text-xs px-2 py-0.5 rounded-full font-medium ${
                        r.status === 'active'
                          ? 'bg-emerald-100 text-emerald-700'
                          : 'bg-slate-100 text-slate-600'
                      }`}
                    >
                      {r.status}
                    </span>
                  </div>
                  {r.parking_lot_address && (
                    <div className="text-xs text-slate-600 flex items-center gap-1">
                      <MapPin className="w-3 h-3 text-slate-400 shrink-0" />
                      <span>{r.parking_lot_address}</span>
                    </div>
                  )}
                  <div className="text-xs text-slate-500">Тариф: {r.tariff_name}</div>
                  <div className="text-xs text-slate-500">
                    {new Date(r.start_time).toLocaleString('uk-UA')} —{' '}
                    {new Date(r.end_time).toLocaleTimeString('uk-UA')}
                  </div>
                  <div className="text-[11px] font-mono text-slate-400 break-all">
                    {r.qr_code_data}
                  </div>
                  {r.status === 'active' && (
                    <button
                      onClick={() => handleCancelReservation(r.id)}
                      className="mt-2 inline-flex items-center gap-1 text-xs text-red-600 hover:underline"
                    >
                      <XCircle className="w-3.5 h-3.5" /> Скасувати бронювання
                    </button>
                  )}
                </div>

                {r.status === 'active' && (
                  <div className="p-2 bg-white border border-slate-200 rounded-xl shrink-0">
                    <QRCodeSVG value={r.qr_code_data} size={88} />
                  </div>
                )}
              </div>
            ))}
          </div>
        )}
      </div>

      {/* Автомобілі та спільні абонементи */}
      <div className="grid grid-cols-1 lg:grid-cols-2 gap-6">
        <div className="bg-white p-5 rounded-2xl border border-slate-200 shadow-sm">
          <h2 className="text-lg font-bold text-slate-900 mb-3 flex items-center gap-2">
            <Car className="w-5 h-5 text-blue-600" /> Мої транспортні засоби
          </h2>
          <div className="max-h-[220px] overflow-y-auto pr-1 space-y-2 mb-4">
            {vehicles.map((v) => (
              <div
                key={v.id}
                className="flex items-center justify-between p-3 rounded-xl bg-slate-50 border border-slate-200"
              >
                <div>
                  <span className="font-mono font-bold text-slate-900 mr-2">{v.plate_number}</span>
                  <span className="text-sm text-slate-600">
                    {v.brand} {v.model}
                  </span>
                </div>
                <button
                  onClick={() => handleDeleteVehicle(v.id)}
                  className="text-slate-400 hover:text-red-600 p-1"
                  title="Видалити авто"
                >
                  <Trash2 className="w-4 h-4" />
                </button>
              </div>
            ))}
          </div>

          <form onSubmit={handleAddVehicle} className="space-y-2.5 pt-3 border-t">
            <div className="flex gap-2">
              <input
                type="text"
                required
                placeholder="Держномер (AA1234BB)"
                value={plate}
                onChange={(e) => setPlate(e.target.value)}
                className="flex-1 border border-slate-300 rounded-xl px-3 py-2 text-sm uppercase font-mono"
              />
              <button
                type="button"
                disabled={lookingUpPlate || plate.trim().length < 3}
                onClick={handleLookupPlate}
                className="px-3 py-2 bg-blue-50 hover:bg-blue-100 text-blue-700 text-xs font-semibold rounded-xl flex items-center gap-1.5 transition disabled:opacity-50"
              >
                <Search className="w-3.5 h-3.5" />
                {lookingUpPlate ? 'Пошук...' : 'Знайти в реєстрі'}
              </button>
            </div>

            <div className="grid grid-cols-3 gap-2">
              <input
                type="text"
                placeholder="Марка (авто)"
                value={brand}
                onChange={(e) => setBrand(e.target.value)}
                className="border border-slate-300 rounded-xl px-3 py-2 text-sm"
              />
              <input
                type="text"
                placeholder="Модель (авто)"
                value={model}
                onChange={(e) => setModel(e.target.value)}
                className="border border-slate-300 rounded-xl px-3 py-2 text-sm"
              />
              <select
                value={carType}
                onChange={(e) => setCarType(e.target.value)}
                className="border border-slate-300 rounded-xl px-2.5 py-2 text-sm"
              >
                <option value="sedan">Седан</option>
                <option value="suv">Кросовер / SUV</option>
                <option value="electric">Електромобіль</option>
              </select>
            </div>

            <button
              type="submit"
              disabled={lookingUpPlate}
              className="w-full py-2 bg-slate-900 hover:bg-slate-800 text-white text-sm font-semibold rounded-xl flex items-center justify-center gap-1 disabled:opacity-50"
            >
              <Plus className="w-4 h-4" />
              {lookingUpPlate ? 'Отримання даних...' : 'Додати автомобіль'}
            </button>
          </form>
        </div>

        <div className="bg-white p-5 rounded-2xl border border-slate-200 shadow-sm">
          <h2 className="text-lg font-bold text-slate-900 mb-3 flex items-center gap-2">
            <ShieldCheck className="w-5 h-5 text-blue-600" /> Абонементи мережі паркінгів
          </h2>
          <div className="max-h-[300px] overflow-y-auto pr-1 space-y-3">
            {plans.map((p) => (
              <div
                key={p.id}
                className="p-4 rounded-xl border border-slate-200 flex items-center justify-between"
              >
                <div>
                  <div className="font-bold text-slate-900">{p.name}</div>
                  <div className="text-xs text-slate-500">Термін дії: {p.days} днів</div>
                </div>
                <button
                  onClick={() => handleBuySubscription(p.code)}
                  className="px-4 py-2 bg-blue-600 hover:bg-blue-700 text-white text-sm font-semibold rounded-xl"
                >
                  Оформити за {p.price} ₴
                </button>
              </div>
            ))}
          </div>
        </div>
      </div>
    </div>
  );
};