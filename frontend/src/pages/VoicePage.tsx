import {
  AlertTriangle,
  Delete,
  Grid,
  History,
  Mic,
  MicOff,
  Phone,
  PhoneIncoming,
  PhoneMissed,
  PhoneOff,
  PhoneOutgoing,
  Trash2,
  Volume2,
} from 'lucide-react';
import { useCallback, useEffect, useState } from 'react';
import { api } from '../api/client';
import type { ActiveCall, CallRecord, ModemRecord } from '../api/types';
import type { VoiceAudioState } from '../audio/pcmEngine';
import { formatCallTime } from '../utils/time';

interface VoicePageProps {
  modem: ModemRecord | null;
  timezone: string;
  activeCall: ActiveCall | null;
  audioState: VoiceAudioState;
  callRefreshSignal: number;
  onDial: (number: string) => Promise<void>;
  onAnswer: () => Promise<void>;
  onHangup: () => Promise<void>;
  onToggleMute: () => void;
  onReconnectAudio: () => void;
  onSelectAudioOutput: (deviceId?: string) => Promise<void>;
  onNotify: (msg: string, tone?: 'info' | 'error') => void;
}

const DIAL_KEYS: { digit: string; sub: string }[] = [
  { digit: '1', sub: '' },
  { digit: '2', sub: 'ABC' },
  { digit: '3', sub: 'DEF' },
  { digit: '4', sub: 'GHI' },
  { digit: '5', sub: 'JKL' },
  { digit: '6', sub: 'MNO' },
  { digit: '7', sub: 'PQRS' },
  { digit: '8', sub: 'TUV' },
  { digit: '9', sub: 'WXYZ' },
  { digit: '*', sub: '' },
  { digit: '0', sub: '+' },
  { digit: '#', sub: '' },
];

function formatDuration(sec: number): string {
  const m = Math.floor(sec / 60);
  const s = sec % 60;
  return `${String(m).padStart(2, '0')}:${String(s).padStart(2, '0')}`;
}

function stateLabel(state: ActiveCall['state']): string {
  switch (state) {
    case 'dialing':
      return '正在呼叫...';
    case 'alerting':
      return '对方振铃中...';
    case 'ringing':
      return '来电振铃中...';
    case 'active':
      return 'VoLTE 通话中';
    default:
      return '空闲';
  }
}

export function VoicePage({
  modem,
  timezone,
  activeCall,
  audioState,
  callRefreshSignal,
  onDial,
  onAnswer,
  onHangup,
  onToggleMute,
  onReconnectAudio,
  onSelectAudioOutput,
  onNotify,
}: VoicePageProps) {
  const [dialNumber, setDialNumber] = useState('');
  const [mobileView, setMobileView] = useState<'dialer' | 'history'>('dialer');
  const [showDtmf, setShowDtmf] = useState(false);
  const [dtmfEntered, setDtmfEntered] = useState('');
  const [calls, setCalls] = useState<CallRecord[]>([]);
  const [loadingCalls, setLoadingCalls] = useState(false);
  const [busy, setBusy] = useState(false);
  const [elapsedSec, setElapsedSec] = useState(0);

  const imei = modem?.imei ?? null;
  const isOnline = Boolean(modem && modem.status === 'online' && modem.connected !== false);
  const inCall = Boolean(activeCall && activeCall.state !== 'idle');

  const loadHistory = useCallback(async () => {
    if (!imei) return;
    setLoadingCalls(true);
    try {
      const res = await api.listCalls(imei, 60);
      setCalls(res.calls);
    } catch {
      // ignore transient errors
    } finally {
      setLoadingCalls(false);
    }
  }, [imei]);

  useEffect(() => {
    void loadHistory();
  }, [loadHistory, callRefreshSignal]);

  // Live active call timer
  useEffect(() => {
    if (!activeCall || activeCall.state !== 'active' || !activeCall.answered_at) {
      setElapsedSec(0);
      return;
    }
    const baseMs = new Date(activeCall.answered_at).getTime();
    const tick = () => setElapsedSec(Math.max(0, Math.floor((Date.now() - baseMs) / 1000)));
    tick();
    const id = window.setInterval(tick, 1000);
    return () => window.clearInterval(id);
  }, [activeCall?.state, activeCall?.answered_at]);

  // Reset DTMF overlay when call ends
  useEffect(() => {
    if (!inCall) {
      setShowDtmf(false);
      setDtmfEntered('');
    }
  }, [inCall]);

  if (!modem) {
    return (
      <div className="rounded-2xl border border-dashed border-slate-300 bg-white px-6 py-20 text-center text-sm text-slate-500">
        暂无在线模组，连接 EC20 后即可使用网页 VoLTE 电话。
      </div>
    );
  }

  const handleDialClick = async (target?: string) => {
    const num = (target ?? dialNumber).trim();
    if (!num || busy || !isOnline) return;
    setBusy(true);
    try {
      await onDial(num);
    } finally {
      setBusy(false);
    }
  };

  const handleDtmfPress = async (digit: string) => {
    if (!imei) return;
    setDtmfEntered((prev) => prev + digit);
    try {
      await api.sendDtmf(imei, digit);
    } catch (e) {
      onNotify(e instanceof Error ? e.message : '发送按键音失败', 'error');
    }
  };

  const handleDeleteCall = async (callId: number) => {
    if (!imei) return;
    try {
      await api.deleteCall(imei, callId);
      setCalls((prev) => prev.filter((c) => c.id !== callId));
    } catch (e) {
      onNotify(e instanceof Error ? e.message : '删除失败', 'error');
    }
  };

  const isHttpsOrLocal = window.isSecureContext;

  return (
    <div className="space-y-4">
      {/* HTTPS guidance banner for mobile LAN testing */}
      {!isHttpsOrLocal && (
        <div className="flex items-start gap-2.5 rounded-2xl border border-amber-200 bg-amber-50 px-4 py-3 text-xs text-amber-800">
          <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-amber-600" />
          <div>
            <span className="font-semibold">当前为 HTTP 非安全上下文：</span>
            手机浏览器仅在 <code className="rounded bg-amber-100 px-1">HTTPS</code> 下允许调用麦克风。你可以正常拨号/挂断并收听对方声音；如需在局域网手机上完整双向通话，请通过 HTTPS 地址访问。
          </div>
        </div>
      )}

      {/* Mobile view switcher (Dialer vs History) when idle */}
      {!inCall && (
        <div className="grid grid-cols-2 gap-1.5 rounded-2xl border border-slate-200 bg-white p-1 md:hidden">
          <button
            type="button"
            onClick={() => setMobileView('dialer')}
            className={`flex items-center justify-center gap-1.5 rounded-xl py-2 text-xs font-semibold transition ${
              mobileView === 'dialer' ? 'bg-blue-600 text-white shadow-xs' : 'text-slate-600'
            }`}
          >
            <Phone className="h-3.5 w-3.5" />
            拨号盘
          </button>
          <button
            type="button"
            onClick={() => setMobileView('history')}
            className={`flex items-center justify-center gap-1.5 rounded-xl py-2 text-xs font-semibold transition ${
              mobileView === 'history' ? 'bg-blue-600 text-white shadow-xs' : 'text-slate-600'
            }`}
          >
            <History className="h-3.5 w-3.5" />
            通话记录 ({calls.length})
          </button>
        </div>
      )}

      <div className="grid grid-cols-1 gap-5 md:grid-cols-12">
        {/* Left/Main column: Active call OR Dialpad */}
        <div
          className={`md:col-span-6 lg:col-span-5 ${
            !inCall && mobileView !== 'dialer' ? 'hidden md:block' : 'block'
          }`}
        >
          {inCall && activeCall ? (
            /* Active Call Card (phone-like fullscreen feel on mobile) */
            <div className="flex flex-col items-center rounded-3xl border border-slate-800 bg-gradient-to-b from-slate-900 to-slate-950 px-6 py-8 text-white shadow-xl">
              <span className="rounded-full bg-emerald-500/15 px-3 py-1 text-xs font-medium text-emerald-300 ring-1 ring-emerald-500/30">
                {stateLabel(activeCall.state)}
              </span>

              <div className="mt-4 max-w-full truncate font-mono text-2xl font-bold tracking-wider sm:text-3xl">
                {activeCall.peer_number || '未知号码'}
              </div>

              <div className="mt-1.5 font-mono text-sm text-slate-400">
                {activeCall.state === 'active'
                  ? formatDuration(elapsedSec)
                  : activeCall.direction === 'in'
                    ? '呼入电话'
                    : '呼出电话'}
              </div>

              {/* Audio levels */}
              <div className="mt-6 w-full max-w-xs space-y-2.5 rounded-2xl bg-white/5 p-3.5 text-xs">
                <div className="flex items-center justify-between text-[11px] text-slate-400">
                  <span>音频通道 (/ws/audio)</span>
                  <span className={audioState.connected ? 'text-emerald-400' : 'text-amber-400'}>
                    {audioState.connected ? '8kHz PCM 已连通' : '未连接'}
                  </span>
                </div>
                <div className="flex items-center gap-2">
                  <Volume2 className="h-3.5 w-3.5 shrink-0 text-sky-400" />
                  <div className="h-2 flex-1 overflow-hidden rounded-full bg-slate-800">
                    <div
                      className="h-full rounded-full bg-sky-400 transition-all duration-75"
                      style={{ width: `${audioState.rxLevel}%` }}
                    />
                  </div>
                </div>
                <div className="flex items-center gap-2">
                  {audioState.muted || !audioState.micActive ? (
                    <MicOff className="h-3.5 w-3.5 shrink-0 text-slate-500" />
                  ) : (
                    <Mic className="h-3.5 w-3.5 shrink-0 text-emerald-400" />
                  )}
                  <div className="h-2 flex-1 overflow-hidden rounded-full bg-slate-800">
                    <div
                      className="h-full rounded-full bg-emerald-400 transition-all duration-75"
                      style={{ width: `${audioState.muted ? 0 : audioState.txLevel}%` }}
                    />
                  </div>
                </div>
                {!audioState.connected && activeCall.state !== 'ringing' && (
                  <button
                    type="button"
                    onClick={onReconnectAudio}
                    className="mt-1 w-full rounded-xl bg-blue-600/80 py-1.5 text-xs font-medium text-white hover:bg-blue-600"
                  >
                    点击连接浏览器语音
                  </button>
                )}

                {/* Audio output device selector (iOS 18.4+ Safari native picker & Desktop setSinkId) */}
                {activeCall.state !== 'ringing' && (
                  <div className="border-t border-white/10 pt-2.5">
                    {audioState.canSelectOutput ? (
                      audioState.supportsNativePicker ? (
                        <button
                          type="button"
                          onClick={() => void onSelectAudioOutput()}
                          className="flex w-full items-center justify-between gap-2 rounded-xl bg-white/10 px-3 py-2 text-left text-xs text-white transition active:bg-white/20 hover:bg-white/15"
                        >
                          <span className="inline-flex items-center gap-1.5 text-slate-300">
                            <Volume2 className="h-3.5 w-3.5 text-sky-400" />
                            声音输出
                          </span>
                          <span className="truncate font-medium text-sky-300">
                            {audioState.selectedSinkLabel} ▾
                          </span>
                        </button>
                      ) : (
                        <div className="flex items-center justify-between gap-2">
                          <span className="shrink-0 text-[11px] text-slate-400">声音输出</span>
                          <select
                            value={audioState.selectedSinkId}
                            onChange={(e) => void onSelectAudioOutput(e.target.value)}
                            className="min-w-0 flex-1 truncate rounded-lg border border-white/15 bg-slate-800 px-2 py-1 text-[11px] text-slate-100 outline-none focus:border-sky-400"
                          >
                            {audioState.outputDevices.length === 0 ? (
                              <option value="">系统默认</option>
                            ) : (
                              audioState.outputDevices.map((d) => (
                                <option key={d.deviceId} value={d.deviceId}>
                                  {d.label}
                                </option>
                              ))
                            )}
                          </select>
                        </div>
                      )
                    ) : (
                      <div className="text-[11px] leading-snug text-slate-400">
                        声音输出由系统控制（如切换听筒/扬声器/耳机，请使用系统控制中心或蓝牙设备）
                      </div>
                    )}
                  </div>
                )}
              </div>

              {audioState.notice && (
                <div className="mt-3 w-full max-w-xs rounded-xl border border-amber-400/30 bg-amber-500/10 px-3 py-2 text-[11px] text-amber-200">
                  {audioState.notice}
                </div>
              )}

              {/* DTMF in-call keypad */}
              {showDtmf && activeCall.state === 'active' && (
                <div className="mt-5 w-full max-w-xs">
                  {dtmfEntered && (
                    <div className="mb-2 text-center font-mono text-sm tracking-widest text-sky-300">
                      {dtmfEntered}
                    </div>
                  )}
                  <div className="grid grid-cols-3 gap-2.5">
                    {DIAL_KEYS.map((k) => (
                      <button
                        key={k.digit}
                        type="button"
                        onClick={() => void handleDtmfPress(k.digit)}
                        className="flex h-12 flex-col items-center justify-center rounded-2xl bg-white/10 text-base font-semibold text-white active:bg-white/25 hover:bg-white/15"
                      >
                        {k.digit}
                      </button>
                    ))}
                  </div>
                </div>
              )}

              {/* Call action buttons */}
              <div className="mt-7 flex items-center justify-center gap-6">
                {activeCall.state === 'ringing' ? (
                  <>
                    <button
                      type="button"
                      disabled={busy}
                      onClick={() => void onHangup()}
                      className="flex h-16 w-16 items-center justify-center rounded-full bg-rose-600 text-white shadow-lg shadow-rose-600/30 active:scale-95 hover:bg-rose-500"
                      title="拒接"
                    >
                      <PhoneOff className="h-7 w-7" />
                    </button>
                    <button
                      type="button"
                      disabled={busy}
                      onClick={() => void onAnswer()}
                      className="flex h-16 w-16 items-center justify-center rounded-full bg-emerald-500 text-white shadow-lg shadow-emerald-500/30 active:scale-95 hover:bg-emerald-400"
                      title="接听"
                    >
                      <Phone className="h-7 w-7" />
                    </button>
                  </>
                ) : (
                  <>
                    <button
                      type="button"
                      onClick={onToggleMute}
                      className={`flex h-14 w-14 flex-col items-center justify-center rounded-full transition active:scale-95 ${
                        audioState.muted
                          ? 'bg-white text-slate-900'
                          : 'bg-white/10 text-white hover:bg-white/20'
                      }`}
                      title={audioState.muted ? '取消静音' : '静音'}
                    >
                      {audioState.muted ? <MicOff className="h-5 w-5" /> : <Mic className="h-5 w-5" />}
                    </button>

                    <button
                      type="button"
                      disabled={busy}
                      onClick={() => void onHangup()}
                      className="flex h-16 w-16 items-center justify-center rounded-full bg-rose-600 text-white shadow-lg shadow-rose-600/40 active:scale-95 hover:bg-rose-500"
                      title="挂断"
                    >
                      <PhoneOff className="h-7 w-7" />
                    </button>

                    <button
                      type="button"
                      disabled={activeCall.state !== 'active'}
                      onClick={() => setShowDtmf((v) => !v)}
                      className={`flex h-14 w-14 flex-col items-center justify-center rounded-full transition active:scale-95 disabled:opacity-35 ${
                        showDtmf
                          ? 'bg-white text-slate-900'
                          : 'bg-white/10 text-white hover:bg-white/20'
                      }`}
                      title="DTMF 按键"
                    >
                      <Grid className="h-5 w-5" />
                    </button>
                  </>
                )}
              </div>
            </div>
          ) : (
            /* Idle Dialpad */
            <div className="rounded-3xl border border-slate-200 bg-white p-5 shadow-xs sm:p-6">
              <div className="mb-1 flex items-center justify-between text-xs text-slate-400">
                <span>VoLTE 语音拨号</span>
                <span className={modem.ims_registered ? 'text-emerald-600 font-medium' : 'text-amber-600'}>
                  {modem.ims_registered ? 'VoLTE IMS 已注册' : 'IMS 未注册'}
                </span>
              </div>

              {/* Number input bar */}
              <div className="mt-2 flex items-center gap-2 rounded-2xl border border-slate-200 bg-slate-50 px-3 py-2.5">
                <input
                  type="tel"
                  inputMode="tel"
                  value={dialNumber}
                  onChange={(e) => setDialNumber(e.target.value)}
                  onKeyDown={(e) => {
                    if (e.key === 'Enter') void handleDialClick();
                  }}
                  placeholder="输入电话号码"
                  className="min-w-0 flex-1 bg-transparent text-center font-mono text-2xl font-bold tracking-wider text-slate-900 placeholder-slate-300 outline-none"
                />
                {dialNumber && (
                  <button
                    type="button"
                    onClick={() => setDialNumber((prev) => prev.slice(0, -1))}
                    onContextMenu={(e) => {
                      e.preventDefault();
                      setDialNumber('');
                    }}
                    className="rounded-xl p-2 text-slate-400 active:bg-slate-200 hover:bg-slate-200/70 hover:text-slate-700"
                    title="退格（右键清空）"
                  >
                    <Delete className="h-5 w-5" />
                  </button>
                )}
              </div>

              {/* 3x4 Touch-friendly mobile keypad */}
              <div className="mx-auto mt-5 grid max-w-[270px] grid-cols-3 gap-3.5">
                {DIAL_KEYS.map((k) => (
                  <button
                    key={k.digit}
                    type="button"
                    onClick={() => setDialNumber((prev) => prev + k.digit)}
                    className="flex h-16 w-full flex-col items-center justify-center rounded-full bg-slate-100 text-slate-900 transition active:scale-95 active:bg-blue-100 hover:bg-slate-200/80"
                  >
                    <span className="text-xl font-semibold leading-none">{k.digit}</span>
                    {k.sub && <span className="mt-0.5 text-[9px] font-medium tracking-widest text-slate-400">{k.sub}</span>}
                  </button>
                ))}
              </div>

              <div className="mt-6 flex justify-center">
                <button
                  type="button"
                  disabled={!isOnline || busy || !dialNumber.trim()}
                  onClick={() => void handleDialClick()}
                  className="flex h-16 w-16 items-center justify-center rounded-full bg-emerald-500 text-white shadow-lg shadow-emerald-500/30 transition active:scale-95 hover:bg-emerald-600 disabled:cursor-not-allowed disabled:opacity-45"
                  title="拨打电话"
                >
                  <Phone className="h-7 w-7" />
                </button>
              </div>
            </div>
          )}
        </div>

        {/* Right column: Call history */}
        <div
          className={`md:col-span-6 lg:col-span-7 ${
            !inCall && mobileView !== 'history' ? 'hidden md:block' : 'block'
          }`}
        >
          <div className="flex h-full flex-col rounded-2xl border border-slate-200 bg-white shadow-xs">
            <div className="flex items-center justify-between border-b border-slate-100 px-5 py-3.5">
              <div className="flex items-center gap-2">
                <History className="h-4 w-4 text-blue-600" />
                <h3 className="text-sm font-bold text-slate-900">通话记录</h3>
              </div>
              <span className="text-xs text-slate-400">最近 {calls.length} 条</span>
            </div>

            <div className="flex-1 divide-y divide-slate-100 overflow-y-auto max-h-[540px]">
              {loadingCalls && calls.length === 0 ? (
                <div className="p-8 text-center text-xs text-slate-400">正在加载通话记录...</div>
              ) : calls.length === 0 ? (
                <div className="p-10 text-center text-xs text-slate-400">暂无通话记录</div>
              ) : (
                calls.map((rec) => {
                  const missed = rec.status === 'missed' || rec.status === 'rejected';
                  return (
                    <div
                      key={rec.id}
                      className="flex items-center justify-between gap-3 px-4 py-3 hover:bg-slate-50"
                    >
                      <div className="flex min-w-0 items-center gap-3">
                        <div
                          className={`flex h-9 w-9 shrink-0 items-center justify-center rounded-full ${
                            missed
                              ? 'bg-rose-50 text-rose-600'
                              : rec.direction === 'in'
                                ? 'bg-emerald-50 text-emerald-600'
                                : 'bg-blue-50 text-blue-600'
                          }`}
                        >
                          {missed ? (
                            <PhoneMissed className="h-4 w-4" />
                          ) : rec.direction === 'in' ? (
                            <PhoneIncoming className="h-4 w-4" />
                          ) : (
                            <PhoneOutgoing className="h-4 w-4" />
                          )}
                        </div>
                        <div className="min-w-0">
                          <div className={`truncate font-mono text-sm font-semibold ${missed ? 'text-rose-700' : 'text-slate-900'}`}>
                            {rec.peer_number}
                          </div>
                          <div className="text-[11px] text-slate-400">
                            {formatCallTime(rec.started_at, timezone)} ·{' '}
                            {rec.duration_sec > 0
                              ? `通话 ${formatDuration(rec.duration_sec)}`
                              : rec.status === 'missed'
                                ? '未接来电'
                                : rec.status === 'rejected'
                                  ? '已拒接'
                                  : rec.status === 'active'
                                    ? '通话中'
                                    : '未接通'}
                          </div>
                        </div>
                      </div>

                      <div className="flex shrink-0 items-center gap-1">
                        <button
                          type="button"
                          disabled={!isOnline || inCall || busy}
                          onClick={() => {
                            setDialNumber(rec.peer_number);
                            setMobileView('dialer');
                            void handleDialClick(rec.peer_number);
                          }}
                          className="rounded-lg p-2 text-emerald-600 hover:bg-emerald-50 disabled:opacity-40"
                          title="回拨"
                        >
                          <Phone className="h-4 w-4" />
                        </button>
                        <button
                          type="button"
                          onClick={() => void handleDeleteCall(rec.id)}
                          className="rounded-lg p-2 text-slate-400 hover:bg-rose-50 hover:text-rose-600"
                          title="删除"
                        >
                          <Trash2 className="h-4 w-4" />
                        </button>
                      </div>
                    </div>
                  );
                })
              )}
            </div>
          </div>
        </div>
      </div>
    </div>
  );
}
