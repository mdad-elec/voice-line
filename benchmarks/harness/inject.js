// The caller's ears and mouth inside Chromium, the SAME for every stack (an init script; no stack's page code is changed).
// - getUserMedia: the fake microphone (Chromium plays the caller WAV) is taken with the same constraints for every stack
//   (echo cancellation, noise suppression, auto gain: what the line's page asks and the livekit-client default), then handed to the
//   page through one WebAudio graph: mic -> [recorder ch0] and mic (+ optional echo of the agent) -> the page.
// - RTCPeerConnection: every remote audio track goes to [recorder ch1] (and, when configured, back into the mic as echo:
//   delay ECHO_DELAY_MS, gain ECHO_DB, added after the browser's own audio processing = what a phone's canceller leaves).
// - one AudioWorklet records ch0 and ch1 in the same render quantum: ONE clock (the AudioContext's sample counter), 16 kHz.
(cfg => {
  const C = Object.assign({ echoDb: null, echoDelayMs: 150 }, cfg || {});
  const vc = window.__vc = { chunks: [], events: [], startFrame: null, pcs: [] };
  let ctx = null, rec = null, sum = null, micSrc = null;
  const ev = (k, extra) => vc.events.push(Object.assign({ k, ct: ctx ? ctx.currentTime : null, pn: performance.now() }, extra || {}));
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
    sum = ctx.createGain();
    if (ctx.state !== 'running') await ctx.resume();
    ev('ctx');
  }
  vc.ensure = ensure;
  vc.now = () => ({ ct: ctx ? ctx.currentTime : null, pn: performance.now() });
  vc.mark = (k, extra) => ev(k, extra);
  vc.drain = () => {   // -> base64 of interleaved int16 stereo + the frame of its first sample
    rec && rec.port.postMessage('flush');
    const cs = vc.chunks; vc.chunks = [];
    return cs.map(c => ({ first: c.first, n: c.n, b64: btoa(String.fromCharCode.apply(null, new Uint8Array(c.data.buffer))) }));
  };
  const md = navigator.mediaDevices, gum = md.getUserMedia.bind(md);
  md.getUserMedia = async c => {
    if (!c || !c.audio) return gum(c);
    const s = await gum({ audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true, autoGainControl: true } });
    await ensure();
    if (micSrc) try { micSrc.disconnect(); } catch (e) {}
    micSrc = ctx.createMediaStreamSource(s);
    micSrc.connect(rec, 0, 0); micSrc.connect(sum);
    const dest = ctx.createMediaStreamDestination(); sum.connect(dest);
    const t = s.getAudioTracks()[0].getSettings();
    ev('gum', { settings: { ec: t.echoCancellation, ns: t.noiseSuppression, agc: t.autoGainControl, rate: t.sampleRate } });
    return dest.stream;
  };
  const keep = [];
  async function remote(track) {
    if (track.kind !== 'audio') return;
    await ensure();
    const ms = new MediaStream([track]);
    const el = new Audio(); el.muted = true; el.srcObject = ms; el.play().catch(() => {}); keep.push(el);   // (Chromium: remote audio flows into WebAudio only while an element plays it)
    const rs = ctx.createMediaStreamSource(ms);
    rs.connect(rec, 0, 1);
    if (C.echoDb !== null) {
      const d = ctx.createDelay(1.0); d.delayTime.value = C.echoDelayMs / 1000;
      const g = ctx.createGain(); g.gain.value = Math.pow(10, C.echoDb / 20);
      rs.connect(d); d.connect(g); g.connect(sum);
    }
    ev('remote_track', { id: track.id });
  }
  const Orig = window.RTCPeerConnection;
  class VCPC extends Orig {
    constructor(...a) {
      super(...a);
      vc.pcs.push(this);
      this.addEventListener('track', e => remote(e.track));
      this.addEventListener('connectionstatechange', () => ev('pc_' + this.connectionState));
      this.addEventListener('iceconnectionstatechange', () => ev('ice_' + this.iceConnectionState));
    }
  }
  window.RTCPeerConnection = VCPC;
  window.webkitRTCPeerConnection = VCPC;
})
