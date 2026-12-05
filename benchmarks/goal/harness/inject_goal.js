// The goal benchmark's caller inside Chromium, the SAME for every stack (an init script; no stack's page code is changed).
// Unlike the first comparison's fake-device microphone (one fixed recording), the microphone here is a WebAudio bus the
// harness plays clips into ON CUE (after the agent goes quiet, while the session is busy, ...), plus an optional noise
// bed. One AudioWorklet records ch0 = what the caller's microphone sent and ch1 = what came back, on ONE clock (the
// AudioContext's sample counter), 16 kHz. The agent's level is watched in the page for the cues.
(cfg => {
  const vc = window.__vc = { chunks: [], events: [], startFrame: null, clips: {}, agent: { sounding: false, since: null, last: null } };
  let hpf = null, runOn = 0;
  let ctx = null, rec = null, micBus = null, micDest = null, analyser = null, noiseSrc = null, noiseGain = null;
  const ev = (k, extra) => vc.events.push(Object.assign({ k, ct: ctx ? ctx.currentTime : null, pn: performance.now(), ep: Date.now() }, extra || {}));
  const WORKLET = `
  class VCRec extends AudioWorkletProcessor {
    constructor() { super(); this.ph = 0; this.a = 0; this.b = 0; this.out = []; this.first = null; this.lastPost = 0;
      this.port.onmessage = () => this.flush(); }
    flush() { if (!this.out.length) return; const o = new Int16Array(this.out); this.out = [];
      this.port.postMessage({ first: this.first, n: o.length / 2, data: o }, [o.buffer]); this.first = null; }
    process(inputs) {
      const x = inputs[0] && inputs[0][0], y = inputs[1] && inputs[1][0], n = 128;
      if (this.started === undefined) { this.started = true; this.port.postMessage({ start: currentFrame }); }
      for (let i = 0; i < n; i++) {
        this.a += x ? x[i] : 0; this.b += y ? y[i] : 0; this.ph++;
        if (this.ph === 3) {
          if (this.first === null) this.first = currentFrame + i - 2;
          const A = Math.max(-1, Math.min(1, this.a / 3)), B = Math.max(-1, Math.min(1, this.b / 3));
          this.out.push(Math.round(A * 32767), Math.round(B * 32767)); this.ph = 0; this.a = 0; this.b = 0; }
      }
      if (currentFrame - this.lastPost >= 24000) { this.lastPost = currentFrame; this.flush(); }
      return true;
    }
  }
  registerProcessor('vc-rec', VCRec);`;
  async function ensure() {
    if (ctx) return;
    ctx = new AudioContext({ sampleRate: 48000, latencyHint: 'interactive' });
    await ctx.audioWorklet.addModule(URL.createObjectURL(new Blob([WORKLET], { type: 'application/javascript' })));
    rec = new AudioWorkletNode(ctx, 'vc-rec', { numberOfInputs: 2, numberOfOutputs: 1, outputChannelCount: [1],
      channelCount: 1, channelCountMode: 'explicit' });
    const mute = ctx.createGain(); mute.gain.value = 0; rec.connect(mute); mute.connect(ctx.destination);
    rec.port.onmessage = e => { if (e.data.start !== undefined) { vc.startFrame = e.data.start; ev('rec_start', { frame: e.data.start }); }
      else vc.chunks.push(e.data); };
    micBus = ctx.createGain(); micBus.gain.value = 1;
    noiseGain = ctx.createGain(); noiseGain.gain.value = 0; noiseGain.connect(micBus);
    micDest = ctx.createMediaStreamDestination(); micDest.channelCount = 1;
    micBus.connect(micDest); micBus.connect(rec, 0, 0);
    // the agent's level is read above 150 Hz, and "sounding" needs 10 polls in a row (200 ms): our line's working sounds
    // (short soft ticks while a tool call runs or while it thinks) are not the agent speaking, for the cues as for the scorer
    analyser = ctx.createAnalyser(); analyser.fftSize = 1024;
    hpf = ctx.createBiquadFilter(); hpf.type = 'highpass'; hpf.frequency.value = 150; hpf.connect(analyser);
    if (ctx.state !== 'running') await ctx.resume();
    // the agent's level every 20 ms: sounding = above -50 dBFS (the analyser's rule); the state keeps 0.3 s of hangover
    const buf = new Float32Array(analyser.fftSize);
    setInterval(() => {
      analyser.getFloatTimeDomainData(buf);
      let s = 0; for (let i = 0; i < buf.length; i++) s += buf[i] * buf[i];
      const db = 10 * Math.log10(s / buf.length + 1e-12), t = ctx.currentTime, a = vc.agent;
      runOn = db > -50 ? runOn + 1 : 0;
      if (runOn >= 10) { if (!a.sounding) { a.sounding = true; a.since = t - 0.18; } a.last = t; }
      else if (a.sounding && t - a.last > 0.3) a.sounding = false;
    }, 20);
    ev('ctx');
  }
  vc.ensure = ensure;
  vc.now = () => ({ ct: ctx ? ctx.currentTime : null, pn: performance.now(), ep: Date.now() });
  vc.mark = (k, extra) => ev(k, extra);
  vc.state = () => ({ ct: ctx ? ctx.currentTime : null, ep: Date.now(), agent: vc.agent });
  vc.load = (name, b64, rate) => {
    const raw = atob(b64), n = raw.length / 2, b = ctx.createBuffer(1, n, rate || 16000), d = b.getChannelData(0);
    for (let i = 0; i < n; i++) { let v = raw.charCodeAt(2 * i) | (raw.charCodeAt(2 * i + 1) << 8); if (v >= 32768) v -= 65536; d[i] = v / 32768; }
    vc.clips[name] = b; return b.duration;
  };
  vc.play = name => {
    const b = vc.clips[name]; const s = ctx.createBufferSource(); s.buffer = b; s.connect(micBus);
    const t = ctx.currentTime + 0.02; s.start(t); ev('say', { name, t0: t, t1: t + b.duration });
    return { t0: t, t1: t + b.duration };
  };
  vc.noise = (name, db) => {
    if (noiseSrc) { try { noiseSrc.stop(); } catch (e) {} noiseSrc = null; }
    if (!name) { noiseGain.gain.value = 0; return; }
    noiseSrc = ctx.createBufferSource(); noiseSrc.buffer = vc.clips[name]; noiseSrc.loop = true; noiseSrc.connect(noiseGain);
    noiseGain.gain.value = Math.pow(10, db / 20); noiseSrc.start(); ev('noise', { name, db });
  };
  vc.drain = () => {
    rec && rec.port.postMessage('flush');
    const cs = vc.chunks; vc.chunks = [];
    return cs.map(c => ({ first: c.first, n: c.n, b64: btoa(String.fromCharCode.apply(null, new Uint8Array(c.data.buffer))) }));
  };
  const md = navigator.mediaDevices;
  md.getUserMedia = async c => {
    if (!c || !c.audio) throw new Error('video not offered');
    await ensure();
    const s = new MediaStream([micDest.stream.getAudioTracks()[0].clone()]);
    ev('gum', {});
    return s;
  };
  const keep = [];
  async function remote(track) {
    if (track.kind !== 'audio') return;
    await ensure();
    const ms = new MediaStream([track]);
    const el = new Audio(); el.muted = true; el.srcObject = ms; el.play().catch(() => {}); keep.push(el);
    const rs = ctx.createMediaStreamSource(ms);
    rs.connect(rec, 0, 1); rs.connect(hpf);
    ev('remote_track', { id: track.id });
  }
  const Orig = window.RTCPeerConnection;
  class VCPC extends Orig {
    constructor(...a) {
      super(...a);
      this.addEventListener('track', e => remote(e.track));
      this.addEventListener('connectionstatechange', () => ev('pc_' + this.connectionState));
    }
  }
  window.RTCPeerConnection = VCPC;
  window.webkitRTCPeerConnection = VCPC;
})
