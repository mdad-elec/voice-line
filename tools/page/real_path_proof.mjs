// The real-path proof (2026-11-29): one Chromium call through the line's OWN installed leg and line (already
// running on their ports), forced through the relay (relay=1: the page offers relay candidates only), the caller's side a short
// scripted conversation from the synthetic fixture voices. Passes when the call path is connected over a relay pair,
// the caller's words reached the line (I heard) and my voice reached the page (its sound started), for at least one full turn.
// Never prints the key. Chromium only.
//   PROOF_LINE_PORT=<the line's port> PROOF_LEG_PORT=<the leg's port> PROOF_KEY_FILE=<key file> PROOF_STATE=<the line's state dir> \
//     node tools/page/real_path_proof.mjs
// Environment as the page check: CHECK_PYTHON, PLAYWRIGHT_DIR, TEST_VOICES, CHROMIUM, CHROME_LIBS.
// What it needs: Node 18+, playwright-core (`npm install playwright-core` in this repository or in the folder PLAYWRIGHT_DIR
// names) and Playwright's Chromium (`npx playwright install chromium`, which puts it under ~/.cache/ms-playwright; CHROMIUM
// gives another chrome binary). Chromium needs the system libraries libnss3 and libnspr4 (`npx playwright install-deps
// chromium` as root installs them); without root, unpack those packages somewhere and give their lib folder as CHROME_LIBS.
import { createRequire } from 'node:module';
import { execFileSync } from 'node:child_process';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const root = path.dirname(path.dirname(path.dirname(fileURLToPath(import.meta.url))));
const home = os.homedir();
const require = createRequire(path.join(process.env.PLAYWRIGHT_DIR || root, 'package.json'));
const { chromium } = require('playwright-core');
const python = process.env.CHECK_PYTHON || 'python3';
const sleep = ms => new Promise(r => setTimeout(r, ms));
const LINE = process.env.PROOF_LINE_PORT, LEG = process.env.PROOF_LEG_PORT, STATE = process.env.PROOF_STATE;
if (!LINE || !LEG || !STATE || !process.env.PROOF_KEY_FILE) {
  console.log('set PROOF_LINE_PORT, PROOF_LEG_PORT, PROOF_STATE and PROOF_KEY_FILE (see the head of this file)'); process.exit(2);
}
const run = path.join(root, 'runtime/real-path-proof');
fs.rmSync(run, { recursive: true, force: true });
fs.mkdirSync(run, { recursive: true });
// the caller's side: (clip, silence before it); the first after the pick-up has had time to speak. These reach a real copy of the
// working session: every sentence must be unmistakably a test, never an order, an approval or a decision.
const SCRIPT = JSON.parse(process.env.PROOF_SCRIPT || '[["chat_hello", 20.0], ["chat_how", 16.0]]');
execFileSync(python, [path.join(root, 'tools/page/make_wav.py'), run, JSON.stringify(SCRIPT)], { cwd: root });
const plan = JSON.parse(fs.readFileSync(path.join(run, 'plan.json'), 'utf8'));
const key = fs.readFileSync(process.env.PROOF_KEY_FILE, 'utf8').trim();
const before = new Set(fs.existsSync(path.join(STATE, 'calls')) ? fs.readdirSync(path.join(STATE, 'calls')) : []);
const R = {};
let browser;
try {
  const chromiumDir = process.env.CHROMIUM ? null
    : fs.readdirSync(path.join(home, '.cache/ms-playwright')).filter(x => /^chromium-\d+$/.test(x)).sort().at(-1);
  browser = await chromium.launch({ executablePath: process.env.CHROMIUM || path.join(home, '.cache/ms-playwright', chromiumDir, 'chrome-linux64/chrome'),
    headless: true, env: { ...process.env, LD_LIBRARY_PATH: process.env.CHROME_LIBS || '' },
    args: ['--use-fake-device-for-media-stream', '--use-fake-ui-for-media-stream',
      '--use-file-for-fake-audio-capture=' + path.join(run, 'caller.wav') + '%noloop', '--autoplay-policy=no-user-gesture-required'] });
  const origin = `http://127.0.0.1:${LEG}`;
  const context = await browser.newContext({ viewport: { width: 390, height: 844 } });
  await context.grantPermissions(['microphone'], { origin });
  const page = await context.newPage();
  const errors = [];
  page.on('pageerror', e => errors.push(e.message));
  await page.goto(`${origin}/rtc/?relay=1&linehost=127.0.0.1:${LINE}&linebase=/&metrics=1&k=${encodeURIComponent(key)}`, { waitUntil: 'domcontentloaded' });
  await page.waitForFunction(() => !!window.voiceLine);
  await page.locator('#call').click();
  await page.waitForFunction(() => { const st = window.voiceLine.state(); return st.on && st.rtc && st.path === 'connected'; }, null, { timeout: 60000 });
  R.pair = await page.evaluate(async () => {
    const st = await window.voiceLine.call.pc.getStats(); let pair = null; const c = {};
    let sel = null;
    st.forEach(s => { if (s.type === 'transport' && s.selectedCandidatePairId) sel = s.selectedCandidatePairId; if (/candidate$/.test(s.type)) c[s.id] = s; });
    st.forEach(s => { if (s.type === 'candidate-pair' && (s.id === sel || (!sel && s.nominated && s.state === 'succeeded'))) pair = s; });
    return pair ? { local: c[pair.localCandidateId]?.candidateType, remote: c[pair.remoteCandidateId]?.candidateType,
      protocol: c[pair.localCandidateId]?.protocol } : null;
  });
  await sleep(plan.total * 1000);
  await page.screenshot({ path: path.join(run, 'after.png') });
  const m = await page.evaluate(() => window.voiceLineMetrics || []);
  R.page_sound_starts = m.filter(e => e.k === 'out_on').length;
  R.mic_turns = m.filter(e => e.k === 'mic_on').length;
  await page.locator('#call').click().catch(() => {});
  await sleep(8000);
  const callFile = fs.readdirSync(path.join(STATE, 'calls')).filter(f => f.endsWith('.txt') && !before.has(f)).sort().at(-1);
  const call = callFile ? fs.readFileSync(path.join(STATE, 'calls', callFile), 'utf8').split('\n').filter(Boolean) : [];
  R.call_record = callFile;
  R.lines = { heard: call.filter(l => / {2}I heard: [^(]/.test(l)).length, said: call.filter(l => / {2}I said: /.test(l)).length,
    timing: call.filter(l => / {2}timing: /.test(l)).map(l => l.split('  timing: ')[1]), ended: call.some(l => l.includes('  call: ended')) };
  R.page_errors = errors;
  R.checks = {
    relay_pair: R.pair && R.pair.local === 'relay',
    callers_words_reached_the_line: R.lines.heard >= 1,
    my_voice_reached_the_page: R.page_sound_starts >= 1 && R.lines.said >= 1,
    one_full_turn: call.some(l => / {2}timing: heard /.test(l)),
    ended: R.lines.ended,
  };
  R.pass = Object.values(R.checks).every(Boolean) && errors.length === 0;
} catch (e) {
  R.error = String(e && e.stack || e).replace(key, '<key>');
  R.pass = false;
} finally {
  if (browser) await browser.close();
}
console.log(JSON.stringify(R, null, 1));
process.exit(R.pass ? 0 : 1);
