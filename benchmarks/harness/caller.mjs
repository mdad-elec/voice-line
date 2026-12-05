// The caller: one call into one stack through its real WebRTC transport, in Chromium (fake microphone = the session WAV),
// both directions recorded on ONE clock (harness/inject.js). The harness's own clock (process.hrtime, monotonic) is the
// master for everything outside the page; page clock <-> harness clock pairs are taken every 2 s (bracketed round trips).
//
//   node benchmarks/harness/caller.mjs --stack n|lk|pc --session <dir with caller.wav + plan.json> --out <dir>
//        [--launch] [--echo-db -25] [--echo-delay-ms 150] [--tail 15]
// --launch: start the stack (stacks/<stack>/run.sh, or --runner <file> in that folder) and stop it afterwards; cold start
// is measured from the launch. Settings come from the environment (benchmarks/env.sh; the run scripts source it).
// Before the call and every 20 s during it: BENCH_BUSY_CMD (if set) must not print `open`, else the run stops (aborted.json).
import { createRequire } from 'node:module';
import { fileURLToPath } from 'node:url';
import { spawn, execFileSync } from 'node:child_process';
import fs from 'node:fs';
import http from 'node:http';
import path from 'node:path';
import os from 'node:os';

const VC = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');     // the benchmarks folder
// playwright-core and livekit-client: installed with npm in the benchmarks folder, or in the folder PLAYWRIGHT_DIR names
const NODE_DIR = process.env.PLAYWRIGHT_DIR || VC;
const require = createRequire(path.join(NODE_DIR, 'package.json'));
const ENV = process.env;
const N_LINE = Number(ENV.N_LINE_PORT || 8838), N_LEG = Number(ENV.N_LEG_PORT || 8839), PC_PORT = Number(ENV.PC_PORT || 8870);
const PAGES = Number(ENV.PAGES_PORT || 8890), LK_URL = 'ws://127.0.0.1:7880';
const { chromium } = require('playwright-core');
const A = Object.fromEntries(process.argv.slice(2).reduce((acc, x, i, arr) => {
  if (x.startsWith('--')) acc.push([x.slice(2), arr[i + 1] && !arr[i + 1].startsWith('--') ? arr[i + 1] : true]); return acc; }, []));
const STACK = A.stack, SESSION = path.resolve(A.session), OUT = path.resolve(A.out), TAIL = Number(A.tail || 15);
const ECHO = A['echo-db'] !== undefined ? Number(A['echo-db']) : null, ECHO_DELAY = Number(A['echo-delay-ms'] || 150);
fs.mkdirSync(OUT, { recursive: true });
const plan = JSON.parse(fs.readFileSync(path.join(SESSION, 'plan.json'), 'utf8'));
const now = () => Number(process.hrtime.bigint()) / 1e6;          // harness clock, ms
const sleep = ms => new Promise(r => setTimeout(r, ms));
const H = { stack: STACK, session: path.basename(SESSION), echo_db: ECHO, echo_delay_ms: ECHO_DELAY, marks: {}, sync: [], cpu: [] };
const mark = (k, v) => { H.marks[k] = v === undefined ? now() : v; };
let aborted = null;

async function busy() {
  // BENCH_BUSY_CMD: a shell command that prints `open` while the machine must not be disturbed (see benchmarks/env.sh)
  if (!ENV.BENCH_BUSY_CMD) return false;
  try {
    return execFileSync('bash', ['-c', ENV.BENCH_BUSY_CMD], { stdio: ['ignore', 'pipe', 'ignore'], timeout: 15000 }).toString().trim() === 'open';
  } catch (e) { return 'unknown: ' + e.name; }       // (a failing check is not "busy"; reported only)
}

// ---- the stack's processes: CPU and memory of the whole tree, once a second
function tree(root) {
  const kids = {};
  for (const d of fs.readdirSync('/proc')) {
    if (!/^\d+$/.test(d)) continue;
    try { const s = fs.readFileSync(`/proc/${d}/stat`, 'utf8'); const f = s.slice(s.lastIndexOf(')') + 2).split(' ');
      (kids[f[1]] = kids[f[1]] || []).push(Number(d)); } catch {}
  }
  const out = [], q = [root];
  while (q.length) { const p = q.pop(); out.push(p); (kids[p] || []).forEach(c => q.push(c)); }
  return out;
}
const TCK = 100, PAGE = 4096;
function sample(root) {
  let ticks = 0, rss = 0, n = 0;
  for (const p of tree(root)) {
    try { const s = fs.readFileSync(`/proc/${p}/stat`, 'utf8'); const f = s.slice(s.lastIndexOf(')') + 2).split(' ');
      ticks += Number(f[11]) + Number(f[12]); n++;
      const m = /\nPss:\s+(\d+) kB/.exec('\n' + fs.readFileSync(`/proc/${p}/smaps_rollup`, 'utf8'));
      rss += m ? Number(m[1]) * 1024 : Number(f[21]) * PAGE; } catch {}
  }
  return { t: now(), cpu_s: ticks / TCK, rss_mb: rss / 1048576, procs: n };   // rss_mb: proportional set size (PSS), summed
}

// ---- static pages for the LiveKit and Pipecat callers
function serve() {
  const srv = http.createServer((req, res) => {
    const u = new URL(req.url, 'http://x');
    let f = null;
    if (u.pathname.startsWith('/lk/')) f = path.join(NODE_DIR, 'node_modules/livekit-client/dist', path.basename(u.pathname));
    else f = path.join(VC, 'harness/pages', path.basename(u.pathname));
    if (!fs.existsSync(f)) { res.writeHead(404); res.end(); return; }
    res.writeHead(200, { 'content-type': f.endsWith('.js') ? 'application/javascript' : 'text/html' });
    fs.createReadStream(f).pipe(res);
  });
  return new Promise(r => srv.listen(PAGES, '127.0.0.1', () => r(srv)));
}

async function waitReady(deadlineMs) {
  const t0 = now();
  while (now() - t0 < deadlineMs) {
    try {
      if (STACK === 'n') {
        const key = fs.readFileSync(path.join(VC, 'runtime/n-token'), 'utf8').trim();
        const j = await (await fetch(`http://127.0.0.1:${N_LINE}/api/state?k=${encodeURIComponent(key)}`)).json();
        await fetch(`http://127.0.0.1:${N_LEG}/rtc/`);
        if (j.audio_ready) return true;
      } else if (STACK === 'lk') {
        const log = fs.readFileSync(path.join(OUT, 'lk-agent.log'), 'utf8');
        await fetch(LK_URL.replace('ws:', 'http:') + '/');
        if (/registered worker/i.test(log)) return true;
      } else {
        const j = await (await fetch(`http://127.0.0.1:${PC_PORT}/ready`)).json();
        if (j.ready) return true;
      }
    } catch {}
    await sleep(250);
  }
  return false;
}

const stackProc = { pid: null };
// watchdog: a run that outlives its plan by 10 minutes stops its stack and itself
setTimeout(() => {
  fs.writeFileSync(path.join(OUT, 'watchdog.json'), JSON.stringify({ why: 'run outlived its plan by 600 s' }));
  if (A.launch && stackProc.pid) { try { process.kill(-stackProc.pid, 'SIGKILL'); } catch {} }
  process.kill(process.pid, 'SIGKILL');
}, (plan.total + TAIL + 600) * 1000).unref();
// sockets of the stack's processes whose peer is not loopback (proof that nothing goes off this machine; local interface
// addresses of this machine are listed too and judged in the report)
function outside(when) {
  try {
    const pids = new Set(tree(stackProc.pid).map(String));
    const ss = execFileSync('ss', ['-tunpH'], { stdio: ['ignore', 'pipe', 'ignore'] }).toString().split('\n');
    (H.outside_connections = H.outside_connections || {})[when] = ss.filter(l => [...l.matchAll(/pid=(\d+)/g)].some(m => pids.has(m[1])))
      .filter(l => { const peer = l.trim().split(/\s+/)[5] || ''; return !/^(127\.|\[::1\]|\[::ffff:127\.|\*|0\.0\.0\.0)/.test(peer); })
      .map(l => l.replace(/\s+/g, ' ').slice(0, 200));
  } catch (e) { (H.outside_connections = H.outside_connections || {})[when] = ['ss failed: ' + e.message]; }
}
let browser, srv, cpuTimer;
const chunks = [];
async function sync(page) {
  const a = now(); const p = await page.evaluate(() => window.__vc.now()); const b = now();
  H.sync.push({ h0: a, h1: b, ct: p.ct, pn: p.pn });
}
async function drain(page) {
  const cs = await page.evaluate(() => window.__vc.drain());
  for (const c of cs) chunks.push(c);
}
try {
  if (await busy() === true) { aborted = 'BENCH_BUSY_CMD reported open before the run'; throw new Error(aborted); }
  srv = await serve();
  if (A.launch) {
    mark('launch');
    const p = spawn(path.join(VC, 'stacks', STACK, A.runner || 'run.sh'), [], { env: { ...process.env, RUN: OUT }, stdio: 'ignore', detached: true });
    stackProc.pid = p.pid;
  } else {
    stackProc.pid = Number(A.pid || 0) || null;
  }
  if (stackProc.pid) cpuTimer = setInterval(() => H.cpu.push(sample(stackProc.pid)), 1000);
  if (!await waitReady(300000)) throw new Error('the stack did not get ready in 300 s');
  mark('ready');
  // CHROMIUM: a Chromium binary; default: the newest Playwright Chromium under ~/.cache/ms-playwright. CHROME_LIBS: an extra
  // shared-library folder for it (optional).
  const chromeDir = ENV.CHROMIUM ? null
    : fs.readdirSync(path.join(os.homedir(), '.cache/ms-playwright')).filter(x => /^chromium-\d+$/.test(x)).sort().at(-1);
  const chromeEnv = { ...process.env };
  if (ENV.CHROME_LIBS) chromeEnv.LD_LIBRARY_PATH = ENV.CHROME_LIBS + (ENV.LD_LIBRARY_PATH ? ':' + ENV.LD_LIBRARY_PATH : '');
  browser = await chromium.launch({ executablePath: ENV.CHROMIUM || path.join(os.homedir(), '.cache/ms-playwright', chromeDir, 'chrome-linux64/chrome'),
    headless: true, env: chromeEnv,
    args: ['--use-fake-device-for-media-stream', '--use-fake-ui-for-media-stream', '--autoplay-policy=no-user-gesture-required',
      '--use-file-for-fake-audio-capture=' + path.join(SESSION, 'caller.wav') + '%noloop'] });
  const ctxB = await browser.newContext();
  const inject = fs.readFileSync(path.join(VC, 'harness/inject.js'), 'utf8');
  await ctxB.addInitScript({ content: `(${inject})(${JSON.stringify({ echoDb: ECHO, echoDelayMs: ECHO_DELAY })});` });
  const page = await ctxB.newPage();
  const errors = [];
  page.on('pageerror', e => errors.push(String(e.message).slice(0, 300)));
  if (STACK === 'n') {
    const key = fs.readFileSync(path.join(VC, 'runtime/n-token'), 'utf8').trim();
    await ctxB.grantPermissions(['microphone'], { origin: `http://127.0.0.1:${N_LEG}` });
    await page.goto(`http://127.0.0.1:${N_LEG}/rtc/?linehost=127.0.0.1:${N_LINE}&linebase=/&k=${encodeURIComponent(key)}`, { waitUntil: 'domcontentloaded' });
    await page.waitForFunction(() => !!window.voiceLine);
    await page.evaluate(() => window.__vc.ensure());
    mark('call'); await page.evaluate(() => window.__vc.mark('call'));
    await page.locator('#call').click();
  } else if (STACK === 'lk') {
    const room = 'compare-' + Date.now();
    const tok = execFileSync(ENV.LK_PYTHON || path.join(VC, 'venvs/lk/bin/python'), [path.join(VC, 'stacks/lk/mint_token.py'), room], { stdio: ['ignore', 'pipe', 'ignore'] }).toString().trim();
    await ctxB.grantPermissions(['microphone'], { origin: `http://127.0.0.1:${PAGES}` });
    await page.goto(`http://127.0.0.1:${PAGES}/lk.html`);
    await page.evaluate(() => window.__vc.ensure());
    mark('call'); await page.evaluate(() => window.__vc.mark('call'));
    await page.evaluate(([u, t]) => window.start(u, t), [LK_URL, tok]);
  } else {
    await ctxB.grantPermissions(['microphone'], { origin: `http://127.0.0.1:${PAGES}` });
    await page.goto(`http://127.0.0.1:${PAGES}/pc.html`);
    await page.evaluate(() => window.__vc.ensure());
    mark('call'); await page.evaluate(() => window.__vc.mark('call'));
    await page.evaluate(u => window.start(u), `http://127.0.0.1:${PC_PORT}/api/offer`);
  }
  await page.waitForFunction(() => window.__vc.events.some(e => e.k === 'gum'), null, { timeout: 60000 });
  mark('gum');
  const until = now() + (plan.total + TAIL) * 1000;
  let lastGuard = now();
  while (now() < until) {
    await sleep(2000);
    await sync(page);
    await drain(page);
    if (stackProc.pid && H.sync.length === 10) outside('mid_call');
    if (now() - lastGuard > 20000) {
      lastGuard = now();
      if (await busy() === true) { aborted = 'BENCH_BUSY_CMD reported open during the run'; break; }
    }
  }
  mark('hangup');
  await page.evaluate(() => (window.hangup ? window.hangup() : (document.querySelector('#call') || { click() {} }).click()));
  await sleep(1500);
  await sync(page); await drain(page);
  H.page_events = await page.evaluate(() => window.__vc.events);
  H.start_frame = await page.evaluate(() => window.__vc.startFrame);
  H.page_errors = errors;
} catch (e) {
  H.error = String(e && e.stack || e).slice(0, 2000);
} finally {
  if (browser) await browser.close().catch(() => {});
  if (srv) srv.close();
  if (cpuTimer) clearInterval(cpuTimer);
  if (stackProc.pid) outside('end');
  if (A.launch && stackProc.pid) {
    try { process.kill(-stackProc.pid, 'SIGTERM'); } catch {}
    await sleep(4000);
    for (const p of tree(stackProc.pid).reverse()) { try { process.kill(p, 'SIGKILL'); } catch {} }
    try { process.kill(-stackProc.pid, 'SIGKILL'); } catch {}
  }
}
// ---- the recording: one stereo 16 kHz WAV (ch0 = what the caller's mic captured, ch1 = what came back)
chunks.sort((a, b) => a.first - b.first);
// chunks are placed by their own first frame (48 kHz frames, 3 per 16 kHz sample); a gap is filled with zeros and counted
const f0 = chunks.length ? chunks[0].first : 0;
const last = chunks.length ? chunks.at(-1) : null;
const nTotal = last ? Math.round((last.first - f0) / 3) + last.n : 0;
const data = Buffer.alloc(nTotal * 4);
let gaps = 0, gapSamples = 0, expect = null;
for (const c of chunks) {
  const at = Math.round((c.first - f0) / 3);
  if (expect !== null && at !== expect) { gaps++; gapSamples += at - expect; (H.gap_at = H.gap_at || []).push([expect, at - expect]); }
  Buffer.from(c.b64, 'base64').copy(data, at * 4);
  expect = at + c.n;
}
H.chunk_gaps = gaps; H.chunk_gap_samples = gapSamples;
H.first_frame = chunks.length ? f0 : null;
const hdr = Buffer.alloc(44);
hdr.write('RIFF', 0); hdr.writeUInt32LE(36 + data.length, 4); hdr.write('WAVE', 8); hdr.write('fmt ', 12);
hdr.writeUInt32LE(16, 16); hdr.writeUInt16LE(1, 20); hdr.writeUInt16LE(2, 22); hdr.writeUInt32LE(16000, 24);
hdr.writeUInt32LE(16000 * 4, 28); hdr.writeUInt16LE(4, 32); hdr.writeUInt16LE(16, 34); hdr.write('data', 36); hdr.writeUInt32LE(data.length, 40);
fs.writeFileSync(path.join(OUT, 'rec.wav'), Buffer.concat([hdr, data]));
if (aborted) { H.aborted = aborted; fs.writeFileSync(path.join(OUT, 'aborted.json'), JSON.stringify({ why: aborted })); }
fs.writeFileSync(path.join(OUT, 'harness.json'), JSON.stringify(H));
fs.writeSync(1, JSON.stringify({ out: OUT, secs: (data.length / 4 / 16000).toFixed(1), gaps, error: H.error || null, aborted, page_errors: (H.page_errors || []).length }) + '\n');
// (process.exit once hung in a futex wait after a run with everything written: end hard instead)
process.kill(process.pid, 'SIGKILL');
