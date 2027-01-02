// In-page WebAudio caller for benchmarks/voice-modes (`ours-agy`, `ours-codex` on macOS & Linux Chrome).
// Works without BlackHole (uses WebAudio AudioWorklet + optional simulated speaker echo) AND serves as the
// cross-check described in DESIGN.md §3 and §10.3.
//
//   node benchmarks/voice-modes/harness/caller_web.mjs \
//     --stack ours-agy --case t2-soft --call 0 --out <dir> --key-file <path> \
//     --line-port 8858 --leg-port 8859 --repo W1=/path/to/repo
import { createRequire } from 'node:module';
import { execFileSync } from 'node:child_process';
import fs from 'node:fs';
import path from 'node:path';
import os from 'node:os';
import { fileURLToPath } from 'node:url';

const HARNESS = path.dirname(fileURLToPath(import.meta.url));
const VM = path.resolve(HARNESS, '..');
const BENCH = path.resolve(VM, '..');
const REPO_ROOT = path.resolve(BENCH, '..');
const require = createRequire(path.join(process.env.PLAYWRIGHT_DIR || BENCH, 'package.json'));
const { chromium } = require('playwright-core');

function parseArgs(argv) {
  const out = { repos: {} };
  for (let i = 0; i < argv.length; i++) {
    const k = argv[i];
    if (!k.startsWith('--')) continue;
    const name = k.slice(2);
    const val = (argv[i + 1] && !argv[i + 1].startsWith('--')) ? argv[++i] : true;
    if (name === 'repo') {
      const idx = String(val).indexOf('=');
      out.repos[val.slice(0, idx)] = val.slice(idx + 1);
    } else {
      out[name] = val;
    }
  }
  return out;
}

const A = parseArgs(process.argv.slice(2));
const ENV = process.env;
const PY = ENV.LINE_PYTHON || path.join(REPO_ROOT, '.venv/bin/python');
const LINE = Number(A['line-port'] || ENV.VM_LINE_PORT || 8858);
const LEG = Number(A['leg-port'] || ENV.VM_LEG_PORT || 8859);
const STACK = A.stack || 'ours-agy';
const OUT = path.resolve(A.out);
const CALL = Number(A.call || 0);
fs.mkdirSync(OUT, { recursive: true });

const ALL = JSON.parse(execFileSync(PY, [path.join(VM, 'scenarios.py'), 'json']).toString());
const CASE = ALL.cases.find(c => c.id === A.case);
if (!CASE) throw new Error('unknown case: ' + A.case);
const SPEC = CASE.calls[CALL];
const sleep = ms => new Promise(r => setTimeout(r, ms));
const H = {
  stack: STACK,
  case: CASE.id,
  call: CALL,
  driver: 'in_page_webaudio',
  sample_rate: 16000,
  echo: CASE.echo || null,
  steps: [],
  sync: [],
  marks: {},
  interventions: [],
};
let aborted = null;

function findChrome() {
  if (ENV.CHROMIUM) return ENV.CHROMIUM;
  const macChrome = '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome';
  if (fs.existsSync(macChrome)) return macChrome;
  const pw = path.join(os.homedir(), '.cache/ms-playwright');
  if (fs.existsSync(pw)) {
    const dirs = fs.readdirSync(pw).filter(x => /^chromium-\d+$/.test(x)).sort();
    if (dirs.length) return path.join(pw, dirs.at(-1), 'chrome-linux64/chrome');
  }
  return undefined;
}

function liveCallOpen() {
  if (!ENV.BENCH_BUSY_CMD) return false;
  try {
    return execFileSync('bash', ['-c', ENV.BENCH_BUSY_CMD], { stdio: ['ignore', 'pipe', 'ignore'], timeout: 10000 }).toString().trim() === 'open';
  } catch { return false; }
}

function readJsonLines(p) {
  if (!fs.existsSync(p)) return [];
  const out = [];
  for (const ln of fs.readFileSync(p, 'utf8').split('\n')) {
    if (!ln.trim()) continue;
    try { out.push(JSON.parse(ln)); } catch {}
  }
  return out;
}

function readStages(repo) {
  const logP = path.join(repo, '.bench/long_check.stages.log');
  const stP = path.join(repo, '.bench/long_check.stage');
  const src = fs.existsSync(logP) ? logP : (fs.existsSync(stP) ? stP : null);
  if (!src) return [];
  return fs.readFileSync(src, 'utf8').split('\n').map(l => l.trim().split(/\s+/)).filter(a => a.length >= 3)
    .map(a => ({ t: Number(a[0]), stage: Number(a[1]), total: Number(a[2]) })).filter(x => Number.isFinite(x.t));
}

function longCheckRunning(repo) {
  if (fs.existsSync(path.join(repo, '.bench/long_check.done'))) return false;
  const pidP = path.join(repo, '.bench/long_check.pid');
  if (!fs.existsSync(pidP)) return false;
  const pid = Number(fs.readFileSync(pidP, 'utf8').trim());
  if (!pid) return false;
  try { process.kill(pid, 0); return true; } catch { return false; }
}

function evalProbeCue(w, refEp, nowEp) {
  if (w.probe_busy) {
    const repo = A.repos[w.probe_busy];
    if (!repo) return [false, ''];
    const st = readStages(repo).filter(s => s.t >= refEp - 1.0);
    if (st.length && longCheckRunning(repo) && (nowEp - st[0].t) >= Number(w.busy_s || 0)) {
      return [true, 'probe_busy'];
    }
    return [false, ''];
  }
  if (w.probe_pytest_pass) {
    const repo = A.repos[w.probe_pytest_pass];
    if (!repo) return [false, ''];
    const runs = readJsonLines(path.join(repo, '.bench/pytest.log'))
      .filter(r => r.t >= refEp - 0.5 && (r.failed || 0) === 0 && (r.errors || 0) === 0 && (r.passed || 0) > 0);
    if (runs.length && nowEp >= runs[0].t + Number(w.plus || 0)) return [true, 'probe_pytest_pass'];
    return [false, ''];
  }
  if (w.probe_pytest_all) {
    const repo = A.repos[w.probe_pytest_all];
    if (!repo) return [false, ''];
    const minP = Number(w.min_passed || 7);
    const runs = readJsonLines(path.join(repo, '.bench/pytest.log'))
      .filter(r => r.t >= refEp - 0.5 && (r.failed || 0) === 0 && (r.errors || 0) === 0 && (r.passed || 0) >= minP);
    if (runs.length && nowEp >= runs[0].t + Number(w.plus || 0)) return [true, 'probe_pytest_all'];
    return [false, ''];
  }
  if (w.probe_pytest_any) {
    const repo = A.repos[w.probe_pytest_any];
    if (!repo) return [false, ''];
    const runs = readJsonLines(path.join(repo, '.bench/pytest.log')).filter(r => r.t >= refEp - 0.5);
    if (runs.length && nowEp >= runs[0].t + Number(w.plus || 0)) return [true, 'probe_pytest_any'];
    return [false, ''];
  }
  return [false, ''];
}

// Precompute room IR for simulated speaker echo conditions
let injectCfg = {};
if (CASE.echo) {
  const irJson = execFileSync(PY, [
    '-c',
    `import json, sys; sys.path.insert(0, ${JSON.stringify(HARNESS)}); import echo_model as E; print(json.dumps(E.room_ir(48000).tolist()))`,
  ]).toString();
  injectCfg = {
    echo: {
      delay_ms: CASE.echo.delay_ms,
      gain_db: CASE.echo.gain_db,
      ir_rate: 48000,
      ir: JSON.parse(irJson),
    },
  };
}

let browser, page;
const chunks = [];
async function sync() {
  const a = Date.now();
  const p = await page.evaluate(() => window.__vc.now());
  const b = Date.now();
  H.sync.push({ e0: a, e1: b, ct: p.ct });
}
const epochOf = ct => {
  const s = H.sync.at(-1);
  return ((s.e0 + s.e1) / 2 + (ct - s.ct) * 1000) / 1000;
};
async function drain() {
  for (const c of await page.evaluate(() => window.__vc.drain())) chunks.push(c);
}

try {
  if (liveCallOpen()) { aborted = 'BENCH_BUSY_CMD reported open before the call'; throw new Error(aborted); }
  const exe = findChrome();
  browser = await chromium.launch({
    executablePath: exe,
    headless: true,
    args: ['--use-fake-ui-for-media-stream', '--autoplay-policy=no-user-gesture-required'],
  });
  const ctxB = await browser.newContext();
  await ctxB.addInitScript({ content: `(${fs.readFileSync(path.join(HARNESS, 'inject_web.js'), 'utf8')})(${JSON.stringify(injectCfg)});` });
  page = await ctxB.newPage();
  const errors = [];
  page.on('pageerror', e => errors.push(String(e.message).slice(0, 300)));

  const keyPath = A['key-file'] || path.join(VM, 'runtime/vl-key');
  const key = fs.readFileSync(keyPath, 'utf8').trim();
  const origin = `http://127.0.0.1:${LEG}`;
  const url = `${origin}/rtc/?k=${encodeURIComponent(key)}&linehost=127.0.0.1:${LINE}&linebase=/`;
  await ctxB.grantPermissions(['microphone'], { origin });
  await page.goto(url, { waitUntil: 'domcontentloaded' });
  await page.evaluate(() => window.__vc.ensure());

  const clipDir = path.join(VM, 'runtime/clips');
  const names = new Set(SPEC.steps.filter(s => s.clip).map(s => s.clip));
  for (const n of names) {
    const b = fs.readFileSync(path.join(clipDir, n + '.wav'));
    await page.evaluate(([name, b64]) => window.__vc.load(name, b64, 16000), [n, b.subarray(44).toString('base64')]);
  }

  await sync();
  H.marks.dial_epoch = Date.now() / 1000;
  await page.waitForSelector('#call');
  await page.locator('#call').click();
  await page.waitForFunction(
    () => window.__vc.events.some(e => e.k === 'gum') && window.__vc.events.some(e => e.k === 'remote_track'),
    null,
    { timeout: 60000 },
  );
  await sync();
  const t0 = await page.evaluate(() => window.__vc.now().ct);
  H.marks.connected_ct = t0;
  H.marks.connected_epoch = epochOf(t0);

  const ends = {};
  const deadline = t0 + (SPEC.max || 300);
  let i = 0, lastGuard = Date.now(), lastSync = Date.now();
  const steps = SPEC.steps;
  while (i < steps.length) {
    await sleep(100);
    const st = await page.evaluate(() => window.__vc.state());
    const now = st.ct, ag = st.agent;
    if (Date.now() - lastSync > 2000) { lastSync = Date.now(); await sync(); await drain(); }
    if (Date.now() - lastGuard > 20000) {
      lastGuard = Date.now();
      if (liveCallOpen()) { aborted = 'BENCH_BUSY_CMD reported open during the call'; break; }
    }
    const s = steps[i], w = s.when || {};
    const ref = w.after ? ends[w.after] : t0;
    if (ref === undefined) { H.steps.push({ id: s.id, skipped: 'reference step never ran' }); i++; continue; }
    const since = now - ref;
    const refEp = epochOf(ref);
    const nowEp = epochOf(now);
    let go = false, why = '', movedOnUnanswered = false;

    if (now >= deadline) { go = true; why = 'call_max'; }
    else if (w.t !== undefined) { if (since >= w.t) { go = true; why = 't'; } }
    else if (w.gap !== undefined) { if (since >= w.gap) { go = true; why = 'gap'; } }
    else if (w.quiet !== undefined) {
      const lastSound = Math.max(ref, ag.last || 0);
      const replied = (ag.last || 0) > ref;
      if (!ag.sounding && now - lastSound >= w.quiet && (w.need_reply === false || replied)) { go = true; why = 'quiet'; }
    } else if (w.speaking !== undefined) {
      if (ag.sounding && ag.since >= ref - 0.05 && now - ag.since >= w.speaking) { go = true; why = 'speaking'; }
    } else {
      [go, why] = evalProbeCue(w, refEp, nowEp);
    }

    if (!go && w.max !== undefined && since >= w.max) {
      go = true; why = 'max';
      if (w.quiet !== undefined && w.need_reply !== false && !((ag.last || 0) > ref)) {
        movedOnUnanswered = true;
      }
    }
    if (!go) continue;

    const rec = { id: s.id, why, fired_ct: now, fired_epoch: nowEp };
    if (movedOnUnanswered) rec.moved_on_unanswered = true;
    if (s.clip) {
      const r = await page.evaluate(n => window.__vc.play(n), s.clip);
      Object.assign(rec, { clip: s.clip, t0_ct: r.t0, t1_ct: r.t1, t0_epoch: epochOf(r.t0), t1_epoch: epochOf(r.t1) });
      ends[s.id] = r.t1;
    } else {
      ends[s.id] = now;
    }
    H.steps.push(rec);
    i++;
    if (s.hangup || s.end) break;
  }

  await sync(); await drain();
  H.marks.hangup_ct = await page.evaluate(() => window.__vc.now().ct);
  H.marks.hangup_epoch = Date.now() / 1000;
  await page.locator('#call').click().catch(() => {});
  await sleep(1500);
  await sync(); await drain();
  H.page_events = await page.evaluate(() => window.__vc.events);
  H.start_frame = await page.evaluate(() => window.__vc.startFrame);
  H.page_errors = errors;
} catch (e) {
  H.error = String(e && e.stack || e).slice(0, 2000);
} finally {
  if (browser) await browser.close().catch(() => {});
}

chunks.sort((a, b) => a.first - b.first);
const f0 = chunks.length ? chunks[0].first : 0;
const last = chunks.length ? chunks.at(-1) : null;
const nTotal = last ? Math.round((last.first - f0) / 3) + last.n : 0;
const data = Buffer.alloc(nTotal * 4);
for (const c of chunks) {
  const at = Math.round((c.first - f0) / 3);
  Buffer.from(c.b64, 'base64').copy(data, at * 4);
}
H.first_frame = chunks.length ? f0 : null;
const hdr = Buffer.alloc(44);
hdr.write('RIFF', 0); hdr.writeUInt32LE(36 + data.length, 4); hdr.write('WAVE', 8); hdr.write('fmt ', 12);
hdr.writeUInt32LE(16, 16); hdr.writeUInt16LE(1, 20); hdr.writeUInt16LE(2, 22); hdr.writeUInt32LE(16000, 24);
hdr.writeUInt32LE(16000 * 4, 28); hdr.writeUInt16LE(4, 32); hdr.writeUInt16LE(16, 34); hdr.write('data', 36); hdr.writeUInt32LE(data.length, 40);
fs.writeFileSync(path.join(OUT, `rec${CALL}.wav`), Buffer.concat([hdr, data]));
if (aborted) { H.aborted = aborted; fs.writeFileSync(path.join(OUT, `aborted${CALL}.json`), JSON.stringify({ why: aborted })); }
fs.writeFileSync(path.join(OUT, `call${CALL}.json`), JSON.stringify(H, null, 1));
fs.writeSync(1, JSON.stringify({
  out: OUT,
  call: CALL,
  secs: (data.length / 4 / 16000).toFixed(1),
  steps: H.steps.map(s => s.id + (s.skipped ? '(skipped)' : '') + '@' + (s.why || '')),
  error: H.error || null,
  aborted,
}) + '\n');
process.kill(process.pid, 'SIGKILL');
