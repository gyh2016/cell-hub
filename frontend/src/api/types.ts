export interface ServingCell {
  state: string;
  rat: string | null;
  duplex: string | null;
  mcc: string | null;
  mnc: string | null;
  cell_id: string | null;
  pcid: number | null;
  earfcn: number | null;
  band: string | null;
  ul_bw_mhz: number | null;
  dl_bw_mhz: number | null;
  tac: string | null;
  rsrp: number | null;
  rsrq: number | null;
  rssi: number | null;
  sinr: number | null;
  srxlev: number | null;
}

export interface ModemSnapshot {
  collected_at?: string;
  cfun?: string | null;
  temp_sensors?: Record<string, number>;
  csq?: {
    rssi_raw: number | null;
    ber: number | null;
    rssi_dbm: number | null;
    signal_percent: number | null;
  };
  creg?: { status: string; registered: boolean };
  cereg?: { status: string; registered: boolean };
  ims?: { mode: number | null; registered: boolean };
  cops?: { operator: string | null; network_type: string | null };
  serving_cell?: ServingCell | null;
  ports?: {
    main_interface: number;
    main_alive: boolean;
    aux_interface: number;
    aux_alive: boolean;
    audio_interface: number;
    audio_enabled: boolean;
  };
}

export interface ModemRecord {
  imei: string;
  usb_path: string | null;
  status: 'online' | 'offline' | 'rebooting' | string;
  connected?: boolean;
  manufacturer: string | null;
  model: string | null;
  firmware: string | null;
  imsi: string | null;
  sim_iccid: string | null;
  sim_status: string | null;
  sim_phone_number?: string;
  sim_alias?: string;
  sim_display_label?: string;
  sim_profile_source?: string | null;
  operator_name: string | null;
  network_type: string | null;
  reg_status: string | null;
  ims_registered: boolean;
  csq: number | null;
  rsrp: number | null;
  rsrq: number | null;
  rssi: number | null;
  sinr: number | null;
  band: string | null;
  temp_c: number | null;
  airplane_mode: boolean;
  snapshot: ModemSnapshot | null;
  last_seen_at: string | null;
  updated_at: string;
}

export interface SmsConversation {
  peer_number: string;
  raw_number: string;
  sim_iccid: string;
  last_message_id: number;
  last_direction: 'in' | 'out';
  last_content: string;
  last_sms_timestamp: string | null;
  last_created_at: string;
  message_count: number;
  unread_count: number;
}

export interface SmsMessage {
  id: number;
  modem_imei: string;
  sim_iccid: string;
  direction: 'in' | 'out';
  peer_number: string;
  raw_number: string;
  content: string;
  encoding: string;
  status: string;
  mr: number | null;
  is_read: boolean;
  segment_count: number;
  sms_timestamp: string | null;
  created_at: string;
}

export interface RawAtResult {
  imei: string;
  port: 'aux' | 'main';
  interface: number;
  command: string;
  ok: boolean;
  status: string;
  lines: string[];
  raw_text: string;
  elapsed_ms: number;
}

export interface WsEvent {
  type: string;
  modem_imei: string | null;
  payload: Record<string, unknown>;
  timestamp?: string;
}

export type CallStateName = 'idle' | 'dialing' | 'alerting' | 'ringing' | 'active';

export interface ActiveCall {
  call_id: number | null;
  modem_imei: string;
  sim_iccid: string;
  direction: 'in' | 'out' | null;
  peer_number: string;
  state: CallStateName;
  started_at: string | null;
  answered_at: string | null;
  audio_ready: boolean;
}

export interface CallRecord {
  id: number;
  modem_imei: string;
  sim_iccid: string;
  direction: 'in' | 'out';
  peer_number: string;
  status: string;
  started_at: string;
  answered_at: string | null;
  ended_at: string | null;
  duration_sec: number;
  created_at: string;
}

export interface SupportedChannelMeta {
  channel_type: string;
  display_name: string;
  description: string;
}

export interface FeishuAppStatus {
  configured: boolean;
  channel_id: number | null;
  channel_name: string | null;
  app_id: string | null;
  bound_receive_id: string | null;
  connected: boolean;
  last_error: string | null;
}

export interface NotificationChannel {
  id: number;
  name: string;
  channel_type: string;
  enabled: boolean;
  modem_imei: string | null;
  events: string[];
  config: {
    webhook_url?: string;
    secret?: string;
    app_id?: string;
    app_secret?: string;
    receive_id?: string;
    receive_id_type?: string;
    allowed_open_ids?: string;
    headers?: Record<string, string>;
    [key: string]: unknown;
  };
  created_at: string;
  updated_at: string;
}

export interface NotificationTestResult {
  ok: boolean;
  status_code: number | null;
  detail: string;
  elapsed_ms: number;
}

export interface SimProfile {
  iccid: string;
  phone_number: string;
  alias: string;
  display_label: string;
  source: string;
  updated_at: string;
}

export interface TimezoneOption {
  id: string;
  label: string;
}

export interface AppSettings {
  timezone: string;
  supported_timezones: TimezoneOption[];
}
