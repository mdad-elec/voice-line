// The goal benchmark's caller: ONE call into an already running stack through its real WebRTC transport, in Chromium,
// playing the case's clips ON CUE (scenarios.py "steps"), recording both directions on one clock (inject_goal.js).
//
//   node goal/harness/caller_goal.mjs --stack ours|lk|pc --case <id> --call <n> --out <dir> --rollout <file>
//
// Cues read the agent's level in the page and the working session's own record (its Codex rollout file, read-only).
// Before the call and every 20 s during it BENCH_BUSY_CMD (if set) must not print `open`, else the call stops (aborted<n>.json).
import { createRequire } from 'node:module';
import { execFileSync } from 'node:child_process';
import fs from 'node:fs';
import http from 'node:http';
import path from 'node:path';
import os from 'node:os';
import { fileURLToPath } from 'node:url';

const G = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');     // benchmarks/goal
const VC = path.resolve(G, '..');                                                  // benchmarks
// playwright-core and livekit-client: installed with npm in the benchmarks folder, or in the folder PLAYWRIGHT_DIR names
const require = createRequire(path.join(process.env.PLAYWRIGHT_DIR || VC, 'package.json'));
const ENV = process.env;
const LINE = Number(ENV.GOAL_LINE_PORT || 8848), LEG = Number(ENV.GOAL_LEG_PORT || 8849), PC_PORT = Number(ENV.PC_PORT || 8870), PAGES = Number(ENV.PAGES_PORT || 8890);
const { chromium } = require('playwright-core');
const A = Object.fromEntries(process.argv.slice(2).reduce((acc, x, i, arr) => {
  if (x.startsWith('--')) acc.push([x.slice(2), arr[i + 1] && !arr[i + 1].startsWith('--') ? arr[i + 1] : true]); return acc; }, []));
const STACK = A.stack, OUT = path.resolve(A.out), CALL = Number(A.call || 0);
fs.mkdirSync(OUT, { recursive: true });
const ALL = JSON.parse(execFileSync('python3', [G + '/scenarios.py', 'json']).toString());
const CASE = ALL.cases.find(c => c.id === A.case);
const SPEC = CASE.calls[CALL];
const sleep = ms => new Promise(r => setTimeout(r, ms));
const H = { stack: STACK, case: CASE.id, call: CALL, steps: [], sync: [], marks: {} };
let aborted = null;

async function liveCallOpen() {
  // BENCH_BUSY_CMD (benchmarks/env.sh): a shell command that prints `open` while the machine must not be disturbed
  if (!ENV.BENCH_BUSY_CMD) return false;
  try {
    return execFileSync('bash', ['-c', ENV.BENCH_BUSY_CMD], { stdio: ['ignore', 'pipe', 'ignore'], timeout: 15000 }).toString().trim() === 'open';
  } catch (e) { return 'unknown: ' + e.name; }
}

// ---- the working session's record, read incrementally (turn starts/ends and the caller's messages, wall-clock seconds)
const WS = { off: 0, rest: '', ev: [] };
function wsRead() {
  if (!A.rollout || !fs.existsSync(A.rollout)) return;
  const fd = fs.openSync(A.rollout, 'r'); const st = fs.fstatSync(fd);
  if (st.size > WS.off) {
    const b = Buffer.alloc(st.size - WS.off); fs.readSync(fd, b, 0, b.length, WS.off); WS.off = st.size;
    const lines = (WS.rest + b.toString('utf8')).split('\n'); WS.rest = lines.pop();
    for (const ln of lines) {
      let r; try { r = JSON.parse(ln); } catch { continue; }
      const p = r.payload || {}, t = Date.parse(r.timestamp) / 1000;
      if (r.type === 'event_msg' && p.type === 'task_started') WS.ev.push({ t, k: 'start' });
      else if (r.type === 'event_msg' && p.type === 'task_complete') WS.ev.push({ t, k: 'end' });
      else if (r.type === 'response_item' && p.type === 'message' && p.role === 'user') {
        const txt = (p.content || []).map(c => c.text || '').join(' ');
        if (txt && !txt.startsWith('<')) WS.ev.push({ t, k: 'user' });
      }
    }
  }
  fs.closeSync(fd);
}
const wsBusySince = () => { let s = null; for (const e of WS.ev) { if (e.k === 'start') s = e.t; else if (e.k === 'end') s = null; } return s; };

// ---- static pages for the LiveKit and Pipecat callers (the first comparison's pages)
function serve() {
  const srv = http.createServer((req, res) => {
    const u = new URL(req.url, 'http://x');
    const f = u.pathname.startsWith('/lk/') ? path.join(VC, 'node_modules/livekit-client/dist', path.basename(u.pathname))
      : path.join(VC, 'harness/pages', path.basename(u.pathname));
    if (!fs.existsSync(f)) { res.writeHead(404); res.end(); return; }
    res.writeHead(200, { 'content-type': f.endsWith('.js') ? 'application/javascript' : 'text/html' });
    fs.createReadStream(f).pipe(res);
  });
  return new Promise(r => srv.listen(PAGES, '127.0.0.1', () => r(srv)));
}

let browser, srv, page;
const chunks = [];
async function sync() {
  const a = Date.now(); const p = await page.evaluate(() => window.__vc.now()); const b = Date.now();
  H.sync.push({ e0: a, e1: b, ct: p.ct });
}
const epochOf = ct => { const s = H.sync.at(-1); return ((s.e0 + s.e1) / 2 + (ct - s.ct) * 1000) / 1000; };   // seconds
async function drain() { for (const c of await page.evaluate(() => window.__vc.drain())) chunks.push(c); }

try {
  if (await liveCallOpen() === true) { aborted = 'BENCH_BUSY_CMD reported open before the call'; throw new Error(aborted); }
  srv = await serve();
  // CHROMIUM: a Chromium binary; default: the newest Playwright Chromium under ~/.cache/ms-playwright. CHROME_LIBS: an extra
  // shared-library folder for it (optional).
  const chromeDir = ENV.CHROMIUM ? null
    : fs.readdirSync(path.join(os.homedir(), '.cache/ms-playwright')).filter(x => /^chromium-\d+$/.test(x)).sort().at(-1);
  const chromeEnv = { ...process.env };
  if (ENV.CHROME_LIBS) chromeEnv.LD_LIBRARY_PATH = ENV.CHROME_LIBS + (ENV.LD_LIBRARY_PATH ? ':' + ENV.LD_LIBRARY_PATH : '');
  browser = await chromium.launch({ executablePath: ENV.CHROMIUM || path.join(os.homedir(), '.cache/ms-playwright', chromeDir, 'chrome-linux64/chrome'),
    headless: true, env: chromeEnv,
    args: ['--use-fake-ui-for-media-stream', '--autoplay-policy=no-user-gesture-required'] });
  const ctxB = await browser.newContext();
  await ctxB.addInitScript({ content: `(${fs.readFileSync(G + '/harness/inject_goal.js', 'utf8')})({});` });
  page = await ctxB.newPage();
  const errors = [];
  page.on('pageerror', e => errors.push(String(e.message).slice(0, 300)));
  let origin, url;
  if (STACK === 'ours') {
    const key = fs.readFileSync(G + '/runtime/vl-key', 'utf8').trim();
    origin = `http://127.0.0.1:${LEG}`;
    url = `${origin}/rtc/?k=${encodeURIComponent(key)}&linehost=127.0.0.1:${LINE}&linebase=/`;
  } else { origin = `http://127.0.0.1:${PAGES}`; url = `${origin}/${STACK}.html`; }
  await ctxB.grantPermissions(['microphone'], { origin });
  await page.goto(url, { waitUntil: 'domcontentloaded' });
  await page.evaluate(() => window.__vc.ensure());
  // the clips this call uses
  const names = new Set(SPEC.steps.filter(s => s.clip).map(s => s.clip));
  if (SPEC.noise) names.add(SPEC.noise.clip);
  for (const n of names) {
    const b = fs.readFileSync(path.join(G, 'runtime/clips', n + '.wav'));
    await page.evaluate(([n, b64]) => window.__vc.load(n, b64, 16000), [n, b.subarray(44).toString('base64')]);
  }
  await sync();
  H.marks.dial_epoch = Date.now() / 1000;
  if (STACK === 'ours') {
    await page.waitForSelector('#call');
    await page.locator('#call').click();
  } else if (STACK === 'lk') {
    const room = 'goal-' + Date.now();
    const tok = execFileSync(ENV.LK_PYTHON || path.join(VC, 'venvs/lk/bin/python'), [path.join(VC, 'stacks/lk/mint_token.py'), room], { stdio: ['ignore', 'pipe', 'ignore'] }).toString().trim();
    await page.evaluate(([u, t]) => window.start(u, t), ['ws://127.0.0.1:7880', tok]);
  } else {
    await page.evaluate(u => window.start(u), `http://127.0.0.1:${PC_PORT}/api/offer`);
  }
  // connected = the page took the microphone and the agent's audio track arrived
  await page.waitForFunction(() => window.__vc.events.some(e => e.k === 'gum') && window.__vc.events.some(e => e.k === 'remote_track'), null, { timeout: 60000 });
  await sync();
  const t0 = await page.evaluate(() => window.__vc.now().ct);
  H.marks.connected_ct = t0; H.marks.connected_epoch = epochOf(t0);
  if (SPEC.noise) await page.evaluate(([n, d]) => window.__vc.noise(n, d), [SPEC.noise.clip, SPEC.noise.db]);
  // ---- the script
  const ends = {};            // step id -> end (ct)
  const deadline = t0 + (SPEC.max || 300);
  let i = 0, lastGuard = Date.now(), lastSync = Date.now(), quietFrom = null;
  const steps = SPEC.steps;
  while (i < steps.length) {
    await sleep(100);
    wsRead();
    const st = await page.evaluate(() => window.__vc.state());
    const now = st.ct, ag = st.agent;
    if (Date.now() - lastSync > 2000) { lastSync = Date.now(); await sync(); await drain(); }
    if (Date.now() - lastGuard > 20000) { lastGuard = Date.now(); if (await liveCallOpen() === true) { aborted = 'BENCH_BUSY_CMD reported open during the call'; break; } }
    const s = steps[i], w = s.when || {};
    const ref = w.after ? ends[w.after] : t0;
    if (ref === undefined) { H.steps.push({ id: s.id, skipped: 'reference step never ran' }); i++; continue; }
    const since = now - ref;
    const refEp = epochOf(ref);
    let go = false, why = '';
    if (now >= deadline) { go = true; why = 'call max'; }
    else if (w.t !== undefined) { go = since >= w.t; why = 't'; }
    else if (w.gap !== undefined) { go = since >= w.gap; why = 'gap'; }
    else if (w.quiet !== undefined) {
      const lastSound = Math.max(ref, ag.last || 0);
      const replied = (ag.last || 0) > ref;        // need_reply: the agent has said something since the reference
      // (need_reply is the default: a caller waits for an answer before going on; the retry cue sets it false)
      go = !ag.sounding && now - lastSound >= w.quiet && (w.need_reply === false || replied); why = 'quiet';
    } else if (w.speaking !== undefined) {
      go = ag.sounding && ag.since >= ref - 0.01 && now - ag.since >= w.speaking; why = 'speaking';
    } else if (w.busy !== undefined) {
      const b = wsBusySince();
      go = b !== null && (w.after ? b >= refEp - 1 : true) && Date.now() / 1000 - b >= w.busy; why = 'busy';
    } else if (w.ws_end) {
      const st2 = WS.ev.find(e => e.k === 'start' && e.t >= refEp - 1);
      const en = st2 && WS.ev.find(e => e.k === 'end' && e.t >= st2.t);
      if (en) { const at = en.t + (w.plus || 0); go = Date.now() / 1000 >= at; why = 'ws_end'; }
    }
    if (!go && w.max !== undefined && since >= w.max) { go = true; why = 'max'; }
    if (!go) continue;
    if (s.only_if && s.only_if.no_ws_user_since) {
      const r = ends[s.only_if.no_ws_user_since];
      const got = r !== undefined && WS.ev.some(e => e.k === 'user' && e.t >= epochOf(r) - 0.5);
      if (got) { H.steps.push({ id: s.id, skipped: 'condition: the session already got a message' }); i++; continue; }
    }
    const rec = { id: s.id, why, fired_ct: now, fired_epoch: epochOf(now) };
    if (s.clip) {
      const r = await page.evaluate(n => window.__vc.play(n), s.clip);
      Object.assign(rec, { clip: s.clip, t0_ct: r.t0, t1_ct: r.t1, t0_epoch: epochOf(r.t0), t1_epoch: epochOf(r.t1) });
      ends[s.id] = r.t1;
    } else ends[s.id] = now;
    H.steps.push(rec);
    i++;
    if (s.hangup || s.end) {
      // let the clip finish before hanging up (a hangup step has no clip of its own)
      break;
    }
  }
  await sync(); await drain();
  H.marks.hangup_ct = await page.evaluate(() => window.__vc.now().ct); H.marks.hangup_epoch = Date.now() / 1000;
  if (STACK === 'ours') await page.locator('#call').click().catch(() => {});
  else await page.evaluate(() => window.hangup && window.hangup());
  await sleep(1500);
  await sync(); await drain();
  H.page_events = await page.evaluate(() => window.__vc.events);
  H.start_frame = await page.evaluate(() => window.__vc.startFrame);
  H.page_errors = errors;
} catch (e) {
  H.error = String(e && e.stack || e).slice(0, 2000);
} finally {
  if (browser) await browser.close().catch(() => {});
  if (srv) srv.close();
}
// ---- the recording: one stereo 16 kHz WAV (ch0 = the caller's microphone, ch1 = what came back)
chunks.sort((a, b) => a.first - b.first);
const f0 = chunks.length ? chunks[0].first : 0;
const last = chunks.length ? chunks.at(-1) : null;
const nTotal = last ? Math.round((last.first - f0) / 3) + last.n : 0;
const data = Buffer.alloc(nTotal * 4);
let gaps = 0;
for (const c of chunks) { const at = Math.round((c.first - f0) / 3); Buffer.from(c.b64, 'base64').copy(data, at * 4); }
H.first_frame = chunks.length ? f0 : null;           // ct of sample 0 = (first_frame) / 48000
const hdr = Buffer.alloc(44);
hdr.write('RIFF', 0); hdr.writeUInt32LE(36 + data.length, 4); hdr.write('WAVE', 8); hdr.write('fmt ', 12);
hdr.writeUInt32LE(16, 16); hdr.writeUInt16LE(1, 20); hdr.writeUInt16LE(2, 22); hdr.writeUInt32LE(16000, 24);
hdr.writeUInt32LE(16000 * 4, 28); hdr.writeUInt16LE(4, 32); hdr.writeUInt16LE(16, 34); hdr.write('data', 36); hdr.writeUInt32LE(data.length, 40);
fs.writeFileSync(path.join(OUT, `rec${CALL}.wav`), Buffer.concat([hdr, data]));
if (aborted) { H.aborted = aborted; fs.writeFileSync(path.join(OUT, `aborted${CALL}.json`), JSON.stringify({ why: aborted })); }
fs.writeFileSync(path.join(OUT, `call${CALL}.json`), JSON.stringify(H));
fs.writeSync(1, JSON.stringify({ out: OUT, call: CALL, secs: (data.length / 4 / 16000).toFixed(1), steps: H.steps.map(s => s.id + (s.skipped ? '(skipped)' : '') + '@' + (s.why || '')), error: H.error || null, aborted }) + '\n');
process.kill(process.pid, 'SIGKILL');
