import React, { useState } from 'react';
import {
  AlertTriangle,
  ArrowDownLeft,
  ArrowUpRight,
  CheckCircle2,
  CreditCard,
  MapPin,
  QrCode,
  ScanLine,
} from 'lucide-react';
import { apiRequest } from '../api';

interface GateResponse {
  action: string;
  session_id?: number | null;
  amount_due?: number;
  message: string;
}

interface GateSimulatorViewProps {
  selectedLotId: number | null;
  selectedLotAddress?: string;
  onLotsChanged?: () => void;
}

export const GateSimulatorView: React.FC<GateSimulatorViewProps> = ({
  selectedLotId,
  selectedLotAddress,
  onLotsChanged,
}) => {
  const [entryPlate, setEntryPlate] = useState('AA4589KB');
  const [qrCode, setQrCode] = useState('');
  const [exitPlate, setExitPlate] = useState('AA4589KB');

  const [gateLog, setGateLog] = useState<GateResponse | null>(null);
  const [gateError, setGateError] = useState<string | null>(null);
  const [payingTerminal, setPayingTerminal] = useState(false);

  const handleEntryPlate = async (e: React.FormEvent) => {
    e.preventDefault();
    setGateError(null);
    try {
      const res = await apiRequest<GateResponse>('/api/gate/entry', {
        method: 'POST',
        body: JSON.stringify({
          plate_number: entryPlate,
          parking_lot_id: selectedLotId,
        }),
      });
      setGateLog(res);
      onLotsChanged?.();
    } catch (err: any) {
      setGateError(err.message);
      setGateLog(null);
    }
  };

  const handleEntryQr = async (e: React.FormEvent) => {
    e.preventDefault();
    setGateError(null);
    try {
      const res = await apiRequest<GateResponse>('/api/gate/entry-qr', {
        method: 'POST',
        body: JSON.stringify({
          qr_code_data: qrCode,
          parking_lot_id: selectedLotId,
        }),
      });
      setGateLog(res);
      onLotsChanged?.();
    } catch (err: any) {
      setGateError(err.message);
      setGateLog(null);
    }
  };

  const handleExitPlate = async (e: React.FormEvent) => {
    e.preventDefault();
    setGateError(null);
    try {
      const res = await apiRequest<GateResponse>('/api/gate/exit', {
        method: 'POST',
        body: JSON.stringify({
          plate_number: exitPlate,
          parking_lot_id: selectedLotId,
        }),
      });
      setGateLog(res);
      onLotsChanged?.();
    } catch (err: any) {
      setGateError(err.message);
      setGateLog(null);
    }
  };

  const handleExitTerminalPay = async () => {
    if (!gateLog?.session_id) return;
    setPayingTerminal(true);
    setGateError(null);
    try {
      const res = await apiRequest<GateResponse>('/api/gate/exit-terminal/pay', {
        method: 'POST',
        body: JSON.stringify({
          session_id: gateLog.session_id,
          method: 'exit_terminal_nfc',
        }),
      });
      setGateLog(res);
      onLotsChanged?.();
    } catch (err: any) {
      setGateError(err.message);
    } finally {
      setPayingTerminal(false);
    }
  };

  const isBlocked = gateLog?.action === 'BLOCK_EXIT_PAYMENT_REQUIRED';

  return (
    <div className="space-y-6">
      <div className="bg-slate-900 text-white p-5 rounded-2xl flex flex-wrap items-center justify-between gap-3">
        <div>
          <h2 className="text-lg font-bold flex items-center gap-2">
            <ScanLine className="w-5 h-5 text-emerald-400" /> Емулятор терміналу КПП (ANPR + Шлагбаум)
          </h2>
          <p className="text-xs text-slate-300 mt-1">
            Моделює роботу камер розпізнавання номерів, сканера QR-кодів, POS-терміналу виїзду та шлагбаумів
          </p>
        </div>
        {selectedLotAddress && (
          <div className="px-3 py-1.5 rounded-xl bg-slate-800 border border-slate-700 text-xs text-slate-200 flex items-center gap-1.5">
            <MapPin className="w-3.5 h-3.5 text-emerald-400 shrink-0" />
            <span>{selectedLotAddress}</span>
          </div>
        )}
      </div>

      <div className="grid grid-cols-1 md:grid-cols-2 gap-6">
        {/* В'їзний термінал */}
        <div className="bg-white p-5 rounded-2xl border border-slate-200 shadow-sm space-y-4">
          <h3 className="font-bold text-slate-900 flex items-center gap-2">
            <ArrowDownLeft className="w-5 h-5 text-emerald-600" /> В'їзд на паркінг
          </h3>

          <form onSubmit={handleEntryPlate} className="space-y-2">
            <label className="block text-xs font-medium text-slate-600">
              Камера ANPR-Entry-01 (Номерний знак)
            </label>
            <div className="flex gap-2">
              <input
                type="text"
                required
                value={entryPlate}
                onChange={(e) => setEntryPlate(e.target.value)}
                placeholder="AA4589KB"
                className="flex-1 border border-slate-300 rounded-xl px-3 py-2 font-mono uppercase"
              />
              <button
                type="submit"
                className="px-4 py-2 bg-emerald-600 hover:bg-emerald-700 text-white font-semibold rounded-xl text-sm"
              >
                Сканувати в'їзд
              </button>
            </div>
          </form>

          <form onSubmit={handleEntryQr} className="space-y-2 pt-3 border-t">
            <label className="block text-xs font-medium text-slate-600 flex items-center gap-1">
              <QrCode className="w-3.5 h-3.5" /> Резервний сканер QR-коду бронювання
            </label>
            <div className="flex gap-2">
              <input
                type="text"
                required
                value={qrCode}
                onChange={(e) => setQrCode(e.target.value)}
                placeholder="PARK-RES-1-USER-2-SLOT-A1"
                className="flex-1 border border-slate-300 rounded-xl px-3 py-2 text-xs font-mono"
              />
              <button
                type="submit"
                className="px-4 py-2 bg-blue-600 hover:bg-blue-700 text-white font-semibold rounded-xl text-sm"
              >
                Перевірити QR
              </button>
            </div>
          </form>
        </div>

        {/* Виїзний термінал */}
        <div className="bg-white p-5 rounded-2xl border border-slate-200 shadow-sm space-y-4">
          <h3 className="font-bold text-slate-900 flex items-center gap-2">
            <ArrowUpRight className="w-5 h-5 text-blue-600" /> Виїзд із паркінгу
          </h3>

          <form onSubmit={handleExitPlate} className="space-y-2">
            <label className="block text-xs font-medium text-slate-600">
              Камера ANPR-Exit-01 (Номерний знак)
            </label>
            <div className="flex gap-2">
              <input
                type="text"
                required
                value={exitPlate}
                onChange={(e) => setExitPlate(e.target.value)}
                placeholder="AA4589KB"
                className="flex-1 border border-slate-300 rounded-xl px-3 py-2 font-mono uppercase"
              />
              <button
                type="submit"
                className="px-4 py-2 bg-slate-900 hover:bg-slate-800 text-white font-semibold rounded-xl text-sm"
              >
                Сканувати виїзд
              </button>
            </div>
          </form>
        </div>
      </div>

      {/* Сповіщення про результат роботи КПП */}
      {gateError && (
        <div className="p-4 rounded-2xl bg-red-50 border-2 border-red-400 text-red-900 font-medium flex items-center gap-3">
          <AlertTriangle className="w-5 h-5 text-red-600 shrink-0" />
          <span>{gateError}</span>
        </div>
      )}

      {gateLog && (
        <div
          className={`p-5 rounded-2xl border-2 flex flex-wrap items-center justify-between gap-4 ${
            isBlocked
              ? 'bg-amber-50 border-amber-400 text-amber-950'
              : 'bg-emerald-50 border-emerald-400 text-emerald-950'
          }`}
        >
          <div className="flex items-center gap-3">
            {isBlocked ? (
              <AlertTriangle className="w-6 h-6 text-amber-600 shrink-0" />
            ) : (
              <CheckCircle2 className="w-6 h-6 text-emerald-600 shrink-0" />
            )}
            <div className="text-base font-bold">{gateLog.message}</div>
          </div>

          {isBlocked && gateLog.session_id && (
            <button
              type="button"
              disabled={payingTerminal}
              onClick={handleExitTerminalPay}
              className="px-4 py-2.5 bg-emerald-600 hover:bg-emerald-700 text-white text-sm font-semibold rounded-xl flex items-center gap-2 shadow-sm transition disabled:opacity-50"
            >
              <CreditCard className="w-4 h-4" />
              {payingTerminal
                ? 'Обробка оплати...'
                : `Оплатити на терміналі виїзду (${gateLog.amount_due?.toFixed(2)} ₴)`}
            </button>
          )}
        </div>
      )}
    </div>
  );
};