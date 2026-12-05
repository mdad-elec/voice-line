// The page's loading, working sound and tool lines, checked on the real call path (2026-11-30): a second line instance from
// this checkout on spare loopback ports (UI_CHECK_LINE_PORT / UI_CHECK_LEG_PORT, default 8838 / 8839) with its own state under
// runtime/ui-check, the stand-in copy (tests/fake_fork.py, no model) and the test door (a session-shaped file standing in for
// the working session). Headless Chromium (Chromium only) opens the call page from the WebRTC leg and calls, with a synthetic
// caller voice as its microphone. An installed line and its state are not touched.
//   node tools/page/ui_check.mjs      (the models: from the configuration or VOICE_LINE_MODELS_* variables)
// Checks:
//   1 before the line is ready (its speech models loading) the page shows the loading at its top with the line's real steps,
//     no conversation text, no orb, and the call button off; ready: the loading goes, the text shows;
//   2 after Call, until the copy has read the session: the loading again (call audio, copy, reading the session), no orb, no
//     text; then the orb and the text;
//   3 a working stretch of the (stand-in) working session: its tool calls appear under the orb as icon + command, a
//     secret-looking value masked; the tool-call sound plays (ticks in the call's audio, measured on the page from the
//     line's track) while nobody speaks, stops when the caller's voice starts, and stays off once the work has ended;
//   4 the line heard only the caller's utterances (the working sound was never taken for the caller's voice);
//   5 my text ahead of my voice: a long reply (typed "long" to the stand-in copy) is on the page, gray, before its sound
//     starts; the words light up as the sound goes out; the caller's "Stop." cuts it, and what never sounded is marked, not said.
// Screenshots: runtime/ui-check/1-before-ready.png, 2-call-loading.png, 3-ready-orb.png, 4-tool-lines.png,
// 5-text-ahead.png, 6-reading.png, 7-cut.png.
// Environment: CHECK_PYTHON, PLAYWRIGHT_DIR, TEST_VOICES (tools/make_test_voices.py), CHROMIUM, CHROME_LIBS, as page_check.mjs.
import { createRequire } from 'node:module';
import { spawn, execFileSync } from 'node:child_process';
import crypto from 'node:crypto';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const root = path.dirname(path.dirname(path.dirname(fileURLToPath(import.meta.url))));
const require = createRequire(path.join(process.env.PLAYWRIGHT_DIR || root, 'package.json'));
const { chromium } = require('playwright-core');
const python = process.env.CHECK_PYTHON || 'python3';
const run = path.join(root, 'runtime/ui-check');
const sleep = ms => new Promise(r => setTimeout(r, ms));
const GAP = 32;                     // seconds of the microphone's silence before the caller's words (pick-up, ready, a working stretch)
fs.rmSync(run, { recursive: true, force: true });
fs.mkdirSync(run, { recursive: true });
const CLIP = process.env.UI_CHECK_CLIP || 'chat_hello';   // the caller's one utterance (a clip of TEST_VOICES)
const STOP = process.env.UI_CHECK_STOP_CLIP || 'cmd_stop';  // the caller's word that cuts a long reply (5)
const STOP_GAP = 40;                // seconds of silence between the caller's two clips
execFileSync(python, [path.join(root, 'tools/page/make_wav.py'), run, JSON.stringify([[CLIP, GAP], [STOP, STOP_GAP]])], { cwd: root });
const plan = JSON.parse(fs.readFileSync(path.join(run, 'plan.json'), 'utf8'));
const tokenFile = path.join(run, 'token');
fs.writeFileSync(tokenFile, crypto.randomBytes(16).toString('hex'), { mode: 0o600 });
const token = fs.readFileSync(tokenFile, 'utf8').trim();
const LINE = parseInt(process.env.UI_CHECK_LINE_PORT || '8838', 10), LEG = parseInt(process.env.UI_CHECK_LEG_PORT || '8839', 10);
const state = path.join(run, 'state'), doorDir = path.join(run, 'door');
const env = { ...process.env, VOICE_LINE_MODELS_OFFLINE: 'true', VOICE_LINE_LINE_PORT: String(LINE), VOICE_LINE_LINE_KEY_FILE: tokenFile,
  VOICE_LINE_LINE_KEY_COMMAND: '', VOICE_LINE_LINE_STATE_DIR: state, VOICE_LINE_LINE_NO_AUDIO: 'false',
  VOICE_LINE_RTC_MODE: 'live', VOICE_LINE_RTC_PORT: String(LEG), VOICE_LINE_RTC_TURN_URLS: '', VOICE_LINE_RTC_ICE_SERVERS: '',
  VOICE_LINE_RTC_TURN_SECRET_COMMAND: '', VOICE_LINE_RTC_TURN_SECRET_FILE: '', VOICE_LINE_TEST_RTC_ALLOW_ORIGIN: '',
  VOICE_LINE_TEST_DOOR_DIR: doorDir, VOICE_LINE_TEST_TALKER_COMMAND: `${python} ${path.join(root, 'tests/fake_fork.py')}`,
  VOICE_LINE_SESSION_PROVIDER: '', VOICE_LINE_SESSION_ID: '', VOICE_LINE_COPY_MODEL: '',
  FAKE_FORK_PICKUP_WAIT: '6' };     // (the stand-in copy's first read takes 6 s, so the call's loading can be seen)
const procs = [];
function start(args, name) {
  const p = spawn(python, args, { cwd: root, env });
  const log = fs.createWriteStream(path.join(run, name + '.log'));
  p.stdout.pipe(log); p.stderr.pipe(log);
  procs.push(p);
  return p;
}
// the working session's record (the test door's session file): its tool calls, then the end of its turn
const at = () => new Date().toISOString();
const FAKE_KEY = 'sk-' + 'Zq8Lm2Xv9Rt4Kp7Ws1Yn6Bc3';         // (made up, in the shape of a key)
const STEPS = [['Bash', { command: `curl -s -H "x-api-key: ${FAKE_KEY}" https://example.org/v1/status`, description: 'Check the status' }],
  ['Read', { file_path: '/srv/app/README.md' }], ['Grep', { pattern: 'def readiness', path: '/srv/app' }],
  ['Bash', { command: 'pytest -q tests', description: 'Run the tests' }]];
function sessionRows(rows) { fs.appendFileSync(path.join(doorDir, 'session.jsonl'), rows.map(r => JSON.stringify(r) + '\n').join('')); }
const R = { checks: {} };
let browser;
try {
  start(['-u', '-m', 'voice_line', 'serve'], 'line');
  start(['-m', 'voice_line', 'rtc'], 'leg');
  const chromiumDir = process.env.CHROMIUM ? null
    : fs.readdirSync(path.join(os.homedir(), '.cache/ms-playwright')).filter(x => /^chromium-\d+$/.test(x)).sort().at(-1);
  browser = await chromium.launch({ executablePath: process.env.CHROMIUM || path.join(os.homedir(), '.cache/ms-playwright', chromiumDir, 'chrome-linux64/chrome'),
    headless: true, env: { ...process.env, LD_LIBRARY_PATH: process.env.CHROME_LIBS || [path.join(root, 'runtime/chromelibs/root/usr/lib/x86_64-linux-gnu')].find(fs.existsSync) || '' },
    args: ['--use-fake-device-for-media-stream', '--use-fake-ui-for-media-stream',
      '--use-file-for-fake-audio-capture=' + path.join(run, 'caller.wav') + '%noloop', '--autoplay-policy=no-user-gesture-required'] });
  const origin = `http://127.0.0.1:${LEG}`;
  const context = await browser.newContext({ viewport: { width: 390, height: 844 } });
  await context.grantPermissions(['microphone'], { origin });
  const page = await context.newPage();
  const errors = [];
  page.on('pageerror', e => errors.push(e.message));
  const url = `${origin}/rtc/?linehost=127.0.0.1:${LINE}&linebase=/&metrics=1&t=0&k=${encodeURIComponent(token)}`;
  for (let i = 0; ; i++) {                                     // (the leg serves the page within a second or two)
    try { await page.goto(url, { waitUntil: 'domcontentloaded' }); break; } catch (e) { if (i > 60) throw e; await sleep(500); }
  }
  const look = () => page.evaluate(() => {
    const $ = id => document.getElementById(id), shown = e => !!e && getComputedStyle(e).display !== 'none' && e.getBoundingClientRect().height > 0;
    const cv = $('orb'), g = cv.getContext('2d').getImageData(0, 0, cv.width, cv.height).data;
    let ink = 0; for (let i = 3; i < g.length; i += 4) ink += g[i];
    return { notReady: $('app').classList.contains('not-ready'), loading: shown($('loading')) ? $('loading').innerText : null,
      text: shown($('scroller')), orb: shown(document.querySelector('.vo')) && ink > 0, callDisabled: $('call').disabled,
      rows: document.querySelectorAll('#column > *').length };
  });
  // ---- 1 before the line is ready
  await page.waitForFunction(() => /speech models/.test(document.getElementById('loading').innerText), null, { timeout: 30000 });
  await page.screenshot({ path: path.join(run, '1-before-ready.png') });
  const before = await look();
  R.checks.loading_before_ready = { pass: before.notReady && /speech models\s+loading/.test(before.loading || '') && !before.text && !before.orb && before.callDisabled, ...before };
  await page.waitForFunction(() => !document.getElementById('app').classList.contains('not-ready'), null, { timeout: 300000 });
  const readyIdle = await look();
  R.checks.ready_shows_the_text = { pass: !readyIdle.notReady && readyIdle.loading === null && readyIdle.text && !readyIdle.callDisabled, ...readyIdle };
  // the call's audio as the page plays it: level, and the share of it under 120 Hz (the thump's 60 Hz; under any voice's
  // pitch) every 20 ms
  await page.evaluate(() => {
    window.uiSamples = []; let fd = null, td = null;
    setInterval(() => { const an = window.voiceLine.call.analyser; if (!an) return; an.smoothingTimeConstant = 0;
      if (an.fftSize !== 2048) { an.fftSize = 2048; td = null; }
      if (!td) { td = new Float32Array(an.fftSize); fd = new Float32Array(an.frequencyBinCount); }
      an.getFloatTimeDomainData(td); an.getFloatFrequencyData(fd);
      let e = 0; for (const v of td) e += v * v;
      const hz = an.context.sampleRate / an.fftSize; let low = 0, all = 0;
      for (let i = 0; i < fd.length && i * hz < 8000; i++) { const p = Math.pow(10, fd[i] / 10); all += p; if (i * hz >= 2000) low += p; }
      window.uiSamples.push([performance.now(), Math.sqrt(e / td.length), all > 0 ? low / all : 0]); }, 20);
  });
  // ---- 2 the call, until the copy can speak
  await page.locator('#call').click();
  await page.waitForFunction(() => /reading the session\s+loading/.test(document.getElementById('loading').innerText), null, { timeout: 30000 });
  await page.screenshot({ path: path.join(run, '2-call-loading.png') });
  const callLoading = await look();
  R.checks.loading_after_call_connects = { pass: callLoading.notReady && /call audio\s+ready/.test(callLoading.loading || '')
    && /reading the session\s+loading/.test(callLoading.loading || '') && !callLoading.text && !callLoading.orb, ...callLoading };
  await page.waitForFunction(() => !document.getElementById('app').classList.contains('not-ready'), null, { timeout: 30000 });
  await sleep(1500);                                         // (the orb fades in)
  await page.screenshot({ path: path.join(run, '3-ready-orb.png') });
  const inCall = await look();
  R.checks.orb_and_text_on_ready = { pass: !inCall.notReady && inCall.orb && inCall.text && inCall.loading === null, ...inCall };
  // ---- 3 a working stretch of the working session
  await sleep(2500);                                         // (the greeting said)
  const tWork = await page.evaluate(() => performance.now());
  sessionRows([{ type: 'user', timestamp: at(), isSidechain: false, origin: { kind: 'human' }, message: { role: 'user', content: 'Check the status and run the tests.' } }]);
  for (const [name, input] of STEPS) {
    sessionRows([{ type: 'assistant', timestamp: at(), isSidechain: false, message: { role: 'assistant', content: [{ type: 'tool_use', id: crypto.randomUUID(), name, input }] } }]);
    await sleep(700);
  }
  await page.waitForFunction(() => document.querySelectorAll('#work .tl').length >= 4, null, { timeout: 15000 });
  await page.screenshot({ path: path.join(run, '4-tool-lines.png') });
  const tools = await page.evaluate(() => [...document.querySelectorAll('#work .tl')].map(e => ({ kind: e.dataset.kind, icon: !!e.querySelector('.ic svg'),
    text: e.querySelector('.c').textContent, opacity: +getComputedStyle(e).opacity })));
  const want = ['pytest -q tests', 'def readiness /srv/app', '/srv/app/README.md', 'curl -s -H "x-api-key: •••" https://example.org/v1/status'];
  R.checks.tool_lines_icons_and_commands = { pass: tools.length === 4 && tools.every(t => t.icon) && tools.map(t => t.text).join('\n') === want.join('\n')
    && tools.map(t => t.kind).join(',') === 'shell,search,read,shell' && !tools.some(t => t.text.includes(FAKE_KEY)) && tools[0].opacity > tools[3].opacity, tools };
  // the caller's words come at GAP s of the microphone; wait for them, the reply, then end the work
  await page.waitForFunction(() => (window.voiceLineMetrics || []).some(e => e.k === 'mic_onset'), null, { timeout: 60000 });
  await page.waitForFunction(() => (window.voiceLineMetrics || []).some(e => e.k === 'mic_off'), null, { timeout: 30000 });
  await sleep(9000);                                         // (the caller's reply, then a working stretch again: the work is not over)
  const tEnd = await page.evaluate(() => performance.now());
  sessionRows([{ type: 'assistant', timestamp: at(), isSidechain: false, message: { role: 'assistant', content: [{ type: 'text', text: 'All checks passed.' }] } },
    { type: 'system', subtype: 'turn_duration', timestamp: at(), durationMs: 10 }]);
  await sleep(14000);
  const m = await page.evaluate(() => window.voiceLineMetrics);
  const S = await page.evaluate(() => window.uiSamples);
  const onset = m.find(e => e.k === 'mic_onset').t, off = m.find(e => e.k === 'mic_off' && e.t > onset);
  const micOff = off ? off.at : onset + 3000;
  // (the working sounds are ticks between 2 and 8 kHz: most of their sound above 2 kHz, where a voice has little)
  const thump = S.filter(([, rms, low]) => rms > 0.0015 && low > 0.6).map(([t]) => t);
  const onsets = thump.filter((t, i) => i === 0 || t - thump[i - 1] > 500);
  // (once the work has ended the copy still answers the record's last lines, an update, and may say them: the working sound
  //  may sound while it works on that; after its last sentence nothing may)
  const lastVoice = Math.max(tEnd, ...S.filter(([t, rms, low]) => t > tEnd && rms > 0.003 && low < 0.4).map(([t]) => t));
  const tail = S.at(-1)[0] - Math.max(tEnd + 1500, lastVoice);
  const lastBeforeStop = thump.filter(t => t >= onset).filter(t => t <= onset + 1000);
  const stopMs = lastBeforeStop.length ? Math.round(lastBeforeStop.at(-1) - onset) : 0;
  R.working_sound = { thumps_in_working_stretch: onsets.filter(t => t > tWork && t < onset).length,
    stopped_ms_after_the_callers_voice_began: stopMs, during_the_callers_voice: thump.filter(t => t > onset + 500 && t < micOff).length,
    after_the_work_ended: thump.filter(t => t > Math.max(tEnd + 1500, lastVoice)).length, quiet_tail_s: +(tail / 1000).toFixed(1),
    last_voice_after_work_end_s: +((lastVoice - tWork) / 1000).toFixed(2), thump_onsets_s: onsets.map(t => +((t - tWork) / 1000).toFixed(2)),
    caller_voice_s: [+((onset - tWork) / 1000).toFixed(2), +((micOff - tWork) / 1000).toFixed(2)], work_ended_s: +((tEnd - tWork) / 1000).toFixed(2) };
  const inStretch = onsets.filter(t => t > tWork && t < onset), gaps = inStretch.slice(1).map((t, i) => (t - inStretch[i]) / 1000);
  R.working_sound.gaps_s = gaps.map(g => +g.toFixed(2));
  // (tool calls running from tWork to the end of the work: one sound at once, then one every tool_sound.every_s = 8 s)
  R.checks.working_sound_in_the_silent_working_stretch = { pass: inStretch.length >= 2 && inStretch[0] - tWork < 1500
    && gaps.every(g => g > 7.5 && g < 8.8) };
  R.checks.working_sound_stops_when_the_caller_speaks = { pass: stopMs <= 500 && R.working_sound.during_the_callers_voice === 0 };
  R.checks.working_sound_stops_when_the_work_ends = { pass: R.working_sound.after_the_work_ended === 0 && tail > 4000 };
  // ---- 5 my text ahead of my voice, the reading highlight, and the caller's cut
  await page.evaluate(() => {
    window.uiText = { seen: {}, sound: {}, lit: {}, said: {} };
    setInterval(() => { const now = performance.now(), T = window.uiText, rd = window.voiceLine.reading;
      document.querySelectorAll('#column .ct-asst[data-pid]').forEach(e => { const pid = e.dataset.pid;
        if (!(pid in T.seen)) T.seen[pid] = now;
        const r = rd.get(+pid); if (r && r.played > 0 && !(pid in T.sound)) T.sound[pid] = now;
        const lit = e.querySelectorAll('.w.on').length; if (e.classList.contains('rd') && lit) (T.lit[pid] = T.lit[pid] || []).push([now, lit]);
        T.said[pid] = e.dataset.said; }); }, 20);
  });
  const onset0 = m.find(e => e.k === 'mic_onset').t;
  const stopAt = onset0 + (plan.clips[1].start - plan.clips[0].start) * 1000;
  const typeAt = stopAt - 4500;
  await page.waitForFunction(t => performance.now() >= t, typeAt, { timeout: 120000, polling: 100 });
  await page.locator('#editor').fill('long');
  await page.locator('#editor').press('Enter');
  await page.waitForFunction(() => document.querySelectorAll('#column .ct-asst.rd').length >= 8, null, { timeout: 15000 });
  await page.screenshot({ path: path.join(run, '5-text-ahead.png') });
  await page.waitForFunction(() => [...document.querySelectorAll('#column .ct-asst.rd')].some(e => { const n = e.querySelectorAll('.w').length, k = e.querySelectorAll('.w.on').length; return k > 0 && k < n; }), null, { timeout: 15000, polling: 20 });
  await page.screenshot({ path: path.join(run, '6-reading.png') });
  await page.waitForFunction(t => performance.now() >= t, stopAt + 6000, { timeout: 60000, polling: 100 });
  await page.screenshot({ path: path.join(run, '7-cut.png') });
  const T = await page.evaluate(() => window.uiText);
  const marks = await page.evaluate(() => [...document.querySelectorAll('#column .ct-asst.gone')].map(e => ({ pid: e.dataset.pid, said: e.dataset.said, mark: (e.querySelector('.rd-mark') || {}).textContent })));
  const longPids = Object.keys(T.seen).filter(p => T.seen[p] > typeAt);
  const sounded = longPids.filter(p => p in T.sound);
  const lead = sounded.map(p => T.sound[p] - T.seen[p]).sort((a, b) => a - b);
  const sweeps = Object.values(T.lit).map(xs => new Set(xs.map(x => x[1])).size);
  const neverSounded = longPids.filter(p => !(p in T.sound));
  R.text = { sentences_of_the_long_reply_shown: longPids.length, sounded: sounded.length,
    shown_before_sound_ms_min: lead.length ? Math.round(lead[0]) : null, shown_before_sound_ms_median: lead.length ? Math.round(lead[lead.length >> 1]) : null,
    lit_steps_per_sentence_max: sweeps.length ? Math.max(...sweeps) : 0, never_sounded: neverSounded.length,
    never_sounded_states: [...new Set(neverSounded.map(p => T.said[p]))], gone_marks: [...new Set(marks.map(x => x.mark))] };
  R.checks.text_shown_before_its_sound = { pass: longPids.length >= 8 && sounded.length >= 1 && lead.every(x => x >= 0) };
  R.checks.highlight_advances_while_sound_plays = { pass: R.text.lit_steps_per_sentence_max >= 3 };
  R.checks.cut_in_leaves_nothing_looking_said = { pass: neverSounded.length >= 1 && neverSounded.every(p => T.said[p] === 'cut' || T.said[p] === 'unsaid')
    && marks.length >= 1 && marks.every(x => x.mark === 'cut off' || x.mark === 'not said') };
  // ---- 4 the line heard the caller's utterances and nothing else (its own thread, read only)
  const thread = fs.readFileSync(path.join(state, 'thread.jsonl'), 'utf8').split('\n').filter(Boolean).map(JSON.parse);
  const callerRows = thread.filter(e => (e.k === 'caller' || e.k === 'he') && !e.typed);
  R.checks.only_callers_words_heard = { pass: callerRows.length === plan.clips.length, caller: callerRows.map(e => e.text), noise: thread.filter(e => e.k === 'noise').length };
  R.checks.the_thread_has_the_cut = { pass: thread.some(e => e.k === 'cut' && /long answer/.test(e.text || '')), cuts: thread.filter(e => e.k === 'cut').length };
  await page.locator('#call').click().catch(() => {});
  await sleep(1500);
  R.page_errors = errors;
  R.plan = plan.clips;
  R.pass = Object.values(R.checks).every(c => c.pass) && errors.length === 0;
} catch (e) {
  R.error = String(e && e.stack || e);
  R.pass = false;
} finally {
  if (browser) await browser.close();
  for (const p of procs) p.kill('SIGTERM');
}
console.log(JSON.stringify(R, null, 1));
process.exit(R.pass ? 0 : 1);
