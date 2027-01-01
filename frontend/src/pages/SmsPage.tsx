import {
  ArrowLeft,
  MessageSquarePlus,
  RefreshCw,
  Search,
  Send,
  Trash2,
} from 'lucide-react';
import { FormEvent, KeyboardEvent, useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { api } from '../api/client';
import type { ModemRecord, SimProfile, SmsConversation, SmsMessage } from '../api/types';
import { formatDateTime, formatDeliveryTime, formatShortTime } from '../utils/time';

interface SmsPageProps {
  modem: ModemRecord | null;
  timezone: string;
  refreshSignal: number;
  onNotify: (msg: string, tone?: 'info' | 'error') => void;
}

const GSM7_RE =
  /^[@£$¥èéùìòÇ\nØø\rÅåΔ_ΦΓΛΩΠΨΣΘΞÆæßÉ !"#¤%&'()*+,\-./0-9:;<=>?¡A-ZÄÖÑÜ§¿a-zäöñüà^{}\\[~\]|€\f]*$/;

function estimateSegments(text: string): { encoding: 'GSM-7' | 'UCS2'; chars: number; segments: number } {
  if (!text) return { encoding: 'GSM-7', chars: 0, segments: 0 };
  if (GSM7_RE.test(text)) {
    const extCount = (text.match(/[\^{}\\[~\]|€\f]/g) || []).length;
    const septets = text.length + extCount;
    const segments = septets <= 160 ? 1 : Math.ceil(septets / 153);
    return { encoding: 'GSM-7', chars: septets, segments };
  }
  const units = text.length; // JS string length is UTF-16 code units
  const segments = units <= 70 ? 1 : Math.ceil(units / 67);
  return { encoding: 'UCS2', chars: units, segments };
}

export function SmsPage({ modem, timezone, refreshSignal, onNotify }: SmsPageProps) {
  const [conversations, setConversations] = useState<SmsConversation[]>([]);
  const [availableIccids, setAvailableIccids] = useState<string[]>([]);
  const [simProfiles, setSimProfiles] = useState<Record<string, SimProfile>>({});
  const [selectedIccid, setSelectedIccid] = useState<string>('');
  const [searchText, setSearchText] = useState('');
  const [selectedPeer, setSelectedPeer] = useState<string | null>(null);
  const [composingNew, setComposingNew] = useState(false);
  const [newRecipient, setNewRecipient] = useState('');
  const [messages, setMessages] = useState<SmsMessage[]>([]);
  const [draft, setDraft] = useState('');
  const [loadingList, setLoadingList] = useState(false);
  const [loadingMsgs, setLoadingMsgs] = useState(false);
  const [sending, setSending] = useState(false);
  const [syncing, setSyncing] = useState(false);

  const bottomRef = useRef<HTMLDivElement | null>(null);
  const imei = modem?.imei ?? null;
  const isOnline = Boolean(modem && modem.status === 'online' && modem.connected !== false);

  const loadConversations = useCallback(async () => {
    if (!imei) return;
    setLoadingList(true);
    try {
      const res = await api.listConversations(imei, {
        q: searchText.trim() || undefined,
        sim_iccid: selectedIccid || undefined,
      });
      setConversations(res.conversations);
      setAvailableIccids(res.available_iccids);
      setSimProfiles(res.sim_profiles ?? {});
    } catch (e) {
      onNotify(e instanceof Error ? e.message : '加载短信会话失败', 'error');
    } finally {
      setLoadingList(false);
    }
  }, [imei, searchText, selectedIccid, onNotify]);

  const loadMessages = useCallback(
    async (peer: string) => {
      if (!imei) return;
      setLoadingMsgs(true);
      try {
        const res = await api.getConversationMessages(imei, peer, selectedIccid || undefined);
        setMessages(res.messages);
        // Refresh unread badge in list quietly
        setConversations((prev) =>
          prev.map((c) => (c.peer_number === peer ? { ...c, unread_count: 0 } : c)),
        );
      } catch (e) {
        onNotify(e instanceof Error ? e.message : '加载消息详情失败', 'error');
      } finally {
        setLoadingMsgs(false);
      }
    },
    [imei, selectedIccid, onNotify],
  );

  // Reset active peer when switching modem
  useEffect(() => {
    setSelectedPeer(null);
    setComposingNew(false);
    setMessages([]);
  }, [imei]);

  useEffect(() => {
    const timer = window.setTimeout(() => {
      void loadConversations();
    }, 150);
    return () => window.clearTimeout(timer);
  }, [loadConversations, refreshSignal]);

  useEffect(() => {
    if (selectedPeer && !composingNew) {
      void loadMessages(selectedPeer);
    }
  }, [selectedPeer, composingNew, loadMessages, refreshSignal]);

  useEffect(() => {
    bottomRef.current?.scrollIntoView({ behavior: 'smooth' });
  }, [messages.length, selectedPeer]);

  const segmentInfo = useMemo(() => estimateSegments(draft), [draft]);

  if (!modem) {
    return (
      <div className="rounded-2xl border border-dashed border-slate-300 bg-white px-6 py-20 text-center text-sm text-slate-500">
        暂无可用模组，连接 EC20 后即可收发短信。
      </div>
    );
  }

  const handleSync = async () => {
    if (!imei) return;
    setSyncing(true);
    try {
      const res = await api.syncSms(imei);
      onNotify(res.synced_count > 0 ? `已同步并清理 ${res.synced_count} 条存量短信` : '无新增存量短信');
      await loadConversations();
      if (selectedPeer) await loadMessages(selectedPeer);
    } catch (e) {
      onNotify(e instanceof Error ? e.message : '同步短信失败', 'error');
    } finally {
      setSyncing(false);
    }
  };

  const handleSend = async (e?: FormEvent) => {
    e?.preventDefault();
    if (!imei || sending) return;
    const target = (composingNew ? newRecipient : selectedPeer || '').trim();
    const content = draft.trim();
    if (!target) {
      onNotify('请先输入收件人号码', 'error');
      return;
    }
    if (!content) return;

    setSending(true);
    try {
      const res = await api.sendSms(imei, target, content);
      setDraft('');
      const peer = res.message.peer_number;
      setComposingNew(false);
      setNewRecipient('');
      setSelectedPeer(peer);
      await loadConversations();
      await loadMessages(peer);
      onNotify('短信发送成功');
    } catch (err) {
      onNotify(err instanceof Error ? err.message : '短信发送失败', 'error');
    } finally {
      setSending(false);
    }
  };

  const handleComposerKeyDown = (e: KeyboardEvent<HTMLTextAreaElement>) => {
    if ((e.metaKey || e.ctrlKey) && e.key === 'Enter') {
      e.preventDefault();
      void handleSend();
    }
  };

  const handleDeleteMessage = async (msgId: number) => {
    if (!imei) return;
    try {
      await api.deleteSms(imei, msgId);
      setMessages((prev) => prev.filter((m) => m.id !== msgId));
      await loadConversations();
    } catch (e) {
      onNotify(e instanceof Error ? e.message : '删除失败', 'error');
    }
  };

  const handleDeleteConversation = async (peer: string) => {
    if (!imei || !window.confirm(`确认删除与 ${peer} 的全部短信记录？`)) return;
    try {
      await api.deleteConversation(imei, peer);
      setSelectedPeer(null);
      setMessages([]);
      await loadConversations();
      onNotify(`已删除与 ${peer} 的会话`);
    } catch (e) {
      onNotify(e instanceof Error ? e.message : '删除会话失败', 'error');
    }
  };

  const showDetailOnMobile = composingNew || selectedPeer !== null;

  const resolveSimLabel = (iccid: string | null | undefined): string => {
    const clean = (iccid || '').trim();
    if (!clean) return '';
    const fromMap = simProfiles[clean]?.display_label;
    if (fromMap) return fromMap;
    if (modem.sim_iccid === clean && modem.sim_display_label) {
      return modem.sim_display_label;
    }
    return '';
  };

  return (
    <div className="flex h-[calc(100vh-10.5rem)] min-h-[480px] overflow-hidden rounded-2xl border border-slate-200 bg-white shadow-xs md:h-[calc(100vh-7.5rem)]">
      {/* Left pane: conversation list */}
      <aside
        className={`flex w-full shrink-0 flex-col border-r border-slate-200 md:w-80 lg:w-96 ${
          showDetailOnMobile ? 'hidden md:flex' : 'flex'
        }`}
      >
        <div className="space-y-2.5 border-b border-slate-200 p-3.5">
          <div className="flex items-center justify-between gap-2">
            <h2 className="text-sm font-bold text-slate-900">短信会话</h2>
            <div className="flex items-center gap-1.5">
              <button
                type="button"
                disabled={!isOnline || syncing}
                onClick={handleSync}
                title="立即扫描模组 ME / SIM 卡存量短信"
                className="inline-flex items-center gap-1 rounded-lg border border-slate-200 px-2.5 py-1.5 text-xs font-medium text-slate-600 hover:bg-slate-50 disabled:opacity-50"
              >
                <RefreshCw className={`h-3.5 w-3.5 ${syncing ? 'animate-spin' : ''}`} />
                同步
              </button>
              <button
                type="button"
                disabled={!isOnline}
                onClick={() => {
                  setComposingNew(true);
                  setSelectedPeer(null);
                  setMessages([]);
                }}
                className="inline-flex items-center gap-1 rounded-lg bg-blue-600 px-2.5 py-1.5 text-xs font-semibold text-white hover:bg-blue-700 disabled:opacity-50"
              >
                <MessageSquarePlus className="h-3.5 w-3.5" />
                新短信
              </button>
            </div>
          </div>

          <div className="relative">
            <Search className="pointer-events-none absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-slate-400" />
            <input
              type="text"
              value={searchText}
              onChange={(e) => setSearchText(e.target.value)}
              placeholder="搜索号码或短信内容..."
              className="w-full rounded-xl border border-slate-200 bg-slate-50 py-1.5 pl-8 pr-3 text-xs text-slate-800 outline-none focus:border-blue-500 focus:bg-white"
            />
          </div>

          {availableIccids.length > 1 && (
            <select
              value={selectedIccid}
              onChange={(e) => setSelectedIccid(e.target.value)}
              className="w-full rounded-xl border border-slate-200 bg-slate-50 px-2.5 py-1.5 font-mono text-[11px] text-slate-700 outline-none focus:border-blue-500"
            >
              <option value="">全部 SIM / eSIM 卡 ({availableIccids.length})</option>
              {availableIccids.map((id) => {
                const prof = simProfiles[id];
                const label = prof?.display_label
                  ? `${prof.display_label} (…${id.slice(-6)})`
                  : `ICCID: ${id}`;
                return (
                  <option key={id} value={id}>
                    {label}
                  </option>
                );
              })}
            </select>
          )}
        </div>

        <div className="flex-1 overflow-y-auto divide-y divide-slate-100">
          {loadingList && conversations.length === 0 ? (
            <div className="p-6 text-center text-xs text-slate-400">正在加载会话...</div>
          ) : conversations.length === 0 ? (
            <div className="p-8 text-center text-xs text-slate-400">
              {searchText ? '没有匹配的短信记录' : '暂无短信会话，可点击右上角“新短信”发送'}
            </div>
          ) : (
            conversations.map((conv) => {
              const active = !composingNew && selectedPeer === conv.peer_number;
              const convSimLabel = resolveSimLabel(conv.sim_iccid);
              return (
                <button
                  key={conv.peer_number}
                  type="button"
                  onClick={() => {
                    setComposingNew(false);
                    setSelectedPeer(conv.peer_number);
                  }}
                  className={`flex w-full items-start gap-3 px-4 py-3 text-left transition ${
                    active ? 'bg-blue-50/80' : 'hover:bg-slate-50'
                  }`}
                >
                  <div
                    className={`flex h-9 w-9 shrink-0 items-center justify-center rounded-full text-xs font-bold ${
                      active ? 'bg-blue-600 text-white' : 'bg-slate-200 text-slate-700'
                    }`}
                  >
                    {conv.peer_number.slice(-2)}
                  </div>
                  <div className="min-w-0 flex-1">
                    <div className="flex items-center justify-between gap-2">
                      <span className="truncate font-mono text-sm font-semibold text-slate-900">
                        {conv.peer_number}
                      </span>
                      <span className="shrink-0 text-[11px] text-slate-400">
                        {formatShortTime(conv.last_sms_timestamp || conv.last_created_at, timezone)}
                      </span>
                    </div>
                    {convSimLabel && (
                      <div className="mt-0.5 truncate text-[10px] text-slate-400">
                        {convSimLabel}
                      </div>
                    )}
                    <div className="mt-0.5 flex items-center justify-between gap-2">
                      <p className="truncate text-xs text-slate-500">
                        {conv.last_direction === 'out' ? '我: ' : ''}
                        {conv.last_content}
                      </p>
                      {conv.unread_count > 0 && (
                        <span className="shrink-0 rounded-full bg-blue-600 px-1.5 py-0.5 text-[10px] font-bold text-white">
                          {conv.unread_count}
                        </span>
                      )}
                    </div>
                  </div>
                </button>
              );
            })
          )}
        </div>
      </aside>

      {/* Right pane: chat thread or new SMS composer */}
      <section
        className={`flex flex-1 flex-col bg-slate-50/60 ${
          showDetailOnMobile ? 'flex' : 'hidden md:flex'
        }`}
      >
        {!composingNew && !selectedPeer ? (
          <div className="flex flex-1 flex-col items-center justify-center p-8 text-center text-slate-400">
            <MessageSquarePlus className="mb-3 h-10 w-10 text-slate-300" />
            <p className="text-sm font-medium text-slate-600">选择左侧会话查看详情，或发送新短信</p>
            <p className="mt-1 text-xs">收到新短信时通过 WebSocket 自动推送，无需刷新页面</p>
          </div>
        ) : (
          <>
            {/* Thread header */}
            <div className="flex items-center justify-between gap-3 border-b border-slate-200 bg-white px-4 py-3">
              <div className="flex min-w-0 flex-1 items-center gap-2.5">
                <button
                  type="button"
                  onClick={() => {
                    setSelectedPeer(null);
                    setComposingNew(false);
                  }}
                  className="rounded-lg p-1 text-slate-500 hover:bg-slate-100 md:hidden"
                >
                  <ArrowLeft className="h-5 w-5" />
                </button>
                {composingNew ? (
                  <div className="flex flex-1 items-center gap-2">
                    <span className="shrink-0 text-xs font-medium text-slate-500">收件人:</span>
                    <input
                      type="text"
                      autoFocus
                      value={newRecipient}
                      onChange={(e) => setNewRecipient(e.target.value)}
                      placeholder="输入手机号或短号（如 10001 / +86138...）"
                      className="w-full rounded-lg border border-slate-200 bg-slate-50 px-2.5 py-1.5 font-mono text-sm text-slate-900 outline-none focus:border-blue-500 focus:bg-white"
                    />
                  </div>
                ) : (
                  <div className="min-w-0">
                    <h3 className="truncate font-mono text-sm font-bold text-slate-900">
                      {selectedPeer}
                    </h3>
                    <p className="text-[11px] text-slate-400">共 {messages.length} 条记录</p>
                  </div>
                )}
              </div>

              {!composingNew && selectedPeer && (
                <button
                  type="button"
                  onClick={() => handleDeleteConversation(selectedPeer)}
                  className="inline-flex items-center gap-1 rounded-lg px-2.5 py-1.5 text-xs text-rose-600 hover:bg-rose-50"
                >
                  <Trash2 className="h-3.5 w-3.5" />
                  删除会话
                </button>
              )}
            </div>

            {/* Messages list */}
            <div className="flex-1 space-y-3 overflow-y-auto p-4">
              {composingNew ? (
                <div className="py-12 text-center text-xs text-slate-400">
                  支持中英文自动切换 GSM-7 / UCS2，超长短信将通过 UDH 自动拆分发送
                </div>
              ) : loadingMsgs && messages.length === 0 ? (
                <div className="py-12 text-center text-xs text-slate-400">正在加载消息...</div>
              ) : (
                messages.map((msg) => {
                  const isOut = msg.direction === 'out';
                  const simLabel = resolveSimLabel(msg.sim_iccid);
                  return (
                    <div key={msg.id} className={`group flex ${isOut ? 'justify-end' : 'justify-start'}`}>
                      <div className={`max-w-[85%] sm:max-w-[75%] ${isOut ? 'items-end' : 'items-start'} flex flex-col`}>
                        <div
                          className={`rounded-2xl px-4 py-2.5 text-sm leading-relaxed whitespace-pre-wrap break-words shadow-xs ${
                            isOut
                              ? msg.status === 'failed'
                                ? 'rounded-br-sm bg-rose-600 text-white'
                                : 'rounded-br-sm bg-blue-600 text-white'
                              : 'rounded-bl-sm border border-slate-200 bg-white text-slate-800'
                          }`}
                        >
                          {msg.content}
                        </div>
                        <div
                          className="mt-1 flex flex-wrap items-center gap-x-2 gap-y-0.5 px-1 text-[11px] text-slate-400"
                          title={
                            isOut
                              ? `发送时间: ${formatDateTime(msg.created_at, timezone)}${msg.sim_iccid ? `\nSIM ICCID: ${msg.sim_iccid}` : ''}`
                              : `短信中心时间: ${formatDateTime(msg.sms_timestamp, timezone)}\n实际送达时间: ${formatDateTime(msg.created_at, timezone)}${msg.sim_iccid ? `\nSIM ICCID: ${msg.sim_iccid}` : ''}`
                          }
                        >
                          {simLabel && <span>{simLabel} ·</span>}
                          {isOut ? (
                            <span>{formatDateTime(msg.sms_timestamp || msg.created_at, timezone)}</span>
                          ) : (
                            <>
                              <span>{formatDateTime(msg.sms_timestamp || msg.created_at, timezone)}</span>
                              {msg.created_at && (
                                <span className="text-slate-500">
                                  · 送达 {formatDeliveryTime(msg.sms_timestamp, msg.created_at, timezone)}
                                </span>
                              )}
                            </>
                          )}
                          <span>· {msg.encoding.toUpperCase()}</span>
                          {msg.segment_count > 1 && <span>· {msg.segment_count}段拼接</span>}
                          {msg.status === 'failed' && <span className="font-medium text-rose-600">发送失败</span>}
                          <button
                            type="button"
                            onClick={() => handleDeleteMessage(msg.id)}
                            className="opacity-60 transition hover:text-rose-600 group-hover:opacity-100"
                            title="删除该条记录"
                          >
                            <Trash2 className="h-3 w-3" />
                          </button>
                        </div>
                      </div>
                    </div>
                  );
                })
              )}
              <div ref={bottomRef} />
            </div>

            {/* Composer */}
            <form onSubmit={handleSend} className="border-t border-slate-200 bg-white p-3">
              <div className="flex items-end gap-2">
                <textarea
                  rows={2}
                  value={draft}
                  onChange={(e) => setDraft(e.target.value)}
                  onKeyDown={handleComposerKeyDown}
                  disabled={!isOnline || sending}
                  placeholder={
                    isOnline ? '输入短信内容（Ctrl/Cmd + Enter 发送）...' : '当前模组离线，暂不可发送'
                  }
                  className="max-h-36 flex-1 resize-none rounded-xl border border-slate-200 bg-slate-50 px-3 py-2 text-sm text-slate-900 outline-none focus:border-blue-500 focus:bg-white disabled:opacity-60"
                />
                <button
                  type="submit"
                  disabled={!isOnline || sending || !draft.trim()}
                  className="inline-flex h-10 shrink-0 items-center gap-1.5 rounded-xl bg-blue-600 px-4 text-xs font-semibold text-white shadow-xs transition hover:bg-blue-700 disabled:cursor-not-allowed disabled:opacity-50"
                >
                  <Send className="h-3.5 w-3.5" />
                  {sending ? '发送中' : '发送'}
                </button>
              </div>
              <div className="mt-1.5 flex items-center justify-between px-1 text-[11px] text-slate-400">
                <span>
                  编码: {segmentInfo.encoding} · 字符单位: {segmentInfo.chars} · 预计 {segmentInfo.segments || 1} 条分段
                </span>
                <span>PDU 模式 (AT+CMGF=0)</span>
              </div>
            </form>
          </>
        )}
      </section>
    </div>
  );
}
