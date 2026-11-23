import React, { useCallback, useEffect, useRef, useState } from 'react';
import {
  Activity,
  AlertTriangle,
  CalendarClock,
  Car,
  Check,
  CheckCircle2,
  Clock,
  DollarSign,
  Download,
  MoreVertical,
  Pencil,
  Plus,
  RefreshCw,
  Trash2,
  Wrench,
  X,
} from 'lucide-react';
import {
  ActiveReservationAdminItem,
  ActiveSessionAdminItem,
  AdminStats,
  apiRequest,
  DeviceEvent,
  downloadApiFile,
  Slot,
  Tariff,
} from '../api';

const SLOT_STATUS_OPTIONS = [
  { value: 0, label: 'Вільне', dot: 'bg-emerald-500' },
  { value: 1, label: 'Заброньоване', dot: 'bg-amber-500' },
  { value: 2, label: 'Зайняте', dot: 'bg-rose-500' },
  { value: 3, label: 'Ремонт / Недоступне', dot: 'bg-slate-500' },
];

interface ContextMenuState {
  slot: Slot;
  top: number;
  left: number;
}

interface AdminViewProps {
  selectedLotId: number | null;
  onLotsChanged?: () => void;
}

export const AdminView: React.FC<AdminViewProps> = ({ selectedLotId, onLotsChanged }) => {
  const [stats, setStats] = useState<AdminStats | null>(null);
  const [slots, setSlots] = useState<Slot[]>([]);
  const [tariffs, setTariffs] = useState<Tariff[]>([]);
  const [activeSessions, setActiveSessions] = useState<ActiveSessionAdminItem[]>([]);
  const [activeReservations, setActiveReservations] = useState<ActiveReservationAdminItem[]>([]);

  // Журнал подій та його фільтри
  const [logs, setLogs] = useState<DeviceEvent[]>([]);
  const [onlyErrorLogs, setOnlyErrorLogs] = useState(false);
  const [allLotsLogs, setAllLotsLogs] = useState(false);
  const [exportingLogs, setExportingLogs] = useState(false);

  // Додавання нового тарифу
  const [newTariffName, setNewTariffName] = useState('');
  const [newTariffPrice, setNewTariffPrice] = useState('');

  // Редагування існуючого тарифу
  const [editingTariffId, setEditingTariffId] = useState<number | null>(null);
  const [editTariffName, setEditTariffName] = useState('');
  const [editTariffPrice, setEditTariffPrice] = useState('');

  // Плаваюче контекстне меню паркомісця
  const [contextMenu, setContextMenu] = useState<ContextMenuState | null>(null);
  const menuRef = useRef<HTMLDivElement | null>(null);

  const [message, setMessage] = useState<string | null>(null);

  const loadAdminData = useCallback(async () => {
    try {
      const lotQuery = selectedLotId !== null ? `?parking_lot_id=${selectedLotId}` : '';

      const logParams = new URLSearchParams({ limit: '100' });
      if (!allLotsLogs && selectedLotId !== null) {
        logParams.set('parking_lot_id', String(selectedLotId));
      }
      if (onlyErrorLogs) {
        logParams.set('only_errors', 'true');
      }

      const [statsData, slotsData, tariffsData, sessionsData, reservationsData, logsData] =
        await Promise.all([
          apiRequest<AdminStats>(`/api/admin/stats${lotQuery}`),
          apiRequest<Slot[]>(`/api/parking/slots${lotQuery}`),
          apiRequest<Tariff[]>('/api/parking/tariffs'),
          apiRequest<ActiveSessionAdminItem[]>(`/api/admin/sessions/active${lotQuery}`),
          apiRequest<ActiveReservationAdminItem[]>(`/api/admin/reservations/active${lotQuery}`),
          apiRequest<DeviceEvent[]>(`/api/admin/logs?${logParams.toString()}`),
        ]);
      setStats(statsData);
      setSlots(slotsData);
      setTariffs(tariffsData);
      setActiveSessions(sessionsData);
      setActiveReservations(reservationsData);
      setLogs(logsData);
    } catch (err: any) {
      setMessage(err.message);
    }
  }, [selectedLotId, allLotsLogs, onlyErrorLogs]);

  useEffect(() => {
    setContextMenu(null);
    loadAdminData();
    const timer = setInterval(loadAdminData, 10000);
    return () => clearInterval(timer);
  }, [loadAdminData]);

  useEffect(() => {
    if (!contextMenu) return;

    const handleClickOutside = (event: MouseEvent) => {
      if (menuRef.current && !menuRef.current.contains(event.target as Node)) {
        setContextMenu(null);
      }
    };

    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        setContextMenu(null);
      }
    };

    document.addEventListener('mousedown', handleClickOutside);
    document.addEventListener('keydown', handleKeyDown);
    return () => {
      document.removeEventListener('mousedown', handleClickOutside);
      document.removeEventListener('keydown', handleKeyDown);
    };
  }, [contextMenu]);

  const openSlotMenu = (slot: Slot, targetEl: HTMLElement) => {
    if (contextMenu?.slot.id === slot.id) {
      setContextMenu(null);
      return;
    }

    const rect = targetEl.getBoundingClientRect();
    const menuWidth = 208;
    const menuHeight = 185;

    const left = Math.min(Math.max(8, rect.left), window.innerWidth - menuWidth - 12);
    const top =
      rect.bottom + menuHeight > window.innerHeight
        ? Math.max(8, rect.top - menuHeight - 6)
        : rect.bottom + 6;

    setContextMenu({ slot, top, left });
  };

  const handleSetSlotStatus = async (slot: Slot, nextStatus: number) => {
    setContextMenu(null);
    if (slot.status === nextStatus) return;

    try {
      await apiRequest(`/api/admin/slots/${slot.id}/status`, {
        method: 'PATCH',
        body: JSON.stringify({ status: nextStatus }),
      });
      const statusLabel =
        SLOT_STATUS_OPTIONS.find((opt) => opt.value === nextStatus)?.label || nextStatus;
      setMessage(`Статус місця ${slot.label} змінено на «${statusLabel}»`);
      await loadAdminData();
      onLotsChanged?.();
    } catch (err: any) {
      setMessage(err.message);
    }
  };

  const handleCreateTariff = async (e: React.FormEvent) => {
    e.preventDefault();
    try {
      await apiRequest('/api/admin/tariffs', {
        method: 'POST',
        body: JSON.stringify({
          name: newTariffName,
          price_per_hour: parseFloat(newTariffPrice),
        }),
      });
      setNewTariffName('');
      setNewTariffPrice('');
      setMessage('Новий тариф створено');
      await loadAdminData();
    } catch (err: any) {
      setMessage(err.message);
    }
  };

  const startEditingTariff = (tariff: Tariff) => {
    setEditingTariffId(tariff.id);
    setEditTariffName(tariff.name);
    setEditTariffPrice(String(tariff.price_per_hour));
  };

  const cancelEditingTariff = () => {
    setEditingTariffId(null);
    setEditTariffName('');
    setEditTariffPrice('');
  };

  const handleSaveTariff = async (tariffId: number) => {
    const parsedPrice = parseFloat(editTariffPrice);
    if (!editTariffName.trim() || isNaN(parsedPrice) || parsedPrice <= 0) {
      setMessage('Вкажіть коректну назву та додатну ціну тарифу');
      return;
    }

    try {
      await apiRequest(`/api/admin/tariffs/${tariffId}`, {
        method: 'PATCH',
        body: JSON.stringify({
          name: editTariffName.trim(),
          price_per_hour: parsedPrice,
        }),
      });
      setEditingTariffId(null);
      setMessage('Тариф успішно оновлено');
      await loadAdminData();
    } catch (err: any) {
      setMessage(err.message);
    }
  };

  const handleDeleteTariff = async (tariff: Tariff) => {
    if (!window.confirm(`Ви дійсно бажаєте видалити тариф «${tariff.name}»?`)) {
      return;
    }

    try {
      await apiRequest(`/api/admin/tariffs/${tariff.id}`, {
        method: 'DELETE',
      });
      if (editingTariffId === tariff.id) {
        cancelEditingTariff();
      }
      setMessage(`Тариф «${tariff.name}» видалено`);
      await loadAdminData();
    } catch (err: any) {
      setMessage(err.message);
    }
  };

  const handleSimulateFault = async () => {
    try {
      const params = new URLSearchParams({ device_name: 'ANPR-Entry-01' });
      if (selectedLotId !== null) {
        params.set('parking_lot_id', String(selectedLotId));
      }
      await apiRequest(`/api/admin/devices/simulate-fault?${params.toString()}`, {
        method: 'POST',
      });
      setMessage('Зафіксовано тестовий збій обладнання в журналі подій');
      await loadAdminData();
    } catch (err: any) {
      setMessage(err.message);
    }
  };

  const handleExportLogs = async () => {
    setExportingLogs(true);
    try {
      const params = new URLSearchParams();
      if (!allLotsLogs && selectedLotId !== null) {
        params.set('parking_lot_id', String(selectedLotId));
      }
      if (onlyErrorLogs) {
        params.set('only_errors', 'true');
      }
      const query = params.toString() ? `?${params.toString()}` : '';
      const dateTag = new Date().toISOString().slice(0, 10);
      await downloadApiFile(`/api/admin/logs/export${query}`, `parking_logs_${dateTag}.csv`);
    } catch (err: any) {
      setMessage(err.message);
    } finally {
      setExportingLogs(false);
    }
  };

  const isDense = slots.length > 24;
  const isCompact = slots.length > 12 && !isDense;

  const adminSlotGridClass = isDense
    ? 'grid-cols-4 sm:grid-cols-6 gap-1.5'
    : isCompact
    ? 'grid-cols-4 sm:grid-cols-5 gap-2'
    : 'grid-cols-3 sm:grid-cols-4 gap-2.5';

  const adminSlotCardClass = isDense
    ? 'p-1.5 rounded-lg'
    : isCompact
    ? 'p-2 rounded-xl'
    : 'p-3 rounded-xl';

  const getSlotStyle = (status: number) => {
    const iconSize = isDense ? 'w-3 h-3 shrink-0' : 'w-3.5 h-3.5 shrink-0';
    switch (status) {
      case 0:
        return {
          card: 'bg-emerald-50 border-emerald-300 text-emerald-900 hover:border-emerald-500',
          label: 'Вільне',
          icon: <CheckCircle2 className={`${iconSize} text-emerald-600`} />,
        };
      case 1:
        return {
          card: 'bg-amber-50 border-amber-300 text-amber-900 hover:border-amber-500',
          label: 'Бронь',
          icon: <Clock className={`${iconSize} text-amber-600`} />,
        };
      case 2:
        return {
          card: 'bg-rose-50 border-rose-300 text-rose-900 hover:border-rose-500',
          label: 'Зайнято',
          icon: <Car className={`${iconSize} text-rose-600`} />,
        };
      default:
        return {
          card: 'bg-slate-200 border-slate-400 text-slate-700 hover:border-slate-600',
          label: 'Ремонт',
          icon: <Wrench className={`${iconSize} text-slate-600`} />,
        };
    }
  };

  return (
    <div className="space-y-6">
      {message && (
        <div className="p-3 rounded-xl bg-blue-50 border border-blue-200 text-blue-800 text-sm flex justify-between items-center">
          <span>{message}</span>
          <button onClick={() => setMessage(null)} className="font-bold ml-4">
            ×
          </button>
        </div>
      )}

      {/* KPI-віджети */}
      {stats && (
        <div className="grid grid-cols-2 lg:grid-cols-4 gap-4">
          <div className="bg-white p-4 rounded-2xl border border-slate-200 shadow-sm">
            <div className="flex items-center justify-between text-slate-500 text-xs uppercase font-medium">
              <span>Завантаженість</span>
              <Activity className="w-4 h-4 text-blue-600" />
            </div>
            <div className="text-2xl font-bold mt-2">{stats.occupancy_percent}%</div>
            <div className="text-xs text-slate-400">
              {stats.occupied_or_reserved} з {stats.total_slots} місць
            </div>
          </div>

          <div className="bg-white p-4 rounded-2xl border border-slate-200 shadow-sm">
            <div className="flex items-center justify-between text-slate-500 text-xs uppercase font-medium">
              <span>Дохід за сьогодні</span>
              <DollarSign className="w-4 h-4 text-emerald-600" />
            </div>
            <div className="text-2xl font-bold text-emerald-600 mt-2">
              {stats.daily_revenue.toFixed(2)} ₴
            </div>
          </div>

          <div className="bg-white p-4 rounded-2xl border border-slate-200 shadow-sm">
            <div className="text-slate-500 text-xs uppercase font-medium">Активні сесії</div>
            <div className="text-2xl font-bold mt-2">{stats.active_sessions}</div>
          </div>

          <div className="bg-white p-4 rounded-2xl border border-slate-200 shadow-sm">
            <div className="flex items-center justify-between text-slate-500 text-xs uppercase font-medium">
              <span>Інциденти / Збої</span>
              <AlertTriangle className="w-4 h-4 text-amber-500" />
            </div>
            <div className="text-2xl font-bold text-amber-600 mt-2">
              {stats.recent_errors_count}
            </div>
          </div>
        </div>
      )}

      {/* Активні паркувальні сесії */}
      <div className="bg-white p-5 rounded-2xl border border-slate-200 shadow-sm">
        <div className="flex items-center justify-between mb-3">
          <div>
            <h2 className="text-lg font-bold text-slate-900 flex items-center gap-2">
              <Car className="w-5 h-5 text-blue-600" /> Активні паркувальні сесії (
              {activeSessions.length})
            </h2>
            <p className="text-xs text-slate-500">
              Транспортні засоби, що перебувають на території обраного паркінгу в реальному часі
            </p>
          </div>
          <button
            onClick={() => {
              loadAdminData();
              onLotsChanged?.();
            }}
            title="Оновити список сесій"
            className="p-2 border rounded-xl hover:bg-slate-50"
          >
            <RefreshCw className="w-4 h-4" />
          </button>
        </div>

        {activeSessions.length === 0 ? (
          <p className="text-sm text-slate-500 py-3">Наразі на обраному паркінгу немає активних сесій.</p>
        ) : (
          <div className="max-h-[320px] overflow-y-auto overflow-x-auto pr-1">
            <table className="w-full text-left border-collapse text-sm">
              <thead className="sticky top-0 bg-white z-10">
                <tr className="border-b border-slate-200 text-xs uppercase text-slate-500">
                  <th className="py-2.5 px-3">Автомобіль</th>
                  <th className="py-2.5 px-3">Власник</th>
                  <th className="py-2.5 px-3">Місце</th>
                  <th className="py-2.5 px-3">Час в'їзду / Тривалість</th>
                  <th className="py-2.5 px-3">Тариф</th>
                  <th className="py-2.5 px-3 text-right">Нараховано / Статус</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100">
                {activeSessions.map((s) => (
                  <tr key={s.id} className="hover:bg-slate-50">
                    <td className="py-3 px-3">
                      <div className="font-mono font-bold text-slate-900">{s.plate_number}</div>
                      <div className="text-xs text-slate-500">{s.vehicle_info}</div>
                    </td>
                    <td className="py-3 px-3">
                      <span
                        className={`text-xs px-2 py-0.5 rounded-full font-medium ${
                          s.is_guest
                            ? 'bg-amber-100 text-amber-800'
                            : 'bg-slate-100 text-slate-700'
                        }`}
                      >
                        {s.driver_name}
                      </span>
                    </td>
                    <td className="py-3 px-3">
                      <span className="font-bold text-slate-900">{s.slot_label}</span>
                      <span className="text-xs text-slate-400 ml-1">(пов. {s.floor})</span>
                    </td>
                    <td className="py-3 px-3 text-xs text-slate-600">
                      <div>{new Date(s.entry_time).toLocaleString('uk-UA')}</div>
                      <div className="text-slate-400">{s.duration_minutes} хв на паркінгу</div>
                    </td>
                    <td className="py-3 px-3 text-xs text-slate-700">{s.tariff_name}</td>
                    <td className="py-3 px-3 text-right">
                      <div className="font-bold text-slate-900">
                        {s.current_amount.toFixed(2)} ₴
                      </div>
                      <div
                        className={`text-xs font-medium ${
                          s.is_paid ? 'text-emerald-600' : 'text-amber-600'
                        }`}
                      >
                        {s.is_paid ? 'Оплачено' : 'Не оплачено'}
                      </div>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>

      {/* Активні бронювання */}
      <div className="bg-white p-5 rounded-2xl border border-slate-200 shadow-sm">
        <div className="flex items-center justify-between mb-3">
          <div>
            <h2 className="text-lg font-bold text-slate-900 flex items-center gap-2">
              <CalendarClock className="w-5 h-5 text-amber-600" /> Активні бронювання (
              {activeReservations.length})
            </h2>
            <p className="text-xs text-slate-500">
              Зарезервовані водіями паркувальні місця на обраному паркінгу, очікувані до заїзду
            </p>
          </div>
          <button
            onClick={() => {
              loadAdminData();
              onLotsChanged?.();
            }}
            title="Оновити список бронювань"
            className="p-2 border rounded-xl hover:bg-slate-50"
          >
            <RefreshCw className="w-4 h-4" />
          </button>
        </div>

        {activeReservations.length === 0 ? (
          <p className="text-sm text-slate-500 py-3">Активних бронювань наразі немає.</p>
        ) : (
          <div className="max-h-[300px] overflow-y-auto overflow-x-auto pr-1">
            <table className="w-full text-left border-collapse text-sm">
              <thead className="sticky top-0 bg-white z-10">
                <tr className="border-b border-slate-200 text-xs uppercase text-slate-500">
                  <th className="py-2.5 px-3">Автомобіль</th>
                  <th className="py-2.5 px-3">Водій</th>
                  <th className="py-2.5 px-3">Місце</th>
                  <th className="py-2.5 px-3">Час бронювання</th>
                  <th className="py-2.5 px-3">Тариф</th>
                  <th className="py-2.5 px-3 text-right">Статус</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100">
                {activeReservations.map((r) => (
                  <tr key={r.id} className="hover:bg-slate-50">
                    <td className="py-3 px-3">
                      <div className="font-mono font-bold text-slate-900">{r.plate_number}</div>
                      <div className="text-xs text-slate-500">{r.vehicle_info}</div>
                    </td>
                    <td className="py-3 px-3 text-slate-700 font-medium">{r.driver_name}</td>
                    <td className="py-3 px-3">
                      <span className="font-bold text-slate-900">{r.slot_label}</span>
                      <span className="text-xs text-slate-400 ml-1">(пов. {r.floor})</span>
                    </td>
                    <td className="py-3 px-3 text-xs text-slate-600">
                      <div>Початок: {new Date(r.start_time).toLocaleString('uk-UA')}</div>
                      <div className="text-slate-400">
                        Діє до: {new Date(r.end_time).toLocaleString('uk-UA')}
                      </div>
                    </td>
                    <td className="py-3 px-3 text-xs text-slate-700">{r.tariff_name}</td>
                    <td className="py-3 px-3 text-right">
                      <span className="text-xs px-2.5 py-1 rounded-full bg-amber-100 text-amber-800 font-semibold">
                        Активне
                      </span>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>

      <div className="grid grid-cols-1 lg:grid-cols-2 gap-6">
        {/* Керування станом місць із прокруткою та контекстним меню */}
        <div className="bg-white p-5 rounded-2xl border border-slate-200 shadow-sm">
          <div className="flex items-center justify-between mb-3">
            <div>
              <h2 className="text-lg font-bold text-slate-900">
                Керування місцями ({slots.length})
              </h2>
              <p className="text-xs text-slate-500">
                Натисніть або клацніть правою кнопкою миші по місцю, щоб відкрити меню станів
              </p>
            </div>
            <button
              onClick={() => {
                loadAdminData();
                onLotsChanged?.();
              }}
              title="Оновити"
              className="p-2 border rounded-xl hover:bg-slate-50"
            >
              <RefreshCw className="w-4 h-4" />
            </button>
          </div>

          <div
            onScroll={() => {
              if (contextMenu) setContextMenu(null);
            }}
            className="max-h-[380px] overflow-y-auto pr-1"
          >
            <div className={`grid ${adminSlotGridClass}`}>
              {slots.map((s) => {
                const style = getSlotStyle(s.status);
                const isMenuOpen = contextMenu?.slot.id === s.id;

                return (
                  <button
                    key={s.id}
                    type="button"
                    onClick={(e) => openSlotMenu(s, e.currentTarget)}
                    onContextMenu={(e) => {
                      e.preventDefault();
                      openSlotMenu(s, e.currentTarget);
                    }}
                    className={`w-full ${adminSlotCardClass} border text-left transition ${
                      style.card
                    } ${isMenuOpen ? 'ring-2 ring-blue-500' : ''}`}
                  >
                    <div className="flex items-center justify-between gap-1">
                      <span className={`font-bold ${isDense ? 'text-xs' : 'text-sm'}`}>
                        {s.label}
                      </span>
                      <MoreVertical className="w-3.5 h-3.5 opacity-60 shrink-0" />
                    </div>
                    <div
                      className={`flex items-center gap-1 font-medium mt-1 ${
                        isDense ? 'text-[10px]' : 'text-[11px]'
                      }`}
                    >
                      {style.icon}
                      <span className="truncate">{style.label}</span>
                    </div>
                  </button>
                );
              })}
            </div>
          </div>
        </div>

        {/* Спільна тарифна сітка */}
        <div className="bg-white p-5 rounded-2xl border border-slate-200 shadow-sm">
          <h2 className="text-lg font-bold text-slate-900 mb-3">Тарифна сітка (спільна)</h2>
          <div className="max-h-[290px] overflow-y-auto pr-1 space-y-2 mb-4">
            {tariffs.map((t) => {
              const isEditing = editingTariffId === t.id;

              return (
                <div
                  key={t.id}
                  className="p-3 rounded-xl bg-slate-50 border border-slate-200"
                >
                  {isEditing ? (
                    <div className="flex flex-wrap items-center gap-2">
                      <input
                        type="text"
                        value={editTariffName}
                        onChange={(e) => setEditTariffName(e.target.value)}
                        className="flex-1 min-w-[140px] bg-white border border-slate-300 rounded-lg px-2.5 py-1.5 text-sm focus:ring-2 focus:ring-blue-500 focus:outline-none"
                      />
                      <input
                        type="number"
                        step="0.5"
                        min="1"
                        value={editTariffPrice}
                        onChange={(e) => setEditTariffPrice(e.target.value)}
                        className="w-24 bg-white border border-slate-300 rounded-lg px-2.5 py-1.5 text-sm focus:ring-2 focus:ring-blue-500 focus:outline-none"
                      />
                      <div className="flex items-center gap-1">
                        <button
                          type="button"
                          onClick={() => handleSaveTariff(t.id)}
                          title="Зберегти зміни"
                          className="p-1.5 rounded-lg bg-emerald-600 hover:bg-emerald-700 text-white"
                        >
                          <Check className="w-4 h-4" />
                        </button>
                        <button
                          type="button"
                          onClick={cancelEditingTariff}
                          title="Скасувати"
                          className="p-1.5 rounded-lg bg-slate-200 hover:bg-slate-300 text-slate-700"
                        >
                          <X className="w-4 h-4" />
                        </button>
                      </div>
                    </div>
                  ) : (
                    <div className="flex justify-between items-center gap-2">
                      <span className="font-medium text-slate-800">{t.name}</span>
                      <div className="flex items-center gap-2">
                        <span className="font-bold text-blue-600 mr-1">{t.price_per_hour} ₴/год</span>
                        <button
                          type="button"
                          onClick={() => startEditingTariff(t)}
                          title="Редагувати тариф"
                          className="p-1.5 rounded-lg text-slate-500 hover:text-blue-600 hover:bg-white border border-transparent hover:border-slate-200 transition"
                        >
                          <Pencil className="w-4 h-4" />
                        </button>
                        <button
                          type="button"
                          onClick={() => handleDeleteTariff(t)}
                          title="Видалити тариф"
                          className="p-1.5 rounded-lg text-slate-500 hover:text-red-600 hover:bg-white border border-transparent hover:border-slate-200 transition"
                        >
                          <Trash2 className="w-4 h-4" />
                        </button>
                      </div>
                    </div>
                  )}
                </div>
              );
            })}
          </div>

          <form onSubmit={handleCreateTariff} className="flex gap-2 pt-3 border-t">
            <input
              type="text"
              required
              placeholder="Назва тарифу"
              value={newTariffName}
              onChange={(e) => setNewTariffName(e.target.value)}
              className="flex-1 border border-slate-300 rounded-xl px-3 py-2 text-sm"
            />
            <input
              type="number"
              step="0.5"
              min="1"
              required
              placeholder="₴/год"
              value={newTariffPrice}
              onChange={(e) => setNewTariffPrice(e.target.value)}
              className="w-24 border border-slate-300 rounded-xl px-3 py-2 text-sm"
            />
            <button
              type="submit"
              className="px-4 py-2 bg-blue-600 hover:bg-blue-700 text-white rounded-xl text-sm font-semibold flex items-center gap-1"
            >
              <Plus className="w-4 h-4" /> Додати
            </button>
          </form>
        </div>
      </div>

      {/* Постійний журнал подій системи, бронювань, оплат та КПП */}
      <div className="bg-white p-5 rounded-2xl border border-slate-200 shadow-sm">
        <div className="flex flex-wrap items-center justify-between gap-3 mb-3">
          <div>
            <h2 className="text-lg font-bold text-slate-900 flex items-center gap-2">
              <Wrench className="w-5 h-5 text-slate-700" /> Журнал подій системи та КПП ({logs.length})
            </h2>
            <p className="text-xs text-slate-500">
              Зберігається у БД та файлі <code className="font-mono">logs/parking_events.log</code>: бронювання, оплати, сесії, КПП
            </p>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <label className="inline-flex items-center gap-1.5 text-xs text-slate-700 bg-slate-100 px-2.5 py-1.5 rounded-xl cursor-pointer">
              <input
                type="checkbox"
                checked={allLotsLogs}
                onChange={(e) => setAllLotsLogs(e.target.checked)}
                className="rounded"
              />
              Уся мережа
            </label>

            <label className="inline-flex items-center gap-1.5 text-xs text-slate-700 bg-slate-100 px-2.5 py-1.5 rounded-xl cursor-pointer">
              <input
                type="checkbox"
                checked={onlyErrorLogs}
                onChange={(e) => setOnlyErrorLogs(e.target.checked)}
                className="rounded"
              />
              Лише помилки
            </label>

            <button
              onClick={handleExportLogs}
              disabled={exportingLogs}
              className="px-3 py-1.5 bg-slate-900 hover:bg-slate-800 text-white text-xs font-semibold rounded-xl flex items-center gap-1.5 disabled:opacity-50"
            >
              <Download className="w-3.5 h-3.5" />
              {exportingLogs ? 'Експорт...' : 'Експорт у CSV'}
            </button>

            <button
              onClick={handleSimulateFault}
              className="px-3 py-1.5 bg-amber-100 hover:bg-amber-200 text-amber-900 text-xs font-semibold rounded-xl"
            >
              Імітувати збій ANPR
            </button>
          </div>
        </div>

        <div className="space-y-2 max-h-80 overflow-y-auto pr-1">
          {logs.length === 0 ? (
            <p className="text-sm text-slate-500 py-3">За обраними фільтрами подій не знайдено.</p>
          ) : (
            logs.map((ev, idx) => (
              <div
                key={ev.id ?? idx}
                className={`p-3 rounded-xl border text-xs flex flex-wrap justify-between items-start gap-2 ${
                  ev.is_error
                    ? 'bg-red-50 border-red-200 text-red-800'
                    : 'bg-slate-50 border-slate-200 text-slate-700'
                }`}
              >
                <div className="space-y-0.5">
                  <div>
                    <span className="font-bold mr-2">[{ev.device}]</span>
                    <span className="font-mono text-[11px] px-1.5 py-0.5 rounded bg-white/70 border border-black/10 mr-2">
                      {ev.event_type}
                    </span>
                    <span>{ev.message}</span>
                  </div>
                  {ev.parking_lot_address && (
                    <div className="text-[11px] opacity-75">Паркінг: {ev.parking_lot_address}</div>
                  )}
                </div>
                <span className="text-slate-400 font-mono shrink-0">
                  {new Date(ev.timestamp).toLocaleString('uk-UA')}
                </span>
              </div>
            ))
          )}
        </div>
      </div>

      {/* Плаваюче контекстне меню вибору стану місця */}
      {contextMenu && (
        <div
          ref={menuRef}
          style={{ top: contextMenu.top, left: contextMenu.left }}
          className="fixed w-52 bg-white rounded-xl shadow-2xl border border-slate-200 py-1.5 z-50"
        >
          <div className="px-3 py-1 text-[11px] font-semibold text-slate-400 uppercase border-b border-slate-100">
            Стан місця {contextMenu.slot.label}
          </div>
          {SLOT_STATUS_OPTIONS.map((option) => {
            const isCurrent = contextMenu.slot.status === option.value;
            return (
              <button
                key={option.value}
                type="button"
                disabled={isCurrent}
                onClick={() => handleSetSlotStatus(contextMenu.slot, option.value)}
                className={`w-full px-3 py-2 text-left text-xs flex items-center justify-between transition ${
                  isCurrent
                    ? 'bg-slate-50 text-slate-400 cursor-default font-semibold'
                    : 'text-slate-700 hover:bg-blue-50 hover:text-blue-700'
                }`}
              >
                <span className="flex items-center gap-2">
                  <span className={`w-2 h-2 rounded-full ${option.dot}`} />
                  {option.label}
                </span>
                {isCurrent && <Check className="w-3.5 h-3.5 text-slate-400" />}
              </button>
            );
          })}
        </div>
      )}
    </div>
  );
};