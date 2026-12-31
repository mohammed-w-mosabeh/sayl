// Driven by ui_check.py. Prints a JSON report on stdout; screenshots go to SAYL_OUT.
import { execFile, spawn } from "node:child_process";
import { readFileSync } from "node:fs";
import { createRequire } from "node:module";
import { promisify } from "node:util";

const require = createRequire(import.meta.url);
const { chromium } = require(process.env.PLAYWRIGHT_CORE);
const { SAYL_URL: url, SAYL_API: api, SAYL_TOKEN: token, SAYL_OUT: out } = process.env;

const axe = readFileSync(process.env.AXE, "utf8");

const RUNS = [
  { name: "en-light", language: "en", theme: "light", dialog: true, settings: true },
  { name: "ar-light", language: "ar", theme: "light", dialog: true, settings: true },
  { name: "ar-dark", language: "ar", theme: "dark", settings: true },
];
const ENGINE = { en: "aria2 (segmented)", ar: "aria2 (مقسّم)" };
const NAME_HEADER = { en: "Name", ar: "الاسم" };
const BAR_QUALITY = "1080p";
const STATS_DONE = { en: "Completed", ar: "المكتملة" };

/** Every screen that is photographed is also checked for contrast, names and roles (WCAG 2 AA). */
function auditScreens(page, problems) {
  const known = new Set();
  const screenshot = page.screenshot.bind(page);
  page.screenshot = async (options) => {
    const image = await screenshot(options);
    if (!(await page.evaluate(() => "axe" in window))) await page.evaluate(axe);
    const { violations } = await page.evaluate(() =>
      window.axe.run(document, { runOnly: ["wcag2a", "wcag2aa", "wcag21aa"], resultTypes: ["violations"] }),
    );
    for (const { id, nodes } of violations) {
      for (const node of nodes) {
        const key = `${id} ${node.html.slice(0, 160)}`;
        if (known.has(key)) continue;
        known.add(key);
        const why = [...node.any, ...node.all, ...node.none][0]?.message ?? "";
        problems.push(`a11y ${options.path.split("/").pop()}: ${key} | ${why}`);
      }
    }
    return image;
  };
}

/** The introduction, from the settings page: a first run is tested in welcome.test.tsx. */
async function welcomeFlow(page, run, problems) {
  await page.locator("#intro-show").click();
  await page.locator("#welcome-capture:enabled").waitFor({ timeout: 10000 });
  await page.screenshot({ path: `${out}/welcome-${run.name}.png` });
  await page.locator("#welcome-capture").click();
  await page.locator("#capture-accept").waitFor();
  await page.keyboard.press("Escape");
  await page.locator("#welcome-phone:enabled").click();
  await page.locator("#phone-pair-close").click();
  await page.locator("#welcome-done").click();
  await page.locator("#welcome").waitFor({ state: "detached" });
  const prefs = await page.evaluate(() => JSON.parse(localStorage.getItem("sayl.prefs")));
  if (!prefs.welcomed) problems.push("the introduction was not remembered");
}

/** Import a settings file whose schedule runs a command: it has to arrive switched off. */
async function settingsFileFlow(page, run, problems) {
  const headers = { Authorization: `Bearer ${token}` };
  const get = async (path) => (await fetch(`${api}${path}`, { headers })).json();
  const document = await get("/settings/export");
  document.schedules = [
    {
      name: `Imported ${run.name}`,
      cron: "0 3 * * *",
      action: "start_queue",
      params: { command: ["true"] },
      post_action: "command",
      enabled: true,
    },
  ];
  const text = JSON.stringify(document);
  if (text.includes(token)) problems.push("the settings file holds the API token");
  const input = page.locator("#settings-file-input");
  await input.setInputFiles({ name: "s.json", mimeType: "application/json", buffer: Buffer.from(text) });
  await page.locator("#settings-file-message").waitFor();
  const added = (await get("/schedules")).find((row) => row.name === `Imported ${run.name}`);
  if (!added || added.enabled) problems.push(`imported schedule: ${JSON.stringify(added)}`);
  await page.locator("#settings-file-message").scrollIntoViewIfNeeded();
  await page.screenshot({ path: `${out}/settings-file-${run.name}.png` });
}

/** Add a cut that is on now, see downloads wait, go on anyway, and take it away again. */
async function powerFlow(page, run, problems) {
  const headers = { Authorization: `Bearer ${token}`, "Content-Type": "application/json" };
  const state = async () => (await (await fetch(`${api}/power`, { headers })).json()).state;
  const hold = (value) => page.locator(`#power-now[data-hold="${value}"]`).waitFor({ timeout: 15000 });
  const days = ["sun", "mon", "tue", "wed", "thu", "fri", "sat"];
  const night = { name: "Night bundle", days, start: "23:00", end: "07:00", speed_limit: 0 };
  const cut = { name: "Grid", days: ["sun", "tue", "thu"], start: "10:00", end: "14:00" };
  await fetch(`${api}/power`, { method: "PUT", headers, body: JSON.stringify({ windows: [night], cuts: [cut] }) });
  await page.goto(`${url}power/`);
  await page.locator("#power-cuts li").waitFor({ timeout: 15000 });
  await page.screenshot({ path: `${out}/power-week-${run.name}.png` });
  await fetch(`${api}/power`, { method: "PUT", headers, body: JSON.stringify({ windows: [night] }) });
  await page.goto(`${url}power/`);
  await page.locator("#power-windows li").waitFor({ timeout: 15000 });
  await hold("");
  await page.locator("#cut-add").click();
  await page.locator("#cut-name").fill(run.language === "ar" ? "انقطاع" : "Grid");
  await page.screenshot({ path: `${out}/power-form-${run.name}.png` });
  await page.locator("#cut-start").fill("00:00");
  await page.locator("#cut-end").fill("00:00");
  await page.locator("#cut-save").click();
  await hold("cut");
  await page.locator("#power-cuts li").waitFor();
  await page.evaluate(() => document.querySelector("main").scrollTo(0, 0));
  await page.screenshot({ path: `${out}/power-${run.name}.png` });
  await page.locator("#window-add").click();
  await page.locator("#window-speed").selectOption("at");
  await page.locator("#window-save").scrollIntoViewIfNeeded();
  await page.screenshot({ path: `${out}/power-window-${run.name}.png` });
  await page.goto(url);
  await page.locator("#power-banner").waitFor({ timeout: 15000 });
  await page.screenshot({ path: `${out}/power-banner-${run.name}.png` });
  await page.locator("#power-banner button").click();
  await page.locator("#power-banner").waitFor({ state: "detached", timeout: 15000 });
  if (!(await state()).anyway) problems.push("downloading anyway did not reach sayld");
  await fetch(`${api}/power`, { method: "PUT", headers, body: "{}" });
}

/** Write a sorting rule, preview it, move a file, undo it, and unpack a broken archive. */
async function afterFlow(page, run, problems) {
  const headers = { Authorization: `Bearer ${token}`, "Content-Type": "application/json" };
  const sorted = async () =>
    (await (await fetch(`${api}/downloads`, { headers })).json()).find((row) => row.filename === "archive.tar.gz").dest_dir;
  const before = await sorted();
  await page.goto(`${url}after/`);
  await page.locator("#rule-add").click();
  await page.locator("#rule-name").fill(run.language === "ar" ? "أرشيفات" : "Archives");
  await page.locator("#rule-types").fill("tar.gz, zip");
  await page.locator("#rule-sites").fill("127.0.0.1");
  await page.locator("#rule-min").fill("1");
  await page.locator("#rule-folder").fill(`~/Sorted ${run.name}`);
  await page.locator("#rule-preview").click();
  await page.locator("#rule-form .preview-moves li").waitFor({ timeout: 15000 });
  await page.locator("#rule-save").scrollIntoViewIfNeeded();
  await page.screenshot({ path: `${out}/after-form-${run.name}.png` });
  if ((await sorted()) !== before) problems.push("a preview moved a file");
  await page.locator("#rule-save").click();
  await page.locator("#rules li").waitFor({ timeout: 15000 });
  await page.locator("#preview-show").click();
  await page.locator("#preview-move").click();
  const moved = page.locator('#journal li[data-action="move"]').first();
  await moved.and(page.locator('[data-state="done"]')).waitFor({ timeout: 15000 });
  if (!(await sorted()).endsWith(`Sorted ${run.name}`)) problems.push("the rule did not move the file");
  await page.evaluate(() => document.querySelector("main").scrollTo(0, 0));
  await page.screenshot({ path: `${out}/after-${run.name}.png` });
  await moved.getByRole("button").click();
  await moved.and(page.locator('[data-state="undone"]')).waitFor({ timeout: 15000 });
  if ((await sorted()) !== before) problems.push("undo did not bring the file back");
  await fetch(`${api}/after`, { method: "PUT", headers, body: "{}" });
  await page.goto(url);
  await page.getByText("archive.tar.gz", { exact: true }).first().click();
  await page.locator("#unpack").click();
  await page.screenshot({ path: `${out}/after-details-${run.name}.png` });
  await page.goto(`${url}after/`);
  await page.locator('#journal li[data-action="extract"][data-state="failed"]').first().waitFor({ timeout: 15000 });
  await page.locator("#journal").scrollIntoViewIfNeeded();
  await page.screenshot({ path: `${out}/after-journal-${run.name}.png` });
}

/** The capture flow a person follows: consent, on, edit the list, remove everything. */
async function captureFlow(page, run, problems) {
  const status = async () =>
    (await fetch(`${api}/capture`, { headers: { Authorization: `Bearer ${token}` } })).json();
  const health = (value) => page.locator(`#capture-health[data-health=${value}]`).waitFor({ timeout: 30000 });
  await page.locator("#capture-switch").scrollIntoViewIfNeeded();
  await health("off");
  await page.locator("#capture-switch").click();
  await page.locator("#capture-accept").waitFor();
  if ((await status()).enabled) problems.push("capture turned on before consent");
  await page.screenshot({ path: `${out}/capture-consent-${run.name}.png` });
  await page.locator("#capture-accept").click();
  await health("on");
  const on = await status();
  if (!on.system_proxy || !on.ca.stores.length) problems.push(`capture is not complete: ${JSON.stringify(on)}`);
  await page.locator("#capture-hosts").fill("Corp.test");
  await page.locator("form:has(#capture-hosts) button[type=submit]").click();
  await page.locator("#capture-hosts").and(page.locator(":text('corp.test')")).waitFor();
  await page.locator("details:has(input, button[role=switch]) summary").last().click();
  await page.locator("#capture-switch").scrollIntoViewIfNeeded();
  await page.screenshot({ path: `${out}/capture-on-${run.name}.png` });
  await page.locator("#capture-remove").click();
  await page.locator("#capture-remove-confirm").click();
  await page.getByRole("dialog").waitFor({ state: "detached", timeout: 30000 }); // Closes when all is done.
  await health("off");
  const off = await status();
  if (off.system_proxy || off.ca) problems.push(`capture was not removed: ${JSON.stringify(off)}`);
}

/** Pair a fake phone with the code on screen, then answer the links it shares. */
async function phoneFlow(page, run, problems) {
  const files = process.env.SAYL_LAN_FILES;
  if (!files) return; // A machine without a local network.
  const headers = { Authorization: `Bearer ${token}` };
  const get = async (path) => (await fetch(`${api}${path}`, { headers })).json();
  const phone = (uri, ...links) =>
    promisify(execFile)(process.env.PYTHON, ["-m", "tests.fake_phone", uri, ...links], {
      cwd: process.env.SAYL_ROOT,
    });
  await page.goto(`${url}settings/`);
  await page.locator("#phone-pair").scrollIntoViewIfNeeded();
  const answer = page.waitForResponse((r) => r.url().endsWith("/phones/pairing") && r.request().method() === "POST" && r.ok());
  await page.locator("#phone-pair").click();
  const { uri } = await (await answer).json();
  await page.getByRole("dialog").locator("svg[role=img]").waitFor();
  await page.screenshot({ path: `${out}/phone-pair-${run.name}.png` });
  const shared = ["one", "two", "three"].map((name) => `${files}/archive.tar.gz?${run.name}-${name}`);
  await phone(uri, ...shared);
  // The first link opened the add dialog on the main page; the others wait in the banner.
  await page.getByRole("dialog").getByText(ENGINE[run.language]).waitFor({ timeout: 15000 });
  if ((await page.locator("#add-url").inputValue()) !== shared[0]) problems.push("the dialog has another link");
  await page.screenshot({ path: `${out}/phone-add-${run.name}.png` });
  await page.getByRole("dialog").locator("button[type=submit]").click();
  await page.getByRole("dialog").waitFor({ state: "detached" });
  await page.locator("#phone-links").getByRole("button").nth(1).waitFor();
  await page.screenshot({ path: `${out}/phone-links-${run.name}.png` });
  await page.locator("#phone-links").getByRole("button").nth(1).click();
  await page.locator("#phone-links").waitFor({ state: "detached" });
  const urls = (await get("/downloads")).map((row) => row.url);
  if (!shared.every((link) => urls.includes(link))) problems.push(`shared links: ${urls}`);
  if ((await get("/phones")).links.length) problems.push("answered links still wait");
  await page.goto(`${url}settings/`);
  const row = page.locator("[data-phone=Pixel]");
  await row.getByRole("switch").click();
  await row.locator("[role=switch][data-state=checked]").waitFor();
  await row.scrollIntoViewIfNeeded();
  await page.screenshot({ path: `${out}/settings-phone-${run.name}.png` });
  await row.locator("[data-action=remove]").click();
  await row.locator("[data-action=confirm-remove]").click();
  await row.waitFor({ state: "detached" });
  const after = await get("/phones");
  if (after.phones.length || after.addresses.length) problems.push(`the phone was not removed: ${JSON.stringify(after)}`);
}

/** A paired phone lends its mobile data: allow it, then fetch a whole file through it. */
async function lendFlow(page, run, problems) {
  if (!process.env.SAYL_LAN_FILES) return;
  const headers = { Authorization: `Bearer ${token}`, "Content-Type": "application/json" };
  const { uri } = await (await fetch(`${api}/phones/pairing`, { method: "POST", headers })).json();
  const phone = spawn(process.env.PYTHON, ["-m", "tests.fake_phone", "--lend", uri], {
    cwd: process.env.SAYL_ROOT,
    stdio: ["pipe", "ignore", "inherit"],
  });
  try {
    await page.goto(url);
    const banner = page.locator("#phone-connection");
    await banner.waitFor({ timeout: 15000 });
    await page.screenshot({ path: `${out}/phone-detected-${run.name}.png` });
    await banner.locator("input").fill("700");
    await banner.locator("button[type=submit]").click();
    await banner.waitFor({ state: "detached" });
    await page.locator("header button").first().click();
    const link = `${process.env.SAYL_LAN_FILES}/archive.tar.gz?${run.name}-through`;
    await page.locator("#add-url").fill(link);
    await page.locator("#add-through").selectOption({ label: "Pixel" });
    await page.getByRole("dialog").getByText(ENGINE[run.language]).waitFor({ timeout: 15000 });
    await page.locator("#add-through").scrollIntoViewIfNeeded();
    await page.screenshot({ path: `${out}/phone-through-${run.name}.png` });
    await page.getByRole("dialog").locator("button[type=submit]").click();
    await page.getByRole("dialog").waitFor({ state: "detached" });
    let row;
    for (let tries = 0; tries < 60 && row?.status !== "completed"; tries++) {
      await page.waitForTimeout(250);
      row = (await (await fetch(`${api}/downloads`, { headers })).json()).find((one) => one.url === link);
    }
    const used = Object.values(row?.swarm?.used ?? {});
    if (row?.status !== "completed" || used.length !== 1 || used[0].kind !== "phone") {
      problems.push(`through the phone: ${row?.status} ${row?.error} ${JSON.stringify(row?.swarm)}`);
    }
    await page.goto(`${url}sources/`);
    await page.locator("[data-source=Pixel] [data-phone-state]").waitFor();
    await page.locator("[data-source=Pixel]").scrollIntoViewIfNeeded();
    await page.screenshot({ path: `${out}/sources-phone-${run.name}.png` });
  } finally {
    phone.stdin.end();
    const { phones } = await (await fetch(`${api}/phones`, { headers })).json();
    for (const one of phones) await fetch(`${api}/phones/${one.id}`, { method: "DELETE", headers });
  }
}

/** Invite a guest with the code on screen, see them, and send them away. */
async function guestFlow(page, run) {
  if (!process.env.SAYL_LAN_FILES) return;
  await page.goto(`${url}sources/`);
  await page.locator("#guests-invite").click();
  await page.locator("#guests-quota").fill("300");
  await page.screenshot({ path: `${out}/guests-invite-${run.name}.png` });
  const answer = page.waitForResponse((r) => r.url().endsWith("/guests") && r.request().method() === "POST" && r.ok());
  await page.getByRole("dialog").locator("button[type=submit]").click();
  const { urls } = await (await answer).json();
  await page.getByRole("dialog").locator("svg[role=img]").waitFor();
  const guest = spawn(process.env.PYTHON, ["-m", "tests.fake_guest", urls[0]], {
    cwd: process.env.SAYL_ROOT,
    stdio: ["pipe", "ignore", "ignore"], // It is cut off below, and says so.
  });
  try {
    await page.locator("#guests-helping", { hasText: "1" }).waitFor({ timeout: 15000 });
    await page.screenshot({ path: `${out}/guests-code-${run.name}.png` });
    await page.locator("#guests-close").click();
    const row = page.locator("[data-guest=Sara]");
    await row.scrollIntoViewIfNeeded();
    await page.screenshot({ path: `${out}/guests-${run.name}.png` });
    await row.locator("[data-action=kick]").click();
    await row.waitFor({ state: "detached" });
    await page.locator("#guests-stop").click();
    await page.locator("#guests-stop").waitFor({ state: "detached" });
  } finally {
    guest.stdin.end();
  }
}

/** Change the mode and one connection's quota, and check the daemon kept them. */
async function sourcesFlow(page, run, problems) {
  const get = async () =>
    (await fetch(`${api}/sources`, { headers: { Authorization: `Bearer ${token}` } })).json();
  await page.locator("#sources-mode").selectOption("off");
  await page.waitForTimeout(500);
  if ((await get()).mode !== "off") problems.push("the mode was not saved");
  await page.locator("#sources-mode").selectOption("auto");
  const mirrors = page.locator("#sources-mirrors");
  for (const wanted of [false, true]) {
    await mirrors.click();
    await page.waitForTimeout(500);
    if ((await get()).mirrors !== wanted) problems.push(`mirrors were not set to ${wanted}`);
  }
  const first = page.locator("[data-source]").first();
  if (!(await first.count())) return; // A machine without a network card.
  const name = await first.getAttribute("data-source");
  await first.locator("summary").click();
  await first.locator(`#source-${name}-quota`).fill("500");
  await first.locator(`#source-${name}-quota`).press("Enter");
  await page.waitForTimeout(500);
  const saved = (await get()).sources.find((row) => row.name === name);
  if (saved?.rule.quota !== 500 * 1024 * 1024) problems.push(`quota of ${name}: ${saved?.rule.quota}`);
}

/** How a download from mirrors looks. Real ones would need the internet, so the answer is changed. */
async function mirrorsFlow(page, run) {
  const used = {
    "mac:1": { name: "wlan0", kind: "wifi", bytes: 41e6, speed: 1.1e6 },
    "mirror:1": { name: "ftp.halifax.rwth-aachen.example", kind: "mirror", bytes: 96e6, speed: 3.4e6 },
    "mirror:2": { name: "mirror.example.org:8443", kind: "mirror", bytes: 58e6, speed: 2.2e6 },
  };
  const change = async (route) => {
    const response = await route.fetch();
    const rows = await response.json();
    for (const row of rows) if (row.filename.endsWith(".iso")) Object.assign(row, { swarm: { used }, status: "active", speed: 6.7e6, error: "" });
    await route.fulfill({ response, json: rows });
  };
  const list = (address) => address.href.startsWith(api) && address.pathname === "/downloads";
  await page.route(list, change);
  await page.goto(url);
  await page.getByText("ubuntu-24.04-desktop-amd64.iso").first().click();
  await page.getByText("mirror.example.org:8443").waitFor({ timeout: 10000 });
  await page.getByText("mirror.example.org:8443").scrollIntoViewIfNeeded();
  await page.screenshot({ path: `${out}/mirrors-${run.name}.png` });
  await page.unroute(list, change);
}

/** Make a token, use it, revoke it: it opens /v1 and nothing else, and then nothing at all. */
async function tokensFlow(page, run, problems) {
  const name = `Hearth ${run.name}`;
  await page.locator("#token-name").fill(name);
  await page.locator("#token-create").click();
  const value = (await page.locator("#token-value").innerText()).trim();
  const ask = async (path) =>
    (await fetch(`${api}${path}`, { headers: { Authorization: `Bearer ${value}` } })).status;
  const codes = [await ask("/v1/status"), await ask("/downloads")];
  if (codes.join() !== "200,403") problems.push(`a new token got ${codes}`);
  await page.locator("#token-create").scrollIntoViewIfNeeded();
  await page.screenshot({ path: `${out}/tokens-${run.name}.png` });
  await page.locator("#token-done").click();
  if ((await page.content()).includes(value)) problems.push("the token is still on the page");
  const row = page.locator(`[data-token="${name}"]`);
  await row.locator("[data-action=revoke]").click();
  await row.locator("[data-action=confirm-revoke]").click();
  await row.waitFor({ state: "detached", timeout: 10000 });
  if ((await ask("/v1/status")) !== 401) problems.push("a revoked token still works");
}

const browser = await chromium.launch({ executablePath: process.env.CHROME });
async function open(run) {
  const context = await browser.newContext({ viewport: { width: 1200, height: 720 } });
  await context.addInitScript(
    ([connection, prefs]) => {
      sessionStorage.setItem("sayl.dev-connection", JSON.stringify(connection));
      localStorage.setItem("sayl.prefs", JSON.stringify(prefs));
    },
    [{ baseUrl: api, token }, { language: run.language, theme: run.theme, notifications: true }],
  );
  return context;
}

// The main window for the README, before the flows below fill the list.
for (const run of RUNS) {
  const context = await open(run);
  const page = await context.newPage();
  await page.goto(url);
  await page.getByText("ubuntu-24.04-desktop-amd64.iso").first().click();
  await page.waitForTimeout(1500);
  await page.screenshot({ path: `${out}/main-${run.name}.png` });
  await context.close();
}

const runs = [];
for (const run of RUNS) {
  const problems = [];
  const context = await open(run);
  const page = await context.newPage();
  auditScreens(page, problems);
  page.on("console", (message) => message.type() === "error" && problems.push(`console: ${message.text()}`));
  page.on("pageerror", (error) => problems.push(`page: ${error.message}`));
  try {
    await page.goto(url);
    await page.getByText(NAME_HEADER[run.language], { exact: true }).waitFor({ timeout: 15000 });
    await page.getByText("ubuntu-24.04-desktop-amd64.iso").first().click();
    await page.locator("[role=status] .bg-success").waitFor({ timeout: 10000 });
    await page.waitForTimeout(1200);
    const dir = await page.evaluate(() => document.documentElement.dir);
    if (dir !== (run.language === "ar" ? "rtl" : "ltr")) problems.push(`dir is ${dir}`);
    const dark = await page.evaluate(() => document.documentElement.classList.contains("dark"));
    if (dark !== (run.theme === "dark")) problems.push(`dark class is ${dark}`);
    await page.screenshot({ path: `${out}/list-${run.name}.png` });
    if (run.dialog) {
      await page.keyboard.press("Control+n");
      await page.locator("#add-url").fill(url.replace(/:\d+\/$/, ":3297/archive.tar.gz"));
      await page.getByRole("dialog").getByText(ENGINE[run.language]).waitFor({ timeout: 15000 });
      await page.screenshot({ path: `${out}/add-${run.name}.png` });
      await page.keyboard.press("Escape");
      for (const [label, name] of [
        [run.language === "ar" ? "دفعة" : "Batch", "batch"],
        [run.language === "ar" ? "جلب موقع" : "Grab site", "grab"],
      ]) {
        await page.getByRole("button", { name: label, exact: true }).click();
        await page.getByRole("dialog").waitFor();
        await page.screenshot({ path: `${out}/${name}-${run.name}.png` });
        await page.keyboard.press("Escape");
      }
      const stop = run.language === "ar" ? "إيقاف قائمة الانتظار" : "Stop queue";
      const start = run.language === "ar" ? "تشغيل قائمة الانتظار" : "Start queue";
      await page.getByRole("button", { name: stop, exact: true }).click();
      await page.getByRole("status").filter({ hasText: run.language === "ar" ? "متوقفة" : "stopped" }).waitFor();
      await page.screenshot({ path: `${out}/queue-stopped-${run.name}.png` });
      await page.getByRole("button", { name: start, exact: true }).first().click();
    }
    if (run.settings) {
      await page.goto(`${url}settings/`);
      await page.locator("#language").waitFor({ timeout: 15000 });
      await page.waitForTimeout(500);
      await page.screenshot({ path: `${out}/settings-${run.name}.png` });
      await page.locator("#at-once").fill("4");
      await page.locator("#defaults-save").click();
      await page.locator("#defaults-save svg").waitFor();
      const info = await fetch(`${api}/info`, { headers: { Authorization: `Bearer ${token}` } });
      if ((await info.json()).max_concurrent !== 4) problems.push("downloads at once were not saved");
      await page.locator("#at-once").fill("3");
      await page.locator("#defaults-save").click();
      await welcomeFlow(page, run, problems);
      await captureFlow(page, run, problems);
      await tokensFlow(page, run, problems);
      await settingsFileFlow(page, run, problems);
      await page.locator("#clip-ignore").scrollIntoViewIfNeeded();
      await page.screenshot({ path: `${out}/settings-clipboard-${run.name}.png` });
      await page.locator("#sched-name").scrollIntoViewIfNeeded();
      await page.screenshot({ path: `${out}/settings-schedules-${run.name}.png` });
      await page.locator("#proxy-url").scrollIntoViewIfNeeded();
      await page.screenshot({ path: `${out}/settings-proxy-${run.name}.png` });
      await page.locator("#ytdlp-check").scrollIntoViewIfNeeded();
      await page.screenshot({ path: `${out}/settings-ytdlp-${run.name}.png` });
      await page.locator("#login-host").scrollIntoViewIfNeeded();
      await page.getByText("files.example.com", { exact: true }).waitFor({ timeout: 10000 });
      await page.screenshot({ path: `${out}/settings-logins-${run.name}.png` });
      await page.getByText(run.language === "ar" ? "وكيل النظام" : "System proxy", { exact: true }).waitFor();
      await page.locator("#diag-repair").scrollIntoViewIfNeeded();
      await page.screenshot({ path: `${out}/settings-diagnostics-${run.name}.png` });
    }
    await page.goto(`${url}sources/`);
    await page.locator("#sources-mode").waitFor({ timeout: 15000 });
    await sourcesFlow(page, run, problems);
    await page.screenshot({ path: `${out}/sources-${run.name}.png` });
    await mirrorsFlow(page, run);
    await phoneFlow(page, run, problems);
    await lendFlow(page, run, problems);
    await guestFlow(page, run);
    await powerFlow(page, run, problems);
    await afterFlow(page, run, problems);
    await page.goto(`${url}stats/`);
    await page.getByText(STATS_DONE[run.language], { exact: true }).first().waitFor({ timeout: 15000 });
    await page.waitForTimeout(500);
    await page.screenshot({ path: `${out}/stats-${run.name}.png` });
    const bar = await context.newPage();
    auditScreens(bar, problems);
    bar.on("pageerror", (error) => problems.push(`bar: ${error.message}`));
    await bar.setViewportSize({ width: 480, height: 64 });
    await bar.goto(`${url}grabber/`);
    await bar.locator("select option", { hasText: BAR_QUALITY }).waitFor({ state: "attached", timeout: 30000 });
    await bar.screenshot({ path: `${out}/bar-${run.name}.png` });
  } catch (error) {
    problems.push(String(error).split("\n")[0]);
  }
  runs.push({ name: run.name, problems });
  await context.close();
}
await browser.close();
process.stdout.write(JSON.stringify({ runs }));
