// Website cost in Chromium on a slow-phone profile. Run from the repository root:
//   node benchmarks/web.mjs <out-dir> [runs]
// Expects `next start` on http://127.0.0.1:3744 (built with NEXT_PUBLIC_API_URL=the
// bench gateway); this script serves it over HTTPS on :3743, which the cookies need.
import { createRequire } from 'node:module';
import fs from 'node:fs';
import http from 'node:http';
import https from 'node:https';
import zlib from 'node:zlib';

const { chromium } = createRequire(`${process.cwd()}/package.json`)('playwright');
const [outDir, runs = '7'] = process.argv.slice(2);
const WEB = 'https://localhost:3743';
const TITLE = 'd59f6678-1131-59ec-8ee5-4c160df4ba69'; // a seeded title (number 4489)
const USER = { email: 'bench3@example.com', password: 'Bench-Passw0rd!2026' };

const certs = 'apps/web/certificates';
const proxy = https.createServer(
  { key: fs.readFileSync(`${certs}/localhost-key.pem`), cert: fs.readFileSync(`${certs}/localhost.pem`) },
  (req, res) => {
    const headers = { ...req.headers, 'x-forwarded-proto': 'https', 'x-forwarded-host': req.headers.host };
    const upstream = http.request({ host: '127.0.0.1', port: 3744, path: req.url, method: req.method, headers }, (r) => {
      res.writeHead(r.statusCode, r.headers);
      r.pipe(res);
    });
    upstream.on('error', () => res.writeHead(502).end());
    req.pipe(upstream);
  },
);
await new Promise((ok) => proxy.listen(3743, '127.0.0.1', ok));

const OBSERVE = () => {
  window.__m = { lcp: 0, cls: 0, input: 0 };
  new PerformanceObserver((l) => l.getEntries().forEach((e) => { window.__m.lcp = e.startTime; }))
    .observe({ type: 'largest-contentful-paint', buffered: true });
  new PerformanceObserver((l) => l.getEntries().forEach((e) => { if (!e.hadRecentInput) window.__m.cls += e.value; }))
    .observe({ type: 'layout-shift', buffered: true });
  new PerformanceObserver((l) => l.getEntries().forEach((e) => { window.__m.input = Math.max(window.__m.input, e.duration); }))
    .observe({ type: 'event', durationThreshold: 16, buffered: true });
};

const PAGES = [
  { name: 'home', path: '/', auth: false },
  { name: 'browse', path: '/browse', auth: true },
  { name: 'watch', path: `/watch/${TITLE}`, auth: true },
  { name: 'sign_in', path: '/login', auth: false },
  { name: 'billing', path: '/billing', auth: true },
];

const browser = await chromium.launch();

async function load(page_, { profile = false } = {}) {
  const context = await browser.newContext({ ignoreHTTPSErrors: true, viewport: { width: 390, height: 844 }, isMobile: true, hasTouch: true });
  await context.addInitScript(OBSERVE);
  const page = await context.newPage();
  const cdp = await context.newCDPSession(page);
  await cdp.send('Network.enable');
  if (page_.auth) {
    await page.goto(`${WEB}/login`);
    await page.fill('#email', USER.email);
    await page.fill('#password', USER.password);
    await Promise.all([page.waitForURL((u) => !u.pathname.startsWith('/login'), { timeout: 60000 }), page.click('button[type=submit]')]);
    await page.waitForLoadState('networkidle');
  }
  await cdp.send('Network.clearBrowserCache');
  await cdp.send('Emulation.setCPUThrottlingRate', { rate: 4 });
  await cdp.send('Network.emulateNetworkConditions', { offline: false, latency: 150, downloadThroughput: 200_000, uploadThroughput: 94_000 });
  const types = new Map();
  const bytes = { Script: 0, total: 0 };
  let requests = 0;
  cdp.on('Network.responseReceived', (e) => types.set(e.requestId, e.type));
  cdp.on('Network.loadingFinished', (e) => {
    requests += 1;
    bytes.total += e.encodedDataLength;
    if (types.get(e.requestId) === 'Script') bytes.Script += e.encodedDataLength;
  });
  if (profile) {
    await cdp.send('Profiler.enable');
    await cdp.send('Profiler.setSamplingInterval', { interval: 500 });
    await cdp.send('Profiler.start');
  }
  await page.goto(`${WEB}${page_.path}`, { waitUntil: 'load', timeout: 90000 });
  await page.waitForLoadState('networkidle', { timeout: 60000 }).catch(() => {});
  await page.waitForTimeout(1000);
  let cpu;
  if (profile) cpu = (await cdp.send('Profiler.stop')).profile;
  const before = await page.evaluate(() => ({ lcp: window.__m.lcp, cls: window.__m.cls }));
  // One real interaction: type into the first field, else press the first button.
  const field = page.locator('input:visible').first();
  if (await field.count()) await field.pressSequentially('abc');
  else await page.locator('button:visible').first().click().catch(() => {});
  await page.waitForTimeout(800);
  const input = await page.evaluate(() => window.__m.input);
  const url = new URL(page.url()).pathname;
  await context.close();
  return { lcp_ms: before.lcp, cls: before.cls, input_ms: input, js_bytes: bytes.Script, total_bytes: bytes.total, requests, url, cpu };
}

const median = (v) => [...v].sort((a, b) => a - b)[Math.floor(v.length / 2)];
const result = {};
const samples = {};
for (let turn = 0; turn < Number(runs); turn += 1) {
  for (const p of PAGES) {
    const got = await load(p);
    (samples[p.name] ??= []).push(got);
  }
  console.log('round', turn + 1, 'done');
}
for (const [name, got] of Object.entries(samples)) {
  result[name] = { landed_on: got[0].url };
  for (const key of ['lcp_ms', 'cls', 'input_ms', 'js_bytes', 'total_bytes', 'requests']) {
    const v = got.map((g) => g[key]);
    result[name][key] = { median: median(v), min: Math.min(...v), max: Math.max(...v) };
  }
}
fs.writeFileSync(`${outDir}/web.json`, JSON.stringify(result, null, 1));

for (const p of PAGES.filter((x) => ['home', 'browse'].includes(x.name))) {
  const { cpu } = await load(p, { profile: true });
  fs.writeFileSync(`${outDir}/${p.name}.cpuprofile.gz`, zlib.gzipSync(JSON.stringify(cpu), { level: 9 }));
  const self = new Map();
  const node = new Map(cpu.nodes.map((n) => [n.id, n]));
  cpu.samples.forEach((id, i) => {
    const f = node.get(id).callFrame;
    const key = `${f.functionName || '(anonymous)'} ${f.url.split('/').pop()}:${f.lineNumber}`;
    self.set(key, (self.get(key) || 0) + (cpu.timeDeltas[i] || 0) / 1000);
  });
  const top = [...self].sort((a, b) => b[1] - a[1]).slice(0, 25);
  fs.writeFileSync(`${outDir}/${p.name}.self-time.txt`, top.map(([k, ms]) => `${ms.toFixed(0)} ms  ${k}`).join('\n') + '\n');
  console.log(p.name, 'profiled');
}
await browser.close();
proxy.close();
