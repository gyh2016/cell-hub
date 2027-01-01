import type {
  ActiveCall,
  AppSettings,
  CallRecord,
  FeishuAppStatus,
  ModemRecord,
  NotificationChannel,
  NotificationTestResult,
  RawAtResult,
  SimProfile,
  SmsConversation,
  SmsMessage,
  SupportedChannelMeta,
  WsEvent,
} from './types';

const TOKEN_STORAGE_KEY = 'cellhub_token';

export function getStoredToken(): string | null {
  return localStorage.getItem(TOKEN_STORAGE_KEY);
}

export function setStoredToken(token: string | null): void {
  if (token) {
    localStorage.setItem(TOKEN_STORAGE_KEY, token);
  } else {
    localStorage.removeItem(TOKEN_STORAGE_KEY);
  }
}

export class ApiError extends Error {
  status: number;

  constructor(status: number, message: string) {
    super(message);
    this.status = status;
  }
}

let unauthorizedHandler: (() => void) | null = null;

export function setUnauthorizedHandler(fn: (() => void) | null): void {
  unauthorizedHandler = fn;
}

async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  const token = getStoredToken();
  const headers = new Headers(init.headers);
  if (!headers.has('Content-Type') && init.body) {
    headers.set('Content-Type', 'application/json');
  }
  if (token) {
    headers.set('Authorization', `Bearer ${token}`);
  }

  const resp = await fetch(path, { ...init, headers });
  if (resp.status === 401) {
    if (path !== '/api/auth/login') {
      setStoredToken(null);
      unauthorizedHandler?.();
    }
    let detail = '认证已失效，请重新登录';
    try {
      const errBody = await resp.json();
      if (errBody?.detail) detail = String(errBody.detail);
    } catch {
      // ignore
    }
    throw new ApiError(401, detail);
  }

  if (!resp.ok) {
    let detail = `请求失败 (${resp.status})`;
    try {
      const errBody = await resp.json();
      if (errBody?.detail) detail = String(errBody.detail);
    } catch {
      // ignore
    }
    throw new ApiError(resp.status, detail);
  }

  return (await resp.json()) as T;
}

export const api = {
  login(password: string) {
    return request<{ token: string; expires_at: string }>('/api/auth/login', {
      method: 'POST',
      body: JSON.stringify({ password }),
    });
  },

  checkMe() {
    return request<{ authenticated: boolean; auth_enabled: boolean }>('/api/auth/me');
  },

  listModems() {
    return request<{ count: number; modems: ModemRecord[] }>('/api/modems');
  },

  getModem(imei: string) {
    return request<ModemRecord>(`/api/modems/${encodeURIComponent(imei)}`);
  },

  refreshModem(imei: string) {
    return request<ModemRecord>(`/api/modems/${encodeURIComponent(imei)}/refresh`, {
      method: 'POST',
    });
  },

  rebootModem(imei: string) {
    return request<{ ok: boolean; message: string }>(
      `/api/modems/${encodeURIComponent(imei)}/reboot`,
      { method: 'POST' },
    );
  },

  setAirplaneMode(imei: string, enabled: boolean) {
    return request<ModemRecord>(`/api/modems/${encodeURIComponent(imei)}/airplane`, {
      method: 'POST',
      body: JSON.stringify({ enabled }),
    });
  },

  sendRawAt(imei: string, command: string, port: 'aux' | 'main' = 'aux', timeout = 5.0) {
    return request<RawAtResult>(`/api/modems/${encodeURIComponent(imei)}/at`, {
      method: 'POST',
      body: JSON.stringify({ command, port, timeout }),
    });
  },

  listConversations(imei: string, params?: { q?: string; sim_iccid?: string }) {
    const qs = new URLSearchParams();
    if (params?.q) qs.set('q', params.q);
    if (params?.sim_iccid) qs.set('sim_iccid', params.sim_iccid);
    const suffix = qs.toString() ? `?${qs.toString()}` : '';
    return request<{
      modem_imei: string;
      count: number;
      available_iccids: string[];
      sim_profiles?: Record<string, SimProfile>;
      conversations: SmsConversation[];
    }>(`/api/modems/${encodeURIComponent(imei)}/sms/conversations${suffix}`);
  },

  getConversationMessages(imei: string, peerNumber: string, simIccid?: string) {
    const qs = new URLSearchParams({ mark_read: 'true', limit: '200' });
    if (simIccid) qs.set('sim_iccid', simIccid);
    return request<{
      modem_imei: string;
      peer_number: string;
      count: number;
      messages: SmsMessage[];
    }>(
      `/api/modems/${encodeURIComponent(imei)}/sms/conversations/${encodeURIComponent(peerNumber)}?${qs.toString()}`,
    );
  },

  sendSms(imei: string, to: string, content: string) {
    return request<{ ok: boolean; message: SmsMessage }>(
      `/api/modems/${encodeURIComponent(imei)}/sms/send`,
      {
        method: 'POST',
        body: JSON.stringify({ to, content }),
      },
    );
  },

  syncSms(imei: string) {
    return request<{ ok: boolean; synced_count: number; messages: SmsMessage[] }>(
      `/api/modems/${encodeURIComponent(imei)}/sms/sync`,
      { method: 'POST' },
    );
  },

  deleteSms(imei: string, messageId: number) {
    return request<{ ok: boolean }>(
      `/api/modems/${encodeURIComponent(imei)}/sms/${messageId}`,
      { method: 'DELETE' },
    );
  },

  deleteConversation(imei: string, peerNumber: string) {
    return request<{ ok: boolean; deleted_count: number }>(
      `/api/modems/${encodeURIComponent(imei)}/sms/conversations/${encodeURIComponent(peerNumber)}`,
      { method: 'DELETE' },
    );
  },

  // --- Voice calls (Phase 2.2) ---
  listCalls(imei: string, limit = 50) {
    return request<{
      modem_imei: string;
      count: number;
      active_call: ActiveCall;
      calls: CallRecord[];
    }>(`/api/modems/${encodeURIComponent(imei)}/calls?limit=${limit}`);
  },

  getActiveCall(imei: string) {
    return request<ActiveCall>(`/api/modems/${encodeURIComponent(imei)}/calls/active`);
  },

  dialCall(imei: string, number: string) {
    return request<{ ok: boolean; call: ActiveCall }>(
      `/api/modems/${encodeURIComponent(imei)}/calls/dial`,
      { method: 'POST', body: JSON.stringify({ number }) },
    );
  },

  answerCall(imei: string) {
    return request<{ ok: boolean; call: ActiveCall }>(
      `/api/modems/${encodeURIComponent(imei)}/calls/answer`,
      { method: 'POST' },
    );
  },

  hangupCall(imei: string) {
    return request<{ ok: boolean; call: ActiveCall }>(
      `/api/modems/${encodeURIComponent(imei)}/calls/hangup`,
      { method: 'POST' },
    );
  },

  sendDtmf(imei: string, digit: string) {
    return request<{ ok: boolean; digit: string }>(
      `/api/modems/${encodeURIComponent(imei)}/calls/dtmf`,
      { method: 'POST', body: JSON.stringify({ digit }) },
    );
  },

  deleteCall(imei: string, callId: number) {
    return request<{ ok: boolean }>(`/api/modems/${encodeURIComponent(imei)}/calls/${callId}`, {
      method: 'DELETE',
    });
  },

  // --- Notification forwarding (Phase 2.1) ---
  listNotifications() {
    return request<{
      count: number;
      supported_channels: SupportedChannelMeta[];
      supported_events: string[];
      feishu_app_status: FeishuAppStatus;
      notifications: NotificationChannel[];
    }>('/api/notifications');
  },

  createNotification(payload: {
    name: string;
    channel_type: string;
    enabled: boolean;
    modem_imei: string | null;
    events: string[];
    config: Record<string, unknown>;
  }) {
    return request<{ ok: boolean; notification: NotificationChannel }>('/api/notifications', {
      method: 'POST',
      body: JSON.stringify(payload),
    });
  },

  updateNotification(
    id: number,
    payload: Partial<{
      name: string;
      channel_type: string;
      enabled: boolean;
      modem_imei: string | null;
      events: string[];
      config: Record<string, unknown>;
    }>,
  ) {
    return request<{ ok: boolean; notification: NotificationChannel }>(`/api/notifications/${id}`, {
      method: 'PUT',
      body: JSON.stringify(payload),
    });
  },

  deleteNotification(id: number) {
    return request<{ ok: boolean }>(`/api/notifications/${id}`, { method: 'DELETE' });
  },

  testNotification(id: number) {
    return request<NotificationTestResult>(`/api/notifications/${id}/test`, { method: 'POST' });
  },

  // --- SIM profiles (bound by ICCID) ---
  listSims() {
    return request<{ count: number; sims: SimProfile[] }>('/api/sims');
  },

  updateSimProfile(iccid: string, payload: { phone_number: string; alias: string }) {
    return request<{ ok: boolean; sim: SimProfile }>(
      `/api/sims/${encodeURIComponent(iccid)}`,
      {
        method: 'PUT',
        body: JSON.stringify(payload),
      },
    );
  },

  // --- Global settings (timezone) ---
  getSettings() {
    return request<AppSettings>('/api/settings');
  },

  updateSettings(timezone: string) {
    return request<AppSettings & { ok: boolean }>('/api/settings', {
      method: 'PUT',
      body: JSON.stringify({ timezone }),
    });
  },
};

export function connectEventStream(
  token: string | null,
  onEvent: (event: WsEvent) => void,
  onStatus: (connected: boolean) => void,
): () => void {
  let closedByCaller = false;
  let ws: WebSocket | null = null;
  let reconnectTimer: number | null = null;
  let pingTimer: number | null = null;

  const scheduleReconnect = () => {
    if (closedByCaller) return;
    if (reconnectTimer !== null) window.clearTimeout(reconnectTimer);
    reconnectTimer = window.setTimeout(open, 3000);
  };

  const open = () => {
    if (closedByCaller) return;
    const proto = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
    const query = token ? `?token=${encodeURIComponent(token)}` : '';
    const url = `${proto}//${window.location.host}/ws/events${query}`;
    ws = new WebSocket(url);

    ws.onopen = () => {
      onStatus(true);
      if (pingTimer !== null) window.clearInterval(pingTimer);
      pingTimer = window.setInterval(() => {
        if (ws && ws.readyState === WebSocket.OPEN) {
          ws.send('ping');
        }
      }, 25000);
    };

    ws.onmessage = (ev) => {
      try {
        const parsed = JSON.parse(ev.data) as WsEvent;
        if (parsed.type !== 'pong') {
          onEvent(parsed);
        }
      } catch {
        // ignore non-JSON frames
      }
    };

    ws.onclose = (ev) => {
      onStatus(false);
      if (pingTimer !== null) {
        window.clearInterval(pingTimer);
        pingTimer = null;
      }
      if (ev.code === 4401) {
        setStoredToken(null);
        unauthorizedHandler?.();
        return;
      }
      scheduleReconnect();
    };

    ws.onerror = () => {
      ws?.close();
    };
  };

  open();

  return () => {
    closedByCaller = true;
    if (reconnectTimer !== null) window.clearTimeout(reconnectTimer);
    if (pingTimer !== null) window.clearInterval(pingTimer);
    ws?.close();
  };
}
