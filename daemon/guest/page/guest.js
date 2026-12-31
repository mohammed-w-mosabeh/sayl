// The guest's page: fetches the ranges Sayl asks for from the website and passes them on.
const WINDOW = 2 * 1024 * 1024; // As in daemon/guest/source.py.
const PIECE = 128 * 1024;
const PING_MS = 20_000;

const $ = (id) => document.getElementById(id);
const words = {};
let language = navigator.language.toLowerCase().startsWith("ar") ? "ar" : "en";
let view = { title: "loading", text: "" };
let computer = "";
let quota = 0;
let used = 0;
let site = "";
let socket = null;
let session = sessionStorage.getItem("sayl.session") ?? "";
let over = false;
let attempt = 0;

const code = location.hash.slice(1);
if (code) {
  session = ""; // A new invitation counts more than an old visit.
  history.replaceState(null, "", location.pathname);
}

const t = (key, values = {}) =>
  (words[language][key] ?? key).replace(/\{(\w+)\}/g, (_, name) => values[name] ?? "");

function size(bytes) {
  const units = ["megabyte", "gigabyte", "terabyte"];
  let value = bytes / 1024 ** 2;
  let unit = 0;
  while (value >= 1024 && unit < 2) {
    value /= 1024;
    unit += 1;
  }
  return new Intl.NumberFormat(`${language}-u-nu-latn`, {
    style: "unit",
    unit: units[unit],
    maximumFractionDigits: 1,
  }).format(value);
}

function draw() {
  document.documentElement.lang = language;
  document.documentElement.dir = language === "ar" ? "rtl" : "ltr";
  $("language").textContent = t("language");
  $("title").textContent = t(view.title, { computer });
  $("text").textContent = view.text ? t(view.text) : "";
  $("join").hidden = view.title !== "ask";
  $("work").hidden = view.title !== "helping";
  $("point-data").textContent = t("point_data");
  $("point-limit").textContent = t("point_limit", { limit: size(quota) });
  $("point-see").textContent = t("point_see");
  $("name-label").textContent = t("name");
  $("start").textContent = t("start");
  $("stop").textContent = t("stop");
  $("keep").textContent = t("keep");
  $("used").textContent = t("used", { used: size(used), limit: size(quota) });
  $("bar").value = quota ? Math.min(1, used / quota) : 0;
  $("now").textContent =
    used >= quota ? t("limit_reached") : site ? t("fetching", { site }) : t("waiting");
  document.querySelector("main").hidden = false;
}

function show(title, text = "") {
  view = { title, text };
  draw();
}

const say = (message) => {
  if (socket?.readyState === WebSocket.OPEN) socket.send(JSON.stringify(message));
};

// Fetching

const jobs = new Map(); // id → what cancels it and how much may still be sent.
const finals = new Map(); // Where a link led, so the website is not asked for each part.

async function ask(url, start, end, signal) {
  const options = {
    headers: { Range: `bytes=${start}-${end}` },
    mode: "cors",
    credentials: "omit",
    referrerPolicy: "no-referrer",
    cache: "no-store",
    signal,
  };
  const known = finals.get(url);
  if (known) {
    const reply = await fetch(known, options).catch(() => null);
    signal.throwIfAborted();
    if (reply?.status === 206) return reply;
    await reply?.body?.cancel();
    finals.delete(url); // Such addresses often work for a short time only.
  }
  const reply = await fetch(url, options);
  if (reply.status === 206) finals.set(url, reply.url);
  return reply;
}

async function pour(id, body, job, ends) {
  const reader = body.getReader();
  let left = ends;
  while (left > 0) {
    const { done, value } = await reader.read();
    if (done) throw new Error("short");
    for (let at = 0; at < value.length && left > 0; ) {
      while (job.credit <= 0) await new Promise((wake) => (job.wake = wake));
      job.control.signal.throwIfAborted();
      const part = value.subarray(at, at + Math.min(PIECE, job.credit, left));
      const frame = new Uint8Array(4 + part.length);
      new DataView(frame.buffer).setUint32(0, id);
      frame.set(part, 4);
      socket.send(frame);
      at += part.length;
      left -= part.length;
      job.credit -= part.length;
      used += part.length;
    }
  }
  await reader.cancel();
}

async function get({ id, url, start, end }) {
  const job = { control: new AbortController(), credit: WINDOW, wake: () => {} };
  jobs.set(id, job);
  site = new URL(url).hostname;
  try {
    const reply = await ask(url, start, end, job.control.signal);
    say({ type: "reply", id, status: reply.status });
    if (reply.status === 206) await pour(id, reply.body, job, end - start + 1);
    else await reply.body?.cancel();
    say({ type: "end", id });
  } catch {
    if (!job.control.signal.aborted) say({ type: "failed", id });
    job.control.abort();
  } finally {
    jobs.delete(id);
    if (!jobs.size) site = "";
  }
}

function dropAll() {
  for (const job of jobs.values()) {
    job.control.abort();
    job.wake();
  }
}

// The computer

const ENDINGS = { stopped: "ended", kicked: "kicked", bad_data: "kicked", expired: "expired", full: "full" };

function finish(title, text) {
  over = true;
  session = "";
  sessionStorage.removeItem("sayl.session");
  dropAll();
  socket?.close();
  show(title, text);
}

const HANDLERS = {
  offer(message) {
    ({ computer, quota } = message);
    show("ask", "ask_text");
    $("name").focus();
  },
  joined(message) {
    ({ session, computer, quota, used } = message);
    sessionStorage.setItem("sayl.session", session);
    attempt = 0;
    show("helping");
  },
  get: (message) => void get(message),
  ack({ id, bytes }) {
    const job = jobs.get(id);
    if (!job) return;
    job.credit += bytes;
    job.wake();
  },
  cancel({ id }) {
    const job = jobs.get(id);
    job?.control.abort();
    job?.wake();
  },
  pong(message) {
    ({ quota, used } = message);
    draw();
  },
  bye: ({ reason }) => finish("over_title", ENDINGS[reason] ?? "ended"),
};

function connect() {
  if (!code && !session) return finish("over_title", "expired");
  socket = new WebSocket(`ws://${location.host}/ws`);
  socket.binaryType = "arraybuffer";
  socket.onopen = () => say(session ? { type: "back", session } : { type: "look", code });
  socket.onmessage = ({ data }) => {
    const message = JSON.parse(data);
    HANDLERS[message.type]?.(message);
  };
  socket.onclose = () => {
    dropAll();
    if (over) return;
    show("loading", "lost");
    attempt += 1;
    setTimeout(connect, Math.min(10_000, 500 * 2 ** attempt));
  };
}

$("join").addEventListener("submit", (event) => {
  event.preventDefault();
  say({ type: "join", code, name: $("name").value });
});
$("stop").addEventListener("click", () => finish("stopped_title", "stopped"));
$("language").addEventListener("click", () => {
  language = language === "ar" ? "en" : "ar";
  draw();
});

for (const name of ["en", "ar"]) words[name] = await (await fetch(`/${name}.json`)).json();
draw();
connect();
setInterval(() => say({ type: "ping" }), PING_MS);
setInterval(() => view.title === "helping" && draw(), 1000);
