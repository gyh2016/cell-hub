import {
  Bell,
  Globe,
  LayoutDashboard,
  LogOut,
  MessageSquare,
  Phone,
  Radio,
  Terminal,
  Wifi,
  WifiOff,
} from 'lucide-react';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  api,
  connectEventStream,
  getStoredToken,
  setStoredToken,
  setUnauthorizedHandler,
} from './api/client';
import type { ActiveCall, ModemRecord, TimezoneOption, WsEvent } from './api/types';
import { PcmVoiceEngine, type VoiceAudioState } from './audio/pcmEngine';
import { IncomingCallBanner } from './components/IncomingCallBanner';
import { ConsolePage } from './pages/ConsolePage';
import { DashboardPage } from './pages/DashboardPage';
import { LoginPage } from './pages/LoginPage';
import { NotificationsPage } from './pages/NotificationsPage';
import { SmsPage } from './pages/SmsPage';
import { VoicePage } from './pages/VoicePage';

type TabKey = 'dashboard' | 'sms' | 'voice' | 'notifications' | 'console';

interface Toast {
  id: number;
  message: string;
  tone: 'info' | 'error';
}

export function App() {
  const [token, setToken] = useState<string | null>(() => getStoredToken());
  const [authEnabled, setAuthEnabled] = useState<boolean>(true);
  const [authenticated, setAuthenticated] = useState<boolean>(false);
  const [checkingAuth, setCheckingAuth] = useState<boolean>(true);
  const [activeTab, setActiveTab] = useState<TabKey>('dashboard');
  const [modems, setModems] = useState<ModemRecord[]>([]);
  const [selectedImei, setSelectedImei] = useState<string | null>(null);
  const [wsConnected, setWsConnected] = useState(false);
  const [smsRefreshSignal, setSmsRefreshSignal] = useState(0);
  const [callRefreshSignal, setCallRefreshSignal] = useState(0);
  const [activeCall, setActiveCall] = useState<ActiveCall | null>(null);
  const [callActionBusy, setCallActionBusy] = useState(false);
  const [audioState, setAudioState] = useState<VoiceAudioState>({
    connected: false,
    micActive: false,
    muted: false,
    rxLevel: 0,
    txLevel: 0,
    notice: null,
    canSelectOutput: false,
    supportsNativePicker: false,
    outputDevices: [],
    selectedSinkId: '',
    selectedSinkLabel: '系统默认',
  });
  const [toasts, setToasts] = useState<Toast[]>([]);
  const [timezone, setTimezone] = useState<string>('Asia/Shanghai');
  const [timezoneOptions, setTimezoneOptions] = useState<TimezoneOption[]>([
    { id: 'Asia/Shanghai', label: 'UTC+8 北京 / 上海' },
    { id: 'UTC', label: 'UTC+0 协调世界时' },
  ]);

  const voiceEngineRef = useRef<PcmVoiceEngine | null>(null);
  if (!voiceEngineRef.current) {
    voiceEngineRef.current = new PcmVoiceEngine();
  }

  useEffect(() => {
    const engine = voiceEngineRef.current!;
    engine.setListener(setAudioState);
    return () => {
      engine.setListener(null);
      engine.stop();
    };
  }, []);

  const pushToast = useCallback((message: string, tone: 'info' | 'error' = 'info') => {
    const id = Date.now() + Math.floor(Math.random() * 1000);
    setToasts((prev) => [...prev.slice(-2), { id, message, tone }]);
    window.setTimeout(() => {
      setToasts((prev) => prev.filter((t) => t.id !== id));
    }, 4000);
  }, []);

  const handleLogout = useCallback(() => {
    voiceEngineRef.current?.stop();
    setStoredToken(null);
    setToken(null);
    setAuthenticated(false);
    setActiveCall(null);
    setModems([]);
    setSelectedImei(null);
    setWsConnected(false);
  }, []);

  useEffect(() => {
    setUnauthorizedHandler(handleLogout);
    return () => setUnauthorizedHandler(null);
  }, [handleLogout]);

  useEffect(() => {
    let cancelled = false;
    setCheckingAuth(true);
    api
      .checkMe()
      .then((res) => {
        if (cancelled) return;
        setAuthEnabled(res.auth_enabled);
        setAuthenticated(Boolean(res.authenticated));
      })
      .catch(() => {
        if (cancelled) return;
        setAuthEnabled(true);
        setAuthenticated(false);
      })
      .finally(() => {
        if (!cancelled) setCheckingAuth(false);
      });
    return () => {
      cancelled = true;
    };
  }, [token]);

  const fetchModems = useCallback(async () => {
    if (!authenticated) return;
    try {
      const res = await api.listModems();
      setModems(res.modems);
      setSelectedImei((prev) => {
        if (prev && res.modems.some((m) => m.imei === prev)) return prev;
        return res.modems[0]?.imei ?? null;
      });
    } catch {
      // handled by global 401 handler or transient network retry
    }
  }, [authenticated]);

  useEffect(() => {
    if (authenticated && !checkingAuth) {
      void fetchModems();
      api
        .getSettings()
        .then((s) => {
          if (s.timezone) setTimezone(s.timezone);
          if (s.supported_timezones?.length) setTimezoneOptions(s.supported_timezones);
        })
        .catch(() => {});
    }
  }, [authenticated, checkingAuth, fetchModems]);

  const handleTimezoneChange = useCallback(
    async (nextTz: string) => {
      setTimezone(nextTz);
      try {
        const res = await api.updateSettings(nextTz);
        setTimezone(res.timezone);
        pushToast(`全局时区已切换为 ${res.timezone}`);
      } catch (e) {
        pushToast(e instanceof Error ? e.message : '保存时区失败', 'error');
      }
    },
    [pushToast],
  );

  // Real-time WebSocket subscription
  useEffect(() => {
    if (!authenticated || checkingAuth) return;
    return connectEventStream(
      authEnabled ? token : null,
      (ev: WsEvent) => {
        if (ev.type === 'modem_online' || ev.type === 'modem_status') {
          const rec = ev.payload as unknown as ModemRecord;
          if (rec && rec.imei) {
            setModems((prev) => {
              const exists = prev.some((m) => m.imei === rec.imei);
              const nextRec: ModemRecord = {
                ...rec,
                connected: rec.status === 'online',
              };
              if (!exists) return [nextRec, ...prev];
              return prev.map((m) => (m.imei === rec.imei ? nextRec : m));
            });
            setSelectedImei((prev) => prev ?? rec.imei);
          }
          if (ev.type === 'modem_online') {
            pushToast(`模组 ${ev.modem_imei ?? ''} 已上线`);
          }
        } else if (ev.type === 'modem_offline') {
          setModems((prev) =>
            prev.map((m) =>
              m.imei === ev.modem_imei ? { ...m, status: 'offline', connected: false } : m,
            ),
          );
          pushToast(`模组 ${ev.modem_imei ?? ''} 已离线`, 'error');
        } else if (ev.type === 'sms_received') {
          setSmsRefreshSignal((n) => n + 1);
          const peer = String(ev.payload.peer_number ?? '');
          const preview = String(ev.payload.content ?? '').slice(0, 36);
          pushToast(`新短信 (${peer}): ${preview}`);
        } else if (ev.type === 'sms_sent') {
          setSmsRefreshSignal((n) => n + 1);
        } else if (ev.type === 'call_state') {
          const next = ev.payload as unknown as ActiveCall;
          if (next && next.state) {
            setActiveCall(next.state === 'idle' ? null : next);
            if (next.state === 'idle') {
              voiceEngineRef.current?.stop();
              setCallRefreshSignal((n) => n + 1);
            }
          }
        } else if (ev.type === 'call_ended') {
          voiceEngineRef.current?.stop();
          setActiveCall(null);
          setCallRefreshSignal((n) => n + 1);
        } else if (ev.type === 'call_missed') {
          const num = String(ev.payload.peer_number ?? '未知号码');
          pushToast(`未接来电: ${num}`, 'error');
          setCallRefreshSignal((n) => n + 1);
        } else if (ev.type === 'call_ringing') {
          const num = ev.payload.number ? String(ev.payload.number) : '未知号码';
          pushToast(`来电提醒: ${num}`);
        } else if (ev.type === 'settings_updated') {
          const nextTz = ev.payload.timezone;
          if (typeof nextTz === 'string' && nextTz) {
            setTimezone(nextTz);
          }
        }
      },
      setWsConnected,
    );
  }, [authenticated, authEnabled, token, checkingAuth, pushToast]);

  const activeModem = useMemo(
    () => modems.find((m) => m.imei === selectedImei) ?? modems[0] ?? null,
    [modems, selectedImei],
  );

  // Sync active call state on initial load or modem switch
  useEffect(() => {
    if (!authenticated || !activeModem) return;
    let cancelled = false;
    api
      .getActiveCall(activeModem.imei)
      .then((c) => {
        if (!cancelled) {
          setActiveCall(c.state === 'idle' ? null : c);
        }
      })
      .catch(() => {});
    return () => {
      cancelled = true;
    };
  }, [authenticated, activeModem?.imei]);

  const handleDial = useCallback(
    async (number: string) => {
      if (!activeModem) return;
      // Unlock AudioContext synchronously inside click handler for mobile Safari/Chrome
      voiceEngineRef.current?.unlock();
      try {
        const res = await api.dialCall(activeModem.imei, number);
        setActiveCall(res.call);
        void voiceEngineRef.current?.start(activeModem.imei, authEnabled ? token : null);
      } catch (e) {
        pushToast(e instanceof Error ? e.message : '拨号失败', 'error');
      }
    },
    [activeModem, authEnabled, token, pushToast],
  );

  const handleAnswer = useCallback(async () => {
    const targetImei = activeCall?.modem_imei ?? activeModem?.imei;
    if (!targetImei || callActionBusy) return;
    voiceEngineRef.current?.unlock();
    setCallActionBusy(true);
    try {
      const res = await api.answerCall(targetImei);
      setActiveCall(res.call);
      setActiveTab('voice');
      void voiceEngineRef.current?.start(targetImei, authEnabled ? token : null);
    } catch (e) {
      pushToast(e instanceof Error ? e.message : '接听失败', 'error');
    } finally {
      setCallActionBusy(false);
    }
  }, [activeCall, activeModem, callActionBusy, authEnabled, token, pushToast]);

  const handleHangup = useCallback(async () => {
    const targetImei = activeCall?.modem_imei ?? activeModem?.imei;
    if (!targetImei || callActionBusy) return;
    setCallActionBusy(true);
    try {
      voiceEngineRef.current?.stop();
      await api.hangupCall(targetImei);
      setActiveCall(null);
      setCallRefreshSignal((n) => n + 1);
    } catch (e) {
      pushToast(e instanceof Error ? e.message : '挂断失败', 'error');
    } finally {
      setCallActionBusy(false);
    }
  }, [activeCall, activeModem, callActionBusy, pushToast]);

  const handleToggleMute = useCallback(() => {
    voiceEngineRef.current?.setMuted(!audioState.muted);
  }, [audioState.muted]);

  const handleReconnectAudio = useCallback(() => {
    const targetImei = activeCall?.modem_imei ?? activeModem?.imei;
    if (!targetImei) return;
    voiceEngineRef.current?.unlock();
    void voiceEngineRef.current?.start(targetImei, authEnabled ? token : null);
  }, [activeCall, activeModem, authEnabled, token]);

  const handleSelectAudioOutput = useCallback(
    async (deviceId?: string) => {
      try {
        const label = await voiceEngineRef.current?.selectOutputDevice(deviceId);
        if (label) pushToast(`声音输出已切换至: ${label}`);
      } catch (e) {
        if (e instanceof DOMException && e.name === 'NotAllowedError') {
          return; // user cancelled native picker
        }
        pushToast(e instanceof Error ? e.message : '切换音频输出失败', 'error');
      }
    },
    [pushToast],
  );

  const handleModemUpdated = useCallback((updated: ModemRecord) => {
    setModems((prev) => prev.map((m) => (m.imei === updated.imei ? updated : m)));
  }, []);

  if (checkingAuth) {
    return (
      <div className="flex h-full items-center justify-center bg-slate-50 text-sm text-slate-500">
        正在校验登录态...
      </div>
    );
  }

  if (!authenticated) {
    return (
      <LoginPage
        onSuccess={(newToken) => {
          setToken(newToken);
          setAuthenticated(true);
          setAuthEnabled(true);
        }}
      />
    );
  }

  const navItems: { key: TabKey; label: string; shortLabel: string; icon: typeof LayoutDashboard }[] = [
    { key: 'dashboard', label: '状态监控', shortLabel: '状态', icon: LayoutDashboard },
    { key: 'sms', label: '短信中心', shortLabel: '短信', icon: MessageSquare },
    { key: 'voice', label: '电话语音', shortLabel: '电话', icon: Phone },
    { key: 'notifications', label: '通知转发', shortLabel: '通知', icon: Bell },
    { key: 'console', label: 'AT 控制台', shortLabel: 'AT', icon: Terminal },
  ];

  const isInCall = Boolean(activeCall && activeCall.state !== 'idle');

  return (
    <div className="flex min-h-full bg-slate-50 text-slate-900">
      {/* Desktop sidebar */}
      <aside className="hidden w-60 shrink-0 flex-col border-r border-slate-200 bg-white md:flex">
        <div className="flex items-center gap-2.5 border-b border-slate-100 px-5 py-4">
          <div className="flex h-9 w-9 items-center justify-center rounded-xl bg-blue-600 text-white shadow-sm">
            <Radio className="h-5 w-5" />
          </div>
          <div>
            <div className="text-base font-bold tracking-tight text-slate-900">CellHub</div>
            <div className="text-[11px] text-slate-400">EC20 4G Portal</div>
          </div>
        </div>

        <nav className="flex-1 space-y-1 p-3">
          {navItems.map((item) => {
            const Icon = item.icon;
            const active = activeTab === item.key;
            return (
              <button
                key={item.key}
                type="button"
                onClick={() => setActiveTab(item.key)}
                className={`flex w-full items-center gap-3 rounded-xl px-3.5 py-2.5 text-sm font-medium transition ${
                  active
                    ? 'bg-blue-50 text-blue-700'
                    : 'text-slate-600 hover:bg-slate-100 hover:text-slate-900'
                }`}
              >
                <Icon className="h-4 w-4" />
                <span className="flex-1 text-left">{item.label}</span>
                {item.key === 'voice' && isInCall && (
                  <span className="h-2 w-2 rounded-full bg-emerald-500 animate-pulse" />
                )}
              </button>
            );
          })}
        </nav>

        <div className="space-y-2 border-t border-slate-100 p-3">
          <div className="rounded-xl bg-slate-50 px-3 py-2 text-xs">
            <label className="mb-1 flex items-center gap-1.5 text-[11px] text-slate-500">
              <Globe className="h-3.5 w-3.5 text-slate-400" />
              <span>全局时区</span>
            </label>
            <select
              value={timezone}
              onChange={(e) => void handleTimezoneChange(e.target.value)}
              className="w-full truncate rounded-lg border border-slate-200 bg-white px-2 py-1 text-[11px] text-slate-700 outline-none focus:border-blue-500"
            >
              {!timezoneOptions.some((o) => o.id === timezone) && (
                <option value={timezone}>{timezone}</option>
              )}
              {timezoneOptions.map((opt) => (
                <option key={opt.id} value={opt.id}>
                  {opt.label}
                </option>
              ))}
            </select>
          </div>
          <div className="flex items-center justify-between rounded-xl bg-slate-50 px-3 py-2 text-xs">
            <span className="text-slate-500">实时推送</span>
            <span
              className={`inline-flex items-center gap-1 font-medium ${
                wsConnected ? 'text-emerald-600' : 'text-amber-600'
              }`}
            >
              {wsConnected ? <Wifi className="h-3.5 w-3.5" /> : <WifiOff className="h-3.5 w-3.5" />}
              {wsConnected ? '已连接' : '重连中'}
            </span>
          </div>
          {authEnabled && (
            <button
              type="button"
              onClick={handleLogout}
              className="flex w-full items-center justify-center gap-2 rounded-xl border border-slate-200 px-3 py-2 text-xs font-medium text-slate-600 transition hover:bg-slate-50 hover:text-slate-900"
            >
              <LogOut className="h-3.5 w-3.5" />
              退出登录
            </button>
          )}
        </div>
      </aside>

      {/* Main area */}
      <div className="flex min-w-0 flex-1 flex-col pb-16 md:pb-0">
        {/* Top bar */}
        <header className="sticky top-0 z-30 flex items-center justify-between gap-3 border-b border-slate-200 bg-white/90 px-4 py-3 backdrop-blur md:px-6">
          <div className="flex items-center gap-2.5 md:hidden">
            <div className="flex h-8 w-8 items-center justify-center rounded-lg bg-blue-600 text-white">
              <Radio className="h-4 w-4" />
            </div>
            <span className="text-base font-bold text-slate-900">CellHub</span>
          </div>

          <div className="hidden text-sm font-semibold text-slate-800 md:block">
            {navItems.find((n) => n.key === activeTab)?.label}
          </div>

          <div className="flex items-center gap-2">
            <select
              value={timezone}
              onChange={(e) => void handleTimezoneChange(e.target.value)}
              title="全局时区"
              className="max-w-[110px] truncate rounded-xl border border-slate-200 bg-slate-50 px-2 py-1.5 text-[11px] text-slate-600 outline-none focus:border-blue-500 md:hidden"
            >
              {!timezoneOptions.some((o) => o.id === timezone) && (
                <option value={timezone}>{timezone}</option>
              )}
              {timezoneOptions.map((opt) => (
                <option key={opt.id} value={opt.id}>
                  {opt.label}
                </option>
              ))}
            </select>
            {modems.length > 0 && (
              <select
                value={activeModem?.imei ?? ''}
                onChange={(e) => setSelectedImei(e.target.value)}
                className="max-w-[200px] truncate rounded-xl border border-slate-200 bg-slate-50 px-3 py-1.5 font-mono text-xs text-slate-700 outline-none focus:border-blue-500 sm:max-w-xs"
              >
                {modems.map((m) => (
                  <option key={m.imei} value={m.imei}>
                    {m.status === 'online' ? '● ' : '○ '}
                    {m.sim_display_label || `${m.model || 'EC20'} (${m.imei.slice(-6)})`}
                  </option>
                ))}
              </select>
            )}
            {authEnabled && (
              <button
                type="button"
                onClick={handleLogout}
                className="rounded-lg p-1.5 text-slate-500 hover:bg-slate-100 md:hidden"
                title="退出登录"
              >
                <LogOut className="h-4 w-4" />
              </button>
            )}
          </div>
        </header>

        {/* Return-to-call bar when user switches tab mid-call */}
        {isInCall && activeCall && activeCall.state !== 'ringing' && activeTab !== 'voice' && (
          <button
            type="button"
            onClick={() => setActiveTab('voice')}
            className="flex items-center justify-center gap-2 bg-emerald-600 px-4 py-2 text-xs font-semibold text-white hover:bg-emerald-700"
          >
            <Phone className="h-3.5 w-3.5 animate-pulse" />
            正在与 {activeCall.peer_number} 通话 · 点击返回通话界面
          </button>
        )}

        {/* Page body */}
        <main className="mx-auto w-full max-w-6xl flex-1 p-4 md:p-6">
          {activeTab === 'dashboard' && (
            <DashboardPage
              modem={activeModem}
              timezone={timezone}
              onModemUpdated={handleModemUpdated}
              onNotify={pushToast}
            />
          )}
          {activeTab === 'sms' && (
            <SmsPage
              modem={activeModem}
              timezone={timezone}
              refreshSignal={smsRefreshSignal}
              onNotify={pushToast}
            />
          )}
          {activeTab === 'voice' && (
            <VoicePage
              modem={activeModem}
              timezone={timezone}
              activeCall={activeCall}
              audioState={audioState}
              callRefreshSignal={callRefreshSignal}
              onDial={handleDial}
              onAnswer={handleAnswer}
              onHangup={handleHangup}
              onToggleMute={handleToggleMute}
              onReconnectAudio={handleReconnectAudio}
              onSelectAudioOutput={handleSelectAudioOutput}
              onNotify={pushToast}
            />
          )}
          {activeTab === 'notifications' && (
            <NotificationsPage modems={modems} onNotify={pushToast} />
          )}
          {activeTab === 'console' && <ConsolePage modem={activeModem} timezone={timezone} />}
        </main>
      </div>

      {/* Mobile bottom tab bar with iOS safe-area support */}
      <nav className="fixed inset-x-0 bottom-0 z-40 flex border-t border-slate-200 bg-white/95 pb-[env(safe-area-inset-bottom)] backdrop-blur md:hidden">
        {navItems.map((item) => {
          const Icon = item.icon;
          const active = activeTab === item.key;
          return (
            <button
              key={item.key}
              type="button"
              onClick={() => setActiveTab(item.key)}
              className={`relative flex flex-1 flex-col items-center justify-center gap-0.5 py-2 text-[11px] font-medium ${
                active ? 'text-blue-600' : 'text-slate-500'
              }`}
            >
              <Icon className="h-4 w-4" />
              {item.shortLabel}
              {item.key === 'voice' && isInCall && (
                <span className="absolute right-1/4 top-1.5 h-2 w-2 rounded-full bg-emerald-500 animate-pulse" />
              )}
            </button>
          );
        })}
      </nav>

      {/* Global incoming call banner when ringing on any tab */}
      {activeCall && activeCall.state === 'ringing' && activeTab !== 'voice' && (
        <IncomingCallBanner
          call={activeCall}
          busy={callActionBusy}
          onAnswer={() => void handleAnswer()}
          onReject={() => void handleHangup()}
        />
      )}

      {/* Toast stack */}
      {toasts.length > 0 && (
        <div className="pointer-events-none fixed right-4 top-16 z-50 flex max-w-sm flex-col gap-2">
          {toasts.map((t) => (
            <div
              key={t.id}
              className={`pointer-events-auto rounded-xl border px-4 py-2.5 text-xs font-medium shadow-lg backdrop-blur ${
                t.tone === 'error'
                  ? 'border-rose-200 bg-rose-50/95 text-rose-800'
                  : 'border-slate-200 bg-white/95 text-slate-800'
              }`}
            >
              {t.message}
            </div>
          ))}
        </div>
      )}
    </div>
  );
}
