import React, { useCallback, useEffect, useState } from 'react';
import { Car, LayoutDashboard, LogOut, MapPin, ScanLine, Shield } from 'lucide-react';
import {
  apiRequest,
  AuthSession,
  getStoredParkingLotId,
  getStoredSession,
  ParkingLot,
  saveStoredParkingLotId,
  saveStoredSession,
} from './api';
import { AdminView } from './components/AdminView';
import { AuthView } from './components/AuthView';
import { DriverView } from './components/DriverView';
import { GateSimulatorView } from './components/GateSimulatorView';

type Tab = 'driver' | 'admin' | 'gate';

export default function App() {
  const [session, setSession] = useState<AuthSession | null>(() => getStoredSession());
  const [activeTab, setActiveTab] = useState<Tab>(() =>
    getStoredSession()?.role === 1 ? 'admin' : 'driver'
  );
  const [parkingLots, setParkingLots] = useState<ParkingLot[]>([]);
  const [selectedLotId, setSelectedLotId] = useState<number | null>(() =>
    getStoredParkingLotId()
  );

  const loadParkingLots = useCallback(async () => {
    try {
      const lots = await apiRequest<ParkingLot[]>('/api/parking/lots');
      setParkingLots(lots);
      if (lots.length > 0) {
        setSelectedLotId((prev) => {
          const validId = prev && lots.some((l) => l.id === prev) ? prev : lots[0].id;
          saveStoredParkingLotId(validId);
          return validId;
        });
      }
    } catch {
      // Помилка завантаження списку паркінгів буде оброблена на рівні вкладок
    }
  }, []);

  useEffect(() => {
    const handleExpired = () => setSession(null);
    window.addEventListener('auth:expired', handleExpired);
    return () => window.removeEventListener('auth:expired', handleExpired);
  }, []);

  useEffect(() => {
    if (session) {
      loadParkingLots();
    }
  }, [session, loadParkingLots]);

  const handleSelectLot = (lotId: number) => {
    setSelectedLotId(lotId);
    saveStoredParkingLotId(lotId);
  };

  const handleLogout = async () => {
    if (session?.refresh_token) {
      await apiRequest('/api/auth/logout', {
        method: 'POST',
        body: JSON.stringify({ refresh_token: session.refresh_token }),
      }).catch(() => {});
    }
    saveStoredSession(null);
    setSession(null);
  };

  if (!session) {
    return (
      <AuthView
        onSuccess={(newSession) => {
          setSession(newSession);
          setActiveTab(newSession.role === 1 ? 'admin' : 'driver');
        }}
      />
    );
  }

  const currentLot = parkingLots.find((l) => l.id === selectedLotId) || null;

  return (
    <div className="min-h-screen flex flex-col">
      <header className="bg-white border-b border-slate-200 sticky top-0 z-40">
        <div className="max-w-5xl mx-auto px-4 h-16 flex items-center justify-between gap-2">
          <div className="flex items-center gap-2 font-bold text-slate-900">
            <div className="w-9 h-9 rounded-xl bg-blue-600 text-white flex items-center justify-center">
              <Car className="w-5 h-5" />
            </div>
            <span className="hidden sm:inline">SmartParking</span>
          </div>

          <nav className="flex items-center gap-1 bg-slate-100 p-1 rounded-xl">
            <button
              onClick={() => setActiveTab('driver')}
              className={`px-3 py-1.5 rounded-lg text-xs sm:text-sm font-medium flex items-center gap-1.5 transition ${
                activeTab === 'driver' ? 'bg-white text-blue-600 shadow-sm' : 'text-slate-600'
              }`}
            >
              <LayoutDashboard className="w-4 h-4" /> Водій
            </button>

            {session.role === 1 && (
              <>
                <button
                  onClick={() => setActiveTab('admin')}
                  className={`px-3 py-1.5 rounded-lg text-xs sm:text-sm font-medium flex items-center gap-1.5 transition ${
                    activeTab === 'admin' ? 'bg-white text-blue-600 shadow-sm' : 'text-slate-600'
                  }`}
                >
                  <Shield className="w-4 h-4" /> Адмін
                </button>

                <button
                  onClick={() => setActiveTab('gate')}
                  className={`px-3 py-1.5 rounded-lg text-xs sm:text-sm font-medium flex items-center gap-1.5 transition ${
                    activeTab === 'gate' ? 'bg-white text-blue-600 shadow-sm' : 'text-slate-600'
                  }`}
                >
                  <ScanLine className="w-4 h-4" /> КПП
                </button>
              </>
            )}
          </nav>

          <div className="flex items-center gap-3">
            <span className="hidden md:inline text-sm font-medium text-slate-700">
              {session.full_name}
            </span>
            <button
              onClick={handleLogout}
              title="Вийти"
              className="p-2 rounded-xl text-slate-500 hover:bg-slate-100 hover:text-red-600"
            >
              <LogOut className="w-4 h-4" />
            </button>
          </div>
        </div>

        {/* Єдиний селектор паркінгу для всіх інтерфейсів */}
        {parkingLots.length > 0 && (
          <div className="border-t border-slate-100 bg-slate-50/90">
            <div className="max-w-5xl mx-auto px-4 py-2 flex flex-wrap items-center justify-between gap-2">
              <div className="flex items-center gap-2 flex-1 min-w-[240px]">
                <MapPin className="w-4 h-4 text-blue-600 shrink-0" />
                <span className="text-xs font-semibold text-slate-500 uppercase tracking-wide shrink-0">
                  Паркінг:
                </span>
                <select
                  value={selectedLotId ?? ''}
                  onChange={(e) => handleSelectLot(Number(e.target.value))}
                  className="flex-1 max-w-md text-xs sm:text-sm font-medium text-slate-800 bg-white border border-slate-300 rounded-xl px-3 py-1.5 focus:ring-2 focus:ring-blue-500 focus:outline-none"
                >
                  {parkingLots.map((lot) => (
                    <option key={lot.id} value={lot.id}>
                      {lot.address} (вільно {lot.available_slots}/{lot.total_slots})
                    </option>
                  ))}
                </select>
              </div>

              {currentLot && (
                <div className="hidden sm:flex items-center gap-3 text-xs text-slate-500">
                  <span>
                    Поверхів: <strong className="text-slate-700">{currentLot.floors}</strong>
                  </span>
                  <span>•</span>
                  <span>
                    Зони: <strong className="text-slate-700">{currentLot.zones}</strong>
                  </span>
                </div>
              )}
            </div>
          </div>
        )}
      </header>

      <main className="flex-1 max-w-5xl w-full mx-auto px-4 py-6">
        {activeTab === 'driver' && (
          <DriverView selectedLotId={selectedLotId} onLotsChanged={loadParkingLots} />
        )}
        {activeTab === 'admin' && session.role === 1 && (
          <AdminView selectedLotId={selectedLotId} onLotsChanged={loadParkingLots} />
        )}
        {activeTab === 'gate' && session.role === 1 && (
          <GateSimulatorView
            selectedLotId={selectedLotId}
            selectedLotAddress={currentLot?.address}
            onLotsChanged={loadParkingLots}
          />
        )}
      </main>
    </div>
  );
}