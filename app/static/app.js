/* Mahindra Voice of Customer — single-page dashboard (vanilla JS, no build). */
"use strict";

const $ = (s, el = document) => el.querySelector(s);
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const fmtN = (n) => (n == null ? "—" : Number(n).toLocaleString("en-IN"));
const fmtPct = (n) => (n == null ? "—" : `${n.toFixed(1)}%`);
const SENT = ["positive", "mixed", "neutral", "negative"];
const COLOR = { positive: "var(--pos)", negative: "var(--neg)", neutral: "var(--neu)", mixed: "var(--mix)" };
const MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"];

let META = null;
const state = {
  view: "sentiment", bu: "all", channel: "all", voice: "public", preset: "90", from: null, to: null,
  compare: "prev", cfrom: null, cto: null, product: "", open: ["mahindra"], selected: null,
  feedQ: "", feedPage: 1,
};

/* ---------------- state persistence (FR-05, FR-14, §9.3) ---------------- */
function save() {
  const { feedPage, ...rest } = state;
  sessionStorage.setItem("voc-state", JSON.stringify(rest));
}
function load() {
  try { Object.assign(state, JSON.parse(sessionStorage.getItem("voc-state") || "{}")); } catch (_) {}
}

/* ---------------- dates ---------------- */
const iso = (d) => d.toISOString().slice(0, 10);
function today() { return new Date(META.today + "T00:00:00Z"); }
function resolveRange() {
  const t = today();
  if (state.preset === "custom") return [state.from, state.to];
  if (state.preset === "all") return [null, null];
  if (state.preset === "ytd") return [`${t.getUTCFullYear()}-01-01`, iso(t)];
  const days = Number(state.preset);
  const f = new Date(t); f.setUTCDate(f.getUTCDate() - days + 1);
  return [iso(f), iso(t)];
}
function humanDate(s) {
  if (!s) return "";
  const [y, m, d] = s.slice(0, 10).split("-").map(Number);
  return `${d} ${MONTHS[m - 1]} ${y}`;
}
function rangeText() {
  const [f, t] = resolveRange();
  if (!f) return "All time in the available corpus";
  return `${humanDate(f)} to ${humanDate(t)}`;
}

function params(extra = {}) {
  const [f, t] = resolveRange();
  const p = new URLSearchParams({ bu: state.bu, channel: state.channel, voice: state.voice, compare: f ? state.compare : "none" });
  if (f) { p.set("date_from", f); p.set("date_to", t); }
  if (state.compare === "custom" && state.cfrom && state.cto) { p.set("cmp_from", state.cfrom); p.set("cmp_to", state.cto); }
  for (const [k, v] of Object.entries(extra)) if (v != null && v !== "") p.set(k, v);
  return p;
}
async function api(path, extra) {
  const r = await fetch(`/api/${path}?${params(extra)}`);
  if (!r.ok) throw new Error(`${path}: ${r.status}`);
  return r.json();
}

/* ---------------- filter bar ---------------- */
function initFilters() {
  $("#f-bu").innerHTML = META.business_units.map((b) => `<option value="${b.id}">${esc(b.name)}</option>`).join("");
  $("#f-channel").innerHTML = META.channels.map((c) =>
    `<option value="${c.id}" ${c.live ? "" : "disabled"}>${esc(c.name)}${c.live ? "" : " — not connected"}</option>`).join("");
  $("#f-voice").innerHTML = META.voices.map((v) => `<option value="${v.id}">${esc(v.name)}</option>`).join("");
  fillProducts();
  const bind = (id, key, after) => $(id).addEventListener("change", (e) => { state[key] = e.target.value; after && after(); refresh(); });
  bind("#f-bu", "bu", () => { state.product = ""; state.selected = null; fillProducts(); });
  // keep channel and voice compatible: News is press-only, Reddit / Team-BHP are public-only
  const voicesOf = (ch) => META.channels.find((c) => c.id === ch)?.voices || ["public", "press"];
  bind("#f-channel", "channel", () => {
    const vs = voicesOf(state.channel);
    if (state.channel !== "all" && state.voice !== "all" && !vs.includes(state.voice)) state.voice = vs[0];
  });
  bind("#f-voice", "voice", () => {
    if (state.channel !== "all" && state.voice !== "all" && !voicesOf(state.channel).includes(state.voice)) state.channel = "all";
  });
  bind("#f-preset", "preset", () => {
    if (state.preset === "custom" && !state.from) { [state.from, state.to] = resolveRangeFor("90"); }
  });
  bind("#f-from", "from"); bind("#f-to", "to");
  bind("#f-compare", "compare"); bind("#f-cfrom", "cfrom"); bind("#f-cto", "cto");
  bind("#f-product", "product", () => { state.selected = state.product || null; });
  $("#clear").addEventListener("click", () => {
    Object.assign(state, { bu: "all", channel: "all", voice: "public", preset: "90", compare: "prev", product: "", selected: null, feedQ: "" });
    $("#feed-q").value = ""; fillProducts(); refresh();
  });
}
function voiceName() { return META.voices.find((v) => v.id === state.voice)?.name || "All voices"; }
function voiceNote() {
  if (state.voice === "public") return "Showing the public voice only (owners, viewers, forum members); publishers' articles and YouTubers' own videos are excluded — change Voice to include them. ";
  if (state.voice === "press") return "Showing press &amp; creators only (publishers' articles, YouTubers' own videos), not the public. ";
  return "Public voice and press &amp; creators are counted together. ";
}
function resolveRangeFor(preset) { const p = state.preset; state.preset = preset; const r = resolveRange(); state.preset = p; return r; }
function fillProducts() {
  const ps = META.products.filter((p) => state.bu === "all" || p.business_unit === state.bu);
  $("#f-product").innerHTML = `<option value="">All products</option>` +
    ps.map((p) => `<option value="${p.id}">${p.parent ? "— " : ""}${esc(p.name)}</option>`).join("");
}
function syncFilterUI() {
  $("#f-bu").value = state.bu; $("#f-channel").value = state.channel; $("#f-preset").value = state.preset;
  if (!META.voices.some((v) => v.id === state.voice)) state.voice = "public";
  $("#f-voice").value = state.voice;
  $("#f-compare").value = state.compare; $("#f-product").value = state.product || "";
  $("#custom-range").hidden = state.preset !== "custom";
  $("#cmp-range").hidden = state.compare !== "custom";
  if (state.preset === "custom") { $("#f-from").value = state.from || ""; $("#f-to").value = state.to || ""; }
  $("#f-cfrom").value = state.cfrom || ""; $("#f-cto").value = state.cto || "";
  $("#f-compare").disabled = state.preset === "all";
  $("#range-text").textContent = rangeText();
  const ch = META.channels.find((c) => c.id === state.channel)?.name;
  const bu = META.business_units.find((b) => b.id === state.bu)?.name;
  const cmpLbl = $("#f-compare").selectedOptions[0]?.textContent;
  $("#print-meta").innerHTML = `
    <div><b>Company</b>${esc(META.company.name)}</div>
    <div><b>View</b>${state.view === "sentiment" ? "Sentiment Analysis" : "Social Pulse"}</div>
    <div><b>Business unit</b>${esc(bu)}</div>
    <div><b>Channel</b>${esc(ch)}</div>
    <div><b>Voice</b>${esc(voiceName())}</div>
    <div><b>Date range</b>${esc(rangeText())}</div>
    <div><b>Comparison</b>${state.preset === "all" ? "None (all time)" : esc(cmpLbl)}</div>
    <div><b>Mentions</b><span id="pm-count">—</span></div>
    <div><b>Printed on</b>${humanDate(new Date().toISOString())}</div>
    <div><b>Data</b>${META.corpus.sample ? "Includes SAMPLE (synthetic) data" : "Public mentions"}</div>`;
}

/* ---------------- shell ---------------- */
function initShell() {
  document.querySelectorAll(".tabs button").forEach((b) => b.addEventListener("click", () => { state.view = b.dataset.view; refresh(); }));
  const theme = localStorage.getItem("voc-theme") || "light";
  document.documentElement.dataset.theme = theme;
  $("#theme").addEventListener("click", () => {
    const t = document.documentElement.dataset.theme === "dark" ? "light" : "dark";
    document.documentElement.dataset.theme = t; localStorage.setItem("voc-theme", t);
  });
  $("#print").addEventListener("click", () => window.print());
  $("#drawer-close").addEventListener("click", closeDrawer);
  $("#scrim").addEventListener("click", closeDrawer);
  document.addEventListener("keydown", (e) => { if (e.key === "Escape") closeDrawer(); });
  let t;
  $("#feed-q").addEventListener("input", (e) => {
    clearTimeout(t); t = setTimeout(() => { state.feedQ = e.target.value.trim(); state.feedPage = 1; renderFeed(); }, 250);
  });
  $("#sample-banner").hidden = !META.corpus.sample;
  showLastIngest();
  $("#ingest-btn").addEventListener("click", startIngest);
  pollIngest(true); // pick up a run already in progress (page reload, or one started from the terminal)
}

function showLastIngest() {
  const last = Object.values(META.last_ingest).map((r) => r.finished_at).sort().pop();
  const el = $("#ingest");
  el.classList.remove("busy");
  el.textContent = last ? `Last ingest ${humanDate(last)} ${last.slice(11, 16)} UTC` : "No ingest yet";
}

/* ---------------- Refresh data (ingestion) ---------------- */
const CH_LABEL = { youtube: "YouTube", reddit: "Reddit", news: "News", teambhp: "Team-BHP" };
let ingestTimer = null;
let ingestSeenRunning = false;

async function startIngest() {
  const btn = $("#ingest-btn");
  btn.disabled = true;
  try {
    const r = await fetch("/api/ingest", { method: "POST" });
    const body = await r.json();
    if (!r.ok) { toast(body.detail || `Could not start (${r.status})`, true); btn.disabled = false; pollIngest(true); return; }
    const live = body.channels.filter((c) => c !== "teambhp").map((c) => CH_LABEL[c] || c).join(", ");
    const parts = [live && `${live}, last ${body.days} day${body.days === 1 ? "" : "s"}`,
      body.channels.includes("teambhp") && "new Team-BHP files"].filter(Boolean);
    setIngestText(`Starting: ${parts.join(" + ")}…`, true);
    ingestSeenRunning = true;
    pollIngest();
  } catch (e) {
    toast(`Could not start: ${e.message}`, true); btn.disabled = false;
  }
}

function setIngestText(text, busy) {
  const el = $("#ingest");
  el.textContent = text;
  el.classList.toggle("busy", busy);
}

async function pollIngest(initial = false) {
  clearTimeout(ingestTimer);
  let s;
  try { s = await fetch("/api/ingest").then((r) => r.json()); } catch (_) { ingestTimer = setTimeout(pollIngest, 4000); return; }
  const btn = $("#ingest-btn");
  const skipped = Object.entries(s.readiness).filter(([, r]) => !r.ready).map(([c, r]) => `${CH_LABEL[c] || c} (${r.reason})`);
  const ready = Object.entries(s.readiness).filter(([c, r]) => r.ready && c !== "teambhp").map(([c]) => CH_LABEL[c] || c);
  btn.title = `Collect ${ready.join(", ")}${s.next_days ? ` for the last ${s.next_days} day(s)` : ""}` +
    (s.readiness.teambhp?.ready ? ", read Team-BHP files added or changed since the last refresh," : "") +
    " and score new mentions." + (skipped.length ? `\nSkipped — ${skipped.join("; ")}` : "");
  if (s.running) {
    ingestSeenRunning = true;
    btn.disabled = true;
    setIngestText(s.external ? "Ingestion running from the command line…" : (s.progress?.detail || "Starting…"), true);
    ingestTimer = setTimeout(pollIngest, 2000);
    return;
  }
  btn.disabled = false;
  if (ingestSeenRunning && !initial) {
    ingestSeenRunning = false;
    await finishIngest(s);
  } else {
    showLastIngest();
  }
}

async function finishIngest(s) {
  META = await fetch("/api/meta").then((r) => r.json());
  showLastIngest();
  $("#sample-banner").hidden = !META.corpus.sample;
  const p = s.progress;
  if (!p) { toast("Ingestion finished."); refresh(); return; }
  const parts = Object.entries(p.channels).map(([c, r]) =>
    r.error ? `${CH_LABEL[c] || c}: failed` : `${CH_LABEL[c] || c} +${fmtN(r.new)} new`);
  const scored = p.scored != null ? ` · ${fmtN(p.scored)} scored` : "";
  const failed = s.exit_code && s.exit_code !== 0;
  const msg = (failed && !parts.length)
    ? `Ingestion stopped: ${p.errors[0] || `exit code ${s.exit_code}`}`
    : `Data refreshed — ${parts.join(", ") || "no new mentions"}${scored}.` +
      (p.errors.length ? ` Problems: ${p.errors.join(" | ")}` : "");
  toast(msg, failed || p.errors.length > 0);
  refresh();
}

function toast(msg, isError = false) {
  document.querySelectorAll(".toast").forEach((t) => t.remove());
  const t = document.createElement("div");
  t.className = `toast${isError ? " err" : ""}`;
  t.setAttribute("role", "status");
  t.innerHTML = `<button aria-label="Dismiss">✕</button>${esc(msg)}`;
  t.querySelector("button").onclick = () => t.remove();
  document.body.appendChild(t);
  if (!isError) setTimeout(() => t.remove(), 12000);
}

async function refresh() {
  save(); syncFilterUI();
  document.querySelectorAll(".tabs button").forEach((b) => b.setAttribute("aria-selected", String(b.dataset.view === state.view)));
  $("#view-sentiment").hidden = state.view !== "sentiment";
  $("#view-pulse").hidden = state.view !== "pulse";
  $("#view-title").textContent = state.view === "sentiment" ? "Sentiment Analysis" : "Social Pulse";
  try {
    if (state.view === "sentiment") await renderSentiment(); else await renderPulse();
  } catch (e) { console.error(e); }
}

/* ---------------- movement ---------------- */
function move(v, goodWhenUp) {
  if (v == null) return `<span class="mv na" title="No comparison available">—</span>`;
  if (Math.abs(v) < 0.05) return `<span class="mv flat">0.0 pp</span>`;
  const up = v > 0;
  const cls = up ? (goodWhenUp ? "up-good" : "up-bad") : (goodWhenUp ? "down-bad" : "down-good");
  return `<span class="mv ${cls}">${up ? "▲" : "▼"} ${Math.abs(v).toFixed(1)} pp</span>`;
}

/* ================= Sentiment Analysis ================= */
async function renderSentiment() {
  const data = await api("tree");
  const tb = $("#tree tbody");
  const rows = [];
  const walk = (n, depth) => {
    rows.push(rowHTML(n, depth));
    if (state.open.includes(n.id)) n.children.forEach((c) => walk(c, depth + 1));
  };
  walk(data.root, 0);
  tb.innerHTML = rows.join("");
  $("#pm-count") && ($("#pm-count").textContent = fmtN(data.root.mentions));
  const cw = data.compare_window;
  $("#tree-note").innerHTML = voiceNote() +
    `Shares use unique mentions and overall sentiment; mentions below ${Math.round(META.confidence_floor * 100)}% confidence are held out of share. ` +
    `The Mahindra row counts every mention once (including ${fmtN(data.root.brand_only ?? 0)} brand-only), so it is not the sum of the model rows. ` +
    `Reasons use aspect sentiment. ` + (cw ? `Movement compares with ${humanDate(cw[0])} – ${humanDate(cw[1])}.` : `No comparison window.`);
  tb.onclick = onTreeClick;
  if (state.selected) await renderCard(state.selected); else { $("#insight").hidden = true; $("#view-sentiment").classList.remove("with-card"); }
}

function rowHTML(n, depth) {
  const hasKids = n.children && n.children.length;
  const open = state.open.includes(n.id);
  const chips = (list, cls, s) => list.length
    ? `<div class="chips">${list.map((r) => `<button class="chip ${cls}" data-ev="aspect" data-node="${n.id}" data-aspect="${r.aspect}" data-as="${s}" title="Open the ${r.count} mentions">${esc(r.label)}<b>${r.count}</b></button>`).join("")}</div>`
    : `<span class="empty">—</span>`;
  const empty = !n.mentions;
  return `<tr class="lvl-${n.level} ${state.selected === n.id ? "sel" : ""}" data-id="${n.id}">
    <td><div class="node" style="padding-left:${depth * 1.3}rem">
      ${hasKids ? `<button class="tw" data-tw="${n.id}" aria-expanded="${open}" aria-label="${open ? "Collapse" : "Expand"} ${esc(n.name)}">${open ? "▾" : "▸"}</button>` : `<span style="width:1.4rem"></span>`}
      <button class="nm" data-open="${n.id}">${esc(n.name)}</button>
      ${n.level === "variant" ? `<span class="lvl">variant</span>` : ""}
    </div></td>
    <td class="num">${fmtN(n.mentions)}</td>
    <td class="num">${empty ? "—" : `<button class="share pos" data-ev="sent" data-node="${n.id}" data-s="positive">${fmtPct(n.positive)}</button>`}${empty ? "" : move(n.positive_move, true)}</td>
    <td class="num">${empty ? "—" : `<button class="share neg" data-ev="sent" data-node="${n.id}" data-s="negative">${fmtPct(n.negative)}</button>`}${empty ? "" : move(n.negative_move, false)}</td>
    <td>${chips(n.top_positive, "pos", "positive")}</td>
    <td>${chips(n.top_negative, "neg", "negative")}</td>
  </tr>`;
}

function onTreeClick(e) {
  const b = e.target.closest("button"); if (!b) return;
  if (b.dataset.tw) {
    const id = b.dataset.tw;
    state.open = state.open.includes(id) ? state.open.filter((x) => x !== id) : [...state.open, id];
    refresh();
  } else if (b.dataset.open) {
    state.selected = b.dataset.open;
    state.product = b.dataset.open === META.company.id ? "" : b.dataset.open; // model on tree = product on pulse (§9.3)
    refresh();
  } else if (b.dataset.ev) evidenceFromButton(b);
}

async function renderCard(id) {
  const c = await api(`node/${id}`);
  const el = $("#insight");
  $("#view-sentiment").classList.add("with-card");
  el.hidden = false;
  const empty = !c.mentions;
  const resid = empty ? null : Math.max(0, 100 - (c.positive || 0) - (c.negative || 0));
  const list = (items, s) => items.length
    ? `<ul class="rlist">${items.map((r) => `<li><button data-ev="aspect" data-node="${id}" data-aspect="${r.aspect}" data-as="${s}"><span>${esc(r.label)}</span><span class="cnt">${fmtN(r.count)}</span></button></li>`).join("")}</ul>`
    : `<p class="empty">None in this filter.</p>`;
  el.innerHTML = `
    <div class="head">
      <div class="ident"><div class="wm">${esc(c.name.toUpperCase())}</div><div class="type">${esc(c.type_label)} · ${fmtN(c.mentions)} mentions${c.low_confidence ? ` · ${fmtN(c.low_confidence)} low-confidence held out` : ""}</div></div>
      <button class="icon-btn no-print" id="card-close" aria-label="Close card">✕</button>
    </div>
    ${empty ? `<p class="empty" style="margin-top:1rem">No mentions for ${esc(c.name)} in this filter. Nothing to score — no split is shown.</p>` : `
    <div class="shares">
      <div><div class="meta">Positive share</div><div class="big pos">${fmtPct(c.positive)}</div>${move(c.positive_move, true)}</div>
      <div><div class="meta">Negative share</div><div class="big neg">${fmtPct(c.negative)}</div>${move(c.negative_move, false)}</div>
    </div>
    ${stackbar(c.counts)}
    <div class="legend">${SENT.map((s) => `<span><i style="background:${COLOR[s]}"></i>${s[0].toUpperCase() + s.slice(1)} ${fmtN(c.counts[s])}</span>`).join("")}</div>
    <p class="meta">Neutral + mixed residual: ${fmtPct(resid)} — positive and negative need not add to 100.</p>
    <h3 style="margin:1rem 0 0;font-size:.95rem">Detailed insight</h3>
    <div class="cols">
      <div><h3 class="pos">Strengths</h3>${list(c.strengths, "positive")}</div>
      <div><h3 class="neg">Areas to improve</h3>${list(c.improve, "negative")}</div>
    </div>
    <p class="no-print" style="margin-top:1rem"><button class="btn ghost" id="to-pulse">Open ${esc(c.name)} in Social Pulse →</button></p>`}`;
  el.onclick = (e) => {
    const b = e.target.closest("button"); if (!b) return;
    if (b.id === "card-close") { state.selected = null; refresh(); }
    else if (b.id === "to-pulse") { state.view = "pulse"; refresh(); }
    else if (b.dataset.ev) evidenceFromButton(b);
  };
}

function stackbar(counts) {
  const tot = SENT.reduce((a, s) => a + (counts[s] || 0), 0);
  if (!tot) return `<div class="stackbar"></div>`;
  return `<div class="stackbar" role="img" aria-label="${SENT.map((s) => `${s} ${counts[s]}`).join(", ")}">${SENT.map((s) => `<span style="width:${(100 * (counts[s] || 0)) / tot}%;background:${COLOR[s]}" title="${s} ${counts[s]}"></span>`).join("")}</div>`;
}

/* ================= Social Pulse ================= */
async function renderPulse() {
  const extra = { product: state.product };
  const d = await api("pulse", extra);
  const k = d.kpis;
  $("#pm-count") && ($("#pm-count").textContent = fmtN(k.mentions));
  $("#kpis").innerHTML = [
    ["Unique mentions", fmtN(k.mentions), "", `${fmtN(k.aspect_mentions)} aspect mentions`],
    ["Pulse score", k.pulse ?? "—", "", "0–100, 50 = balanced"],
    ["Positive share", fmtPct(k.positive), "pos", "of mentions in share"],
    ["Negative share", fmtPct(k.negative), "neg", `neutral ${fmtPct(k.neutral)} · mixed ${fmtPct(k.mixed)}`],
    ["Avg. confidence", k.avg_confidence == null ? "—" : `${Math.round(k.avg_confidence * 100)}%`, "", `${fmtN(k.low_confidence)} held out as low-confidence`],
  ].map(([l, v, c, f]) => `<div class="kpi card-surface"><div class="lbl">${l}</div><div class="val ${c}">${v}</div><div class="foot">${f}</div></div>`).join("");

  $("#ch-volume").innerHTML = volumeChart(d.volume, d.bucket);
  $("#ch-mix").innerHTML = `${stackbar(d.sentiment_mix)}<div class="legend" style="margin-top:.6rem">${SENT.map((s) => `<span><i style="background:${COLOR[s]}"></i>${s} <b>${fmtN(d.sentiment_mix[s])}</b></span>`).join("")}</div>` +
    SENT.map((s) => hbar(s[0].toUpperCase() + s.slice(1), d.sentiment_mix[s], k.mentions, COLOR[s], `data-ev="sent" data-s="${s}"`)).join("");
  const maxC = Math.max(1, ...d.by_channel.map((c) => c.total));
  $("#ch-channel").innerHTML = d.by_channel.length ? d.by_channel.map((c) => hbar(c.label, c.total, maxC)).join("") : `<p class="empty">No mentions.</p>`;
  $("#ch-sbc").innerHTML = d.by_channel.length ? d.by_channel.map((c) =>
    `<div class="hbar"><span class="nm">${esc(c.label)}</span>${stackbar(c)}<span class="n">${fmtN(c.total)}</span></div>`).join("") : `<p class="empty">No mentions.</p>`;
  const maxP = Math.max(1, ...d.by_product.map((p) => p.total));
  $("#ch-product").innerHTML = d.by_product.length ? d.by_product.slice(0, 12).map((p) => hbar(p.name, p.total, maxP)).join("") : `<p class="empty">No mentions.</p>`;

  renderAspects(d.aspects);
  $("#quotes").innerHTML = quote(d.strongest_positive, "Strongest positive", "") + quote(d.loudest_negative, "Loudest negative", "neg");
  $("#ch-voice").innerHTML = state.voice === "all" && d.by_voice.length > 1
    ? `<h3 class="sub-h">Public voice vs press &amp; creators</h3>` + d.by_voice.map((v) =>
      `<div class="hbar"><span class="nm">${esc(v.label)}</span>${stackbar(v)}<span class="n">${fmtN(v.total)}</span></div>`).join("") +
      `<p class="meta">Each bar is that voice's own sentiment mix.</p>`
    : "";
  $("#ch-mix").onclick = (e) => { const b = e.target.closest("[data-ev]"); if (b) evidenceFromButton(b); };
  state.feedPage = 1;
  await renderFeed();
}

function hbar(label, n, max, color, attrs = "") {
  const w = max ? (100 * (n || 0)) / max : 0;
  return `<div class="hbar" ${attrs} ${attrs ? 'style="cursor:pointer"' : ""}><span class="nm" title="${esc(label)}">${esc(label)}</span><span class="track"><span class="fill" style="width:${w}%;${color ? `background:${color};opacity:1` : ""}"></span></span><span class="n">${fmtN(n)}</span></div>`;
}

function volumeChart(series, bucket) {
  if (!series.length) return `<p class="empty">No mentions in range.</p>`;
  const W = 640, H = 220, L = 34, B = 26, T = 8;
  const max = Math.max(1, ...series.map((s) => s.total));
  const bw = (W - L) / series.length;
  const y = (v) => T + (H - T - B) * (1 - v / max);
  let bars = "";
  series.forEach((s, i) => {
    let base = 0;
    for (const k of ["negative", "mixed", "neutral", "positive"]) {
      const v = s[k]; if (!v) continue;
      const y0 = y(base + v), h = y(base) - y0;
      bars += `<rect x="${L + i * bw + 0.5}" y="${y0}" width="${Math.max(1, bw - 1)}" height="${h}" fill="${COLOR[k]}"><title>${s.bucket}: ${k} ${v}</title></rect>`;
      base += v;
    }
  });
  const ticks = [0, Math.round(max / 2), max].map((v) => `<text x="${L - 4}" y="${y(v) + 4}" text-anchor="end">${v}</text><line x1="${L}" x2="${W}" y1="${y(v)}" y2="${y(v)}" stroke="var(--line)"/>`).join("");
  const step = Math.ceil(series.length / 8);
  const labels = series.map((s, i) => i % step ? "" : `<text x="${L + i * bw + bw / 2}" y="${H - 8}" text-anchor="middle">${bucket === "month" ? s.bucket : s.bucket.slice(5)}</text>`).join("");
  return `<svg viewBox="0 0 ${W} ${H}" width="100%" role="img" aria-label="Mention volume by ${bucket}, stacked by sentiment">${ticks}${bars}${labels}</svg>
    <div class="legend">${SENT.map((s) => `<span><i style="background:${COLOR[s]}"></i>${s}</span>`).join("")}<span>Bucketed by ${bucket}; empty ${bucket}s stay on the axis.</span></div>`;
}

let aspectSort = { key: "mentions", dir: -1 };
let lastAspects = [];
function renderAspects(rows) {
  lastAspects = rows;
  const sorted = [...rows].sort((a, b) => (a[aspectSort.key] > b[aspectSort.key] ? 1 : -1) * aspectSort.dir);
  const h = (k, l) => `<th data-k="${k}" aria-sort="${aspectSort.key === k ? (aspectSort.dir > 0 ? "ascending" : "descending") : "none"}">${l}${aspectSort.key === k ? (aspectSort.dir > 0 ? " ▲" : " ▼") : ""}</th>`;
  $("#aspects").innerHTML = `<thead><tr>${h("label", "Aspect")}${h("family", "Family")}${h("mentions", "Aspect mentions")}<th>Mix</th>${h("avg_score", "Avg. score")}</tr></thead><tbody>` +
    (sorted.length ? sorted.map((a) => `<tr class="click" data-aspect="${a.aspect}"><td>${esc(a.label)}</td><td>${esc(a.family)}</td><td>${fmtN(a.mentions)}</td><td>${stackbar(a)}</td><td>${a.avg_score > 0 ? "+" : ""}${a.avg_score.toFixed(2)}</td></tr>`).join("")
      : `<tr><td colspan="5" class="empty">No aspects in this filter.</td></tr>`) + "</tbody>";
  $("#aspects").onclick = (e) => {
    const th = e.target.closest("th[data-k]");
    if (th) { aspectSort = { key: th.dataset.k, dir: aspectSort.key === th.dataset.k ? -aspectSort.dir : (th.dataset.k === "label" || th.dataset.k === "family" ? 1 : -1) }; renderAspects(lastAspects); return; }
    const tr = e.target.closest("tr[data-aspect]");
    if (tr) openEvidence({ aspect: tr.dataset.aspect, product: state.product }, `Aspect: ${tr.cells[0].textContent}`);
  };
}

function quote(m, title, cls) {
  if (!m) return `<div class="card-surface quote ${cls}"><h2>${title}</h2><p class="empty">None in this filter.</p></div>`;
  return `<div class="card-surface quote ${cls}"><h2>${title}</h2><blockquote>“${esc(m.text)}”</blockquote>${mentionMeta(m)}</div>`;
}

function mentionMeta(m) {
  const date = m.undated ? `<span class="badge warn" title="Source gave no publish time; dated to collection time">undated</span>` : humanDate(m.published_at);
  const link = m.url ? ` · <a href="${esc(m.url)}" target="_blank" rel="noopener">source ↗</a>` : "";
  return `<div class="meta">${esc(m.author || "unknown")} · ${esc(m.channel_label)} · ${date} · ${esc(m.products.join(", "))}${link}</div>`;
}

function readBadge(m) {
  const creator = m.voice === "press" && m.channel !== "news" ? `<span class="badge ch" title="The creator's own video, not a viewer comment">creator video</span>` : "";
  if (m.read === "full") return creator + `<span class="badge read" title="Sentiment was scored on the whole article / post; only an excerpt is shown here">full text read</span>`;
  if (m.read === "headline") return creator + `<span class="badge thin" title="Only the headline and snippet were available to score (Google News link, or the publisher blocks automated readers)">headline only</span>`;
  return creator;
}

function mentionHTML(m) {
  return `<div class="mention">
    <div class="top">
      <span class="badge ch">${esc(m.channel_label)}</span>
      <span class="badge ${m.sentiment}">${m.sentiment}</span>
      ${m.low_confidence ? `<span class="badge warn" title="Below confidence floor; not in share maths">low confidence ${Math.round((m.confidence || 0) * 100)}%</span>` : `<span title="Model confidence">${Math.round((m.confidence || 0) * 100)}%</span>`}
      ${m.is_sample ? `<span class="badge sample">sample</span>` : ""}
      ${m.undated ? `<span class="badge warn">undated</span>` : `<span>${humanDate(m.published_at)}</span>`}
      <span>· ${esc(m.author || "unknown")}</span>
      <span>· ${esc(m.products.join(", "))}</span>
      ${m.lang === "hi" ? `<span class="badge ch">हिंदी</span>` : ""}
      ${readBadge(m)}
    </div>
    ${m.title || m.context ? `<div class="ctx">${esc(m.title || "on: " + m.context)}</div>` : ""}
    <div class="text">${esc(m.text)}</div>
    <div class="achips">${m.aspects.map((a) => `<span class="achip ${a.sentiment}" title="${a.sentiment}, score ${a.score?.toFixed(2)}">${esc(a.label)} ${a.score > 0 ? "+" : ""}${(a.score ?? 0).toFixed(1)}</span>`).join("")}
      ${m.url ? `<a class="meta" href="${esc(m.url)}" target="_blank" rel="noopener">source ↗</a>` : ""}</div>
  </div>`;
}

async function renderFeed() {
  const d = await api("mentions", { product: state.product, q: state.feedQ, page: state.feedPage, size: 20 });
  $("#feed").innerHTML = d.items.length ? d.items.map(mentionHTML).join("") : `<p class="empty">No mentions.</p>`;
  $("#feed-note").textContent = state.feedQ
    ? `Feed narrowed by search to ${fmtN(d.total)} of ${fmtN(d.total_before_search)} mentions. KPIs and charts above are not affected by search.`
    : `${fmtN(d.total)} mentions, newest first.`;
  pager($("#feed-pager"), d, (p) => { state.feedPage = p; renderFeed(); });
}

function pager(el, d, go) {
  const pages = Math.max(1, Math.ceil(d.total / d.size));
  el.innerHTML = `<button ${d.page <= 1 ? "disabled" : ""} data-p="${d.page - 1}">‹ Prev</button><span>Page ${d.page} of ${pages}</span><button ${d.page >= pages ? "disabled" : ""} data-p="${d.page + 1}">Next ›</button>`;
  el.onclick = (e) => { const b = e.target.closest("button[data-p]"); if (b && !b.disabled) go(Number(b.dataset.p)); };
}

/* ================= Evidence drawer (FR-30) ================= */
let evidence = null;
function evidenceFromButton(b) {
  const node = b.dataset.node || null;
  const nodeName = node ? (node === META.company.id ? META.company.name : META.products.find((p) => p.id === node)?.name) : null;
  if (b.dataset.ev === "sent") {
    const extra = node ? { node } : { product: state.product };
    openEvidence({ ...extra, sentiment: b.dataset.s }, `${b.dataset.s[0].toUpperCase() + b.dataset.s.slice(1)} mentions${nodeName ? " · " + nodeName : ""}`);
  } else {
    const label = b.querySelector("span")?.textContent || b.childNodes[0].textContent;
    openEvidence({ node, aspect: b.dataset.aspect, aspect_sentiment: b.dataset.as },
      `${label} (${b.dataset.as})${nodeName ? " · " + nodeName : ""}`);
  }
}
async function openEvidence(cut, title) {
  evidence = { cut, title, page: 1 };
  $("#drawer").classList.add("open"); $("#drawer").setAttribute("aria-hidden", "false"); $("#scrim").hidden = false;
  await loadEvidence();
}
async function loadEvidence() {
  const d = await api("mentions", { ...evidence.cut, page: evidence.page, size: 25 });
  $("#drawer-title").textContent = evidence.title;
  $("#drawer-sub").textContent = `${fmtN(d.total)} mentions · ${rangeText()} · ${META.channels.find((c) => c.id === state.channel)?.name} · ${voiceName()}`;
  $("#drawer-body").innerHTML = d.items.length ? d.items.map(mentionHTML).join("") : `<p class="empty">No mentions.</p>`;
  pager($("#drawer-pager"), d, (p) => { evidence.page = p; loadEvidence(); });
}
function closeDrawer() {
  $("#drawer").classList.remove("open"); $("#drawer").setAttribute("aria-hidden", "true"); $("#scrim").hidden = true;
}

/* ================= boot ================= */
(async function boot() {
  META = await fetch("/api/meta").then((r) => r.json());
  load();
  initShell(); initFilters();
  refresh();
})();
