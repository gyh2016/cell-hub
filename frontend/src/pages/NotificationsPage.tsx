import {
  Bell,
  CheckCircle2,
  Edit3,
  Plus,
  RefreshCw,
  Send,
  Trash2,
  Webhook,
  Wifi,
  WifiOff,
  X,
  XCircle,
} from 'lucide-react';
import { FormEvent, useCallback, useEffect, useState } from 'react';
import { api } from '../api/client';
import type { FeishuAppStatus, ModemRecord, NotificationChannel } from '../api/types';

interface NotificationsPageProps {
  modems: ModemRecord[];
  onNotify: (msg: string, tone?: 'info' | 'error') => void;
}

const EVENT_OPTIONS: { key: string; label: string }[] = [
  { key: 'sms_received', label: '收到新短信' },
  { key: 'call_ringing', label: '收到新来电' },
  { key: 'call_missed', label: '未接来电' },
  { key: 'modem_offline', label: '模组离线告警' },
  { key: 'modem_online', label: '模组上线恢复' },
];

const CHANNEL_LABELS: Record<string, string> = {
  feishu_app: '飞书应用（双向短信）',
  feishu: '飞书群 Webhook',
  webhook: '通用 Webhook',
};

type EditableChannelType = 'feishu_app' | 'feishu' | 'webhook';

interface FormState {
  id: number | null;
  name: string;
  channel_type: EditableChannelType;
  enabled: boolean;
  modem_imei: string;
  events: string[];
  webhook_url: string;
  secret: string;
  app_id: string;
  app_secret: string;
  receive_id: string;
  allowed_open_ids: string;
}

const EMPTY_FORM: FormState = {
  id: null,
  name: '',
  channel_type: 'feishu_app',
  enabled: true,
  modem_imei: '',
  events: ['sms_received', 'call_ringing', 'call_missed', 'modem_offline'],
  webhook_url: '',
  secret: '',
  app_id: '',
  app_secret: '',
  receive_id: '',
  allowed_open_ids: '',
};

export function NotificationsPage({ modems, onNotify }: NotificationsPageProps) {
  const [items, setItems] = useState<NotificationChannel[]>([]);
  const [feishuStatus, setFeishuStatus] = useState<FeishuAppStatus | null>(null);
  const [loading, setLoading] = useState(true);
  const [modalOpen, setModalOpen] = useState(false);
  const [form, setForm] = useState<FormState>(EMPTY_FORM);
  const [saving, setSaving] = useState(false);
  const [testingId, setTestingId] = useState<number | null>(null);
  const [lastTest, setLastTest] = useState<Record<number, { ok: boolean; text: string }>>({});

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const res = await api.listNotifications();
      setItems(res.notifications);
      setFeishuStatus(res.feishu_app_status ?? null);
    } catch (e) {
      onNotify(e instanceof Error ? e.message : '加载通知配置失败', 'error');
    } finally {
      setLoading(false);
    }
  }, [onNotify]);

  useEffect(() => {
    void load();
  }, [load]);

  const openCreate = () => {
    setForm(EMPTY_FORM);
    setModalOpen(true);
  };

  const openEdit = (item: NotificationChannel) => {
    const ct: EditableChannelType =
      item.channel_type === 'feishu_app'
        ? 'feishu_app'
        : item.channel_type === 'webhook'
          ? 'webhook'
          : 'feishu';
    setForm({
      id: item.id,
      name: item.name,
      channel_type: ct,
      enabled: item.enabled,
      modem_imei: item.modem_imei || '',
      events: item.events.length > 0 ? item.events : ['sms_received'],
      webhook_url: String(item.config?.webhook_url || ''),
      secret: String(item.config?.secret || ''),
      app_id: String(item.config?.app_id || ''),
      app_secret: String(item.config?.app_secret || ''),
      receive_id: String(item.config?.receive_id || ''),
      allowed_open_ids: String(item.config?.allowed_open_ids || ''),
    });
    setModalOpen(true);
  };

  const toggleEvent = (evKey: string) => {
    setForm((prev) => ({
      ...prev,
      events: prev.events.includes(evKey)
        ? prev.events.filter((k) => k !== evKey)
        : [...prev.events, evKey],
    }));
  };

  const handleSave = async (e: FormEvent) => {
    e.preventDefault();
    if (!form.name.trim()) {
      onNotify('请填写通道名称', 'error');
      return;
    }
    if (form.channel_type === 'feishu_app') {
      if (!form.app_id.trim() || !form.app_secret.trim()) {
        onNotify('请填写飞书自建应用的 App ID 和 App Secret', 'error');
        return;
      }
    } else if (!form.webhook_url.trim()) {
      onNotify('请填写 Webhook URL', 'error');
      return;
    }
    if (form.events.length === 0) {
      onNotify('请至少勾选一个触发事件', 'error');
      return;
    }
    setSaving(true);
    const config: Record<string, unknown> =
      form.channel_type === 'feishu_app'
        ? {
            app_id: form.app_id.trim(),
            app_secret: form.app_secret.trim(),
            ...(form.receive_id.trim() ? { receive_id: form.receive_id.trim() } : {}),
            ...(form.allowed_open_ids.trim()
              ? { allowed_open_ids: form.allowed_open_ids.trim() }
              : {}),
          }
        : {
            webhook_url: form.webhook_url.trim(),
            ...(form.secret.trim() ? { secret: form.secret.trim() } : {}),
          };

    const payload = {
      name: form.name.trim(),
      channel_type: form.channel_type,
      enabled: form.enabled,
      modem_imei: form.modem_imei.trim() || null,
      events: form.events,
      config,
    };
    try {
      if (form.id === null) {
        await api.createNotification(payload);
        onNotify('通知通道已创建');
      } else {
        await api.updateNotification(form.id, payload);
        onNotify('通知通道已更新');
      }
      setModalOpen(false);
      await load();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : '保存失败', 'error');
    } finally {
      setSaving(false);
    }
  };

  const handleToggleEnabled = async (item: NotificationChannel) => {
    try {
      await api.updateNotification(item.id, { enabled: !item.enabled });
      await load();
    } catch (e) {
      onNotify(e instanceof Error ? e.message : '切换失败', 'error');
    }
  };

  const handleDelete = async (item: NotificationChannel) => {
    if (!window.confirm(`确认删除通知通道「${item.name}」？`)) return;
    try {
      await api.deleteNotification(item.id);
      await load();
      onNotify('已删除通知通道');
    } catch (e) {
      onNotify(e instanceof Error ? e.message : '删除失败', 'error');
    }
  };

  const handleTest = async (item: NotificationChannel) => {
    setTestingId(item.id);
    try {
      const res = await api.testNotification(item.id);
      setLastTest((prev) => ({
        ...prev,
        [item.id]: { ok: res.ok, text: `${res.detail} (${res.elapsed_ms}ms)` },
      }));
      onNotify(res.ok ? `测试推送成功: ${res.detail}` : `测试推送失败: ${res.detail}`, res.ok ? 'info' : 'error');
    } catch (e) {
      const msg = e instanceof Error ? e.message : '测试请求失败';
      setLastTest((prev) => ({ ...prev, [item.id]: { ok: false, text: msg } }));
      onNotify(msg, 'error');
    } finally {
      setTestingId(null);
    }
  };

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-3 rounded-2xl border border-slate-200 bg-white p-4 shadow-xs sm:p-5">
        <div>
          <div className="flex items-center gap-2">
            <Bell className="h-4 w-4 text-blue-600" />
            <h2 className="text-base font-bold text-slate-900">通知转发</h2>
          </div>
          <p className="mt-1 text-xs text-slate-500">
            支持「飞书应用机器人」（长连接双向收发/回复短信，无需公网 IP）、单向飞书群 Webhook 与通用 Webhook。
          </p>
        </div>
        <div className="flex items-center gap-2">
          <button
            type="button"
            onClick={() => void load()}
            className="inline-flex items-center gap-1 rounded-xl border border-slate-200 px-3 py-2 text-xs font-medium text-slate-600 hover:bg-slate-50"
          >
            <RefreshCw className="h-3.5 w-3.5" />
            刷新状态
          </button>
          <button
            type="button"
            onClick={openCreate}
            className="inline-flex items-center gap-1.5 rounded-xl bg-blue-600 px-3.5 py-2 text-xs font-semibold text-white shadow-xs hover:bg-blue-700"
          >
            <Plus className="h-4 w-4" />
            添加通道
          </button>
        </div>
      </div>

      {/* Feishu App WS long-connection status banner */}
      {feishuStatus?.configured && (
        <div
          className={`flex flex-wrap items-center justify-between gap-2 rounded-2xl border px-4 py-3 text-xs ${
            feishuStatus.connected
              ? 'border-emerald-200 bg-emerald-50 text-emerald-800'
              : 'border-amber-200 bg-amber-50 text-amber-800'
          }`}
        >
          <div className="flex items-center gap-2">
            {feishuStatus.connected ? (
              <Wifi className="h-4 w-4 text-emerald-600" />
            ) : (
              <WifiOff className="h-4 w-4 text-amber-600" />
            )}
            <span className="font-semibold">
              飞书双向长连接（{feishuStatus.channel_name}）：
              {feishuStatus.connected ? '已在线' : '连接中 / 未就绪'}
            </span>
            <span className="font-mono text-[11px] opacity-80">
              {feishuStatus.bound_receive_id
                ? `已绑定会话 ${feishuStatus.bound_receive_id}`
                : '尚未绑定会话（请在飞书给机器人发送 /bind）'}
            </span>
          </div>
          {feishuStatus.last_error && (
            <span className="truncate font-mono text-[11px] text-rose-700">
              {feishuStatus.last_error}
            </span>
          )}
        </div>
      )}

      {loading ? (
        <div className="rounded-2xl border border-slate-200 bg-white p-10 text-center text-xs text-slate-400">
          正在加载通知通道...
        </div>
      ) : items.length === 0 ? (
        <div className="flex flex-col items-center justify-center rounded-2xl border border-dashed border-slate-300 bg-white px-6 py-16 text-center">
          <Webhook className="mb-3 h-9 w-9 text-slate-300" />
          <p className="text-sm font-semibold text-slate-700">尚未配置通知转发通道</p>
          <p className="mt-1 max-w-sm text-xs text-slate-500">
            添加飞书群机器人或通用 Webhook 后，模组收到短信、来电或掉线时将第一时间推送通知。
          </p>
          <button
            type="button"
            onClick={openCreate}
            className="mt-4 inline-flex items-center gap-1.5 rounded-xl bg-blue-600 px-4 py-2 text-xs font-semibold text-white hover:bg-blue-700"
          >
            <Plus className="h-4 w-4" />
            立即配置
          </button>
        </div>
      ) : (
        <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
          {items.map((item) => {
            const testResult = lastTest[item.id];
            return (
              <div
                key={item.id}
                className="flex flex-col justify-between rounded-2xl border border-slate-200 bg-white p-4 shadow-xs sm:p-5"
              >
                <div>
                  <div className="flex items-start justify-between gap-3">
                    <div className="min-w-0">
                      <div className="flex flex-wrap items-center gap-2">
                        <h3 className="truncate text-sm font-bold text-slate-900">{item.name}</h3>
                        <span
                          className={`rounded-md px-2 py-0.5 text-[11px] font-medium ${
                            item.channel_type === 'feishu_app'
                              ? 'bg-emerald-50 text-emerald-700 ring-1 ring-emerald-200'
                              : item.channel_type === 'feishu'
                                ? 'bg-sky-50 text-sky-700 ring-1 ring-sky-200'
                                : 'bg-violet-50 text-violet-700 ring-1 ring-violet-200'
                          }`}
                        >
                          {CHANNEL_LABELS[item.channel_type] ?? item.channel_type}
                        </span>
                      </div>
                      <p className="mt-1 truncate font-mono text-[11px] text-slate-400">
                        {item.channel_type === 'feishu_app'
                          ? `App ID: ${String(item.config?.app_id || '--')} · 目标: ${String(item.config?.receive_id || '待 /bind 绑定')}`
                          : String(item.config?.webhook_url || '--')}
                      </p>
                    </div>

                    {/* Enable switch */}
                    <button
                      type="button"
                      onClick={() => void handleToggleEnabled(item)}
                      className={`relative inline-flex h-6 w-11 shrink-0 items-center rounded-full transition ${
                        item.enabled ? 'bg-blue-600' : 'bg-slate-200'
                      }`}
                      title={item.enabled ? '点击禁用' : '点击启用'}
                    >
                      <span
                        className={`inline-block h-4 w-4 transform rounded-full bg-white shadow transition ${
                          item.enabled ? 'translate-x-6' : 'translate-x-1'
                        }`}
                      />
                    </button>
                  </div>

                  <div className="mt-3 flex flex-wrap gap-1.5">
                    {item.events.map((ev) => (
                      <span
                        key={ev}
                        className="rounded-lg bg-slate-100 px-2 py-0.5 text-[11px] text-slate-600"
                      >
                        {EVENT_OPTIONS.find((o) => o.key === ev)?.label ?? ev}
                      </span>
                    ))}
                    <span className="rounded-lg bg-slate-50 px-2 py-0.5 font-mono text-[11px] text-slate-400">
                      {item.modem_imei ? `IMEI ...${item.modem_imei.slice(-6)}` : '全部模组'}
                    </span>
                  </div>

                  {testResult && (
                    <div
                      className={`mt-3 flex items-center gap-1.5 rounded-xl px-3 py-1.5 text-[11px] ${
                        testResult.ok ? 'bg-emerald-50 text-emerald-700' : 'bg-rose-50 text-rose-700'
                      }`}
                    >
                      {testResult.ok ? (
                        <CheckCircle2 className="h-3.5 w-3.5 shrink-0" />
                      ) : (
                        <XCircle className="h-3.5 w-3.5 shrink-0" />
                      )}
                      <span className="truncate">{testResult.text}</span>
                    </div>
                  )}
                </div>

                <div className="mt-4 flex items-center justify-end gap-2 border-t border-slate-100 pt-3">
                  <button
                    type="button"
                    disabled={testingId === item.id}
                    onClick={() => void handleTest(item)}
                    className="inline-flex items-center gap-1 rounded-xl border border-slate-200 px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50 disabled:opacity-50"
                  >
                    <Send className="h-3.5 w-3.5" />
                    {testingId === item.id ? '发送中...' : '测试推送'}
                  </button>
                  <button
                    type="button"
                    onClick={() => openEdit(item)}
                    className="inline-flex items-center gap-1 rounded-xl border border-slate-200 px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50"
                  >
                    <Edit3 className="h-3.5 w-3.5" />
                    编辑
                  </button>
                  <button
                    type="button"
                    onClick={() => void handleDelete(item)}
                    className="inline-flex items-center gap-1 rounded-xl border border-rose-200 px-3 py-1.5 text-xs font-medium text-rose-600 hover:bg-rose-50"
                  >
                    <Trash2 className="h-3.5 w-3.5" />
                    删除
                  </button>
                </div>
              </div>
            );
          })}
        </div>
      )}

      {/* Create / Edit Modal */}
      {modalOpen && (
        <div className="fixed inset-0 z-50 flex items-end justify-center bg-slate-900/50 p-0 backdrop-blur-xs sm:items-center sm:p-4">
          <div className="max-h-[90vh] w-full overflow-y-auto rounded-t-3xl bg-white p-5 shadow-2xl sm:max-w-lg sm:rounded-2xl sm:p-6">
            <div className="flex items-center justify-between border-b border-slate-100 pb-3">
              <h3 className="text-base font-bold text-slate-900">
                {form.id === null ? '添加通知通道' : '编辑通知通道'}
              </h3>
              <button
                type="button"
                onClick={() => setModalOpen(false)}
                className="rounded-lg p-1.5 text-slate-400 hover:bg-slate-100"
              >
                <X className="h-4 w-4" />
              </button>
            </div>

            <form onSubmit={handleSave} className="mt-4 space-y-4">
              <div>
                <label className="mb-1 block text-xs font-medium text-slate-700">通道类型</label>
                <div className="grid grid-cols-1 gap-2 sm:grid-cols-3">
                  {(['feishu_app', 'feishu', 'webhook'] as const).map((ct) => (
                    <button
                      key={ct}
                      type="button"
                      onClick={() => setForm((f) => ({ ...f, channel_type: ct }))}
                      className={`rounded-xl border px-3 py-2.5 text-xs font-semibold transition ${
                        form.channel_type === ct
                          ? 'border-blue-500 bg-blue-50 text-blue-700'
                          : 'border-slate-200 bg-white text-slate-600 hover:bg-slate-50'
                      }`}
                    >
                      {CHANNEL_LABELS[ct]}
                    </button>
                  ))}
                </div>
              </div>

              <div>
                <label className="mb-1 block text-xs font-medium text-slate-700">通道名称</label>
                <input
                  type="text"
                  required
                  value={form.name}
                  onChange={(e) => setForm((f) => ({ ...f, name: e.target.value }))}
                  placeholder={
                    form.channel_type === 'feishu_app'
                      ? '例如：CellHub 飞书短信助手'
                      : form.channel_type === 'feishu'
                        ? '例如：家庭飞书通知群'
                        : '例如：Home Assistant Webhook'
                  }
                  className="w-full rounded-xl border border-slate-200 bg-slate-50 px-3 py-2 text-sm outline-none focus:border-blue-500 focus:bg-white"
                />
              </div>

              {form.channel_type === 'feishu_app' ? (
                <>
                  <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                    <div>
                      <label className="mb-1 block text-xs font-medium text-slate-700">App ID</label>
                      <input
                        type="text"
                        required
                        value={form.app_id}
                        onChange={(e) => setForm((f) => ({ ...f, app_id: e.target.value }))}
                        placeholder="cli_xxxxxxxxxx"
                        className="w-full rounded-xl border border-slate-200 bg-slate-50 px-3 py-2 font-mono text-xs outline-none focus:border-blue-500 focus:bg-white"
                      />
                    </div>
                    <div>
                      <label className="mb-1 block text-xs font-medium text-slate-700">App Secret</label>
                      <input
                        type="password"
                        required
                        value={form.app_secret}
                        onChange={(e) => setForm((f) => ({ ...f, app_secret: e.target.value }))}
                        placeholder="填写应用凭证 App Secret"
                        className="w-full rounded-xl border border-slate-200 bg-slate-50 px-3 py-2 font-mono text-xs outline-none focus:border-blue-500 focus:bg-white"
                      />
                    </div>
                  </div>
                  <div>
                    <label className="mb-1 block text-xs font-medium text-slate-700">
                      推送目标会话 ID（可留空，保存后在飞书给机器人发 <code className="rounded bg-slate-100 px-1">/bind</code> 自动填入）
                    </label>
                    <input
                      type="text"
                      value={form.receive_id}
                      onChange={(e) => setForm((f) => ({ ...f, receive_id: e.target.value }))}
                      placeholder="oc_xxx (chat_id) 或 ou_xxx (open_id)，推荐留空后用 /bind"
                      className="w-full rounded-xl border border-slate-200 bg-slate-50 px-3 py-2 font-mono text-xs outline-none focus:border-blue-500 focus:bg-white"
                    />
                  </div>
                  <div>
                    <label className="mb-1 block text-xs font-medium text-slate-700">
                      允许发短信的用户 open_id 白名单（可选，多人用逗号分隔；发 <code className="rounded bg-slate-100 px-1">/whoami</code> 查询）
                    </label>
                    <input
                      type="text"
                      value={form.allowed_open_ids}
                      onChange={(e) => setForm((f) => ({ ...f, allowed_open_ids: e.target.value }))}
                      placeholder="留空则不限制；群聊场景建议填入自己的 ou_xxx"
                      className="w-full rounded-xl border border-slate-200 bg-slate-50 px-3 py-2 font-mono text-xs outline-none focus:border-blue-500 focus:bg-white"
                    />
                  </div>
                </>
              ) : (
                <>
                  <div>
                    <label className="mb-1 block text-xs font-medium text-slate-700">Webhook URL</label>
                    <input
                      type="url"
                      required
                      value={form.webhook_url}
                      onChange={(e) => setForm((f) => ({ ...f, webhook_url: e.target.value }))}
                      placeholder={
                        form.channel_type === 'feishu'
                          ? 'https://open.feishu.cn/open-apis/bot/v2/hook/...'
                          : 'https://your-server.example/hook'
                      }
                      className="w-full rounded-xl border border-slate-200 bg-slate-50 px-3 py-2 font-mono text-xs outline-none focus:border-blue-500 focus:bg-white"
                    />
                  </div>

                  <div>
                    <label className="mb-1 block text-xs font-medium text-slate-700">
                      {form.channel_type === 'feishu' ? '签名校验密钥 Secret（可选）' : '鉴权密钥 Secret / Bearer（可选）'}
                    </label>
                    <input
                      type="password"
                      value={form.secret}
                      onChange={(e) => setForm((f) => ({ ...f, secret: e.target.value }))}
                      placeholder={
                        form.channel_type === 'feishu'
                          ? '飞书机器人若开启“签名校验”，填入对应密钥'
                          : '将自动携带 Authorization: Bearer 与 X-CellHub-Signature-256'
                      }
                      className="w-full rounded-xl border border-slate-200 bg-slate-50 px-3 py-2 font-mono text-xs outline-none focus:border-blue-500 focus:bg-white"
                    />
                  </div>
                </>
              )}

              <div>
                <label className="mb-1.5 block text-xs font-medium text-slate-700">订阅事件</label>
                <div className="flex flex-wrap gap-2">
                  {EVENT_OPTIONS.map((ev) => {
                    const checked = form.events.includes(ev.key);
                    return (
                      <button
                        key={ev.key}
                        type="button"
                        onClick={() => toggleEvent(ev.key)}
                        className={`rounded-xl border px-3 py-1.5 text-xs font-medium transition ${
                          checked
                            ? 'border-blue-500 bg-blue-50 text-blue-700'
                            : 'border-slate-200 bg-white text-slate-600'
                        }`}
                      >
                        {checked ? '✓ ' : ''}
                        {ev.label}
                      </button>
                    );
                  })}
                </div>
              </div>

              <div>
                <label className="mb-1 block text-xs font-medium text-slate-700">作用模组</label>
                <select
                  value={form.modem_imei}
                  onChange={(e) => setForm((f) => ({ ...f, modem_imei: e.target.value }))}
                  className="w-full rounded-xl border border-slate-200 bg-slate-50 px-3 py-2 font-mono text-xs outline-none focus:border-blue-500 focus:bg-white"
                >
                  <option value="">全部模组</option>
                  {modems.map((m) => (
                    <option key={m.imei} value={m.imei}>
                      {m.model || 'EC20'} ({m.imei})
                    </option>
                  ))}
                </select>
              </div>

              <div className="flex items-center justify-between pt-2">
                <label className="inline-flex items-center gap-2 text-xs font-medium text-slate-700">
                  <input
                    type="checkbox"
                    checked={form.enabled}
                    onChange={(e) => setForm((f) => ({ ...f, enabled: e.target.checked }))}
                    className="h-4 w-4 rounded border-slate-300 text-blue-600"
                  />
                  启用该通道
                </label>

                <div className="flex gap-2">
                  <button
                    type="button"
                    onClick={() => setModalOpen(false)}
                    className="rounded-xl border border-slate-200 px-4 py-2 text-xs font-medium text-slate-600 hover:bg-slate-50"
                  >
                    取消
                  </button>
                  <button
                    type="submit"
                    disabled={saving}
                    className="rounded-xl bg-blue-600 px-4 py-2 text-xs font-semibold text-white hover:bg-blue-700 disabled:opacity-50"
                  >
                    {saving ? '保存中...' : '保存'}
                  </button>
                </div>
              </div>
            </form>
          </div>
        </div>
      )}
    </div>
  );
}
