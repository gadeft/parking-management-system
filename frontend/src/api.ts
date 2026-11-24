export interface AuthSession {
  access_token: string;
  refresh_token: string;
  role: number; // 0 = driver, 1 = admin
  user_id: number;
  full_name: string;
}

export interface ParkingLot {
  id: number;
  address: string;
  zones: string;
  floors: number;
  total_slots: number;
  available_slots: number;
}

export interface Slot {
  id: number;
  parking_lot_id: number;
  number: number;
  zone: string;
  floor: number;
  status: number; // 0 = Available, 1 = Reserved, 2 = Occupied, 3 = OutOfService
  label: string;
}

export interface Tariff {
  id: number;
  name: string;
  price_per_hour: number;
}

export interface Vehicle {
  id: number;
  plate_number: string;
  type: string;
  brand: string;
  model: string;
}

export interface SubscriptionPlan {
  id: number;
  code: string;
  name: string;
  days: number;
  price: number;
}

export interface UserSubscription {
  id: number;
  plan_id: number;
  plan_name: string;
  valid_until: string;
}

export interface Reservation {
  id: number;
  vehicle_id: number;
  plate_number: string;
  parking_lot_id?: number | null;
  parking_lot_address?: string | null;
  parking_slot_id: number;
  slot_label: string;
  tariff_id: number | null;
  tariff_name: string;
  start_time: string;
  end_time: string;
  status: string;
  qr_code_data: string;
}

export interface ReservationCheckoutResponse {
  payment_id: number;
  invoice_id: string;
  slot_label: string;
  tariff_name: string;
  duration_hours: number;
  amount: number;
  status: string;
  checkout_url: string | null;
}

export interface ParkingSessionItem {
  id: number;
  plate_number: string;
  parking_lot_id?: number | null;
  parking_lot_address?: string | null;
  slot_label: string;
  tariff_name: string;
  entry_time: string;
  exit_time: string | null;
  duration_minutes: number;
  calculated_amount: number;
  is_paid: boolean;
}

export interface DeviceEvent {
  id?: number;
  timestamp: string;
  device: string;
  event_type: string;
  message: string;
  is_error: boolean;
  parking_lot_id?: number | null;
  parking_lot_address?: string | null;
  user_id?: number | null;
}

export interface ActiveSessionAdminItem {
  id: number;
  plate_number: string;
  vehicle_info: string;
  driver_name: string;
  is_guest: boolean;
  parking_lot_id?: number | null;
  parking_lot_address?: string | null;
  slot_label: string;
  floor: number;
  tariff_name: string;
  entry_time: string;
  duration_minutes: number;
  current_amount: number;
  is_paid: boolean;
}

export interface ActiveReservationAdminItem {
  id: number;
  plate_number: string;
  vehicle_info: string;
  driver_name: string;
  parking_lot_id?: number | null;
  parking_lot_address?: string | null;
  slot_label: string;
  floor: number;
  tariff_name: string;
  start_time: string;
  end_time: string;
  status: string;
}

export interface AdminStats {
  total_slots: number;
  occupied_or_reserved: number;
  occupancy_percent: number;
  daily_revenue: number;
  active_sessions: number;
  recent_errors_count: number;
  device_events: DeviceEvent[];
}

const SESSION_KEY = 'smart_parking_session';
const SELECTED_LOT_KEY = 'smart_parking_selected_lot';

export function getStoredSession(): AuthSession | null {
  const raw = localStorage.getItem(SESSION_KEY);
  return raw ? JSON.parse(raw) : null;
}

export function saveStoredSession(session: AuthSession | null): void {
  if (session) {
    localStorage.setItem(SESSION_KEY, JSON.stringify(session));
  } else {
    localStorage.removeItem(SESSION_KEY);
  }
}

export function getStoredParkingLotId(): number | null {
  const raw = localStorage.getItem(SELECTED_LOT_KEY);
  if (!raw) return null;
  const parsed = Number(raw);
  return Number.isFinite(parsed) ? parsed : null;
}

export function saveStoredParkingLotId(lotId: number | null): void {
  if (lotId !== null) {
    localStorage.setItem(SELECTED_LOT_KEY, String(lotId));
  } else {
    localStorage.removeItem(SELECTED_LOT_KEY);
  }
}

async function tryRefreshTokens(): Promise<string | null> {
  const session = getStoredSession();
  if (!session?.refresh_token) return null;

  try {
    const res = await fetch('/api/auth/refresh', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ refresh_token: session.refresh_token }),
    });
    if (!res.ok) {
      saveStoredSession(null);
      return null;
    }
    const updated: AuthSession = await res.json();
    saveStoredSession(updated);
    return updated.access_token;
  } catch {
    return null;
  }
}

export async function apiRequest<T>(
  url: string,
  options: RequestInit = {},
  retry = true
): Promise<T> {
  const session = getStoredSession();
  const headers = new Headers(options.headers || {});
  if (!headers.has('Content-Type') && options.body) {
    headers.set('Content-Type', 'application/json');
  }
  if (session?.access_token) {
    headers.set('Authorization', `Bearer ${session.access_token}`);
  }

  const response = await fetch(url, { ...options, headers });

  if (response.status === 401 && retry && session?.refresh_token) {
    const newAccessToken = await tryRefreshTokens();
    if (newAccessToken) {
      return apiRequest<T>(url, options, false);
    }
    window.dispatchEvent(new Event('auth:expired'));
  }

  if (!response.ok) {
    const errorData = await response.json().catch(() => ({ detail: 'Помилка запиту до сервера' }));
    throw new Error(errorData.detail || `HTTP ${response.status}`);
  }

  if (response.status === 204) {
    return null as T;
  }

  return response.json();
}

export async function downloadApiFile(url: string, fallbackFilename: string): Promise<void> {
  const session = getStoredSession();
  const headers = new Headers();
  if (session?.access_token) {
    headers.set('Authorization', `Bearer ${session.access_token}`);
  }

  const response = await fetch(url, { headers });
  if (!response.ok) {
    throw new Error(`Помилка завантаження файлу (HTTP ${response.status})`);
  }

  const blob = await response.blob();
  const objectUrl = URL.createObjectURL(blob);
  const link = document.createElement('a');
  link.href = objectUrl;
  link.download = fallbackFilename;
  document.body.appendChild(link);
  link.click();
  link.remove();
  URL.revokeObjectURL(objectUrl);
}