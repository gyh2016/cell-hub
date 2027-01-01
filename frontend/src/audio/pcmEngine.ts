/**
 * Browser full-duplex 8kHz 16-bit signed LE mono PCM engine over WebSocket (/ws/audio/{imei}).
 * Designed for mobile (iOS Safari / Android Chrome) and desktop browsers with:
 * - Synchronous user-gesture AudioContext unlock (`unlock()`)
 * - Inline AudioWorkletNode with box-averaging downsampler (48k/44.1k -> 8k) & linear-interpolation jitter buffer
 * - Automatic ScriptProcessorNode fallback if AudioWorklet is unavailable
 * - Graceful listen-only fallback when microphone is unavailable (e.g. non-HTTPS LAN HTTP or no mic)
 */

const TARGET_RATE = 8000;
const FRAME_SAMPLES = 160; // 20ms @ 8kHz = 320 bytes Int16LE

const WORKLET_CODE = `
class CellHubPcmProcessor extends AudioWorkletProcessor {
  constructor() {
    super();
    this.targetRate = 8000;
    this.ratio = sampleRate / this.targetRate;

    // Downlink jitter ring buffer at 8kHz float samples
    this.rxCapacity = 4800; // 600ms
    this.rxBuf = new Float32Array(this.rxCapacity);
    this.rxRead = 0;
    this.rxWrite = 0;
    this.rxAvail = 0;
    this.rxStarted = false;
    this.rxPhase = 0;
    this.rxLast = 0;
    this.rxCurr = 0;
    this.rxPeak = 0;

    // Uplink box-averaging accumulator for clean downsampling to 8kHz
    this.txAcc = 0;
    this.txAccCount = 0;
    this.txStepPhase = 0;
    this.txFrame = new Int16Array(160);
    this.txFrameIdx = 0;
    this.txPeak = 0;
    this.muted = false;
    this.levelCounter = 0;

    this.port.onmessage = (ev) => {
      const msg = ev.data;
      if (!msg) return;
      if (msg.type === 'mute') {
        this.muted = Boolean(msg.muted);
        return;
      }
      if (msg.type === 'rx' && msg.pcm) {
        const view = new Int16Array(msg.pcm);
        for (let i = 0; i < view.length; i++) {
          const s = view[i] / 32768.0;
          const abs = s < 0 ? -s : s;
          if (abs > this.rxPeak) this.rxPeak = abs;
          if (this.rxAvail >= this.rxCapacity) {
            this.rxRead = (this.rxRead + 1) % this.rxCapacity;
            this.rxAvail--;
          }
          this.rxBuf[this.rxWrite] = s;
          this.rxWrite = (this.rxWrite + 1) % this.rxCapacity;
          this.rxAvail++;
        }
        // Trim latency if buffer grows beyond ~220ms
        if (this.rxAvail > 1760) {
          const drop = this.rxAvail - 640;
          this.rxRead = (this.rxRead + drop) % this.rxCapacity;
          this.rxAvail -= drop;
        }
      }
    };
  }

  _popRxSample() {
    if (this.rxAvail <= 0) {
      this.rxStarted = false;
      return 0;
    }
    const v = this.rxBuf[this.rxRead];
    this.rxRead = (this.rxRead + 1) % this.rxCapacity;
    this.rxAvail--;
    return v;
  }

  process(inputs, outputs) {
    const output = outputs[0]?.[0];
    if (output) {
      if (!this.rxStarted && this.rxAvail >= 240) {
        this.rxStarted = true;
        this.rxLast = this._popRxSample();
        this.rxCurr = this._popRxSample();
        this.rxPhase = 0;
      }
      if (this.rxStarted) {
        const step = 1.0 / this.ratio;
        for (let i = 0; i < output.length; i++) {
          output[i] = this.rxLast + (this.rxCurr - this.rxLast) * this.rxPhase;
          this.rxPhase += step;
          while (this.rxPhase >= 1.0) {
            this.rxPhase -= 1.0;
            this.rxLast = this.rxCurr;
            this.rxCurr = this._popRxSample();
          }
        }
      } else {
        output.fill(0);
      }
    }

    const input = inputs[0]?.[0];
    if (input) {
      for (let i = 0; i < input.length; i++) {
        const raw = this.muted ? 0 : input[i];
        this.txAcc += raw;
        this.txAccCount++;
        this.txStepPhase += 1.0;
        if (this.txStepPhase >= this.ratio) {
          this.txStepPhase -= this.ratio;
          const avg = this.txAccCount > 0 ? this.txAcc / this.txAccCount : 0;
          this.txAcc = 0;
          this.txAccCount = 0;
          const abs = avg < 0 ? -avg : avg;
          if (abs > this.txPeak) this.txPeak = abs;
          const clamped = Math.max(-1, Math.min(1, avg));
          this.txFrame[this.txFrameIdx++] = clamped < 0 ? clamped * 32768 : clamped * 32767;
          if (this.txFrameIdx >= 160) {
            const buf = this.txFrame.buffer.slice(0);
            this.port.postMessage({ type: 'tx', pcm: buf }, [buf]);
            this.txFrameIdx = 0;
          }
        }
      }
    }

    this.levelCounter += (output ? output.length : 128);
    if (this.levelCounter >= sampleRate / 12) {
      this.levelCounter = 0;
      this.port.postMessage({
        type: 'levels',
        rx: Math.min(100, Math.round(this.rxPeak * 140)),
        tx: Math.min(100, Math.round(this.txPeak * 140)),
      });
      this.rxPeak = 0;
      this.txPeak = 0;
    }
    return true;
  }
}
registerProcessor('cellhub-pcm-processor', CellHubPcmProcessor);
`;

export interface AudioOutputDevice {
  deviceId: string;
  label: string;
}

export interface VoiceAudioState {
  connected: boolean;
  micActive: boolean;
  muted: boolean;
  rxLevel: number;
  txLevel: number;
  notice: string | null;
  canSelectOutput: boolean;
  supportsNativePicker: boolean;
  outputDevices: AudioOutputDevice[];
  selectedSinkId: string;
  selectedSinkLabel: string;
}

interface SinkCapableAudioElement extends HTMLAudioElement {
  setSinkId(sinkId: string): Promise<void>;
}

interface OutputSelectableMediaDevices extends MediaDevices {
  selectAudioOutput?: (options?: { deviceId?: string }) => Promise<MediaDeviceInfo>;
}

function detectOutputCapabilities(): { canSelectOutput: boolean; supportsNativePicker: boolean } {
  if (typeof window === 'undefined' || typeof HTMLMediaElement === 'undefined') {
    return { canSelectOutput: false, supportsNativePicker: false };
  }
  const hasSetSink =
    typeof (HTMLMediaElement.prototype as unknown as SinkCapableAudioElement).setSinkId ===
    'function';
  const hasPicker =
    typeof (navigator.mediaDevices as OutputSelectableMediaDevices | undefined)
      ?.selectAudioOutput === 'function';
  return { canSelectOutput: hasSetSink, supportsNativePicker: hasPicker };
}

export class PcmVoiceEngine {
  private ctx: AudioContext | null = null;
  private workletNode: AudioWorkletNode | null = null;
  private scriptNode: ScriptProcessorNode | null = null;
  private streamDest: MediaStreamAudioDestinationNode | null = null;
  private outputAudioEl: SinkCapableAudioElement | null = null;
  private micStream: MediaStream | null = null;
  private micSource: MediaStreamAudioSourceNode | null = null;
  private ws: WebSocket | null = null;
  private pingTimer: number | null = null;
  private workletUrl: string | null = null;
  private workletLoadedCtx: AudioContext | null = null;
  private muted = false;
  private activeImei: string | null = null;
  private selectedSinkId = '';
  private selectedSinkLabel = '系统默认';
  private deviceChangeBound: (() => void) | null = null;
  private onState: ((s: VoiceAudioState) => void) | null = null;

  private state: VoiceAudioState = {
    connected: false,
    micActive: false,
    muted: false,
    rxLevel: 0,
    txLevel: 0,
    notice: null,
    ...detectOutputCapabilities(),
    outputDevices: [],
    selectedSinkId: '',
    selectedSinkLabel: '系统默认',
  };

  setListener(fn: ((s: VoiceAudioState) => void) | null): void {
    this.onState = fn;
    if (fn) fn({ ...this.state });
  }

  private emit(patch: Partial<VoiceAudioState>): void {
    this.state = { ...this.state, ...patch };
    this.onState?.({ ...this.state });
  }

  private ensureAudioElement(): SinkCapableAudioElement | null {
    if (!this.state.canSelectOutput) return null;
    if (!this.outputAudioEl) {
      const el = document.createElement('audio') as SinkCapableAudioElement;
      el.autoplay = true;
      el.setAttribute('playsinline', 'true');
      el.style.display = 'none';
      document.body.appendChild(el);
      this.outputAudioEl = el;
    }
    return this.outputAudioEl;
  }

  private async attachOutputNode(sourceNode: AudioNode): Promise<void> {
    const ctx = this.ctx!;
    const audioEl = this.ensureAudioElement();
    if (audioEl && typeof ctx.createMediaStreamDestination === 'function') {
      try {
        const dest = ctx.createMediaStreamDestination();
        sourceNode.connect(dest);
        audioEl.srcObject = dest.stream;
        if (this.selectedSinkId && audioEl.setSinkId) {
          try {
            await audioEl.setSinkId(this.selectedSinkId);
          } catch {
            // Fall back to default sink if previous device disappeared
            this.selectedSinkId = '';
            this.selectedSinkLabel = '系统默认';
          }
        }
        await audioEl.play();
        this.streamDest = dest;
        return;
      } catch {
        // Fall back to direct AudioContext.destination if <audio>.play() is blocked
        try {
          sourceNode.disconnect();
        } catch {
          // ignore
        }
        audioEl.srcObject = null;
      }
    }
    sourceNode.connect(ctx.destination);
  }

  async refreshOutputDevices(): Promise<void> {
    if (!this.state.canSelectOutput || !navigator.mediaDevices?.enumerateDevices) {
      return;
    }
    try {
      const devices = await navigator.mediaDevices.enumerateDevices();
      const outputs: AudioOutputDevice[] = devices
        .filter((d) => d.kind === 'audiooutput' && d.deviceId)
        .map((d, idx) => ({
          deviceId: d.deviceId,
          label: d.label || (d.deviceId === 'default' ? '系统默认' : `音频输出 ${idx + 1}`),
        }));
      const matched = outputs.find((o) => o.deviceId === this.selectedSinkId);
      if (matched) {
        this.selectedSinkLabel = matched.label;
      }
      this.emit({
        outputDevices: outputs,
        selectedSinkId: this.selectedSinkId,
        selectedSinkLabel: this.selectedSinkLabel,
      });
    } catch {
      // ignore enumeration errors
    }
  }

  async selectOutputDevice(deviceId?: string): Promise<string> {
    if (!this.state.canSelectOutput) {
      throw new Error('当前浏览器不支持网页切换音频输出，请通过系统控制中心或蓝牙耳机切换');
    }
    const audioEl = this.ensureAudioElement();
    if (!audioEl || !audioEl.setSinkId) {
      throw new Error('当前浏览器未开放 setSinkId 接口');
    }

    let targetId = deviceId;
    let targetLabel = '系统默认';

    if (targetId === undefined) {
      const md = navigator.mediaDevices as OutputSelectableMediaDevices | undefined;
      if (md?.selectAudioOutput) {
        const picked = await md.selectAudioOutput();
        targetId = picked.deviceId;
        targetLabel = picked.label || '已选输出设备';
      } else {
        await this.refreshOutputDevices();
        throw new Error('请从设备列表中选择输出设备');
      }
    } else {
      const found = this.state.outputDevices.find((d) => d.deviceId === targetId);
      targetLabel = found?.label || (targetId === '' || targetId === 'default' ? '系统默认' : '已选输出设备');
    }

    await audioEl.setSinkId(targetId);
    this.selectedSinkId = targetId;
    this.selectedSinkLabel = targetLabel;
    this.emit({
      selectedSinkId: targetId,
      selectedSinkLabel: targetLabel,
    });
    void this.refreshOutputDevices();
    return targetLabel;
  }

  /**
   * Call synchronously inside a click/tap handler (Dial / Answer) so iOS Safari unlocks playback.
   */
  unlock(): void {
    if (!this.ctx) {
      const AudioCtx =
        window.AudioContext ||
        (window as unknown as { webkitAudioContext: typeof AudioContext }).webkitAudioContext;
      if (AudioCtx) {
        this.ctx = new AudioCtx({ latencyHint: 'interactive' });
      }
    }
    if (this.ctx && this.ctx.state === 'suspended') {
      void this.ctx.resume();
    }
    this.ensureAudioElement();
  }

  setMuted(muted: boolean): void {
    this.muted = muted;
    this.workletNode?.port.postMessage({ type: 'mute', muted });
    this.emit({ muted });
  }

  isRunningFor(imei: string): boolean {
    return this.activeImei === imei && this.ws !== null && this.ws.readyState <= WebSocket.OPEN;
  }

  async start(imei: string, token: string | null): Promise<void> {
    if (this.isRunningFor(imei)) {
      return;
    }
    this.stop();
    this.activeImei = imei;
    this.unlock();

    if (!this.ctx) {
      this.emit({ notice: '当前浏览器不支持 Web Audio API' });
      return;
    }
    if (this.ctx.state === 'suspended') {
      try {
        await this.ctx.resume();
      } catch {
        // ignore
      }
    }

    // 1. Try acquiring microphone with native browser AEC / NS / AGC
    let notice: string | null = null;
    if (!window.isSecureContext || !navigator.mediaDevices?.getUserMedia) {
      notice =
        '当前为非 HTTPS 页面，浏览器禁止访问麦克风（仅支持收听对方声音）。手机测试双向语音请通过 HTTPS 地址访问。';
    } else {
      try {
        this.micStream = await navigator.mediaDevices.getUserMedia({
          audio: {
            echoCancellation: true,
            noiseSuppression: true,
            autoGainControl: true,
            channelCount: 1,
          },
          video: false,
        });
      } catch (err) {
        const msg = err instanceof Error ? err.message : String(err);
        notice = `麦克风未就绪，已切换为仅收听模式 (${msg})`;
      }
    }

    // 2. Open WebSocket /ws/audio/{imei}
    const proto = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
    const query = token ? `?token=${encodeURIComponent(token)}` : '';
    const ws = new WebSocket(
      `${proto}//${window.location.host}/ws/audio/${encodeURIComponent(imei)}${query}`,
    );
    ws.binaryType = 'arraybuffer';
    this.ws = ws;

    // 3. Setup AudioWorklet (preferred) or ScriptProcessor fallback
    let pushRxToAudio: (buf: ArrayBuffer) => void = () => {};
    const sendTxToWs = (buf: ArrayBuffer) => {
      if (this.ws && this.ws.readyState === WebSocket.OPEN) {
        this.ws.send(buf);
      }
    };

    if (this.ctx.audioWorklet) {
      try {
        if (!this.workletUrl) {
          this.workletUrl = URL.createObjectURL(
            new Blob([WORKLET_CODE], { type: 'application/javascript' }),
          );
        }
        if (this.workletLoadedCtx !== this.ctx) {
          await this.ctx.audioWorklet.addModule(this.workletUrl);
          this.workletLoadedCtx = this.ctx;
        }
        const node = new AudioWorkletNode(this.ctx, 'cellhub-pcm-processor', {
          numberOfInputs: 1,
          numberOfOutputs: 1,
          outputChannelCount: [1],
        });
        node.port.postMessage({ type: 'mute', muted: this.muted });
        node.port.onmessage = (ev) => {
          const msg = ev.data;
          if (!msg) return;
          if (msg.type === 'tx' && msg.pcm) {
            sendTxToWs(msg.pcm as ArrayBuffer);
          } else if (msg.type === 'levels') {
            this.emit({ rxLevel: msg.rx, txLevel: this.micStream ? msg.tx : 0 });
          }
        };
        await this.attachOutputNode(node);
        if (this.micStream) {
          this.micSource = this.ctx.createMediaStreamSource(this.micStream);
          this.micSource.connect(node);
        }
        this.workletNode = node;
        pushRxToAudio = (buf: ArrayBuffer) => {
          node.port.postMessage({ type: 'rx', pcm: buf }, [buf]);
        };
      } catch {
        pushRxToAudio = await this.setupScriptProcessorFallback(sendTxToWs);
      }
    } else {
      pushRxToAudio = await this.setupScriptProcessorFallback(sendTxToWs);
    }

    if (navigator.mediaDevices && !this.deviceChangeBound) {
      this.deviceChangeBound = () => void this.refreshOutputDevices();
      navigator.mediaDevices.addEventListener('devicechange', this.deviceChangeBound);
    }
    void this.refreshOutputDevices();

    this.emit({
      connected: false,
      micActive: Boolean(this.micStream),
      muted: this.muted,
      notice,
    });

    ws.onopen = () => {
      this.emit({ connected: true });
      this.pingTimer = window.setInterval(() => {
        if (ws.readyState === WebSocket.OPEN) ws.send('ping');
      }, 20000);
    };

    ws.onmessage = (ev) => {
      if (ev.data instanceof ArrayBuffer) {
        pushRxToAudio(ev.data);
        return;
      }
      if (typeof ev.data === 'string') {
        try {
          const parsed = JSON.parse(ev.data) as { type?: string; detail?: string };
          if (parsed.type === 'error' && parsed.detail) {
            this.emit({ notice: parsed.detail });
          }
        } catch {
          // ignore
        }
      }
    };

    ws.onclose = () => {
      if (this.ws === ws) {
        this.stop();
      }
    };

    ws.onerror = () => {
      ws.close();
    };
  }

  private async setupScriptProcessorFallback(
    sendTx: (buf: ArrayBuffer) => void,
  ): Promise<(buf: ArrayBuffer) => void> {
    const ctx = this.ctx!;
    const ratio = ctx.sampleRate / TARGET_RATE;
    const rxQueue: number[] = [];
    let txAcc = 0;
    let txCount = 0;
    let txPhase = 0;
    const txFrame = new Int16Array(FRAME_SAMPLES);
    let txIdx = 0;

    const proc = ctx.createScriptProcessor(1024, 1, 1);
    proc.onaudioprocess = (ev) => {
      const out = ev.outputBuffer.getChannelData(0);
      let rxPeak = 0;
      for (let i = 0; i < out.length; i++) {
        const idx = Math.floor(i / ratio);
        const s = idx < rxQueue.length ? rxQueue[idx] : 0;
        out[i] = s;
        if (Math.abs(s) > rxPeak) rxPeak = Math.abs(s);
      }
      const consumed = Math.min(rxQueue.length, Math.floor(out.length / ratio));
      if (consumed > 0) rxQueue.splice(0, consumed);

      let txPeak = 0;
      if (this.micStream) {
        const inp = ev.inputBuffer.getChannelData(0);
        for (let i = 0; i < inp.length; i++) {
          const raw = this.muted ? 0 : inp[i];
          txAcc += raw;
          txCount++;
          txPhase += 1;
          if (txPhase >= ratio) {
            txPhase -= ratio;
            const avg = txCount > 0 ? txAcc / txCount : 0;
            txAcc = 0;
            txCount = 0;
            if (Math.abs(avg) > txPeak) txPeak = Math.abs(avg);
            const c = Math.max(-1, Math.min(1, avg));
            txFrame[txIdx++] = c < 0 ? c * 32768 : c * 32767;
            if (txIdx >= FRAME_SAMPLES) {
              sendTx(txFrame.buffer.slice(0));
              txIdx = 0;
            }
          }
        }
      }
      this.emit({
        rxLevel: Math.min(100, Math.round(rxPeak * 140)),
        txLevel: this.micStream ? Math.min(100, Math.round(txPeak * 140)) : 0,
      });
    };

    await this.attachOutputNode(proc);
    if (this.micStream) {
      this.micSource = ctx.createMediaStreamSource(this.micStream);
      this.micSource.connect(proc);
    }
    this.scriptNode = proc;

    return (buf: ArrayBuffer) => {
      const view = new Int16Array(buf);
      for (let i = 0; i < view.length; i++) {
        rxQueue.push(view[i] / 32768.0);
      }
      if (rxQueue.length > 2000) {
        rxQueue.splice(0, rxQueue.length - 640);
      }
    };
  }

  stop(): void {
    this.activeImei = null;
    if (this.pingTimer !== null) {
      window.clearInterval(this.pingTimer);
      this.pingTimer = null;
    }
    if (this.ws) {
      const w = this.ws;
      this.ws = null;
      try {
        w.close();
      } catch {
        // ignore
      }
    }
    if (this.micSource) {
      try {
        this.micSource.disconnect();
      } catch {
        // ignore
      }
      this.micSource = null;
    }
    if (this.workletNode) {
      try {
        this.workletNode.disconnect();
      } catch {
        // ignore
      }
      this.workletNode = null;
    }
    if (this.scriptNode) {
      try {
        this.scriptNode.disconnect();
      } catch {
        // ignore
      }
      this.scriptNode = null;
    }
    if (this.streamDest) {
      this.streamDest = null;
    }
    if (this.outputAudioEl) {
      try {
        this.outputAudioEl.pause();
        this.outputAudioEl.srcObject = null;
      } catch {
        // ignore
      }
    }
    if (this.deviceChangeBound && navigator.mediaDevices) {
      navigator.mediaDevices.removeEventListener('devicechange', this.deviceChangeBound);
      this.deviceChangeBound = null;
    }
    if (this.micStream) {
      for (const track of this.micStream.getTracks()) {
        track.stop();
      }
      this.micStream = null;
    }
    this.emit({
      connected: false,
      micActive: false,
      rxLevel: 0,
      txLevel: 0,
      notice: null,
    });
  }
}
