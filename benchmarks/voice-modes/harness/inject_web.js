// Voice-mode benchmark in-page WebAudio caller (macOS & Linux Chromium cross-check for `ours-*`).
// Extends goal/harness/inject_goal.js with an optional simulated-speaker echo bus (40 ms delay + room IR + gain_db)
// mixed into micBus BEFORE getUserMedia so the voice-line browser/server echo canceller gets its full chance.
(cfg => {
  const vc = window.__vc = {
    chunks: [],
    events: [],
    startFrame: null,
    clips: {},
    agent: { sounding: false, since: null, last: null, lastSound: null },
  };
  let hpf = null, runOn = 0;
  let ctx = null, rec = null, micBus = null, micDest = null, analyser = null, rawAnalyser = null;
  let echoDelay = null, echoConv = null, echoGain = null;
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
    rec = new AudioWorkletNode(ctx, 'vc-rec', {
      numberOfInputs: 2, numberOfOutputs: 1, outputChannelCount: [1],
      channelCount: 1, channelCountMode: 'explicit',
    });
    const mute = ctx.createGain(); mute.gain.value = 0; rec.connect(mute); mute.connect(ctx.destination);
    rec.port.onmessage = e => {
      if (e.data.start !== undefined) { vc.startFrame = e.data.start; ev('rec_start', { frame: e.data.start }); }
      else vc.chunks.push(e.data);
    };
    micBus = ctx.createGain(); micBus.gain.value = 1;
    // Subtle -72 dBFS room-tone noise floor prevents headless Chrome WebRTC DTX from stalling RTP packets
    // during digital silence (which would otherwise cause artificial 999 ms clock holes when a clip begins).
    const floorBuf = ctx.createBuffer(1, 48000 * 2, 48000);
    const floorData = floorBuf.getChannelData(0);
    const floorAmp = Math.pow(10, -72 / 20);
    for (let i = 0; i < floorData.length; i++) floorData[i] = (Math.random() * 2 - 1) * floorAmp;
    const floorSrc = ctx.createBufferSource();
    floorSrc.buffer = floorBuf;
    floorSrc.loop = true;
    floorSrc.connect(micBus);
    floorSrc.start();
    micDest = ctx.createMediaStreamDestination(); micDest.channelCount = 1;
    micBus.connect(micDest);
    micBus.connect(rec, 0, 0);

    // Optional simulated speaker echo path: remote -> DelayNode(40ms) -> ConvolverNode(roomIR) -> Gain(gain_db) -> micBus
    if (cfg && cfg.echo && cfg.echo.gain_db !== undefined) {
      echoDelay = ctx.createDelay(1.0);
      echoDelay.delayTime.value = (cfg.echo.delay_ms || 40.0) / 1000.0;
      echoGain = ctx.createGain();
      echoGain.gain.value = Math.pow(10, cfg.echo.gain_db / 20.0);
      if (cfg.echo.ir && cfg.echo.ir.length) {
        echoConv = ctx.createConvolver();
        echoConv.normalize = false;
        const buf = ctx.createBuffer(1, cfg.echo.ir.length, cfg.echo.ir_rate || 48000);
        buf.getChannelData(0).set(cfg.echo.ir);
        echoConv.buffer = buf;
        echoDelay.connect(echoConv);
        echoConv.connect(echoGain);
      } else {
        echoDelay.connect(echoGain);
      }
      echoGain.connect(micBus);
      ev('echo_ready', { delay_ms: cfg.echo.delay_ms || 40.0, gain_db: cfg.echo.gain_db });
    }

    // Speech proxy in browser (scorer applies authoritative Silero VAD offline on rec<N>.wav ch1):
    // 250 Hz highpass + 200 ms continuous energy > -46 dBFS avoids short soft 330-1100 Hz working chimes (0.10-0.16s).
    analyser = ctx.createAnalyser(); analyser.fftSize = 1024;
    hpf = ctx.createBiquadFilter(); hpf.type = 'highpass'; hpf.frequency.value = 250; hpf.connect(analyser);
    rawAnalyser = ctx.createAnalyser(); rawAnalyser.fftSize = 1024;

    if (ctx.state !== 'running') await ctx.resume();
    const buf = new Float32Array(analyser.fftSize);
    const rawBuf = new Float32Array(rawAnalyser.fftSize);
    setInterval(() => {
      analyser.getFloatTimeDomainData(buf);
      rawAnalyser.getFloatTimeDomainData(rawBuf);
      let s = 0, sr = 0;
      for (let i = 0; i < buf.length; i++) { s += buf[i] * buf[i]; sr += rawBuf[i] * rawBuf[i]; }
      const db = 10 * Math.log10(s / buf.length + 1e-12);
      const rdb = 10 * Math.log10(sr / rawBuf.length + 1e-12);
      const t = ctx.currentTime, a = vc.agent;
      if (rdb > -50) a.lastSound = t;
      runOn = db > -46 ? runOn + 1 : 0;
      // 11 * 20 ms = 220 ms (>= 200 ms rule, rejecting short 0.10-0.18 s working ticks)
      if (runOn >= 11) {
        if (!a.sounding) { a.sounding = true; a.since = t - 0.20; }
        a.last = t;
      } else if (a.sounding && t - a.last > 0.35) {
        a.sounding = false;
      }
    }, 20);
    ev('ctx');
  }

  vc.ensure = ensure;
  vc.now = () => ({ ct: ctx ? ctx.currentTime : null, pn: performance.now(), ep: Date.now() });
  vc.mark = (k, extra) => ev(k, extra);
  vc.state = () => ({ ct: ctx ? ctx.currentTime : null, ep: Date.now(), agent: vc.agent });
  vc.load = (name, b64, rate) => {
    const raw = atob(b64), n = raw.length / 2, b = ctx.createBuffer(1, n, rate || 16000), d = b.getChannelData(0);
    for (let i = 0; i < n; i++) {
      let v = raw.charCodeAt(2 * i) | (raw.charCodeAt(2 * i + 1) << 8);
      if (v >= 32768) v -= 65536;
      d[i] = v / 32768;
    }
    vc.clips[name] = b;
    return b.duration;
  };
  vc.play = name => {
    const b = vc.clips[name];
    const s = ctx.createBufferSource();
    s.buffer = b;
    s.connect(micBus);
    const t = ctx.currentTime + 0.02;
    s.start(t);
    ev('say', { name, t0: t, t1: t + b.duration });
    return { t0: t, t1: t + b.duration };
  };
  vc.drain = () => {
    rec && rec.port.postMessage('flush');
    const cs = vc.chunks; vc.chunks = [];
    return cs.map(c => ({
      first: c.first,
      n: c.n,
      b64: btoa(String.fromCharCode.apply(null, new Uint8Array(c.data.buffer))),
    }));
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
    rs.connect(rec, 0, 1);
    rs.connect(hpf);
    rs.connect(rawAnalyser);
    if (echoDelay) rs.connect(echoDelay);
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
