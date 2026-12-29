"use strict";
const $ = (id) => document.getElementById(id);
const nf = new Intl.NumberFormat("en");
const songs = (n) => `${nf.format(n)} ${n === 1 ? "song" : "songs"}`;

let state = null;
let collections = [];
let missing = [];
let kind = "all";
const open = new Set();

/** h("li", {class: "x"}, "text", child): text is always added as text, never as HTML. */
function h(tag, attrs, ...children) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else if (v !== null && v !== undefined && v !== false) el.setAttribute(k, v === true ? "" : v);
  }
  el.append(...children.filter((c) => c !== null && c !== undefined));
  return el;
}

async function api(path, body) {
  const options = body === undefined ? {} : {
    method: "POST", headers: { "Content-Type": "application/json", "X-Music-Sync": "1" }, body: JSON.stringify(body),
  };
  let r;
  try {
    r = await fetch(path, options);
  } catch {
    $("offline").hidden = false;
    throw new Error("music-sync isn't running.");
  }
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(data.error || `Something went wrong (${r.status}).`);
  return data;
}

function trouble(message, ...actions) {
  $("trouble").replaceChildren(message, ...actions);
  $("trouble").hidden = !message;
}

async function act(path, body) {
  try {
    await api(path, body === undefined ? {} : body);
    trouble("");
    await refresh();
  } catch (e) {
    trouble(e.message);
  }
}

/* ---------- pages ---------- */

const PAGES = ["library", "missing", "removed", "settings"];
function page() {
  const p = location.hash.slice(1);
  return PAGES.includes(p) ? p : "library";
}

async function show() {
  const current = page();
  for (const p of PAGES) $(`page-${p}`).hidden = p !== current;
  for (const a of document.querySelectorAll("nav a")) {
    if (a.dataset.page === current) a.setAttribute("aria-current", "page");
    else a.removeAttribute("aria-current");
  }
  trouble("");
  try {
    await refresh();
    if (current === "settings") await loadSettings();
  } catch (e) {
    trouble(e.message);
  }
}

async function refresh() {
  state = await api("/api/state");
  $("n-missing").textContent = state.missing ? nf.format(state.missing) : "";
  $("n-removed").textContent = state.removed ? nf.format(state.removed) : "";
  const current = page();
  if (current === "library") {
    collections = await api("/api/collections");
    drawLibrary();
  } else if (current === "missing") {
    missing = await api("/api/missing");
    drawMissing();
  } else if (current === "removed") {
    const list = await api("/api/removed");
    $("removed-list").replaceChildren(...list.map((s) => songRow(s, s.path)));
    if (!list.length) $("removed-list").append(h("li", { class: "empty" }, "Everything you have is still on Spotify."));
  }
  drawActivity(state.activity);
}

/* ---------- library ---------- */

function drawLibrary() {
  const steps = [
    [state.library.dir, "Choose your music folder"],
    [state.spotify.app && state.spotify.signed_in, "Connect Spotify"],
    [state.can_download ?? state.soulseek.account, "Add your Soulseek account, or switch on YouTube"],
  ];
  const ready = steps.every(([ok]) => ok);
  $("setup").hidden = ready;
  if (!ready) {
    $("setup").replaceChildren(
      h("h2", null, "Set up music-sync"),
      h("ol", { class: "steps" }, ...steps.map(([ok, text]) => ok
        ? h("li", { class: "ok" }, `${text}: done`)
        : h("li", null, h("a", { href: "#settings" }, text)))));
  }
  const checked = Boolean(state.last_check);
  $("overview").hidden = !ready && !checked;
  $("list").hidden = !checked;
  $("have").textContent = checked ? nf.format(state.have) : "Ready";
  $("of").textContent = checked ? `of ${songs(state.total)} on your Spotify` : "to read your Spotify library";
  $("checked").textContent = checked
    ? `Spotify checked ${new Date(state.last_check).toLocaleString([], { dateStyle: "medium", timeStyle: "short" })}` : "";
  document.querySelector(".legend").hidden = $("shelf").hidden = !checked;
  const { ready_bytes: needs, library: { free_bytes: free } } = state;
  $("space").hidden = !checked || !needs;
  if (needs) {
    $("space").textContent = `The new songs need up to ${size(needs)}.`
      + (free == null ? "" : ` ${size(free)} is free${free < needs ? ", so they may not all fit. Untick some playlists, or make room first." : "."}`);
  }

  $("connect").hidden = true;
  if (state.library.connectable) {
    $("connect").replaceChildren(
      h("div", null, h("h2", null, "Connect your music folder to start downloading"),
        h("p", null, `Your songs are in ${state.library.dir}. Connecting adds one small marker file there, so music-sync can tell when the drive isn't plugged in.`)),
      h("button", { type: "button", class: "primary", onclick: () => act("/api/settings", { library_dir: state.library.dir }) }, "Connect folder"));
    $("connect").hidden = false;
  } else if (!state.library.ok && state.library.dir) {
    trouble(state.library.problem);
  }
  drawShelf();
  drawCollections();
}

function size(bytes) {
  const gb = bytes / 1e9;
  return gb < 1 ? `${Math.max(1, Math.round(bytes / 1e6))} MB` : `${nf.format(gb < 10 ? Math.round(gb * 10) / 10 : Math.round(gb))} GB`;
}

function drawShelf() {
  $("shelf").replaceChildren(...collections.filter((c) => c.total).map((c) => {
    const spine = h("div", {
      class: `spine${c.selected ? "" : " off"}`, title: `${c.name}: ${nf.format(c.have)} of ${songs(c.total)}`,
      onclick: () => reveal(c.id),
    }, h("i", { class: "new" }), h("i", { class: "have" }));
    // the square root keeps a single next to a 1,300-song playlist visible
    spine.style.flexGrow = Math.sqrt(c.total);
    spine.style.height = `${62 + (hash(c.id) % 39)}%`;
    spine.children[0].style.height = `${(c.new / c.total) * 100}%`;
    spine.children[1].style.height = `${(c.have / c.total) * 100}%`;
    return spine;
  }));
}

function hash(text) {
  let n = 0;
  for (const ch of text) n = (n * 31 + ch.codePointAt(0)) >>> 0;
  return n;
}

function reveal(id) {
  kind = "all";
  $("search").value = "";
  open.add(id);
  drawCollections();
  document.querySelector(`[data-id="${CSS.escape(id)}"]`).scrollIntoView({ block: "center" });
}

const KIND_NAME = { liked: "Liked songs", playlist: "Playlist", album: "Album" };

function drawCollections() {
  for (const b of document.querySelectorAll(".switch button")) b.setAttribute("aria-pressed", String(b.dataset.kind === kind));
  const words = $("search").value.trim().toLowerCase();
  const shown = collections.filter((c) => c.name.toLowerCase().includes(words)
    && (kind === "all" || (kind === "new" ? c.new > 0 : c.kind === kind || (kind === "playlist" && c.kind === "liked"))));
  const focused = document.activeElement?.closest?.("[data-id]")?.dataset.id;
  const focusedClass = document.activeElement?.className;
  $("collections").replaceChildren(...shown.map(collectionRow));
  if (!shown.length) $("collections").append(h("li", { class: "empty" }, "Nothing here matches."));
  if (focused) document.querySelector(`[data-id="${CSS.escape(focused)}"] .${focusedClass || "tick"}`)?.focus();
}

function collectionRow(c) {
  const numbers = h("div", { class: "numbers" }, `${nf.format(c.have)} of ${nf.format(c.total)}`);
  if (c.new) numbers.append(", ", h("em", null, `${nf.format(c.new)} new`));
  if (c.missing) numbers.append(`, ${nf.format(c.missing)} missing`);
  const meter = h("div", { class: "meter", "aria-hidden": "true" }, h("i", { class: "have" }), h("i", { class: "new" }));
  meter.children[0].style.width = `${c.total ? (c.have / c.total) * 100 : 0}%`;
  meter.children[1].style.width = `${c.total ? (c.new / c.total) * 100 : 0}%`;
  const inside = h("ul", { class: "songs inside", hidden: !open.has(c.id) });
  const toggle = h("button", { type: "button", class: "open", "aria-expanded": String(open.has(c.id)) },
    c.name, h("small", null, KIND_NAME[c.kind] || ""));
  toggle.addEventListener("click", () => {
    if (open.has(c.id)) open.delete(c.id); else open.add(c.id);
    inside.hidden = !open.has(c.id);
    toggle.setAttribute("aria-expanded", String(open.has(c.id)));
    if (!inside.hidden) fill(c, inside);
  });
  if (open.has(c.id)) fill(c, inside);
  const cover = c.image
    ? h("img", { class: "cover", src: c.image, alt: "", loading: "lazy", width: 48, height: 48 })
    : h("div", { class: "cover none", "aria-hidden": "true" }, c.kind === "liked" ? "♥" : "♪");
  return h("li", { "data-id": c.id },
    h("div", { class: `item${c.selected ? "" : " off"}` },
      h("input", {
        type: "checkbox", class: "tick", "aria-label": `Download ${c.name}`, checked: c.selected,
        onchange: (e) => act(`/api/collections/${encodeURIComponent(c.id)}`, { selected: e.target.checked }),
      }), cover, toggle, meter, numbers),
    inside);
}

async function fill(c, list) {
  try {
    const all = await api(`/api/collections/${encodeURIComponent(c.id)}`);
    list.replaceChildren(...all.map((s) => songRow(s, s.have ? "In your library" : s.tried ? "Not found" : "New",
      !s.have && !s.tried ? "new" : "")));
    if (!all.length) list.append(h("li", { class: "empty" }, "No songs that can be downloaded."));
  } catch (e) {
    list.replaceChildren(h("li", { class: "empty" }, e.message));
  }
}

/** "From Liked Songs and playlist “Mix”": why this song is being downloaded. */
function whereFrom(sources) {
  if (!sources?.length) return null;
  const names = sources.map((c) => c.kind === "liked" ? "Liked Songs"
    : c.kind === "album" ? `saved album “${c.name}”`
    : `${c.owned ? "your playlist" : "followed playlist"} “${c.name}”`);
  const text = names.length <= 2 ? names.join(" and ") : `${names[0]}, ${names[1]} and ${names.length - 2} more`;
  return h("span", { class: "from", title: names.join("\n") }, `From ${text}`);
}

function songRow(s, status, tone, ...extra) {
  return h("li", null,
    h("b", { class: "title" }, s.title),
    h("span", { class: "who" }, [s.artist, s.album].filter(Boolean).join(", ")),
    whereFrom(s.from),
    h("span", { class: `status ${tone || ""}` }, status, ...extra));
}

/* ---------- missing ---------- */

const RESULT = { not_found: "not found", failed: "download failed" };
const MAX_ROWS = 300;

function drawMissing() {
  const words = $("missing-search").value.trim().toLowerCase();
  const shown = missing.filter((s) => `${s.title} ${s.artist} ${s.album} ${(s.from || []).map((c) => c.name).join(" ")}`.toLowerCase().includes(words));
  $("missing-list").replaceChildren(...shown.slice(0, MAX_ROWS).map((s) => songRow(s,
    Object.entries(s.attempts).map(([d, r]) => `${d[0].toUpperCase()}${d.slice(1)}: ${RESULT[r]}`).join(", ") + " ", "",
    h("button", {
      type: "button", class: "small", disabled: state.activity.running, "aria-label": `Try ${s.title} again`,
      onclick: () => download({ retry: true, uris: [s.uri] }),
    }, "Try again"))));
  if (shown.length > MAX_ROWS) $("missing-list").append(h("li", { class: "empty" }, `And ${nf.format(shown.length - MAX_ROWS)} more. Search to narrow it down.`));
  if (!shown.length) $("missing-list").append(h("li", { class: "empty" }, missing.length ? "No missing song matches." : "Nothing is missing."));
}

async function download(body) {
  try {
    await api("/api/download", body);
    location.hash = "library";
    await refresh();
  } catch (e) {
    trouble(e.message);
  }
}

/* ---------- activity ---------- */

function drawActivity(a) {
  const busy = a.running;
  $("check").disabled = busy || !state.spotify.signed_in;
  $("download").disabled = busy || !state.ready || !state.library.ok;
  $("download").textContent = state.ready ? `Download ${songs(state.ready)}` : "Nothing new to download";
  $("retry-all").disabled = busy || !state.missing;

  $("activity").hidden = !a.kind;
  if (!a.kind) return;
  const isDownload = a.kind === "download";
  const handled = a.done + a.failed;
  const isNavidrome = a.kind === "navidrome";
  const titles = isNavidrome ? {
    running: "Updating Navidrome", done: "Navidrome updated", stopped: "Stopped", error: "Navidrome wasn't updated",
  } : {
    running: isDownload ? (a.paused ? "Waiting for Soulseek" : `Downloading ${nf.format(handled)} of ${nf.format(a.total)}`) : "Checking Spotify",
    done: isDownload ? "Download finished" : "Spotify checked",
    stopped: "Stopped", error: isDownload ? "The download stopped" : "The check didn't work",
  };
  $("act-title").textContent = titles[busy ? "running" : a.state] || "";
  const last = a.notices.at(-1)?.text || "";
  $("act-message").textContent = !busy ? a.message
    : a.stopping ? "Stopping…"
    : isDownload && !a.paused ? `${nf.format(a.done)} downloaded, ${nf.format(a.failed)} not found so far` : last;
  $("stop").hidden = !busy;
  $("stop").disabled = a.stopping;
  $("act-bar").hidden = !isDownload || !busy;
  $("act-bar").max = Math.max(1, a.total);
  $("act-bar").value = handled;
  $("act-current").replaceChildren(...a.current.map((s) => songRow(s,
    s.status === "searching" ? "Searching" : s.status === "waiting" ? "Waiting for a source" : `${Math.round(s.percent)}%`)));
  $("act-more").hidden = !a.finished.length && !a.notices.length;
  $("act-notices").replaceChildren(...a.notices.slice().reverse().map((n) => h("li", null, h("time", null, new Date(n.time * 1000).toLocaleTimeString([], { timeStyle: "short" })), n.text)));
  $("act-finished").replaceChildren(...a.finished.map((s) => songRow(s, s.status === "done" ? "Downloaded" : s.status === "failed" ? "Download failed" : "Not found")));
}

let wasRunning = false;
let lastDone = 0;
let timer = null;
function listen() {
  const source = new EventSource("/api/events");
  source.onopen = () => { $("offline").hidden = true; };
  source.onerror = () => { $("offline").hidden = false; };
  source.onmessage = (e) => {
    const a = JSON.parse(e.data);
    if (!state) return;
    state.activity = a;
    drawActivity(a);
    const changed = a.running !== wasRunning || a.done !== lastDone;
    const ended = wasRunning && !a.running;
    wasRunning = a.running;
    lastDone = a.done;
    // totals follow at most every 5 seconds while songs come in
    if (ended) { clearTimeout(timer); timer = null; refresh().catch(() => {}); }
    else if (changed && !timer) timer = setTimeout(() => { timer = null; refresh().catch(() => {}); }, 5000);
  };
}

/* ---------- settings ---------- */

async function loadSettings() {
  const s = await api("/api/settings");
  $("form-folder").elements.library_dir.value = s.library_dir || s.suggested_dir;
  $("navidrome-docker").hidden = !s.suggested_dir;
  $("form-spotify").elements.spotify_client_id.value = s.spotify_client_id;
  $("redirect").textContent = s.redirect_uri;
  $("signin").hidden = !s.spotify_client_id;
  $("signin").textContent = state.spotify.signed_in ? "Sign in again" : "Sign in to Spotify";
  const f = $("form-soulseek").elements;
  f.soulseek_username.value = s.soulseek_username;
  f.soulseek_password.placeholder = s.soulseek_password_set ? "Saved. Type here only to change it" : "";
  f.soulseek_min_bitrate.replaceChildren(...s.bitrates.map((b) => h("option", { value: b, selected: b === s.soulseek_min_bitrate }, `${b} kbps`)));
  $("test-soulseek").disabled = !s.soulseek_password_set;
  $("form-youtube").elements.youtube_enabled.checked = s.youtube_enabled;
  const n = $("form-navidrome").elements;
  n.navidrome_url.value = s.navidrome_url;
  n.navidrome_username.value = s.navidrome_username;
  n.navidrome_password.placeholder = s.navidrome_password_set ? "Saved. Type here only to change it" : "";
  n.navidrome_enabled.checked = s.navidrome_enabled;
  n.navidrome_complete_albums.checked = s.navidrome_complete_albums;
  $("test-navidrome").disabled = !s.navidrome_password_set;
  $("update-navidrome").disabled = !s.navidrome_password_set || state.activity.running || !state.library.ok;
}

async function report(form, work) {
  const result = form.querySelector(".result");
  result.className = "result";
  result.textContent = "Working…";
  try {
    result.textContent = (await work()).message;
    await refresh();
    await loadSettings();
  } catch (e) {
    result.className = "result bad";
    result.textContent = e.message;
  }
}

for (const id of ["form-folder", "form-spotify", "form-soulseek", "form-youtube", "form-navidrome"]) {
  $(id).addEventListener("submit", (e) => {
    e.preventDefault();
    const body = Object.fromEntries(new FormData(e.target));
    if (body.soulseek_min_bitrate) body.soulseek_min_bitrate = Number(body.soulseek_min_bitrate);
    for (const box of e.target.querySelectorAll("input[type=checkbox]")) body[box.name] = box.checked;
    report(e.target, async () => {
      const r = await api("/api/settings", body);
      for (const field of e.target.querySelectorAll("input[type=password]")) field.value = "";
      return r;
    });
  });
}
$("test-soulseek").addEventListener("click", () => report($("form-soulseek"), () => api("/api/test/soulseek", {})));
$("test-youtube").addEventListener("click", () => report($("form-youtube"), () => api("/api/test/youtube", {})));
$("test-navidrome").addEventListener("click", () => report($("form-navidrome"), () => api("/api/test/navidrome", {})));
$("update-navidrome").addEventListener("click", async () => {
  try {
    await api("/api/navidrome", {});
    location.hash = "library";
  } catch (e) {
    trouble(e.message);
  }
});
$("copy").addEventListener("click", async () => {
  await navigator.clipboard.writeText($("redirect").textContent);
  $("copy").textContent = "Copied";
});

/* ---------- start ---------- */

$("check").addEventListener("click", () => act("/api/check"));
$("download").addEventListener("click", () => download({}));
$("stop").addEventListener("click", () => act("/api/stop"));
$("retry-all").addEventListener("click", () => download({ retry: true, uris: missing.map((s) => s.uri) }));
$("search").addEventListener("input", drawCollections);
$("missing-search").addEventListener("input", drawMissing);
for (const b of document.querySelectorAll(".switch button")) {
  b.addEventListener("click", () => { kind = b.dataset.kind; drawCollections(); });
}
window.addEventListener("hashchange", show);
show().then(listen);
