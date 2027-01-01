import { Play, Terminal, Trash2 } from 'lucide-react';
import { FormEvent, KeyboardEvent, useRef, useState } from 'react';
import { api } from '../api/client';
import type { ModemRecord } from '../api/types';
import { formatNowClock } from '../utils/time';

interface ConsolePageProps {
  modem: ModemRecord | null;
  timezone: string;
}

interface LogEntry {
  id: number;
  time: string;
  port: 'aux' | 'main';
  intf: number;
  command: string;
  ok: boolean;
  elapsedMs: number;
  output: string;
}

const QUICK_COMMANDS = [
  'AT',
  'ATI',
  'AT+QGMR',
  'AT+CSQ',
  'AT+QTEMP',
  'AT+COPS?',
  'AT+CEREG?',
  'AT+QENG="servingcell"',
  'AT+QCFG="ims"',
  'AT+QURCCFG="urcport"',
  'AT+CPMS?',
];

export function ConsolePage({ modem, timezone }: ConsolePageProps) {
  const [port, setPort] = useState<'aux' | 'main'>('aux');
  const [command, setCommand] = useState('');
  const [running, setRunning] = useState(false);
  const [logs, setLogs] = useState<LogEntry[]>([]);
  const [history, setHistory] = useState<string[]>([]);
  const [histIdx, setHistIdx] = useState<number>(-1);
  const seqRef = useRef(1);
  const bottomRef = useRef<HTMLDivElement | null>(null);

  if (!modem) {
    return (
      <div className="rounded-2xl border border-dashed border-slate-300 bg-white px-6 py-20 text-center text-sm text-slate-500">
        暂无在线模组，连接 EC20 后即可使用原始 AT 调试控制台。
      </div>
    );
  }

  const isOnline = modem.status === 'online' && modem.connected !== false;

  const runCommand = async (rawCmd: string) => {
    const cmd = rawCmd.trim();
    if (!cmd || running || !isOnline) return;
    setRunning(true);
    setHistory((prev) => (prev[0] === cmd ? prev : [cmd, ...prev.slice(0, 49)]));
    setHistIdx(-1);

    const now = formatNowClock(timezone);
    try {
      const res = await api.sendRawAt(modem.imei, cmd, port, 8.0);
      setLogs((prev) => [
        ...prev.slice(-199),
        {
          id: seqRef.current++,
          time: now,
          port: res.port,
          intf: res.interface,
          command: res.command,
          ok: res.ok,
          elapsedMs: res.elapsed_ms,
          output: res.raw_text,
        },
      ]);
    } catch (err) {
      setLogs((prev) => [
        ...prev.slice(-199),
        {
          id: seqRef.current++,
          time: now,
          port,
          intf: port === 'main' ? 2 : 3,
          command: cmd,
          ok: false,
          elapsedMs: 0,
          output: err instanceof Error ? err.message : '指令执行失败',
        },
      ]);
    } finally {
      setRunning(false);
      window.setTimeout(() => bottomRef.current?.scrollIntoView({ behavior: 'smooth' }), 30);
    }
  };

  const handleSubmit = (e: FormEvent) => {
    e.preventDefault();
    const toRun = command;
    setCommand('');
    void runCommand(toRun);
  };

  const handleKeyDown = (e: KeyboardEvent<HTMLInputElement>) => {
    if (e.key === 'ArrowUp' && history.length > 0) {
      e.preventDefault();
      const next = Math.min(history.length - 1, histIdx + 1);
      setHistIdx(next);
      setCommand(history[next]);
    } else if (e.key === 'ArrowDown') {
      e.preventDefault();
      if (histIdx <= 0) {
        setHistIdx(-1);
        setCommand('');
      } else {
        const next = histIdx - 1;
        setHistIdx(next);
        setCommand(history[next]);
      }
    }
  };

  return (
    <div className="flex h-[calc(100vh-10.5rem)] min-h-[480px] flex-col gap-3 md:h-[calc(100vh-7.5rem)]">
      {/* Controls & quick presets */}
      <div className="rounded-2xl border border-slate-200 bg-white p-4 shadow-xs">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex items-center gap-2">
            <Terminal className="h-4 w-4 text-blue-600" />
            <h2 className="text-sm font-bold text-slate-900">原始 AT 调试控制台</h2>
            <span className="font-mono text-xs text-slate-400">({modem.imei})</span>
          </div>

          <div className="flex items-center gap-2">
            <div className="inline-flex rounded-xl border border-slate-200 bg-slate-50 p-0.5 text-xs">
              <button
                type="button"
                onClick={() => setPort('aux')}
                className={`rounded-lg px-2.5 py-1 font-medium transition ${
                  port === 'aux' ? 'bg-white text-blue-700 shadow-xs' : 'text-slate-600 hover:text-slate-900'
                }`}
              >
                Interface 3 · 副AT口 (默认)
              </button>
              <button
                type="button"
                onClick={() => setPort('main')}
                className={`rounded-lg px-2.5 py-1 font-medium transition ${
                  port === 'main' ? 'bg-white text-blue-700 shadow-xs' : 'text-slate-600 hover:text-slate-900'
                }`}
              >
                Interface 2 · 主AT口
              </button>
            </div>

            <button
              type="button"
              onClick={() => setLogs([])}
              className="inline-flex items-center gap-1 rounded-xl border border-slate-200 px-2.5 py-1.5 text-xs text-slate-600 hover:bg-slate-50"
            >
              <Trash2 className="h-3.5 w-3.5" />
              清屏
            </button>
          </div>
        </div>

        <div className="mt-3 flex flex-wrap gap-1.5">
          {QUICK_COMMANDS.map((cmd) => (
            <button
              key={cmd}
              type="button"
              disabled={!isOnline || running}
              onClick={() => void runCommand(cmd)}
              className="rounded-lg border border-slate-200 bg-slate-50 px-2.5 py-1 font-mono text-[11px] text-slate-700 transition hover:border-blue-300 hover:bg-blue-50 hover:text-blue-700 disabled:opacity-50"
            >
              {cmd}
            </button>
          ))}
        </div>
      </div>

      {/* Dark terminal output */}
      <div className="flex flex-1 flex-col overflow-hidden rounded-2xl border border-slate-800 bg-slate-950 text-slate-100 shadow-sm">
        <div className="flex-1 space-y-3 overflow-y-auto p-4 font-mono text-xs leading-relaxed">
          {logs.length === 0 ? (
            <div className="text-slate-500">
              // 已连接 CellHub libusb 双口引擎。点击上方快捷指令或在底部输入 AT 指令按回车执行（支持 ↑/↓ 历史记录）。
            </div>
          ) : (
            logs.map((entry) => (
              <div key={entry.id} className="rounded-xl border border-slate-800/80 bg-slate-900/70 p-3">
                <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-800 pb-1.5 text-[11px]">
                  <div className="flex items-center gap-2">
                    <span className="text-slate-500">[{entry.time}]</span>
                    <span className="rounded bg-slate-800 px-1.5 py-0.5 text-sky-400">
                      IF{entry.intf}/{entry.port}
                    </span>
                    <span className="font-semibold text-emerald-400">&gt; {entry.command}</span>
                  </div>
                  <div className="flex items-center gap-2">
                    {entry.elapsedMs > 0 && <span className="text-slate-500">{entry.elapsedMs}ms</span>}
                    <span
                      className={`rounded px-1.5 py-0.5 text-[10px] font-bold ${
                        entry.ok ? 'bg-emerald-500/20 text-emerald-300' : 'bg-rose-500/20 text-rose-300'
                      }`}
                    >
                      {entry.ok ? 'OK' : 'ERR'}
                    </span>
                  </div>
                </div>
                <pre className="mt-2 whitespace-pre-wrap break-all text-slate-200">{entry.output}</pre>
              </div>
            ))
          )}
          <div ref={bottomRef} />
        </div>

        <form onSubmit={handleSubmit} className="flex items-center gap-2 border-t border-slate-800 bg-slate-900 p-3">
          <span className="font-mono text-xs font-bold text-emerald-400">AT&gt;</span>
          <input
            type="text"
            value={command}
            onChange={(e) => setCommand(e.target.value)}
            onKeyDown={handleKeyDown}
            disabled={!isOnline || running}
            placeholder={isOnline ? '输入 AT 指令，例如 AT+QENG="servingcell"' : '当前模组离线'}
            className="flex-1 bg-transparent font-mono text-sm text-white placeholder-slate-500 outline-none disabled:opacity-50"
          />
          <button
            type="submit"
            disabled={!isOnline || running || !command.trim()}
            className="inline-flex items-center gap-1.5 rounded-xl bg-blue-600 px-3.5 py-2 text-xs font-semibold text-white transition hover:bg-blue-500 disabled:opacity-50"
          >
            <Play className="h-3.5 w-3.5" />
            {running ? '执行中' : '发送'}
          </button>
        </form>
      </div>
    </div>
  );
}
