import { Phone, PhoneIncoming, PhoneOff } from 'lucide-react';
import type { ActiveCall } from '../api/types';

interface IncomingCallBannerProps {
  call: ActiveCall;
  busy: boolean;
  onAnswer: () => void;
  onReject: () => void;
}

export function IncomingCallBanner({ call, busy, onAnswer, onReject }: IncomingCallBannerProps) {
  return (
    <div className="fixed inset-x-3 top-3 z-50 mx-auto max-w-md animate-bounce-once md:inset-x-auto md:right-5 md:top-5 md:w-96">
      <div className="rounded-2xl border border-emerald-500/30 bg-slate-900/95 p-4 text-white shadow-2xl backdrop-blur">
        <div className="flex items-center gap-3">
          <div className="flex h-12 w-12 shrink-0 items-center justify-center rounded-full bg-emerald-500/20 text-emerald-400 ring-2 ring-emerald-400/40">
            <PhoneIncoming className="h-6 w-6 animate-pulse" />
          </div>
          <div className="min-w-0 flex-1">
            <div className="text-xs font-medium text-emerald-400">VoLTE 来电振铃中</div>
            <div className="truncate font-mono text-lg font-bold tracking-wide">
              {call.peer_number || '未知号码'}
            </div>
            <div className="text-[11px] text-slate-400">模组 {call.modem_imei.slice(-6)}</div>
          </div>
        </div>

        <div className="mt-4 grid grid-cols-2 gap-3">
          <button
            type="button"
            disabled={busy}
            onClick={onReject}
            className="flex items-center justify-center gap-2 rounded-xl bg-rose-600 py-3 text-sm font-semibold text-white active:scale-98 hover:bg-rose-500 disabled:opacity-60"
          >
            <PhoneOff className="h-4 w-4" />
            挂断
          </button>
          <button
            type="button"
            disabled={busy}
            onClick={onAnswer}
            className="flex items-center justify-center gap-2 rounded-xl bg-emerald-600 py-3 text-sm font-semibold text-white active:scale-98 hover:bg-emerald-500 disabled:opacity-60"
          >
            <Phone className="h-4 w-4" />
            接听
          </button>
        </div>
      </div>
    </div>
  );
}
