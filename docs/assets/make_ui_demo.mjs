// Capture docs/assets/ui-demo.gif directly from the live voice_line/web/page.html in Chromium (dark mode, mobile).
//
//   node docs/assets/make_ui_demo.mjs
//
// Uses Playwright (benchmarks/node_modules/playwright-core or PLAYWRIGHT_DIR) + Google Chrome + ffmpeg.
// Serves the real page.html and capture.js via Playwright route interception with a local mock WebSocket,
// driving the genuine Ember orb, word-by-word reading sweep, CLI-badged tool rows, and Voice/Tasks pickers.
import { createRequire } from 'node:module';
import { execFileSync } from 'node:child_process';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const ASSETS_DIR = path.dirname(fileURLToPath(import.meta.url));
const ROOT = path.dirname(path.dirname(ASSETS_DIR));
const OUT_GIF = path.join(ASSETS_DIR, 'ui-demo.gif');

const require = createRequire(
  path.join(process.env.PLAYWRIGHT_DIR || path.join(ROOT, 'benchmarks'), 'package.json'),
);
const { chromium } = require('playwright-core');

function findChrome() {
  if (process.env.CHROMIUM && fs.existsSync(process.env.CHROMIUM)) return process.env.CHROMIUM;
  const mac = '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome';
  if (fs.existsSync(mac)) return mac;
  const cacheDir = path.join(os.homedir(), '.cache/ms-playwright');
  if (fs.existsSync(cacheDir)) {
    const dirs = fs.readdirSync(cacheDir).filter(x => /^chromium-\d+$/.test(x)).sort();
    if (dirs.length) {
      for (const rel of ['chrome-linux64/chrome', 'chrome-mac-arm64/Google Chrome for Testing.app/Contents/MacOS/Google Chrome for Testing']) {
        const p = path.join(cacheDir, dirs.at(-1), rel);
        if (fs.existsSync(p)) return p;
      }
    }
  }
  throw new Error('Chrome/Chromium not found; set CHROMIUM=/path/to/chrome');
}

const pageHtml = fs
  .readFileSync(path.join(ROOT, 'voice_line/web/page.html'), 'utf8')
  .replace(/__LINE_PATH__/g, '/voice/')
  .replace(/__RTC_PATH__/g, '/rtc/');
const captureJs = fs.readFileSync(path.join(ROOT, 'voice_line/web/capture.js'), 'utf8');

const TALKER_CATALOG = {
  provider: 'claude',
  provider_label: 'Claude Code',
  model: 'sonnet',
  model_label: 'Sonnet',
  selectable: true,
  providers: [
    {
      id: 'claude',
      label: 'Claude Code',
      installed: true,
      default_model: 'sonnet',
      models: [
        { id: 'sonnet', label: 'Sonnet' },
        { id: 'opus', label: 'Opus' },
        { id: 'haiku', label: 'Haiku' },
      ],
    },
    {
      id: 'codex',
      label: 'Codex',
      installed: true,
      default_model: 'gpt-6.2-sol',
      models: [
        { id: 'gpt-6.2-sol', label: 'GPT-6.2-Sol' },
        { id: 'gpt-6-luna', label: 'GPT-6-Luna' },
      ],
    },
    {
      id: 'agy',
      label: 'Antigravity',
      installed: true,
      default_model: 'gemini-4-neon-medium',
      models: [
        { id: 'gemini-4-neon-medium', label: 'Gemini Neon (Medium)' },
        { id: 'gemini-4-hydrogen-medium', label: 'Gemini Hydrogen (Medium)' },
        { id: 'gemini-4-carbon-high', label: 'Gemini Carbon (High)' },
      ],
    },
  ],
};

const WORKER_CATALOG = {
  cli: 'codex',
  cli_label: 'Codex',
  model: '',
  model_label: '',
  effort: '',
  selectable: true,
  clis: [
    {
      id: 'claude',
      label: 'Claude Code',
      installed: true,
      efforts: ['low', 'medium', 'high', 'xhigh', 'max'],
      models: [
        { id: 'opus', label: 'Opus' },
        { id: 'sonnet', label: 'Sonnet' },
      ],
    },
    {
      id: 'codex',
      label: 'Codex',
      installed: true,
      efforts: ['minimal', 'low', 'medium', 'high', 'xhigh'],
      models: [
        { id: 'gpt-6.2-sol', label: 'GPT-6.2-Sol' },
        { id: 'gpt-6.3-astra', label: 'GPT-6.3-Astra' },
      ],
    },
    {
      id: 'agy',
      label: 'Antigravity',
      installed: true,
      efforts: ['low', 'medium', 'high', 'xhigh', 'max'],
      models: [
        { id: 'gemini-4-neon-high', label: 'Gemini Neon (High)' },
        { id: 'gemini-4-neon-medium', label: 'Gemini Neon (Medium)' },
      ],
    },
    {
      id: 'opencode',
      label: 'OpenCode',
      installed: true,
      efforts: ['minimal', 'low', 'medium', 'high', 'max'],
      models: [{ id: 'anthropic/claude-sonnet', label: 'Claude Sonnet' }],
    },
    {
      id: 'gemini',
      label: 'Gemini CLI',
      installed: true,
      efforts: [],
      models: [{ id: 'gemini-3-pro', label: 'Gemini 3 Pro' }],
    },
  ],
};

const FPS = 14;
const FRAME_MS = Math.round(1000 / FPS);
const VIEWPORT = { width: 412, height: 760 };

const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), 'vl-ui-demo-'));
const framesDir = path.join(tmpDir, 'frames');
fs.mkdirSync(framesDir);

let frameIdx = 0;
async function recordFor(page, ms, onTick) {
  const steps = Math.max(1, Math.round(ms / FRAME_MS));
  for (let i = 0; i < steps; i++) {
    const t0 = Date.now();
    if (onTick) await onTick(i, steps);
    const out = path.join(framesDir, `f_${String(frameIdx++).padStart(4, '0')}.png`);
    await page.screenshot({ path: out, type: 'png' });
    const spent = Date.now() - t0;
    if (spent < FRAME_MS) {
      await new Promise(r => setTimeout(r, FRAME_MS - spent));
    }
  }
}

const browser = await chromium.launch({
  executablePath: findChrome(),
  headless: true,
  args: [
    '--use-fake-device-for-media-stream',
    '--use-fake-ui-for-media-stream',
    '--autoplay-policy=no-user-gesture-required',
    '--disable-gpu-sandbox',
  ],
});

try {
  const context = await browser.newContext({
    viewport: VIEWPORT,
    deviceScaleFactor: 2,
    colorScheme: 'dark',
  });
  await context.grantPermissions(['microphone'], { origin: 'http://127.0.0.1:8820' });
  const page = await context.newPage();

  page.on('pageerror', err => console.error('[pageerror]', err));

  // Intercept WebSocket before page scripts run so we drive the real page.html directly.
  await page.addInitScript(() => {
    class DemoWebSocket {
      constructor(url) {
        this.url = url;
        this.readyState = 0;
        this.binaryType = 'arraybuffer';
        window.__demoWs = this;
        window.__demoSent = [];
        setTimeout(() => {
          this.readyState = 1;
          if (this.onopen) this.onopen({ type: 'open' });
        }, 20);
      }
      send(data) {
        if (typeof data === 'string') {
          try {
            const msg = JSON.parse(data);
            window.__demoSent.push(msg);
            if (msg.type === 'call_start') {
              setTimeout(() => {
                this._emit({ type: 'call', state: 'on', call: 'demo-call', mode: 'best' });
                this._emit({
                  type: 'ready',
                  ready: true,
                  call: 'demo-call',
                  steps: [{ label: 'speech models', state: 'done' }],
                });
              }, 30);
            }
          } catch {}
        }
      }
      close() {
        this.readyState = 3;
      }
      _emit(obj) {
        if (this.onmessage) {
          this.onmessage({ data: typeof obj === 'string' ? obj : JSON.stringify(obj) });
        }
      }
      _emitBinary(buf) {
        if (this.onmessage) this.onmessage({ data: buf });
      }
    }
    DemoWebSocket.CONNECTING = 0;
    DemoWebSocket.OPEN = 1;
    DemoWebSocket.CLOSING = 2;
    DemoWebSocket.CLOSED = 3;
    window.WebSocket = DemoWebSocket;

    // Synthesize speech-like envelope chunks into the page's real onChunk pipeline so the
    // Ember orb reacts organically via call.analyser while keeping audio smooth.
    window.__pushVoiceAudio = function (pid, durationSec) {
      const ws = window.__demoWs;
      if (!ws) return;
      const rate = 24000;
      const chunkSamples = Math.round(rate * 0.08);
      const totalSamples = Math.round(rate * durationSec);
      let seq = 0;
      for (let off = 0; off < totalSamples; off += chunkSamples) {
        const n = Math.min(chunkSamples, totalSamples - off);
        const last = off + n >= totalSamples;
        const buf = new ArrayBuffer(16 + n * 2);
        const dv = new DataView(buf);
        dv.setUint32(0, 0xFFFFFFFE, true);
        dv.setUint32(4, pid, true);
        dv.setUint32(8, last ? (seq | 0x80000000) >>> 0 : seq, true);
        dv.setUint32(12, rate, true);
        const pcm = new Int16Array(buf, 16, n);
        for (let i = 0; i < n; i++) {
          const t = (off + i) / rate;
          // Syllable-like amplitude modulation (3.5 Hz + 6.2 Hz) over warm harmonics
          const env = 0.25 + 0.55 * Math.pow(Math.abs(Math.sin(Math.PI * 3.4 * t + 0.3 * Math.sin(2.1 * t))), 1.2);
          const wave = 0.55 * Math.sin(2 * Math.PI * 195 * t) + 0.3 * Math.sin(2 * Math.PI * 390 * t) + 0.15 * Math.sin(2 * Math.PI * 585 * t);
          pcm[i] = Math.max(-32767, Math.min(32767, Math.round(env * wave * 9500)));
        }
        ws._emitBinary(buf);
        seq++;
      }
    };
  });

  await page.route('http://127.0.0.1:8820/**', async route => {
    const u = new URL(route.request().url());
    if (u.pathname === '/' || u.pathname === '/voice' || u.pathname === '/voice/') {
      await route.fulfill({ status: 200, contentType: 'text/html; charset=utf-8', body: pageHtml });
    } else if (u.pathname.endsWith('/capture.js')) {
      await route.fulfill({ status: 200, contentType: 'application/javascript; charset=utf-8', body: captureJs });
    } else {
      await route.fulfill({ status: 200, contentType: 'application/json', body: '{}' });
    }
  });

  await page.goto('http://127.0.0.1:8820/?k=demo&theme=dark&t=0', { waitUntil: 'domcontentloaded' });
  await page.waitForFunction(() => window.__demoWs && window.__demoWs.readyState === 1);

  const push = obj => page.evaluate(m => window.__demoWs._emit(m), obj);

  // Send initial hello + ready
  await push({
    type: 'hello',
    chat: { label: 'Voice line', title: 'Claude Code' },
    readiness: { ready: true, steps: [{ label: 'speech models', state: 'done' }] },
    talker: TALKER_CATALOG,
    worker: WORKER_CATALOG,
    rows: [],
    view: { rows: [], thinking: false },
  });

  // Start the call via the real Call button so AudioContext + orb loop boot cleanly
  await page.click('#call');
  await page.waitForFunction(() => document.getElementById('app').classList.contains('in-call'));
  await new Promise(r => setTimeout(r, 250));

  const P1 = 'Two updates since your last call. Codex finished the rate-limit refactor and all 42 tests pass.';
  const P2 = 'Antigravity is waiting on your OK to run the staging migration. Want me to approve it?';
  const CALLER_PARTIAL = 'Yes, approve the migration and';
  const CALLER_FINAL = 'Yes, approve the migration and have Claude review the auth diff.';
  const P3 = "Done. Staging migration is running in Antigravity, and Claude is reviewing your auth diff now. I'll tell you as soon as either finishes.";

  // ---- Beat 1: Pick-up briefing with word-by-word speaking highlight + pulsing Ember orb (3.2 s)
  await push({
    type: 'view',
    thinking: false,
    rows: [
      { id: 'p1', who: 'me', text: P1, said: 'said' },
      { id: 'p2', who: 'me', text: P2, said: 'playing' },
    ],
  });
  await page.evaluate(() => window.__pushVoiceAudio(2, 2.7));
  await recordFor(page, 2800, async (i, steps) => {
    const frac = Math.min(1, (i + 1) / (steps - 2));
    await push({ type: 'reading', pid: 2, played_s: frac * 2.7, known_s: 2.7, last: true });
  });
  await push({
    type: 'view',
    thinking: false,
    rows: [
      { id: 'p1', who: 'me', text: P1, said: 'said' },
      { id: 'p2', who: 'me', text: P2, said: 'said' },
    ],
  });
  await recordFor(page, 450);

  // ---- Beat 2: Caller speaks (live partial bubble -> final bubble) (2.1 s)
  await push({ type: 'vad', speaking: true });
  await push({ type: 'partial', text: 'Yes, approve the migration' });
  await recordFor(page, 650);
  await push({ type: 'partial', text: CALLER_PARTIAL });
  await recordFor(page, 650);
  await push({ type: 'vad', speaking: false });
  await push({
    type: 'view',
    thinking: true,
    activity: 'Thinking',
    rows: [
      { id: 'p1', who: 'me', text: P1, said: 'said' },
      { id: 'p2', who: 'me', text: P2, said: 'said' },
      { id: 'u1', who: 'caller', text: CALLER_FINAL },
    ],
  });
  await recordFor(page, 500);

  // ---- Beat 3: Multi-CLI tool calls rise cleanly under the spinning Ember orb (3.1 s)
  const tool1 = { id: 1, kind: 'session-read', cli: 'codex', session: 'x7 · api', text: 'x7 · api: pytest -q (42 passed)', age_s: 0.1 };
  const tool2 = { id: 2, kind: 'session-start', cli: 'claude', session: 'c4 · auth', text: 'c4 · auth: review auth diff', age_s: 0.1 };
  const tool3 = { id: 3, kind: 'session-send', cli: 'agy', session: 'a2 · billing', text: 'a2 · billing: approve staging migration', age_s: 0.1 };

  await push({ type: 'tools', rows: [tool1] });
  await recordFor(page, 750);
  await push({ type: 'tools', rows: [tool1, tool2] });
  await recordFor(page, 850);
  await push({ type: 'tools', rows: [tool1, tool2, tool3] });
  await recordFor(page, 1350);

  // ---- Beat 4: Talker replies word-by-word while orb glows (3.4 s)
  await push({
    type: 'view',
    thinking: false,
    rows: [
      { id: 'p1', who: 'me', text: P1, said: 'said' },
      { id: 'p2', who: 'me', text: P2, said: 'said' },
      { id: 'u1', who: 'caller', text: CALLER_FINAL },
      { id: 'p3', who: 'me', text: P3, said: 'playing' },
    ],
  });
  await page.evaluate(() => window.__pushVoiceAudio(3, 3.0));
  await recordFor(page, 3100, async (i, steps) => {
    const frac = Math.min(1, (i + 1) / (steps - 2));
    await push({ type: 'reading', pid: 3, played_s: frac * 3.0, known_s: 3.0, last: true });
  });
  await push({
    type: 'view',
    thinking: false,
    rows: [
      { id: 'p1', who: 'me', text: P1, said: 'said' },
      { id: 'p2', who: 'me', text: P2, said: 'said' },
      { id: 'u1', who: 'caller', text: CALLER_FINAL },
      { id: 'p3', who: 'me', text: P3, said: 'said' },
    ],
  });
  await push({ type: 'tools', rows: [] });
  await recordFor(page, 600);

  // ---- Beat 5: Live Voice picker (switch between Claude Code / Codex / Antigravity) (2.8 s)
  await page.click('#modelBtn');
  await recordFor(page, 1000);
  await page.click('#providerTabs button[data-provider="agy"]');
  await recordFor(page, 1400);
  await page.click('#modelBtn');
  await recordFor(page, 350);

  // ---- Beat 6: Live Tasks picker (CLI, model, and effort for new sessions) (3.3 s)
  await page.click('#workerBtn');
  await recordFor(page, 1000);
  await page.click('#workerTabs button[data-cli="claude"]');
  await recordFor(page, 800);
  await page.click('#workerEfforts button[data-effort="high"]');
  await recordFor(page, 900);
  await page.click('#workerBtn');
  await recordFor(page, 700);

  // Encode palette-optimized GIF at 390px wide (downscaled cleanly from 2x retina PNGs)
  const palette = path.join(tmpDir, 'palette.png');
  const inputPat = path.join(framesDir, 'f_%04d.png');
  execFileSync('ffmpeg', [
    '-y', '-loglevel', 'error',
    '-framerate', String(FPS),
    '-i', inputPat,
    '-vf', 'scale=390:-1:flags=lanczos,palettegen=max_colors=192:stats_mode=diff',
    palette,
  ]);
  execFileSync('ffmpeg', [
    '-y', '-loglevel', 'error',
    '-framerate', String(FPS),
    '-i', inputPat,
    '-i', palette,
    '-lavfi', 'scale=390:-1:flags=lanczos[x];[x][1:v]paletteuse=dither=bayer:bayer_scale=3:diff_mode=rectangle',
    '-loop', '0',
    OUT_GIF,
  ]);

  const kb = (fs.statSync(OUT_GIF).size / 1024).toFixed(0);
  console.log(`wrote ${OUT_GIF} (${frameIdx} frames, ${(frameIdx / FPS).toFixed(1)} s, ${kb} KB)`);

  // Save a few sample frames if PREVIEW_DIR is set (for visual verification)
  if (process.env.PREVIEW_DIR) {
    fs.mkdirSync(process.env.PREVIEW_DIR, { recursive: true });
    const picks = [10, Math.round(frameIdx * 0.25), Math.round(frameIdx * 0.42), Math.round(frameIdx * 0.62), Math.round(frameIdx * 0.78), Math.round(frameIdx * 0.90)];
    for (const n of picks) {
      const idx = Math.max(0, Math.min(frameIdx - 1, n));
      const src = path.join(framesDir, `f_${String(idx).padStart(4, '0')}.png`);
      fs.copyFileSync(src, path.join(process.env.PREVIEW_DIR, `preview_${String(idx).padStart(4, '0')}.png`));
    }
  }
} finally {
  await browser.close();
  fs.rmSync(tmpDir, { recursive: true, force: true });
}
