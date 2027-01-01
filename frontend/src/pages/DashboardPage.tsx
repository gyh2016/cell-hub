import {
  Activity,
  Check,
  Copy,
  Cpu,
  Edit3,
  Plane,
  Radio,
  RefreshCw,
  RotateCcw,
  Signal,
  Smartphone,
  Thermometer,
  Usb,
  Wifi,
  X,
} from 'lucide-react';
import { FormEvent, useState } from 'react';
import { api } from '../api/client';
import type { ModemRecord } from '../api/types';
import { formatDateTime } from '../utils/time';

interface DashboardPageProps {
  modem: ModemRecord | null;
  timezone: string;
  onModemUpdated: (m: ModemRecord) => void;
  onNotify: (msg: string, tone?: 'info' | 'error') => void;
}

function rsrpGrade(rsrp: number | null): { label: string; cls: string } {
  if (rsrp === null) return { label: '--', cls: 'text-slate-400 bg-slate-100' };
  if (rsrp >= -85) return { label: '极佳', cls: 'text-emerald-700 bg-emerald-50 border-emerald-200' };
  if (rsrp >= -100) return { label: '良好', cls: 'text-blue-700 bg-blue-50 border-blue-200' };
  if (rsrp >= -112) return { label: '一般', cls: 'text-amber-700 bg-amber-50 border-amber-200' };
  return { label: '偏弱', cls: 'text-rose-700 bg-rose-50 border-rose-200' };
}

function formatRegStatus(status: string | null): string {
  const map: Record<string, string> = {
    registered_home: '已驻网 (归属地)',
    registered_roaming: '已驻网 (漫游)',
    searching: '正在搜网...',
    not_registered: '未注册',
    registration_denied: '注册被拒',
  };
  return status ? (map[status] ?? status) : '--';
}

export function DashboardPage({ modem, timezone, onModemUpdated, onNotify }: DashboardPageProps) {
  const [busyAction, setBusyAction] = useState<'refresh' | 'airplane' | 'reboot' | null>(null);
  const [confirmReboot, setConfirmReboot] = useState(false);
  const [copiedKey, setCopiedKey] = useState<string | null>(null);
  const [simModalOpen, setSimModalOpen] = useState(false);
  const [simPhoneInput, setSimPhoneInput] = useState('');
  const [simAliasInput, setSimAliasInput] = useState('');
  const [savingSim, setSavingSim] = useState(false);

  if (!modem) {
    return (
      <div className="flex flex-col items-center justify-center rounded-2xl border border-dashed border-slate-300 bg-white px-6 py-20 text-center">
        <Usb className="mb-3 h-10 w-10 text-slate-300" />
        <h2 className="text-base font-semibold text-slate-700">暂未检测到 EC20 模组</h2>
        <p className="mt-1 max-w-md text-sm text-slate-500">
          请确认 EC20（VID 0x2C7C / PID 0x0125）已插入主机 USB 口并正确映射{' '}
          <code className="rounded bg-slate-100 px-1.5 py-0.5 text-xs">/dev/bus/usb</code>，系统每隔数秒会自动扫描热插拔设备。
        </p>
      </div>
    );
  }

  const isOnline = modem.status === 'online' && modem.connected !== false;
  const cell = modem.snapshot?.serving_cell ?? null;
  const sensors = modem.snapshot?.temp_sensors ?? {};
  const csqInfo = modem.snapshot?.csq;
  const ports = modem.snapshot?.ports;
  const grade = rsrpGrade(modem.rsrp);

  const copyValue = async (key: string, val: string | null) => {
    if (!val) return;
    try {
      await navigator.clipboard.writeText(val);
      setCopiedKey(key);
      window.setTimeout(() => setCopiedKey(null), 1500);
    } catch {
      // ignore clipboard errors on non-HTTPS origins
    }
  };

  const handleRefresh = async () => {
    setBusyAction('refresh');
    try {
      const updated = await api.refreshModem(modem.imei);
      onModemUpdated(updated);
      onNotify('模组状态已刷新');
    } catch (e) {
      onNotify(e instanceof Error ? e.message : '刷新失败', 'error');
    } finally {
      setBusyAction(null);
    }
  };

  const handleToggleAirplane = async () => {
    setBusyAction('airplane');
    try {
      const next = !modem.airplane_mode;
      const updated = await api.setAirplaneMode(modem.imei, next);
      onModemUpdated(updated);
      onNotify(next ? '已开启飞行模式 (AT+CFUN=0)' : '已关闭飞行模式 (AT+CFUN=1)');
    } catch (e) {
      onNotify(e instanceof Error ? e.message : '切换飞行模式失败', 'error');
    } finally {
      setBusyAction(null);
    }
  };

  const handleReboot = async () => {
    setConfirmReboot(false);
    setBusyAction('reboot');
    try {
      const res = await api.rebootModem(modem.imei);
      onNotify(res.message);
    } catch (e) {
      onNotify(e instanceof Error ? e.message : '软重启指令发送失败', 'error');
    } finally {
      setBusyAction(null);
    }
  };

  const openSimModal = () => {
    if (!modem.sim_iccid) {
      onNotify('当前未检测到 SIM 卡 ICCID', 'error');
      return;
    }
    setSimPhoneInput(modem.sim_phone_number || '');
    setSimAliasInput(modem.sim_alias || '');
    setSimModalOpen(true);
  };

  const handleSaveSim = async (e: FormEvent) => {
    e.preventDefault();
    if (!modem.sim_iccid) return;
    setSavingSim(true);
    try {
      const res = await api.updateSimProfile(modem.sim_iccid, {
        phone_number: simPhoneInput.trim(),
        alias: simAliasInput.trim(),
      });
      onModemUpdated({
        ...modem,
        sim_phone_number: res.sim.phone_number,
        sim_alias: res.sim.alias,
        sim_display_label: res.sim.display_label,
        sim_profile_source: res.sim.source,
      });
      setSimModalOpen(false);
      onNotify('SIM 卡本机号码与别名已保存');
    } catch (err) {
      onNotify(err instanceof Error ? err.message : '保存失败', 'error');
    } finally {
      setSavingSim(false);
    }
  };

  return (
    <div className="space-y-5">
      {/* Top hero status & actions */}
      <div className="rounded-2xl border border-slate-200 bg-white p-5 shadow-xs">
        <div className="flex flex-col gap-4 lg:flex-row lg:items-center lg:justify-between">
          <div className="flex items-start gap-4">
            <div
              className={`flex h-12 w-12 shrink-0 items-center justify-center rounded-xl ${
                isOnline ? 'bg-blue-50 text-blue-600' : 'bg-slate-100 text-slate-400'
              }`}
            >
              <Radio className="h-6 w-6" />
            </div>
            <div>
              <div className="flex flex-wrap items-center gap-2">
                <h2 className="text-lg font-bold text-slate-900">
                  {modem.manufacturer || 'Quectel'} {modem.model || 'EC20'}
                </h2>
                <span
                  className={`inline-flex items-center gap-1.5 rounded-full px-2.5 py-0.5 text-xs font-medium ${
                    isOnline
                      ? 'bg-emerald-50 text-emerald-700 ring-1 ring-emerald-200'
                      : modem.status === 'rebooting'
                        ? 'bg-amber-50 text-amber-700 ring-1 ring-amber-200'
                        : 'bg-slate-100 text-slate-600 ring-1 ring-slate-200'
                  }`}
                >
                  <span
                    className={`h-1.5 w-1.5 rounded-full ${
                      isOnline ? 'bg-emerald-500' : modem.status === 'rebooting' ? 'bg-amber-500 animate-pulse' : 'bg-slate-400'
                    }`}
                  />
                  {isOnline ? '在线' : modem.status === 'rebooting' ? '正在重启' : '离线'}
                </span>
                {modem.ims_registered && (
                  <span className="rounded-full bg-indigo-50 px-2.5 py-0.5 text-xs font-medium text-indigo-700 ring-1 ring-indigo-200">
                    VoLTE IMS
                  </span>
                )}
                {modem.sim_iccid && (
                  <button
                    type="button"
                    onClick={openSimModal}
                    className={`inline-flex items-center gap-1 rounded-full px-2.5 py-0.5 text-xs font-medium transition ${
                      modem.sim_display_label
                        ? 'bg-blue-50 text-blue-700 ring-1 ring-blue-200 hover:bg-blue-100'
                        : 'bg-slate-100 text-slate-600 ring-1 ring-slate-200 hover:bg-slate-200'
                    }`}
                    title="点击编辑当前 SIM 卡别名与本机手机号（按 ICCID 绑定，换卡自动隔离）"
                  >
                    <span>{modem.sim_display_label || '+ 设置本机号码'}</span>
                    <Edit3 className="h-3 w-3 opacity-70" />
                  </button>
                )}
                {modem.airplane_mode && (
                  <span className="rounded-full bg-amber-50 px-2.5 py-0.5 text-xs font-medium text-amber-700 ring-1 ring-amber-200">
                    飞行模式
                  </span>
                )}
              </div>
              <p className="mt-1 text-xs text-slate-500">
                IMEI: <span className="font-mono text-slate-700">{modem.imei}</span> · USB:{' '}
                <span className="font-mono text-slate-700">{modem.usb_path || '--'}</span> · 更新于{' '}
                {formatDateTime(modem.last_seen_at || modem.updated_at, timezone)}
              </p>
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <button
              type="button"
              disabled={!isOnline || busyAction !== null}
              onClick={handleRefresh}
              className="inline-flex items-center gap-1.5 rounded-xl border border-slate-200 bg-white px-3.5 py-2 text-xs font-medium text-slate-700 transition hover:bg-slate-50 disabled:opacity-50"
            >
              <RefreshCw className={`h-3.5 w-3.5 ${busyAction === 'refresh' ? 'animate-spin' : ''}`} />
              立即采集
            </button>
            <button
              type="button"
              disabled={!isOnline || busyAction !== null}
              onClick={handleToggleAirplane}
              className={`inline-flex items-center gap-1.5 rounded-xl border px-3.5 py-2 text-xs font-medium transition disabled:opacity-50 ${
                modem.airplane_mode
                  ? 'border-amber-300 bg-amber-50 text-amber-800 hover:bg-amber-100'
                  : 'border-slate-200 bg-white text-slate-700 hover:bg-slate-50'
              }`}
            >
              <Plane className="h-3.5 w-3.5" />
              {modem.airplane_mode ? '关闭飞行模式' : '开启飞行模式'}
            </button>
            <button
              type="button"
              disabled={!isOnline || busyAction !== null}
              onClick={() => setConfirmReboot(true)}
              className="inline-flex items-center gap-1.5 rounded-xl border border-rose-200 bg-rose-50 px-3.5 py-2 text-xs font-medium text-rose-700 transition hover:bg-rose-100 disabled:opacity-50"
            >
              <RotateCcw className="h-3.5 w-3.5" />
              软重启模组
            </button>
          </div>
        </div>
      </div>

      {/* 4 Key metric cards */}
      <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
        <div className="rounded-2xl border border-slate-200 bg-white p-4 shadow-xs">
          <div className="flex items-center justify-between text-xs text-slate-500">
            <span>运营商与制式</span>
            <Wifi className="h-4 w-4 text-blue-500" />
          </div>
          <div className="mt-2 truncate text-lg font-bold text-slate-900">
            {modem.operator_name || '--'}
          </div>
          <div className="mt-1 text-xs text-slate-500">
            {modem.network_type || '--'} {modem.band ? `· ${modem.band}` : ''}
          </div>
        </div>

        <div className="rounded-2xl border border-slate-200 bg-white p-4 shadow-xs">
          <div className="flex items-center justify-between text-xs text-slate-500">
            <span>主小区 RSRP</span>
            <Signal className="h-4 w-4 text-emerald-500" />
          </div>
          <div className="mt-2 flex items-baseline gap-2">
            <span className="text-lg font-bold text-slate-900">
              {modem.rsrp !== null ? `${modem.rsrp} dBm` : '--'}
            </span>
            <span className={`rounded-md border px-1.5 py-0.5 text-[11px] font-medium ${grade.cls}`}>
              {grade.label}
            </span>
          </div>
          <div className="mt-1 text-xs text-slate-500">
            CSQ: {modem.csq ?? '--'} {csqInfo?.signal_percent != null ? `(${csqInfo.signal_percent}%)` : ''}
          </div>
        </div>

        <div className="rounded-2xl border border-slate-200 bg-white p-4 shadow-xs">
          <div className="flex items-center justify-between text-xs text-slate-500">
            <span>注册状态</span>
            <Activity className="h-4 w-4 text-indigo-500" />
          </div>
          <div className="mt-2 text-base font-bold text-slate-900">
            {formatRegStatus(modem.reg_status)}
          </div>
          <div className="mt-1 text-xs text-slate-500">
            SIM 状态: {modem.sim_status || '--'}
          </div>
        </div>

        <div className="rounded-2xl border border-slate-200 bg-white p-4 shadow-xs">
          <div className="flex items-center justify-between text-xs text-slate-500">
            <span>模组温度</span>
            <Thermometer className="h-4 w-4 text-orange-500" />
          </div>
          <div className="mt-2 text-lg font-bold text-slate-900">
            {modem.temp_c !== null ? `${modem.temp_c.toFixed(1)} °C` : '--'}
          </div>
          <div className="mt-1 truncate text-xs text-slate-500">
            {Object.keys(sensors).length > 0
              ? Object.entries(sensors)
                  .map(([k, v]) => `${k.replace('_therm', '').toUpperCase()}:${v}°`)
                  .join(' · ')
              : 'AT+QTEMP'}
          </div>
        </div>
      </div>

      {/* Detailed two-column grid */}
      <div className="grid grid-cols-1 gap-5 lg:grid-cols-2">
        {/* Hardware & SIM identity */}
        <div className="rounded-2xl border border-slate-200 bg-white p-5 shadow-xs">
          <div className="mb-4 flex items-center gap-2">
            <Smartphone className="h-4 w-4 text-blue-600" />
            <h3 className="text-sm font-semibold text-slate-900">基础信息与 SIM 标识</h3>
          </div>
          <dl className="divide-y divide-slate-100 text-sm">
            <div className="flex items-center justify-between gap-3 py-2.5">
              <dt className="shrink-0 text-slate-500">本机号码 / 卡别名</dt>
              <dd className="flex min-w-0 items-center gap-1.5 text-xs text-slate-800 sm:text-sm">
                <span className="truncate font-mono">
                  {modem.sim_display_label || (modem.sim_iccid ? '未设置' : '未插卡')}
                </span>
                {modem.sim_phone_number && (
                  <button
                    type="button"
                    onClick={() => copyValue('sim_phone', modem.sim_phone_number || null)}
                    className="rounded p-1 text-slate-400 hover:bg-slate-100 hover:text-slate-700"
                    title="复制本机手机号"
                  >
                    {copiedKey === 'sim_phone' ? (
                      <Check className="h-3.5 w-3.5 text-emerald-600" />
                    ) : (
                      <Copy className="h-3.5 w-3.5" />
                    )}
                  </button>
                )}
                {modem.sim_iccid && (
                  <button
                    type="button"
                    onClick={openSimModal}
                    className="inline-flex items-center gap-1 rounded-lg border border-slate-200 px-2 py-0.5 text-[11px] font-medium text-blue-600 hover:bg-blue-50"
                  >
                    <Edit3 className="h-3 w-3" />
                    编辑
                  </button>
                )}
              </dd>
            </div>
            {[
              { key: 'model', label: '模组型号', value: `${modem.manufacturer || ''} ${modem.model || ''}`.trim() || '--', copy: false },
              { key: 'fw', label: '固件版本', value: modem.firmware || '--', copy: true },
              { key: 'imei', label: 'IMEI', value: modem.imei, copy: true },
              { key: 'iccid', label: '当前 SIM ICCID', value: modem.sim_iccid || '--', copy: Boolean(modem.sim_iccid) },
              { key: 'imsi', label: 'IMSI', value: modem.imsi || '--', copy: Boolean(modem.imsi) },
              { key: 'usb', label: 'USB 拓扑路径', value: modem.usb_path || '--', copy: false },
            ].map((item) => (
              <div key={item.key} className="flex items-center justify-between gap-3 py-2.5">
                <dt className="shrink-0 text-slate-500">{item.label}</dt>
                <dd className="flex min-w-0 items-center gap-1.5 font-mono text-xs text-slate-800 sm:text-sm">
                  <span className="truncate">{item.value}</span>
                  {item.copy && (
                    <button
                      type="button"
                      onClick={() => copyValue(item.key, item.value)}
                      className="rounded p-1 text-slate-400 hover:bg-slate-100 hover:text-slate-700"
                      title="复制"
                    >
                      {copiedKey === item.key ? (
                        <Check className="h-3.5 w-3.5 text-emerald-600" />
                      ) : (
                        <Copy className="h-3.5 w-3.5" />
                      )}
                    </button>
                  )}
                </dd>
              </div>
            ))}
          </dl>
        </div>

        {/* Serving cell RF metrics & USB port map */}
        <div className="rounded-2xl border border-slate-200 bg-white p-5 shadow-xs">
          <div className="mb-4 flex items-center gap-2">
            <Cpu className="h-4 w-4 text-blue-600" />
            <h3 className="text-sm font-semibold text-slate-900">小区射频详情 (AT+QENG)</h3>
          </div>

          <div className="grid grid-cols-2 gap-2.5 sm:grid-cols-4">
            {[
              { label: 'RSRP', value: modem.rsrp !== null ? `${modem.rsrp} dBm` : '--' },
              { label: 'RSRQ', value: modem.rsrq !== null ? `${modem.rsrq} dB` : '--' },
              { label: 'SINR', value: modem.sinr !== null ? `${modem.sinr} dB` : '--' },
              { label: 'RSSI', value: modem.rssi !== null ? `${modem.rssi} dBm` : '--' },
            ].map((m) => (
              <div key={m.label} className="rounded-xl bg-slate-50 px-3 py-2.5">
                <div className="text-[11px] font-medium text-slate-500">{m.label}</div>
                <div className="mt-0.5 font-mono text-sm font-bold text-slate-900">{m.value}</div>
              </div>
            ))}
          </div>

          <dl className="mt-4 divide-y divide-slate-100 text-sm">
            <div className="flex justify-between py-2">
              <dt className="text-slate-500">频段 / 带宽</dt>
              <dd className="font-mono text-xs text-slate-800 sm:text-sm">
                {cell?.band || modem.band || '--'}
                {cell?.dl_bw_mhz ? ` · DL ${cell.dl_bw_mhz} MHz / UL ${cell.ul_bw_mhz ?? '--'} MHz` : ''}
              </dd>
            </div>
            <div className="flex justify-between py-2">
              <dt className="text-slate-500">EARFCN / PCI</dt>
              <dd className="font-mono text-xs text-slate-800 sm:text-sm">
                {cell?.earfcn ?? '--'} / {cell?.pcid ?? '--'}
              </dd>
            </div>
            <div className="flex justify-between py-2">
              <dt className="text-slate-500">Cell ID / TAC</dt>
              <dd className="font-mono text-xs text-slate-800 sm:text-sm">
                {cell?.cell_id || '--'} / {cell?.tac || '--'}
              </dd>
            </div>
            <div className="flex justify-between py-2">
              <dt className="text-slate-500">USB 端点分配</dt>
              <dd className="flex flex-wrap justify-end gap-1.5 text-xs">
                <span
                  className={`rounded-md px-2 py-0.5 font-medium ${
                    ports?.main_alive ? 'bg-emerald-50 text-emerald-700' : 'bg-slate-100 text-slate-500'
                  }`}
                >
                  IF{ports?.main_interface ?? 2} 主AT/URC
                </span>
                <span
                  className={`rounded-md px-2 py-0.5 font-medium ${
                    ports?.aux_alive ? 'bg-emerald-50 text-emerald-700' : 'bg-slate-100 text-slate-500'
                  }`}
                >
                  IF{ports?.aux_interface ?? 3} 副AT/轮询
                </span>
                <span className="rounded-md bg-slate-100 px-2 py-0.5 text-slate-500">
                  IF{ports?.audio_interface ?? 1} PCM预留
                </span>
              </dd>
            </div>
          </dl>
        </div>
      </div>

      {/* Reboot confirmation modal */}
      {confirmReboot && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-slate-900/50 p-4 backdrop-blur-xs">
          <div className="w-full max-w-sm rounded-2xl bg-white p-6 shadow-xl">
            <h3 className="text-base font-bold text-slate-900">确认软重启 EC20 模组？</h3>
            <p className="mt-2 text-sm text-slate-600">
              将向模组 <span className="font-mono">{modem.imei}</span> 下发{' '}
              <code className="rounded bg-slate-100 px-1 py-0.5 text-xs">AT+CFUN=1,1</code>
              。模组会短暂掉线约 10~20 秒，随后 CellHub 将自动重连并重新下发初始化配置。
            </p>
            <div className="mt-5 flex justify-end gap-2">
              <button
                type="button"
                onClick={() => setConfirmReboot(false)}
                className="rounded-xl border border-slate-200 px-4 py-2 text-xs font-medium text-slate-700 hover:bg-slate-50"
              >
                取消
              </button>
              <button
                type="button"
                onClick={handleReboot}
                className="rounded-xl bg-rose-600 px-4 py-2 text-xs font-semibold text-white hover:bg-rose-700"
              >
                确认重启
              </button>
            </div>
          </div>
        </div>
      )}

      {/* SIM profile edit modal */}
      {simModalOpen && modem.sim_iccid && (
        <div className="fixed inset-0 z-50 flex items-end justify-center bg-slate-900/50 p-0 backdrop-blur-xs sm:items-center sm:p-4">
          <div className="w-full rounded-t-3xl bg-white p-5 shadow-2xl sm:max-w-md sm:rounded-2xl sm:p-6">
            <div className="flex items-center justify-between border-b border-slate-100 pb-3">
              <h3 className="text-base font-bold text-slate-900">编辑 SIM 卡信息</h3>
              <button
                type="button"
                onClick={() => setSimModalOpen(false)}
                className="rounded-lg p-1.5 text-slate-400 hover:bg-slate-100"
              >
                <X className="h-4 w-4" />
              </button>
            </div>

            <form onSubmit={handleSaveSim} className="mt-4 space-y-4">
              <div className="rounded-xl bg-slate-50 px-3 py-2 text-xs text-slate-500">
                <div>
                  绑定 ICCID：<span className="font-mono text-slate-800">{modem.sim_iccid}</span>
                </div>
                <div className="mt-0.5 text-[11px] text-slate-400">
                  按唯一 ICCID 独立保存，更换其他 SIM/eSIM 卡后自动识别隔离，不会串号。
                </div>
              </div>

              <div>
                <label className="mb-1 block text-xs font-medium text-slate-700">本机手机号</label>
                <input
                  type="tel"
                  autoFocus
                  value={simPhoneInput}
                  onChange={(e) => setSimPhoneInput(e.target.value)}
                  placeholder="例如：18912345678（留空可清除）"
                  className="w-full rounded-xl border border-slate-200 bg-slate-50 px-3 py-2 font-mono text-sm outline-none focus:border-blue-500 focus:bg-white"
                />
              </div>

              <div>
                <label className="mb-1 block text-xs font-medium text-slate-700">卡别名 / 备注（可选）</label>
                <input
                  type="text"
                  value={simAliasInput}
                  onChange={(e) => setSimAliasInput(e.target.value)}
                  placeholder="例如：电信副卡 / 备用验证码卡"
                  className="w-full rounded-xl border border-slate-200 bg-slate-50 px-3 py-2 text-sm outline-none focus:border-blue-500 focus:bg-white"
                />
              </div>

              <div className="flex justify-end gap-2 pt-1">
                <button
                  type="button"
                  onClick={() => setSimModalOpen(false)}
                  className="rounded-xl border border-slate-200 px-4 py-2 text-xs font-medium text-slate-600 hover:bg-slate-50"
                >
                  取消
                </button>
                <button
                  type="submit"
                  disabled={savingSim}
                  className="rounded-xl bg-blue-600 px-4 py-2 text-xs font-semibold text-white hover:bg-blue-700 disabled:opacity-50"
                >
                  {savingSim ? '保存中...' : '保存'}
                </button>
              </div>
            </form>
          </div>
        </div>
      )}
    </div>
  );
}
