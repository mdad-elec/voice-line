// The copy on the REAL call path, once (2026-11-29): a second line instance from this checkout on spare loopback ports
// (PAGE_CHECK_LINE_PORT / PAGE_CHECK_LEG_PORT, default 8822 / 8823), its own state dir under runtime/, the talker on the Codex
// provider (PAGE_CHECK_MODEL, default gpt-6-luna) against a throwaway Codex working session; Chromium plays a short scripted
// conversation into its real call page. An installed line and its state are not touched. Refuses unless no call is open on
// the installed line, the disk has >= 6000 MB free, >= 6 GB memory available.
//   node tools/page/page_check.mjs      (the models: from the configuration, VOICE_LINE_CONFIG or voice-line.toml)
// Environment: CHECK_PYTHON, PLAYWRIGHT_DIR, TEST_VOICES (made by tools/make_test_voices.py), LIVE_THREAD (the installed line's thread
// file, read only), FREE_DISK (the disk whose free space is checked, default /), CHROMIUM, CHROME_LIBS.
// What it needs: Node 18+, playwright-core (`npm install playwright-core` in this repository or in the folder PLAYWRIGHT_DIR
// names) and Playwright's Chromium (`npx playwright install chromium`, which puts it under ~/.cache/ms-playwright; CHROMIUM
// gives another chrome binary). Chromium needs the system libraries libnss3 and libnspr4 (`npx playwright install-deps
// chromium` as root installs them); without root, unpack those packages somewhere and give their lib folder as CHROME_LIBS.
// --stand-in [shots dir]: no model at all. The talker is the stand-in fork (tests/fake_fork.py) and the working session a TEST
// door (a session-shaped file). Asserts the call's numbers panel shows real numbers (network from the leg's RTCP, the last
// turn's parts, tokens, pick-up) and covers neither the caller's live words nor the call button, at 390 and 1440 px wide; screenshots.
import { createRequire } from 'node:module';
import { spawn, execFileSync } from 'node:child_process';
import crypto from 'node:crypto';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const root = path.dirname(path.dirname(path.dirname(fileURLToPath(import.meta.url))));
const home = os.homedir();
// PLAYWRIGHT_DIR: a folder with playwright-core installed (a package.json beside its node_modules); default: this repository
const require = createRequire(path.join(process.env.PLAYWRIGHT_DIR || root, 'package.json'));
const { chromium } = require('playwright-core');
const python = process.env.CHECK_PYTHON || 'python3';                 // the Python of the speech install (see pyproject.toml)
const STAND_IN = process.argv.includes('--stand-in');
const run = path.join(root, STAND_IN ? 'runtime/talker-page-stand-in' : 'runtime/talker-page');
const shots = STAND_IN ? (process.argv[process.argv.indexOf('--stand-in') + 1] || path.join(run, 'shots')) : run;
const sleep = ms => new Promise(r => setTimeout(r, ms));
const sh = (cmd, args) => execFileSync(cmd, args, { encoding: 'utf8' });

// ---- refuse unless safe
const openCall = sh('python3', ['-c', `import sys; sys.path.insert(0, ${JSON.stringify(path.join(root, 'tools'))}); import replay_guard as G; print(G.live_call_open())`]).trim();
const freeC = parseInt(sh('df', ['-m', process.env.FREE_DISK || '/']).trim().split('\n').at(-1).split(/\s+/)[3], 10);
const availGB = parseInt(sh('free', ['-g']).split('\n')[1].split(/\s+/)[6], 10);
console.log(JSON.stringify({ preflight: { live_call_open: openCall, disk_free_mb: freeC, mem_available_gb: availGB } }));
if (openCall !== 'False' || freeC < 6000 || availGB < 6) { console.log('refused'); process.exit(2); }

fs.rmSync(run, { recursive: true, force: true });
fs.mkdirSync(run, { recursive: true });
fs.mkdirSync(shots, { recursive: true });
const work = path.join(run, 'work');
const W = STAND_IN ? null : sh(python, [path.join(root, 'tools/page/codex_work.py'), 'setup', work]).trim().split('\n').at(-1);
console.log(JSON.stringify({ working_session: W, stand_in: STAND_IN }));
// the caller's side: (clip, silence before it in seconds)
// (PAGE_CHECK_SCRIPT: another script as JSON, e.g. a first clip that lands during the pick-up)
const SCRIPT = process.env.PAGE_CHECK_SCRIPT ? JSON.parse(process.env.PAGE_CHECK_SCRIPT) : STAND_IN ? [['q_status', 8.0], ['brief_live_with', 7.0], ['meant_prs', 7.0]]
  : [['brief_waiting', 22.0], ['yes_two', 16.0], ['number_two_why', 40.0], ['barge', 7.5], ['chat_bye', 16.0]];
execFileSync(python, [path.join(root, 'tools/page/make_wav.py'), run, JSON.stringify(SCRIPT)], { cwd: root });
const plan = JSON.parse(fs.readFileSync(path.join(run, 'plan.json'), 'utf8'));
const tokenFile = path.join(run, 'token');
fs.writeFileSync(tokenFile, crypto.randomBytes(16).toString('hex'), { mode: 0o600 });
const token = fs.readFileSync(tokenFile, 'utf8').trim();
const LINE = parseInt(process.env.PAGE_CHECK_LINE_PORT || '8822', 10), LEG = parseInt(process.env.PAGE_CHECK_LEG_PORT || '8823', 10);
// (the models: where the configuration names them; VOICE_LINE_CONFIG or voice-line.toml at the root, read only)
const parakeet = sh(python, ['-c', 'import sys; sys.path.insert(0, sys.argv[1]); from voice_line import config; print(config.load().models.parakeet_dir)', root]).trim();
if (!fs.existsSync(parakeet)) { console.log(`models.parakeet_dir (${parakeet}) does not exist (voice-line fetch-models fetches the models)`); process.exit(2); }
// (everything else of the test line and leg is set here, over the configuration, by its VOICE_LINE_<SECTION>_<KEY> variables)
const env = { ...process.env, VOICE_LINE_MODELS_OFFLINE: 'true', VOICE_LINE_LINE_PORT: String(LINE), VOICE_LINE_LINE_KEY_FILE: tokenFile,
  VOICE_LINE_LINE_KEY_COMMAND: '', VOICE_LINE_LINE_STATE_DIR: path.join(run, 'state'), VOICE_LINE_LINE_NO_AUDIO: 'false',
  VOICE_LINE_RTC_MODE: 'live', VOICE_LINE_RTC_PORT: String(LEG), VOICE_LINE_RTC_TURN_URLS: '', VOICE_LINE_RTC_ICE_SERVERS: '',
  VOICE_LINE_RTC_TURN_SECRET_COMMAND: '', VOICE_LINE_RTC_TURN_SECRET_FILE: '', VOICE_LINE_TEST_RTC_ALLOW_ORIGIN: '' };
const procs = [];
function start(cmd, args, extra, name) {
  const p = spawn(cmd, args, { cwd: root, env: { ...env, ...extra } });
  const log = fs.createWriteStream(path.join(run, name + '.log'));
  p.stdout.pipe(log); p.stderr.pipe(log);
  procs.push(p);
  return p;
}
const memBefore = parseInt(sh('free', ['-m']).split('\n')[1].split(/\s+/)[6], 10);
const state = path.join(run, 'state');
const line = start(python, ['-u', '-m', 'voice_line', 'serve'], STAND_IN
  ? { VOICE_LINE_TEST_DOOR_DIR: path.join(run, 'door'), VOICE_LINE_TEST_TALKER_COMMAND: `${python} ${path.join(root, 'tests/fake_fork.py')}`,
      VOICE_LINE_SESSION_PROVIDER: '', VOICE_LINE_SESSION_ID: '', VOICE_LINE_COPY_MODEL: '' }
  : { VOICE_LINE_TEST_DOOR_DIR: '', VOICE_LINE_TEST_TALKER_COMMAND: '', VOICE_LINE_SESSION_PROVIDER: 'codex',
      VOICE_LINE_COPY_MODEL: process.env.PAGE_CHECK_MODEL || 'gpt-6-luna', VOICE_LINE_SESSION_ID: W, VOICE_LINE_SESSION_WORKING_DIR: work }, 'line');
const leg = start(python, ['-m', 'voice_line', 'rtc'], {}, 'leg');
if (!STAND_IN) start(python, ['-u', path.join(root, 'tools/page/codex_work.py'), 'run', W, work, path.join(state, 'calls')], {}, 'work');
const rss = pid => { try { return Math.round(parseInt(fs.readFileSync(`/proc/${pid}/status`, 'utf8').match(/VmRSS:\s+(\d+)/)[1], 10) / 1024); } catch { return null; } };
async function ready() {
  for (let i = 0; i < 240; i++) {
    try { const r = await fetch(`http://127.0.0.1:${LINE}/api/state?k=${token}`); if (r.ok && (await r.json()).audio_ready) return; } catch {}
    await sleep(500);
  }
  throw new Error('the test line did not get ready');
}
const R = {};
let browser;
try {
  await ready();
  R.memory = { line_rss_mb: rss(line.pid), leg_rss_mb: rss(leg.pid),
    available_drop_mb: memBefore - parseInt(sh('free', ['-m']).split('\n')[1].split(/\s+/)[6], 10) };
  const chromiumDir = process.env.CHROMIUM ? null
    : fs.readdirSync(path.join(home, '.cache/ms-playwright')).filter(x => /^chromium-\d+$/.test(x)).sort().at(-1);
  browser = await chromium.launch({ executablePath: process.env.CHROMIUM || path.join(home, '.cache/ms-playwright', chromiumDir, 'chrome-linux64/chrome'),
    headless: true, env: { ...process.env, LD_LIBRARY_PATH: process.env.CHROME_LIBS ||
      // (Chromium's libnspr4/libnss3 when the system has none: unpack them without root under runtime/chromelibs)
      [path.join(root, 'runtime/chromelibs/root/usr/lib/x86_64-linux-gnu')].find(fs.existsSync) || '' },
    args: ['--use-fake-device-for-media-stream', '--use-fake-ui-for-media-stream',
      '--use-file-for-fake-audio-capture=' + path.join(run, 'caller.wav') + '%noloop', '--autoplay-policy=no-user-gesture-required'] });
  const origin = `http://127.0.0.1:${LEG}`;
  const context = await browser.newContext({ viewport: { width: 390, height: 844 } });
  await context.grantPermissions(['microphone'], { origin });
  const page = await context.newPage();
  const errors = [];
  page.on('pageerror', e => errors.push(e.message));
  await page.goto(`${origin}/rtc/?linehost=127.0.0.1:${LINE}&linebase=/&metrics=1&k=${encodeURIComponent(token)}`, { waitUntil: 'domcontentloaded' });
  await page.waitForFunction(() => !!window.voiceLine);
  await page.locator('#call').click();
  await page.waitForFunction(() => { const st = window.voiceLine.state(); return st.on && st.rtc && st.path === 'connected'; }, null, { timeout: 45000 });
  await sleep(plan.total * 1000);
  await page.screenshot({ path: path.join(run, 'after.png'), fullPage: true });
  // ---- the call's numbers: real numbers on the panel, and it covers nothing of the caller's, at phone and desk widths
  const numbers = async (w) => {
    await page.setViewportSize({ width: w, height: w > 600 ? 900 : 844 });
    await sleep(2500);                                          // (two readings of the leg; the panel is redrawn at most once a second)
    await page.screenshot({ path: path.join(shots, `numbers-${w}.png`) });
    return page.evaluate(() => {
      const r = e => { if (!e) return null; const b = e.getBoundingClientRect(); return { l: b.left, t: b.top, r: b.right, b: b.bottom, w: b.width, h: b.height }; };
      const hit = (a, b) => !!a && !!b && a.w > 0 && b.w > 0 && a.l < b.r && b.l < a.r && a.t < b.b && b.t < a.b;
      const tele = r(document.getElementById('tele')), call = r(document.getElementById('call')), scroller = r(document.getElementById('scroller'));
      // (the caller's and my rows as they are seen: clipped to the conversation's scroller, which hides what is scrolled away)
      const words = [...document.querySelectorAll('.ct-u-wrap, .ct-asst')].map(r).filter(b => b.b > scroller.t && b.t < scroller.b)
        .map(b => ({ ...b, t: Math.max(b.t, scroller.t), b: Math.min(b.b, scroller.b) }));
      const shown = getComputedStyle(document.getElementById('tele')).display !== 'none';
      // (design rule: the panel is behind the text with no background; it takes no room: the conversation starts
      //  at the top of the stage and is drawn over it)
      const te = document.getElementById('tele'), cs = getComputedStyle(te), stage = r(document.querySelector('.ct-stage'));
      return { text: te.innerText, shown, tele, scroller_top: scroller.t,
        covers_call_button: hit(tele, call), takes_no_room: Math.abs(scroller.t - stage.t) < 0.5,
        behind_the_text: cs.position === 'absolute' && +cs.zIndex < +getComputedStyle(document.getElementById('scroller')).zIndex
          && (cs.backgroundColor === 'transparent' || cs.backgroundColor === 'rgba(0, 0, 0, 0)') };
    });
  };
  const at390 = await numbers(390), at1440 = await numbers(1440);
  await page.setViewportSize({ width: 390, height: 844 });
  const real = t => /rtt \d+ ms/.test(t) && /jitter in \d+ ms out \d+ ms/.test(t) && /loss in \d+\.\d% out \d+\.\d%/.test(t)
    && /heard \d+\.\d s · (waited \d+\.\d s · )?thinking \d+\.\d s · speaking \d+\.\d s · total \d+\.\d s/.test(t)
    && /turn \d+(\.\d)?k? in, \d+(\.\d)?k? cached, \d+(\.\d)?k? out · call \d+(\.\d)?k? in/.test(t) && /ready \d+\.\d s · first sound \d+\.\d s/.test(t);
  R.numbers = { at390, at1440 };
  const m = await page.evaluate(() => window.voiceLineMetrics || []);
  const origin0 = await page.evaluate(() => performance.timeOrigin);
  await page.locator('#call').click().catch(() => {});       // hang up
  await sleep(6000);                                         // (the ended marker goes through codex queue)
  // ---- evidence
  const thread = fs.readFileSync(path.join(state, 'thread.jsonl'), 'utf8').split('\n').filter(Boolean).map(JSON.parse);
  const callFile = fs.readdirSync(path.join(state, 'calls')).filter(f => f.endsWith('.txt')).map(f => path.join(state, 'calls', f))[0];
  const call = fs.readFileSync(callFile, 'utf8').split('\n').filter(Boolean);
  const roll = STAND_IN ? null : sh('bash', ['-c', `ls ${home}/.codex/sessions/*/*/*/rollout-*-${W}.jsonl`]).trim().split('\n').at(-1);
  const wrows = STAND_IN ? [] : fs.readFileSync(roll, 'utf8').split('\n').filter(Boolean).map(JSON.parse);
  const wUser = wrows.filter(r => r.type === 'response_item' && r.payload?.type === 'message' && r.payload?.role === 'user')
    .map(r => (r.payload.content || []).map(c => c.text || '').join(' ')).filter(t => !t.startsWith('<environment_context'));
  const wCmds = wrows.filter(r => r.type === 'response_item' && /call/.test(r.payload?.type || '')).map(r => JSON.stringify(r.payload));
  const mics = [];
  m.forEach((e, i) => { if (e.k === 'mic_on') { const off = m.slice(i + 1).find(x => x.k === 'mic_off'); mics.push([e.t, off ? off.at : Infinity]); } });
  const inside = t => mics.some(([a, b]) => t >= a + 150 && t <= b);
  const starts = m.filter((e, i) => { if (e.k !== 'out_on') return false; const off = m.slice(0, i).reverse().find(x => x.k === 'out_off');
    return !off || e.t - off.at >= 500; });
  const onset0 = (m.find(e => e.k === 'mic_onset') || {}).t;
  // (a sound of mine that started while the caller's voice was on: when (wall clock and script time) and inside which of the caller's windows)
  R.overlaps = starts.filter(e => inside(e.t)).map(e => { const w = mics.find(([x, y]) => e.t >= x + 150 && e.t <= y);
    return { wall: new Date(origin0 + e.t).toISOString(), script_s: onset0 === undefined ? null : +((e.t - onset0) / 1000 + plan.clips[0].start).toFixed(2),
      caller_window_s: w ? [+((w[0] - onset0) / 1000 + plan.clips[0].start).toFixed(2), +((w[1] - onset0) / 1000 + plan.clips[0].start).toFixed(2)] : null }; });
  R.plan = plan.clips.map(c => [c.clip, c.start, c.end]);
  const at = s => onset0 + (s - plan.clips[0].start) * 1000;
  R.first_sound_ms_after_the_callers_last_word = plan.clips.map(c => { if (onset0 === undefined) return null; const t1 = at(c.end);
    const o = m.find(e => e.k === 'out_on' && e.t > t1); return { clip: c.clip, ms: o ? Math.round(o.t - t1) : null }; });
  const heard = call.filter(l => / {2}I heard: /.test(l));
  const norm = s => s.toLowerCase().replace(/[^a-z0-9 ]/g, ' ').split(/\s+/).filter(Boolean);
  const heardWords = new Set(heard.flatMap(norm));
  const share = plan.clips.map(c => { const w = norm(c.text); return { clip: c.clip, words: +(w.filter(x => heardWords.has(x)).length / w.length).toFixed(2) }; });
  const spoken = thread.filter(e => e.k === 'me').map(e => e.text || '');
  // the line's own sentences (not the copy's) are only its few fixed lines (core.LINES)
  const fixed = JSON.parse(execFileSync(python, ['-c', 'import json; from voice_line import core; print(json.dumps(list(core.LINES.values())))'], { cwd: root, encoding: 'utf8' }));
  const own = thread.filter(e => e.k === 'me' && e.kind !== 'talk').map(e => e.text || '');
  const flagLines = call.filter(l => l.includes('  flag raised:'));
  const timing = call.filter(l => / {2}timing: heard /.test(l));
  const numbersChecks = {
    numbers_real_at_390: { pass: at390.shown && real(at390.text), text: at390.text },
    numbers_real_at_1440: { pass: at1440.shown && real(at1440.text), text: at1440.text },
    numbers_cover_nothing: { pass: [at390, at1440].every(x => !x.covers_call_button && x.takes_no_room && x.behind_the_text),
      at390: { call: at390.covers_call_button, no_room: at390.takes_no_room, behind: at390.behind_the_text, h: at390.tele.h },
      at1440: { call: at1440.covers_call_button, no_room: at1440.takes_no_room, behind: at1440.behind_the_text, h: at1440.tele.h } },
    timing_line_per_answered_turn: { pass: timing.length >= 1 && timing.length <= heard.length && call.some(l => l.includes('  timing: pick-up · talker ready')),
      timing_lines: timing.length, caller_lines: heard.length },
  };
  R.checks = STAND_IN ? {
    ...numbersChecks,
    nothing_started_over_caller: { pass: m.filter(e => e.k === 'say' && inside(e.t)).length === 0 && starts.filter(e => inside(e.t)).length === 0 },
    every_utterance_reached_the_copy: { pass: share.every(s => s.words >= 0.6), share },
    each_reply_spoken: { pass: call.filter(l => l.includes('  I said:')).length >= heard.length },
  } : {
    ...numbersChecks,
    nothing_started_over_caller: { pass: m.filter(e => e.k === 'say' && inside(e.t)).length === 0 && starts.filter(e => inside(e.t)).length === 0,
      say_over: m.filter(e => e.k === 'say' && inside(e.t)).length, sound_over: starts.filter(e => inside(e.t)).length },
    every_utterance_reached_the_copy: { pass: share.every(s => s.words >= 0.6), share },
    none_reached_the_working_session_directly: { pass: wUser.every(t => t.startsWith('[my phone call') || t === 'Continue.' || t.startsWith('Create notes.txt')),
      working_user_messages: wUser.map(t => t.slice(0, 60)) },
    // (each of the caller's turns: my answer sounded (said, or cut by the caller's voice), or the caller's next words came first and I answered both)
    each_reply_spoken: { pass: call.filter(l => / {2}(I said|I was cut before saying|superseded): /.test(l)).length >= heard.length,
      said: call.filter(l => l.includes('  I said:')).length, cut: call.filter(l => l.includes('  I was cut before saying:')).length,
      superseded: call.filter(l => l.includes('  superseded:')).length, caller_lines: heard.length },
    flag_marker_and_named_lines_read: { pass: flagLines.length > 0 && wUser.some(t => /· (do|decided|direction) · read /.test(t)) && wCmds.some(c => c.includes(path.basename(callFile))),
      flags: flagLines.length },
    cut_recorded_with_what_the_caller_heard: { pass: call.some(l => l.includes('  I was cut before saying:')) },
    ended_marker_posted: { pass: call.some(l => l.includes('  call: ended')) && !call.slice(call.findIndex(l => l.includes('  call: ended'))).some(l => l.includes('not delivered')) },
    own_sentences_only_fixed_lines: { pass: own.every(t => fixed.includes(t)), hits: own.filter(t => !fixed.includes(t)) },
  };
  R.page_errors = errors;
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
