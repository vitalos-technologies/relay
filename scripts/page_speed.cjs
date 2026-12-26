// How fast the live site is on a mid-range phone with a slow connection (Lighthouse's mobile settings: 150 ms there and
// back, 1.6 Mbit/s, a processor four times slower), nothing cached; the middle of RUNS loads. Used by scripts/weekly_care.py.
//   node scripts/page_speed.cjs '[["News","/news",0]]' 3        (1 instead of 0: signed in as the test member below)
// BASE: the site. COOKIES: {"name": "value"} set before the first load, for a notice every visitor answers once.
// OUT: a file for the figures as JSON. Signed-in pages (Supabase) need SB_URL, SB_ANON, TEST_MEMBER_EMAIL and
// TEST_MEMBER_PASSWORD; without them they are skipped.
const { chromium } = require("playwright");
const { writeFileSync } = require("node:fs");

const BASE = process.env.BASE;
if (!BASE) throw new Error("BASE is the site to open, for example BASE=https://example.com");
const COOKIES = Object.entries(JSON.parse(process.env.COOKIES || "{}"));
const RUNS = Number(process.argv[3] || 3);
const FIGURES = ["ttfb", "fcp", "lcp", "cls", "tbt", "load", "kb", "js", "requests"];
const middle = (v) => v.slice().sort((a, b) => a - b)[Math.floor(v.length / 2)];

async function memberCookies() {
  const { SB_URL, SB_ANON, TEST_MEMBER_EMAIL: email, TEST_MEMBER_PASSWORD: password } = process.env;
  if (!email) return null;
  const r = await fetch(`${SB_URL}/auth/v1/token?grant_type=password`, {
    method: "POST",
    headers: { apikey: SB_ANON, "Content-Type": "application/json" },
    body: JSON.stringify({ email, password }),
  });
  const session = await r.json();
  if (!session.access_token) throw new Error(`the test member could not sign in (${r.status})`);
  const value = `base64-${Buffer.from(JSON.stringify(session)).toString("base64url")}`;
  const name = `sb-${new URL(SB_URL).hostname.split(".")[0]}-auth-token`;
  const parts = value.match(/.{1,3180}/g);
  return parts.map((x, i) => ({ name: parts.length === 1 ? name : `${name}.${i}`, value: x, domain: new URL(BASE).hostname, path: "/", secure: true, sameSite: "Lax" }));
}

// runs in the page before anything else: the largest thing drawn so far, how far things jumped, how long it was busy
function watch() {
  window.speed = { lcp: 0, cls: 0, tbt: 0 };
  const on = (type, add) => new PerformanceObserver((list) => list.getEntries().forEach(add)).observe({ type, buffered: true });
  on("largest-contentful-paint", (e) => { window.speed.lcp = e.startTime; });
  on("layout-shift", (e) => { if (!e.hadRecentInput) window.speed.cls += e.value; });
  on("longtask", (e) => { window.speed.tbt += Math.max(0, e.duration - 50); });
}

async function load(browser, path, cookies) {
  const context = await browser.newContext({
    viewport: { width: 412, height: 892 }, deviceScaleFactor: 2.6, isMobile: true, hasTouch: true, locale: "en-GB", timezoneId: "Europe/London", serviceWorkers: "block",
  });
  try {
    await context.addCookies(COOKIES.map(([name, value]) => ({ name, value, url: BASE })));
    if (cookies) await context.addCookies(cookies);
    const page = await context.newPage();
    const cdp = await context.newCDPSession(page);
    await cdp.send("Network.enable");
    await cdp.send("Network.emulateNetworkConditions", { offline: false, latency: 150, downloadThroughput: (1.6e6 / 8) * 0.9, uploadThroughput: (750e3 / 8) * 0.9 });
    await cdp.send("Emulation.setCPUThrottlingRate", { rate: 4 });
    const type = new Map();
    let bytes = 0, js = 0, requests = 0;
    cdp.on("Network.responseReceived", (e) => type.set(e.requestId, e.type));
    cdp.on("Network.loadingFinished", (e) => {
      bytes += e.encodedDataLength;
      requests += 1;
      if (type.get(e.requestId) === "Script") js += e.encodedDataLength;
    });
    await page.addInitScript(watch);
    const response = await page.goto(BASE + path, { waitUntil: "load", timeout: 60_000 });
    if (!response.ok()) throw new Error(`${path}: ${response.status()}`);
    await page.waitForTimeout(1_500);
    const seen = await page.evaluate(() => {
      const nav = performance.getEntriesByType("navigation")[0];
      const fcp = performance.getEntriesByName("first-contentful-paint")[0];
      return { ttfb: nav.responseStart - nav.requestStart, fcp: fcp ? fcp.startTime : 0, load: nav.loadEventEnd, ...window.speed };
    });
    return { ...seen, kb: bytes / 1024, js: js / 1024, requests };
  } finally {
    await context.close();
  }
}

(async () => {
  const cookies = await memberCookies();
  const todo = JSON.parse(process.argv[2]).filter(([, , signedIn]) => !signedIn || cookies);
  const browser = await chromium.launch();
  const rows = [];
  for (const [name, path, signedIn] of todo) { // one at a time: two loads share the processor and slow each other
    const got = [];
    for (let i = 0; i < RUNS; i += 1) await load(browser, path, signedIn ? cookies : null).then((x) => got.push(x), (e) => console.error(`${name}: ${e.message.split("\n")[0]}`));
    rows.push(got.length ? { name, path, ...Object.fromEntries(FIGURES.map((k) => [k, middle(got.map((x) => x[k]))])) } : { name, path, err: true });
    const r = rows[rows.length - 1];
    console.log(name.padEnd(22), r.err ? "could not be opened" : `main content ${(r.lcp / 1000).toFixed(2)} s, loaded ${(r.load / 1000).toFixed(2)} s, ${Math.round(r.kb)} KB (${Math.round(r.js)} KB JavaScript)`);
  }
  await browser.close();
  if (process.env.OUT) writeFileSync(process.env.OUT, JSON.stringify(rows, null, 1));
})();
