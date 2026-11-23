import React, { useEffect, useState } from 'react';
import { Car, LayoutDashboard, LogOut, ScanLine, Shield } from 'lucide-react';
import { apiRequest, AuthSession, getStoredSession, saveStoredSession } from './api';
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

  useEffect(() => {
    const handleExpired = () => setSession(null);
    window.addEventListener('auth:expired', handleExpired);
    return () => window.removeEventListener('auth:expired', handleExpired);
  }, []);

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
      </header>

      <main className="flex-1 max-w-5xl w-full mx-auto px-4 py-6">
        {activeTab === 'driver' && <DriverView />}
        {activeTab === 'admin' && session.role === 1 && <AdminView />}
        {activeTab === 'gate' && session.role === 1 && <GateSimulatorView />}
      </main>
    </div>
  );
}