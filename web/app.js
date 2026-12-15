"use strict";
const $ = (id) => document.getElementById(id),
  audio = $("audio");
const node = (tag, cls = "", text = "") => {
  const n = document.createElement(tag);
  n.className = cls;
  n.textContent = text;
  return n;
};
const add = (el, ...children) => {
  el.append(...children);
  return el;
};
const btn = (text, cls, fn) => {
  const e = node("button", cls, text);
  e.type = "button";
  e.onclick = fn;
  return e;
};
const link = (url, text) => {
  const a = node("a", "", text);
  a.href = url;
  a.download = "";
  return a;
};
const fields = {
  people: "Person",
  companies: "Company",
  projects: "Project",
  tags: "Topic",
};
const fmt = (n) => {
  n = Math.max(Math.floor(n || 0), 0);
  return (
    (n >= 3600
      ? Math.floor(n / 3600) +
        ":" +
        String(Math.floor(n / 60) % 60).padStart(2, "0")
      : Math.floor(n / 60)) +
    ":" +
    String(n % 60).padStart(2, "0")
  );
};
const day = (t) =>
  new Date(t.recorded.slice(0, 10) + "T12:00:00").toLocaleDateString("en-GB", {
    weekday: "short",
    day: "numeric",
    month: "short",
    year: "numeric",
  });
const clock = (t) => t.recorded.slice(11, 16) || "Time unknown";
const label = (t) => t.title || t.filename;
const lower = (s) =>
  String(s)
    .normalize("NFD")
    .replace(/[\u0300-\u036f]/g, "")
    .toLowerCase();
const items = (t, k) => [
  ...(t.notes[k] || []),
  ...(k === "people"
    ? Object.values(t.speakers)
    : k === "tags"
      ? t.notes.categories || []
      : []),
];
let lib = { rows: [] },
  track = null,
  tab = "overview",
  todo = false,
  latest = 0,
  opened = 0,
  activeLine = null,
  toastTimer,
  queryTimer,
  lastFollow = 0;
async function api(path, body) {
  const res = await fetch(
    "/api/" + path,
    body
      ? {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
            "X-Work-Archive": "1",
          },
          body: JSON.stringify(body),
        }
      : {},
  );
  const val = await res.json();
  if (!res.ok) throw new Error(val.error || "Local request failed");
  return val;
}
function toast(msg) {
  clearTimeout(toastTimer);
  $("toast").hidden = false;
  $("toast").textContent = msg;
  toastTimer = setTimeout(() => ($("toast").hidden = true), 4500);
}
function failure(e) {
  toast(e.message || "Check the local service.");
}
function dialog(title) {
  $("dialogTitle").textContent = title;
  $("dialogContent").replaceChildren();
  $("panel").showModal();
  return $("dialogContent");
}
$("close").onclick = () => $("panel").close();
function schedule() {
  clearTimeout(queryTimer);
  queryTimer = setTimeout(() => refresh().catch(failure), 240);
}
$("find").oninput = schedule;
$("semantic").onchange = schedule;
$("filter").onclick = () => {
  const f = $("filters");
  f.hidden = !f.hidden;
  $("filter").setAttribute("aria-expanded", String(!f.hidden));
};
const fids = ["from", "to", ...Object.keys(fields)];
fids.forEach((id) => ($(id).oninput = drawList));
function resetFilters() {
  fids.forEach((id) => ($(id).value = ""));
  $("semantic").checked = false;
  $("find").value = "";
  refresh().catch(failure);
}
$("clear").onclick = resetFilters;
$("all").onclick = () => {
  todo = false;
  drawList();
};
$("tasks").onclick = () => {
  todo = true;
  drawList();
};
$("back").onclick = () => document.body.classList.remove("open");
function badge(t) {
  return t.status === "ready"
    ? t.warning
      ? "Review"
      : t.lang === "und"
        ? "No speech"
        : t.lang.toUpperCase()
    : t.status;
}
function matches(t) {
  const day = t.recorded.slice(0, 10);
  if (
    ($("from").value && day < $("from").value) ||
    ($("to").value && day > $("to").value)
  )
    return false;
  return Object.keys(fields).every(
    (k) =>
      !$(k).value ||
      items(t, k).some((x) => lower(x).includes(lower($(k).value))),
  );
}
function drawList() {
  const list = $("list");
  const scroll = list.scrollTop;
  list.replaceChildren();
  $("all").classList.toggle("chosen", !todo);
  $("tasks").classList.toggle("chosen", todo);
  $("filter").classList.toggle(
    "on",
    fids.some((k) => $(k).value) || $("semantic").checked,
  );
  const rows = lib.rows.filter(matches);
  let prev = "",
    counter = 0;
  for (const t of rows) {
    const pending = (t.notes.actions || []).filter(
      (s, i) => !t.checked.includes(i),
    );
    counter += pending.length;
    if (todo && !pending.length) continue;
    const heading = t.exact === false ? "Related passages" : day(t);
    if (prev !== heading) list.append(node("div", "day", heading));
    prev = heading;
    const row = btn("", "row" + (t.id === track?.id ? " selected" : ""), () =>
      select(
        t.id,
        true,
        t.match?.start,
        todo ? "overview" : t.match ? "transcript" : "overview",
      ).catch(failure),
    );
    add(row, node("strong", "", todo ? pending.join(" · ") : label(t)));
    if (todo || t.match)
      row.append(node("div", "excerpt", todo ? label(t) : t.match.text));
    const meta = node("div", "rmeta");
    add(meta, clock(t), node("i"), fmt(t.duration), node("em", "", badge(t)));
    row.append(meta);
    list.append(row);
  }
  $("count").textContent = counter;
  if (!list.childElementCount)
    add(
      list,
      node(
        "p",
        "empty",
        todo ? "No open actions in this view." : "No recordings in this view.",
      ),
      btn("Clear filters", "outline", resetFilters),
    );
  list.scrollTop = scroll;
}
async function refresh() {
  const request = ++latest;
  const next = await api(
    "library?q=" +
      encodeURIComponent($("find").value) +
      "&semantic=" +
      Number($("semantic").checked),
  );
  if (request !== latest) return;
  lib = next;
  if ($("panel").open && $("dialogTitle").textContent === "Archive status") {
    updateRecorderPanel();
  }
  const s = lib.stats;
  $("totals").textContent =
    s.total +
    " files · " +
    Math.floor(s.seconds / 3600) +
    "h " +
    Math.floor((s.seconds % 3600) / 60) +
    "m";
  renderRecorderStatus();
  for (const k of Object.keys(fields)) {
    const vals = [...new Set(lib.rows.flatMap((t) => items(t, k)))].sort();
    $(k + "List").replaceChildren(...vals.map((v) => new Option(v, v)));
  }
  drawList();
  if (!track && lib.rows.length) await select(lib.rows[0].id, false);
  else if (
    track &&
    lib.rows.some((t) => t.id === track.id && track.status !== t.status)
  )
    await select(track.id, false, undefined, tab);
  else if (!s.total) {
    $("title").textContent = "Your library is empty";
    $("page").textContent =
      "Save an audio file in Downloads → Soundcore Work to start.";
  }
}
function tag(text) {
  return btn(text, "tag", () => {
    $("tags").value = text;
    drawList();
    document.body.classList.remove("open");
  });
}
async function select(id, show = true, at, which = "overview") {
  const num = ++opened;
  const t = await api("item/" + id);
  if (num !== opened) return;
  const changed = track?.id !== id;
  track = t;
  if (changed) {
    audio.pause();
    audio.src = "/api/audio/" + id;
    audio.playbackRate = 1;
    $("speed").textContent = "1×";
    $("elapsed").textContent = "0:00";
  }
  $("date").textContent = [
    day(t),
    clock(t),
    t.lang === "und" ? "No clear speech" : t.lang.toUpperCase(),
  ]
    .filter(Boolean)
    .join("   ·   ");
  $("title").textContent = label(t);
  $("topics").replaceChildren(...(t.notes.tags || []).slice(0, 5).map(tag));
  $("alert").textContent = [
    t.warning,
    t.date_source.includes("verify")
      ? "Recording date is estimated. Edit to confirm."
      : "",
    t.error,
  ]
    .filter(Boolean)
    .join(" ");
  $("alert").hidden = !$("alert").textContent;
  $("duration").textContent = fmt(t.duration);
  if (show) document.body.classList.add("open");
  drawList();
  showTab(which);
  waveform();
  if (at != null) jump(at, false);
}
function waveform() {
  const c = $("wave"),
    dpr = window.devicePixelRatio || 1,
    w = c.clientWidth,
    h = c.clientHeight;
  if (!w || !h) return;
  c.width = w * dpr;
  c.height = h * dpr;
  const g = c.getContext("2d");
  g.scale(dpr, dpr);
  const wave = track?.wave || [],
    time = audio.currentTime / (audio.duration || track?.duration || 1);
  const n = Math.floor(w / 4);
  for (let i = 0; i < n; i++) {
    const height =
      2 + ((wave[Math.floor((i * wave.length) / n)] || 0) * (h - 3)) / 100;
    g.fillStyle = i / n <= time ? "#e2f9b8" : "#84aa97";
    g.fillRect(i * 4, (h - height) / 2, 2.25, height);
  }
}
new ResizeObserver(waveform).observe($("timeline"));
audio.onloadedmetadata = waveform;
audio.onerror = () => {
  if (track && audio.src.includes("/audio/"))
    audio.src = "/api/fallback/" + track.id;
  else if (track)
    toast(
      "Audio playback unavailable. The original can be downloaded in File details.",
    );
};
function jump(pos, play = true) {
  audio.currentTime = Math.min(
    Math.max(0, pos),
    audio.duration || track.duration,
  );
  if (play) audio.play().catch(failure);
  updatePlayer(true);
}
$("play").onclick = () =>
  audio.paused ? audio.play().catch(failure) : audio.pause();
$("rewind").onclick = () => jump(audio.currentTime - 10, !audio.paused);
$("seek").oninput = () =>
  jump((+$("seek").value / 1000) * (audio.duration || track.duration), false);
$("speed").onclick = () => {
  const rates = [1, 1.25, 1.5, 1.75, 2, 0.75];
  audio.playbackRate =
    rates[(rates.indexOf(audio.playbackRate) + 1) % rates.length];
  $("speed").textContent = audio.playbackRate + "×";
};
audio.onplay = audio.onpause = () => {
  $("shape").setAttribute(
    "d",
    audio.paused ? "M7 4v16l13-8Z" : "M6 4h4v16H6zM14 4h4v16h-4z",
  );
  $("play").setAttribute("aria-label", audio.paused ? "Play" : "Pause");
};
function follow(el) {
  const rect = el.getBoundingClientRect(),
    top = $("intro").getBoundingClientRect().bottom + 18;
  if (rect.top < top || rect.bottom > window.innerHeight - 16)
    $("recording").scrollBy({ top: rect.top - top, behavior: "instant" });
}
function updatePlayer(force = false) {
  if (!track) return;
  let time = audio.currentTime;
  $("elapsed").textContent = fmt(time);
  $("seek").value = (1000 * time) / (audio.duration || track.duration);
  waveform();
  if (tab !== "transcript") return;
  const index = track.segments.findIndex(
    (s) => s.start <= time + 0.025 && s.end > time,
  );
  const current = $("line" + index);
  if (activeLine !== current || force) {
    activeLine?.classList.remove("now");
    current?.classList.add("now");
    activeLine = current;
    if (
      current &&
      $("follow")?.checked &&
      (force || (!audio.paused && Date.now() - lastFollow > 4000))
    )
      follow(current);
  }
}
audio.ontimeupdate = () => updatePlayer();
$("recording").addEventListener("wheel", () => (lastFollow = Date.now()), {
  passive: true,
});
$("recording").addEventListener("touchmove", () => (lastFollow = Date.now()), {
  passive: true,
});
function group(key, title) {
  const arr = track.notes[key] || [];
  if (!arr.length) return;
  const group = node("section", "group");
  group.append(node("h3", "", title));
  if (key === "actions") {
    arr.forEach((text, i) => {
      const box = node("input");
      box.type = "checkbox";
      box.checked = track.checked.includes(i);
      box.onchange = async () => {
        box.disabled = true;
        const tid = track.id;
        try {
          const t = await api("item/" + tid, { toggle: i });
          if (track.id === tid) track.checked = t.checked;
          await refresh();
        } catch (e) {
          box.checked = !box.checked;
          failure(e);
        } finally {
          box.disabled = false;
        }
      };
      const line = add(
        node("div", "taskline"),
        add(node("label", "action"), box, node("span", "", text)),
      );
      const proof = track.notes.evidence?.actions?.[i];
      if (proof) {
        const cue = btn("▷  " + fmt(proof.start), "subtle", () => {
          showTab("transcript");
          jump(proof.start);
        });
        cue.title = proof.quote;
        line.append(cue);
      }
      group.append(line);
    });
  } else if (["projects", "people", "companies", "categories"].includes(key))
    group.append(node("p", "", arr.join(" · ")));
  else group.append(add(node("ul"), ...arr.map((x) => node("li", "", x))));
  $("page").append(group);
}
function notes() {
  const page = $("page");
  if (track.status !== "ready") {
    page.append(
      node("p", "notice", track.error || "Local processing · " + track.status),
    );
    if (track.status === "failed")
      page.append(
        btn("Retry processing", "outline", async () => {
          try {
            await api("item/" + track.id, { retry: true });
            await refresh();
          } catch (e) {
            failure(e);
          }
        }),
      );
    return;
  }
  add(page, node("h3", "", "Summary"), node("p", "lead", track.notes.summary));
  for (const [k, title] of Object.entries({
    actions: "Action items",
    decisions: "Decisions",
    details: "Meeting notes",
    dates: "Dates & deadlines",
    followups: "Follow-up reminders",
    ideas: "Ideas & opportunities",
    people: "People",
    companies: "Companies",
    projects: "Projects",
    categories: "Categories",
  }))
    group(k, title);
  if (track.segments.length)
    add(
      page,
      node(
        "p",
        "notice",
        "Generated on this Mac. Check names, decisions and commitments against the recording.",
      ),
      btn("Read transcript →", "subtle", () => showTab("transcript")),
    );
}
function transcript() {
  const page = $("page"),
    header = node("div", "jumpbar"),
    q = node("input"),
    check = node("input");
  q.placeholder = "Find in transcript";
  q.setAttribute("aria-label", q.placeholder);
  check.type = "checkbox";
  check.id = "follow";
  check.checked = true;
  add(header, q, add(node("label", "check"), check, "Follow playback"));
  page.append(header);
  if (!track.segments.length) {
    page.append(node("p", "notice", "No confident speech segments available."));
    return;
  }
  page.append(
    node(
      "p",
      "muted",
      "Tap a passage to play it. Speaker labels are estimates. Use Edit to name speakers.",
    ),
  );
  const container = node("div");
  page.append(container);
  function render() {
    const term = q.value.trim().toLowerCase();
    container.replaceChildren();
    track.segments.forEach((s, i) => {
      if (term && !s.text.toLowerCase().includes(term)) return;
      const line = btn("", "speech", () => jump(s.start));
      line.id = "line" + i;
      const text = node("div"),
        time = node("time", "", fmt(s.start));
      const name = node(
        "b",
        Number(s.speaker.split(" ")[1]) % 2 === 0 ? "alt" : "",
        track.speakers[s.speaker] || s.speaker,
      );
      if (s.uncertain) name.append(node("small", "", "  ·  estimate"));
      text.append(name);
      const idx = s.text.toLowerCase().indexOf(term);
      if (term && idx >= 0)
        add(
          text,
          s.text.slice(0, idx),
          node("mark", "", s.text.slice(idx, idx + term.length)),
          s.text.slice(idx + term.length),
        );
      else text.append(s.text);
      add(line, time, text);
      container.append(line);
    });
    if (!container.childElementCount)
      container.append(node("p", "empty", "No matching lines."));
    updatePlayer();
  }
  q.value =
    $("find").value &&
    track.segments.some((s) => lower(s.text).includes(lower($("find").value)))
      ? $("find").value
      : "";
  q.oninput = render;
  render();
}
function facts(parent, pairs) {
  const dl = node("dl");
  for (const [k, v] of Object.entries(pairs))
    add(dl, node("dt", "", k), node("dd", "", v));
  parent.append(dl);
}
function details() {
  const t = track,
    s = t.metadata.streams.find((x) => x.codec_type === "audio"),
    f = t.metadata.format;
  facts($("page"), {
    "Original exports": t.sources.map((x) => x.name).join("\n"),
    "Recording date": t.recorded.replace("T", " ") + " · " + t.date_source,
    Imported: new Date(t.imported * 1000).toLocaleString(),
    Audio:
      s.codec_name.toUpperCase() +
      " · " +
      s.channels +
      " channels · " +
      s.sample_rate +
      " Hz decoded · " +
      Math.round(f.bit_rate / 100) / 10 +
      " kb/s file rate",
    "Embedded metadata":
      Object.entries(s.tags || {})
        .map(([k, v]) => k + " = " + v)
        .join("\n") || "None",
    "Source size": Number(f.size).toLocaleString() + " bytes",
    "SHA-256": t.id,
    Processing:
      t.status + " · MLX Whisper large-v3-turbo · Qwen3 4B · multilingual E5",
  });
  const a = link("/api/audio/" + t.id, "Download original audio");
  a.download = t.filename;
  $("page").append(a);
}
function showTab(id) {
  if (!track) return;
  tab = id;
  activeLine = null;
  $("recording").scrollTop = 0;
  $("page").replaceChildren();
  for (const b of document.querySelectorAll("nav button"))
    b.classList.toggle("active", b.id === id);
  ({ overview: notes, transcript, source: details })[id]();
  if (id === "transcript" && audio.currentTime) updatePlayer(true);
}
for (const el of document.querySelectorAll("nav button"))
  el.onclick = () => showTab(el.id);
$("edit").onclick = () => {
  if (!track) return;
  const t = track,
    panel = dialog("Edit recording"),
    form = node("form");
  function field(label, value, parent = form) {
    const input = node("input");
    input.value = value;
    parent.append(add(node("label", "", label), input));
    return input;
  }
  const title = field("Title", label(t));
  title.required = true;
  title.maxLength = 160;
  const date = field("Recording date and time", t.recorded);
  date.type = "datetime-local";
  date.step = 1;
  if (!t.recorded.includes("T")) date.value = t.recorded + "T00:00:00";
  const people = node("div", "grid"),
    names = {},
    entries = {};
  for (const key of new Set(t.segments.map((s) => s.speaker)))
    names[key] = field(key, t.speakers[key] || "", people);
  if (people.childElementCount)
    add(
      form,
      node("small", "", "Speaker names apply to this recording only."),
      people,
    );
  const metadata = node("div", "grid");
  for (const key of [...Object.keys(fields), "categories"])
    entries[key] = field(
      key[0].toUpperCase() + key.slice(1),
      (t.notes[key] || []).join(", "),
      metadata,
    );
  add(
    form,
    node("small", "", "Separate multiple entries with commas."),
    metadata,
  );
  const button = node("button", "primary", "Save changes");
  button.type = "submit";
  form.append(button);
  panel.append(form);
  const initial = date.value;
  form.onsubmit = async (e) => {
    e.preventDefault();
    button.disabled = true;
    const values = { title: title.value, speakers: {}, fields: {} };
    if (initial !== date.value && date.value) values.recorded = date.value;
    for (const [k, n] of Object.entries(names)) values.speakers[k] = n.value;
    for (const [k, n] of Object.entries(entries))
      if (n.value !== (t.notes[k] || []).join(", "))
        values.fields[k] = n.value.split(",");
    try {
      await api("item/" + t.id, values);
      $("panel").close();
      await select(t.id, true, undefined, tab);
      await refresh();
      toast("Saved on this Mac.");
    } catch (err) {
      button.disabled = false;
      form.append(node("p", "notice", err.message));
    }
  };
};
$("export").onclick = () => {
  if (!track) return;
  const panel = dialog("Export recording"),
    links = node("div", "links");
  for (const [ext, n] of Object.entries({
    md: "Markdown",
    txt: "Plain text",
    json: "JSON with metadata",
    srt: "Subtitles · SRT",
    pdf: "PDF",
  }))
    links.append(link("/api/export/" + track.id + "." + ext, n + "   ↓"));
  const a = link("/api/audio/" + track.id, "Original audio   ↓");
  a.download = track.filename;
  links.append(a);
  panel.append(links);
};
let requestedAt = 0, liveRecorder = null, recorderRetryAt = 0, openRecorderOnLoad = location.hash === "#recorder-status";
function fallbackRecorder() {
  const check = lib.ble;
  const message = check?.message || "";
  const age = Date.now() / 1000 - (check?.time || 0);
  if (age < 100 && /^Copying /i.test(message)) {
    const percentage = message.match(/(\d{1,3})%/);
    return { state: "transferring", label: "Syncing", transfer: {percent: percentage ? Math.min(100, Number(percentage[1])) : null}, checked_at: check.time };
  }
  if (lib.linked && !lib.automatic) return {state: "idle", label: "Sync paused"};
  if (age < 125 && check?.ok === false)
    return {state: /recording in progress|recorder busy/i.test(message) ? "idle" : "disconnected",
      label: /turn on bluetooth/i.test(message) ? "Bluetooth off" : /recording in progress|recorder busy/i.test(message) ? "Recording" : "Not connected",
      detail: message, checked_at: check.time};
  if (age < 125 && check?.ok === true && !/^Copying /i.test(message))
    return {state: "idle", label: "Ready · last check connected", checked_at: check.time};
  return {state: "unknown", label: lib.linked ? "Recorder not checked" : "Recorder not linked"};
}
function readableBytes(bytes) {
  return bytes >= 1024 * 1024 ? (bytes / (1024 * 1024)).toFixed(1) + " MB" : Math.round(bytes / 1024) + " KB";
}
function renderRecorderStatus() {
  const s = liveRecorder || fallbackRecorder();
  const header = $("health");
  header.dataset.recorderState = s.label === "Sync paused" ? "paused" : s.state;
  const pct = s.transfer?.percent;
  const top = s.state === "transferring" ? (Number.isFinite(pct) ? "Syncing " + pct + "%" : "Syncing")
    : s.label;
  if ($("local").textContent !== top) $("local").textContent = top;
  header.setAttribute("aria-label", "Soundcore Work: " + top + ". Open recorder status");
  header.title = "Soundcore Work: " + top;
  const target = $("recorderLive");
  if (!target) return;
  const signature = JSON.stringify(s);
  if (target.dataset.statusSignature === signature) return;
  target.dataset.statusSignature = signature;
  target.replaceChildren(node("strong", "recorderStateText", s.label));
  if (s.transfer) {
    const {bytes_received, total_bytes, elapsed_seconds, eta_seconds} = s.transfer;
    const progress = node("progress");
    progress.max = 100; progress.setAttribute("aria-label", "Recording transfer progress");
    if (Number.isFinite(pct)) progress.value = pct;
    const facts = [];
    if (Number.isFinite(pct)) facts.push(pct + "%");
    if (Number.isFinite(bytes_received) && Number.isFinite(total_bytes))
      facts.push(readableBytes(bytes_received) + " / " + readableBytes(total_bytes));
    if (Number.isFinite(elapsed_seconds)) facts.push(fmt(elapsed_seconds) + " elapsed");
    if (Number.isFinite(eta_seconds) && eta_seconds > 0) facts.push("~" + fmt(eta_seconds) + " left");
    target.append(progress, node("p", "recorderDetail", facts.join(" · ") || "Waiting for transfer progress…"));
  } else if (s.detail) target.append(node("p", "recorderDetail", s.detail));
}
async function pollRecorder() {
  if (Date.now() < recorderRetryAt) return;
  try {
    liveRecorder = await api("recorder-status");
  } catch {
    liveRecorder = null;
    recorderRetryAt = Date.now() + 30000;
  }
  renderRecorderStatus();
}

function updateRecorderPanel() {
  const panel = $("dialogContent");
  const w = lib.watch || {},
    s = lib.stats;
  const when = (t) =>
    t ? new Date(t * 1000).toLocaleString() : "No check yet";
  const pending =
    requestedAt &&
    (lib.ble?.time || 0) < requestedAt &&
    Date.now() / 1000 < requestedAt + 90;
  const focused = document.activeElement?.id;
  panel.replaceChildren();
  const tag = lib.automatic
    ? "Automatic imports on"
    : lib.linked
      ? "Imports paused"
      : "Mac pairing pending";
  panel.append(
    add(
      node("div", "recorderHeading"),
      node("strong", "", "Soundcore Work"),
      node("span", "", tag),
    ),
  );
  const currentStatus = node("section", "recorderLive");
  currentStatus.id = "recorderLive";
  currentStatus.setAttribute("aria-label", "Soundcore Work connection and transfer");
  panel.append(currentStatus);
  renderRecorderStatus();
  if (lib.linked) {
    const box = node("div", "recorderControls");
    const sync = btn(
      pending
        ? "Check requested"
        : lib.automatic
          ? "Check recorder now"
          : "Resume automatic imports",
      "primary",
      async () => {
        sync.disabled = true;
        try {
          requestedAt = Date.now() / 1000;
          await api("sync", {});
          await refresh();
        } catch {
          requestedAt = 0;
          sync.textContent = "Check failed · Retry";
          sync.disabled = false;
        }
      },
    );
    sync.id = "syncRecorder";
    sync.disabled = !!pending;
    box.append(sync);
    if (lib.automatic) {
      const pause = btn("Pause imports", "outline", async () => {
        try {
          await api("disable", {});
          requestedAt = 0;
          await refresh();
        } catch {
          pause.textContent = "Pause failed · Retry";
        }
      });
      pause.id = "pauseRecorder";
      box.append(pause);
    }
    panel.append(box);
  }
  const details = node("section", "statusFacts");
  facts(details, {
    "Recorder check":
      (lib.firmware ? "Firmware " + lib.firmware + " · " : "") +
      (lib.ble?.message || "No check yet") +
      (lib.ble?.time ? "\n" + when(lib.ble.time) : ""),
    ...(lib.inventory
      ? {
          "Last file list":
            lib.inventory.files + " on recorder · " + when(lib.inventory.time),
          "Direct import": lib.direct
            ? when(lib.direct.time) + " · " + fmt(lib.direct.seconds)
            : "Waiting for your first recording",
        }
      : {}),
    ...(lib.linked &&
    lib.recorder?.mic_battery != null &&
    lib.recorder.case_battery != null
      ? {
          "Last charge":
            "Recorder " +
            lib.recorder.mic_battery +
            "% · Case " +
            lib.recorder.case_battery +
            "%\n" +
            when(lib.recorder.time),
        }
      : {}),
    Storage: "On this Mac · local processing",
    Library:
      s.ready +
      " ready · " +
      s.total +
      " unique · " +
      s.sources +
      " source files",
    "Last scan": w.timestamp
      ? when(w.timestamp) + " · " + w.waiting + " settling"
      : "Waiting for folder check",
    "Watched folders":
      "~/Downloads/Soundcore Work\n~/Downloads (D3200-tagged OGG only)\n~/Library/Application Support/WorkArchive/inbox",
  });
  panel.append(details);
  if (w.problems?.length)
    panel.append(
      node("div", "notice", w.problems.map((x) => x.join(" · ")).join("\n")),
    );
  if (focused === "syncRecorder" || focused === "pauseRecorder")
    $(focused)?.focus({ preventScroll: true });
}
$("health").onclick = () => {
  dialog("Archive status");
  updateRecorderPanel();
};
window.addEventListener("hashchange", () => {
  if (location.hash === "#recorder-status" && lib.stats) $("health").click();
});
let question = "",
  answer = null,
  busy = false,
  askError = "";
function renderAsk() {
  const area = $("dialogContent");
  area.replaceChildren();
  const form = node("form"),
    box = node("textarea");
  box.rows = 3;
  box.placeholder = "What did we decide about the next meeting?";
  box.maxLength = 800;
  box.required = true;
  box.value = question;
  box.oninput = () => (question = box.value);
  box.disabled = busy;
  const submit = node(
    "button",
    "primary",
    busy ? "Searching & reading locally…" : "Ask on this Mac",
  );
  submit.type = "submit";
  submit.disabled = busy;
  add(
    form,
    add(node("label", "", "Question across all indexed conversations"), box),
    submit,
  );
  area.append(form);
  if (askError) area.append(node("p", "notice", askError));
  if (answer) {
    area.append(node("p", "reply", answer.answer));
    if (answer.sources.length)
      area.append(node("h3", "kicker", "Closest passages"));
    answer.sources.forEach((h, i) => {
      const open = btn(
        "[" + (i + 1) + "]  " + h.title + " · " + fmt(h.start),
        "cite",
        () => {
          $("panel").close();
          select(h.id, true, h.start, "transcript").catch(failure);
        },
      );
      open.append(
        node(
          "small",
          "",
          h.date.slice(0, 10) +
            " · " +
            h.text.slice(0, 150) +
            (h.text.length > 150 ? "…" : ""),
        ),
      );
      area.append(open);
    });
  }
  form.onsubmit = async (e) => {
    e.preventDefault();
    if (busy || !question.trim()) return;
    busy = true;
    answer = null;
    askError = "";
    renderAsk();
    try {
      answer = await api("ask", { question });
    } catch (err) {
      askError = err.message;
    } finally {
      busy = false;
      if ($("panel").open && $("dialogTitle").textContent === "Ask archive")
        renderAsk();
    }
  };
  if (!busy && !answer) box.focus();
}
$("ask").onclick = () => {
  dialog("Ask archive");
  renderAsk();
};
refresh().then(() => {
  if (openRecorderOnLoad) $("health").click();
}).catch(failure);
pollRecorder();
setInterval(pollRecorder, 2500);
setInterval(async () => {
  try {
    const health = await api("health");
    if (
      health.last_scan !== lib.watch?.timestamp ||
      lib.stats?.ready !== health.jobs.ready
    )
      await refresh();
  } catch (e) {
    liveRecorder = {state: "disconnected", label: "Archive offline"};
    renderRecorderStatus();
  }
}, 12000);
