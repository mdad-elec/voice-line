// Microphone capture: ONE path that is correct at any device rate.
//
// Why this file exists (2026-11-12): an earlier capture path turned the device's audio into 16 kHz by averaging "about r" input samples per
// output sample (r = rate/16000). At 48 kHz r is 3 and that is a plain 3-tap average; at 44.1 kHz r is 2.75625, so the
// average alternates between 2 and 3 samples: every output sample lands up to half an input sample early or late (jitter
// noise that grows with pitch), and nothing above 8 kHz is filtered out before it folds back into the speech band. The
// worklet and the ScriptProcessor fallback each carried their own copy of that arithmetic.
//
// Here there is one resampler (a windowed-sinc low-pass evaluated at the exact output instant, any ratio) and one framer.
// The AudioWorklet and the ScriptProcessor fallback run the SAME code: voiceLineCaptureCore's source text is what the worklet
// module is built from. Every frame carries a header (sequence, device rate, input samples consumed, context clock) so the
// server can prove what it received: speed, gaps, lost frames.
//
// Frame: 20-byte little-endian header + mono int16 PCM at 16 kHz (640 samples = 40 ms)
//   u16 magic 0xE1A5 | u8 version 1 | u8 path (0 worklet, 1 script) | u32 seq | u32 device rate | u32 device samples consumed before this block
//   | u32 context clock in ms
function voiceLineCaptureCore() {
  const OUT = 16000, FRAME = 640, HDR = 20, PH = 128;
  class Resampler16k {
    constructor(inRate, zeroCrossings) {
      this.inRate = inRate;
      this.pass = inRate === OUT;
      this.step = inRate / OUT;
      // pass band up to ~6.3 kHz, nothing left at 8 kHz (the 16 kHz output's limit); when the device is slower than
      // 16 kHz the limit is the device's own
      const fc = 0.44 * Math.min(inRate, OUT);
      const scale = 2 * fc / inRate;                 // cutoff as a fraction of the input's Nyquist
      const zc = zeroCrossings || 24;
      this.half = Math.ceil(zc / scale);             // kernel half-width in input samples
      const n = this.half * PH;
      const h = new Float32Array(n + 2);
      for (let i = 0; i <= n; i++) {
        const t = i / PH, x = Math.PI * scale * t;
        const sinc = i === 0 ? 1 : Math.sin(x) / x;
        const w = i / n;                             // 0 at the centre, 1 at the edge: Blackman-Harris, right half
        const win = 0.35875 + 0.48829 * Math.cos(Math.PI * w) + 0.14128 * Math.cos(2 * Math.PI * w) + 0.01168 * Math.cos(3 * Math.PI * w);
        h[i] = scale * sinc * win;
      }
      this.h = h;
      this.buf = new Float32Array(2 * this.half + 16384);
      this.len = this.half;                          // starts with `half` zeros of history: the first output sits at input 0
      this.t = this.half;                            // position of the next output sample, in buffer samples
    }
    // Float32Array of device-rate samples in -> Float32Array at 16 kHz out (may be empty)
    push(x) {
      if (this.pass) return x;
      if (this.len + x.length > this.buf.length) {
        const b = new Float32Array(this.len + x.length + 16384);
        b.set(this.buf.subarray(0, this.len));
        this.buf = b;
      }
      this.buf.set(x, this.len);
      this.len += x.length;
      const half = this.half, h = this.h, buf = this.buf, step = this.step;
      const out = new Float32Array(Math.max(0, Math.ceil((this.len - half - this.t) / step) + 1));
      let n = 0, t = this.t;
      while (t + half < this.len) {
        const k0 = Math.ceil(t - half), k1 = Math.floor(t + half);
        let acc = 0;
        for (let k = k0; k <= k1; k++) {
          const p = Math.abs(t - k) * PH, i = p | 0, f = p - i;
          acc += buf[k] * (h[i] + (h[i + 1] - h[i]) * f);
        }
        out[n++] = acc;
        t += step;
      }
      const drop = Math.max(0, Math.floor(t - half) - 1);   // keep only what a later output can still reach
      if (drop > 0) {
        buf.copyWithin(0, drop, this.len);
        this.len -= drop;
        t -= drop;
      }
      this.t = t;
      return n === out.length ? out : out.subarray(0, n);
    }
  }
  class Framer {
    constructor(inRate, path) {
      this.rs = new Resampler16k(inRate);
      this.inRate = inRate; this.path = path; this.seq = 0; this.inTotal = 0;
      this.pcm = new Int16Array(FRAME); this.n = 0;
    }
    // -> array of ArrayBuffers (whole frames that became ready)
    push(x, ctxSeconds) {
      const before = this.inTotal;                   // device samples consumed before this block
      this.inTotal = (this.inTotal + x.length) >>> 0;
      const y = this.rs.push(x), frames = [];
      for (let j = 0; j < y.length; j++) {
        const s = y[j] < -1 ? -1 : y[j] > 1 ? 1 : y[j];
        this.pcm[this.n++] = s < 0 ? s * 0x8000 : s * 0x7fff;
        if (this.n === FRAME) {
          const ab = new ArrayBuffer(HDR + FRAME * 2), dv = new DataView(ab);
          dv.setUint16(0, 0xE1A5, true); dv.setUint8(2, 1); dv.setUint8(3, this.path);
          dv.setUint32(4, this.seq++, true); dv.setUint32(8, this.inRate, true); dv.setUint32(12, before, true);
          dv.setUint32(16, Math.round((ctxSeconds || 0) * 1000) >>> 0, true);
          new Int16Array(ab, HDR, FRAME).set(this.pcm);
          frames.push(ab);
          this.n = 0;
        }
      }
      return frames;
    }
  }
  return { Resampler16k, Framer, OUT, FRAME, HDR };
}

// The page side. `stream` is the microphone, `ctx` a running AudioContext made AFTER the mic was granted (WebKit gives
// silence to one made before). onFrame(ArrayBuffer, level 0..1) gets every frame; onNote(text) every decision taken.
class LabECapture {
  constructor({ stream, ctx, onFrame, onNote, prefer, scriptBuffer }) {
    // The ScriptProcessor (last resort) runs on the page's main thread and loses blocks when its callbacks come often.
    // Measured 2026-11-12 in Chromium at 44.1 and 48 kHz: buffers of 512-4096 lost 1-8 blocks per 10 s, 16384 none or one.
    // So: about a third of a second per callback at any rate (16384 at 44.1/48 kHz, 4096 at 16 kHz).
    this.scriptBuffer = scriptBuffer || [1024, 2048, 4096, 8192, 16384].find(n => n >= 0.25 * ctx.sampleRate) || 16384;
    this.stream = stream; this.ctx = ctx; this.onFrame = onFrame; this.onNote = onNote || (() => {});
    this.prefer = prefer || 'auto';
    this.path = 'none'; this.frames = 0; this.lastFrameAt = 0; this.emptyQuanta = 0; this.history = [];
    this.src = null; this.node = null; this.sp = null; this.sink = null; this.timer = null; this.stopped = false;
  }
  _frame(ab) {
    this.frames++; this.lastFrameAt = performance.now();
    const pcm = new Int16Array(ab, 20);
    let sum = 0;
    for (let i = 0; i < pcm.length; i += 4) sum += pcm[i] * pcm[i];
    this.onFrame(ab, Math.min(1, Math.sqrt(sum / (pcm.length / 4)) / 32768 * 6));
  }
  _note(text) { this.history.push(text); try { this.onNote(text); } catch (e) {} }
  async start() {
    const ctx = this.ctx;
    this.src = ctx.createMediaStreamSource(this.stream);
    this.sink = ctx.createGain(); this.sink.gain.value = 0; this.sink.connect(ctx.destination);   // pulls the graph, plays nothing
    this.startedAt = performance.now();
    if (this.prefer !== 'script') {
      try { await this._startWorklet(); } catch (e) { this._note('worklet could not start: ' + (e && e.name || e)); }
    }
    if (this.path === 'none') this._startScript('asked for');
    this.timer = setInterval(() => this._watch(), 250);
  }
  async _startWorklet() {
    const ctx = this.ctx;
    if (!LabECapture._loadedContexts) LabECapture._loadedContexts = new WeakSet();
    if (!LabECapture._loadedContexts.has(ctx)) {
      const src = `const core=(${voiceLineCaptureCore.toString()})();
class P extends AudioWorkletProcessor{constructor(){super();this.f=new core.Framer(sampleRate,0);this.empty=0;this.q=0}
process(inputs){const ch=inputs[0]&&inputs[0][0];this.q++;
if(!ch||!ch.length){this.empty++;if(this.q%400===0)this.port.postMessage({empty:this.empty});return true}
const fr=this.f.push(ch,currentTime);for(let i=0;i<fr.length;i++)this.port.postMessage(fr[i],[fr[i]]);return true}}
registerProcessor('voice-line-capture',P)`;
      const url = URL.createObjectURL(new Blob([src], { type: 'application/javascript' }));
      try {
        await ctx.audioWorklet.addModule(url);
        LabECapture._loadedContexts.add(ctx);
      } finally {
        URL.revokeObjectURL(url);
      }
    }
    this.node = new AudioWorkletNode(ctx, 'voice-line-capture', { numberOfInputs: 1, numberOfOutputs: 1, channelCount: 1, channelCountMode: 'explicit' });
    this.node.port.onmessage = e => {
      if (this.path !== 'worklet') return;
      if (e.data instanceof ArrayBuffer) this._frame(e.data); else if (e.data && e.data.empty) this.emptyQuanta = e.data.empty;
    };
    this.src.connect(this.node); this.node.connect(this.sink);
    this.path = 'worklet'; this.pathAt = performance.now();
    this._note(`capture: worklet at ${ctx.sampleRate} Hz`);
  }
  _startScript(why) {
    const ctx = this.ctx;
    try { if (this.node) { this.src.disconnect(this.node); this.node.disconnect(); this.node.port.onmessage = null; } } catch (e) {}
    const core = voiceLineCaptureCore();
    const framer = new core.Framer(ctx.sampleRate, 1);
    // the last resort: this node runs on the page's main thread and loses blocks when its callbacks come often (see scriptBuffer)
    this.sp = ctx.createScriptProcessor(this.scriptBuffer, 1, 1);
    this.sp.onaudioprocess = ev => {
      if (this.path !== 'script') return;
      const fr = framer.push(ev.inputBuffer.getChannelData(0), ev.playbackTime || ctx.currentTime);
      for (let i = 0; i < fr.length; i++) this._frame(fr[i]);
    };
    this.src.connect(this.sp); this.sp.connect(this.sink);
    this.path = 'script'; this.pathAt = performance.now();
    this._note(`capture: script processor at ${ctx.sampleRate} Hz (${why})`);
  }
  _watch() {
    if (this.stopped || this.ctx.state !== 'running') return;
    const now = performance.now(), quiet = now - Math.max(this.lastFrameAt, this.pathAt);
    if (this.path === 'worklet' && quiet > 1000 && this.prefer !== 'worklet') {
      this._startScript(`the worklet gave no audio for ${Math.round(quiet)} ms, ${this.emptyQuanta} empty blocks`);
    } else if (this.path === 'script' && quiet > 2500 && !this.stalled) {
      this.stalled = true;
      this._note(`capture: no audio from either path for ${Math.round(quiet)} ms (track ${this.stream.getAudioTracks()[0].readyState}, muted=${this.stream.getAudioTracks()[0].muted})`);
    }
  }
  stats() { return { path: this.path, frames: this.frames, rate: this.ctx.sampleRate, history: this.history.slice(-6) }; }
  stop() {
    this.stopped = true; clearInterval(this.timer);
    try { this.src && this.src.disconnect(); this.node && this.node.disconnect(); this.sp && this.sp.disconnect(); this.sink && this.sink.disconnect(); } catch (e) {}
    if (this.sp) this.sp.onaudioprocess = null;
  }
}
if (typeof window !== 'undefined') { window.voiceLineCaptureCore = voiceLineCaptureCore; window.LabECapture = LabECapture; }
if (typeof module !== 'undefined') module.exports = { voiceLineCaptureCore };
