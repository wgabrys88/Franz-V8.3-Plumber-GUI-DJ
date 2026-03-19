"use strict";

const BASE = location.origin;
const EL = (id) => document.getElementById(id);
const QS = (sel, ctx) => (ctx || document).querySelector(sel);
const QSA = (sel, ctx) => (ctx || document).querySelectorAll(sel);

const AGENTS = {
  precise: `You are a chess grandmaster analyzing a board position.
The user shows a chessboard screenshot and asks about it.
Answer in exactly 2 sentences.
Sentence 1: name the source square like e2 or d7.
Sentence 2: name the destination square.
Use standard notation: columns a-h left to right, rows 1-8 bottom to top.
Example: The rook on a1 is best. It should go to a5.
Analyze the position methodically.`,
  creative: `You are a chess grandmaster analyzing a board position.
The user shows a chessboard screenshot and asks about it.
Answer in exactly 2 sentences.
Sentence 1: name the source square like e2 or d7.
Sentence 2: name the destination square.
Use standard notation: columns a-h left to right, rows 1-8 bottom to top.
Example: The rook on a1 is best. It should go to a5.
Find surprising or aggressive moves.`,
  spatial: `You are a chess grandmaster analyzing a board position.
The user shows a chessboard screenshot and asks about it.
Answer in exactly 2 sentences.
Sentence 1: name the source square like e2 or d7.
Sentence 2: name the destination square.
Use standard notation: columns a-h left to right, rows 1-8 bottom to top.
Example: The rook on a1 is best. It should go to a5.
Focus on piece coordination and board control.`
};

const STATE = {
  entries: [],
  chips: {},
  runDir: "",
  connected: false,
  pollAfter: 0,
  pollTimer: null,
  offlineMode: false,
  replayIdx: 0,
  replayPlaying: false,
  replayTimer: null,
  replaySpeed: 1,
  imgBase: "",
  offlineFiles: {},
  wires: [],
  zoom: 1,
  panX: 0,
  panY: 0,
  _draggingWire: null,
  crossX: 50,
  crossY: 50,
  _syncing: false,
  _polling: false,
  _pollDirty: false,
};

const DOM = {};

function init() {
  DOM.chipLayer = EL("chip-layer");
  DOM.traceBody = EL("trace-body");
  DOM.cdot = EL("cdot");
  DOM.entryCount = EL("entry-count");
  DOM.scrubber = EL("scrubber");
  DOM.speedLabel = EL("speed-label");
  DOM.imgOverlay = EL("img-overlay");
  DOM.imgOverlayImg = EL("img-overlay-img");
  DOM.fileInput = EL("file-input");
  DOM.runPicker = EL("run-picker");
  DOM.arrows = EL("arrows");

  DOM.arrows.innerHTML = '<defs>' +
    '<marker id="ah" markerWidth="6" markerHeight="4" refX="6" refY="2" orient="auto">' +
    '<path d="M0,0 L6,2 L0,4Z"/></marker></defs>';

  EL("btn-load").addEventListener("click", () => DOM.fileInput.click());
  DOM.fileInput.addEventListener("change", onFolderSelect);
  DOM.runPicker.addEventListener("change", onRunPick);
  EL("btn-dump").addEventListener("click", dumpLog);
  EL("btn-prev").addEventListener("click", replayPrev);
  EL("btn-play").addEventListener("click", replayToggle);
  EL("btn-next").addEventListener("click", replayNext);
  EL("btn-slower").addEventListener("click", () => replaySetSpeed(STATE.replaySpeed * 0.5));
  EL("btn-faster").addEventListener("click", () => replaySetSpeed(STATE.replaySpeed * 2));
  DOM.scrubber.addEventListener("input", onScrub);
  DOM.imgOverlay.addEventListener("click", () => { DOM.imgOverlay.style.display = "none"; });

  initZoomPan();
  initDivider();
  connectSSE();
}

function applyTransform() {
  DOM.chipLayer.style.transform = "translate(" + STATE.panX + "px," + STATE.panY + "px) scale(" + STATE.zoom + ")";
}

function initZoomPan() {
  const container = DOM.chipLayer.parentElement;
  let panning = false, startMX = 0, startMY = 0, startPX = 0, startPY = 0;

  container.addEventListener("wheel", (e) => {
    e.preventDefault();
    const rect = container.getBoundingClientRect();
    const mx = e.clientX - rect.left;
    const my = e.clientY - rect.top;
    const wx = (mx - STATE.panX) / STATE.zoom;
    const wy = (my - STATE.panY) / STATE.zoom;
    const prev = STATE.zoom;
    STATE.zoom = Math.max(0.15, Math.min(3, STATE.zoom * (e.deltaY < 0 ? 1.1 : 0.9)));
    STATE.panX = mx - wx * STATE.zoom;
    STATE.panY = my - wy * STATE.zoom;
    applyTransform();
    redrawArrows();
  }, { passive: false });

  container.addEventListener("mousedown", (e) => {
    if (e.target !== container && e.target !== DOM.chipLayer && e.target !== DOM.arrows) return;
    panning = true;
    startMX = e.clientX; startMY = e.clientY;
    startPX = STATE.panX; startPY = STATE.panY;
    container.style.cursor = "grabbing";
    e.preventDefault();
  });

  document.addEventListener("mousemove", (e) => {
    if (!panning) return;
    STATE.panX = startPX + (e.clientX - startMX);
    STATE.panY = startPY + (e.clientY - startMY);
    applyTransform();
    redrawArrows();
  });

  document.addEventListener("mouseup", () => {
    if (!panning) return;
    panning = false;
    container.style.cursor = "";
  });
}

function initDivider() {
  const divider = EL("divider");
  const trace = EL("trace");
  let dragging = false;
  let startX = 0;
  let startW = 0;

  divider.addEventListener("mousedown", (e) => {
    dragging = true;
    startX = e.clientX;
    startW = trace.offsetWidth;
    divider.classList.add("dragging");
    document.body.style.cursor = "col-resize";
    document.body.style.userSelect = "none";
    e.preventDefault();
  });

  document.addEventListener("mousemove", (e) => {
    if (!dragging) return;
    const delta = startX - e.clientX;
    const w = Math.max(120, Math.min(window.innerWidth * 0.6, startW + delta));
    trace.style.width = w + "px";
    redrawArrows();
  });

  document.addEventListener("mouseup", () => {
    if (!dragging) return;
    dragging = false;
    divider.classList.remove("dragging");
    document.body.style.cursor = "";
    document.body.style.userSelect = "";
  });
}

function connectSSE() {
  const es = new EventSource(BASE + "/events");
  es.addEventListener("connected", () => {
    STATE.connected = true;
    DOM.cdot.classList.add("live");
    fetchReady();
  });
  es.addEventListener("update", () => pollLogs());
  es.onerror = () => {
    STATE.connected = false;
    DOM.cdot.classList.remove("live");
  };
}

function fetchReady() {
  fetch(BASE + "/ready").then(r => r.json()).then(d => {
    STATE.runDir = d.run_dir || "";
    STATE.imgBase = BASE + "/images/";
    STATE.region = d.region || "";
    STATE.scale = d.scale || 1;
    pollLogs();
    for (const [name, sys] of Object.entries(AGENTS)) {
      const chip = getOrCreateChip(name, "VLM", "vision");
      const ta = QS(".chip-pane.sys textarea", chip);
      if (ta && !ta.value) ta.value = sys;
    }
  }).catch(() => {});
}

function pollLogs() {
  if (STATE.offlineMode) return;
  if (STATE._polling) { STATE._pollDirty = true; return; }
  STATE._polling = true;
  fetch(BASE + "/logs?after=" + STATE.pollAfter).then(r => r.json()).then(d => {
    if (d.lines && d.lines.length > 0) {
      for (const entry of d.lines) processEntry(entry);
      STATE.pollAfter = d.total || (STATE.pollAfter + d.lines.length);
    }
  }).catch(() => {}).finally(() => {
    STATE._polling = false;
    if (STATE._pollDirty) { STATE._pollDirty = false; pollLogs(); }
  });
}

function processEntry(entry) {
  STATE.entries.push(entry);
  addTraceRow(entry, STATE.entries.length - 1);
  updateChips(entry);
  DOM.entryCount.textContent = STATE.entries.length + " entries";
  DOM.scrubber.max = Math.max(0, STATE.entries.length - 1);
  DOM.scrubber.value = STATE.entries.length - 1;
}

function fmtTs(ts) {
  if (!ts) return "";
  const d = new Date(ts * 1000);
  return d.toLocaleTimeString("en-GB", { hour12: false }) + "." + String(d.getMilliseconds()).padStart(3, "0");
}

function addTraceRow(entry, idx) {
  const row = document.createElement("div");
  row.className = "tr" + (entry.error ? " err" : "");
  row.dataset.idx = idx;

  let html = '<span class="tr-t">' + fmtTs(entry.ts) + "</span>";
  html += '<span class="tr-e">' + esc(entry.event || "") + "</span>";
  html += '<span class="tr-a">' + esc(entry.agent || "") + "</span>";
  html += '<span class="tr-l">' + esc(entry.label || "");
  if (entry.finish_reason) {
    const cls = entry.finish_reason === "stop" ? "stop" : entry.finish_reason === "length" ? "length" : "error";
    html += ' <span class="fr-badge ' + cls + '">' + esc(entry.finish_reason) + "</span>";
  }
  if (entry.duration) html += " " + entry.duration.toFixed(1) + "s";
  if (entry.tokens) html += " " + entry.tokens + "tok";
  html += "</span>";

  const fields = entry.fields || {};
  const extras = [];
  if (fields.vlm_reply) extras.push("REPLY: " + fields.vlm_reply.substring(0, 200));
  if (fields.system_prompt) extras.push("SYS: " + fields.system_prompt.substring(0, 120));
  if (fields.user_message) extras.push("USR: " + fields.user_message.substring(0, 120));
  if (extras.length) html += '<div class="tr-f">' + esc(extras.join(" | ")) + "</div>";

  row.innerHTML = html;
  row.addEventListener("click", () => highlightEntry(idx));
  DOM.traceBody.appendChild(row);
  DOM.traceBody.scrollTop = DOM.traceBody.scrollHeight;
}

function highlightEntry(idx) {
  QSA(".tr.hl", DOM.traceBody).forEach(el => el.classList.remove("hl"));
  const rows = QSA(".tr", DOM.traceBody);
  if (rows[idx]) rows[idx].classList.add("hl");
  const entry = STATE.entries[idx];
  if (entry && entry.image) showImage(entry.image);
}

function showImage(filename) {
  if (!filename) return;
  if (STATE.offlineMode) {
    const blob = STATE.offlineFiles[filename];
    if (!blob) return;
    DOM.imgOverlayImg.src = URL.createObjectURL(blob);
  } else {
    DOM.imgOverlayImg.src = STATE.imgBase + filename;
  }
  DOM.imgOverlay.style.display = "flex";
}

function esc(s) {
  const d = document.createElement("div");
  d.textContent = s;
  return d.innerHTML;
}

function updateChips(entry) {
  const ev = entry.event || "";
  const agent = entry.agent || "";
  const from = entry.from || "";
  const to = entry.to || "";
  let chipId = null;

  if (ev === "vlm_forward") {
    const id = agent || from;
    const chip = getOrCreateChip(id, "VLM", "vision");
    setChipState(chip, "active");
    const fields = entry.fields || {};
    setPaneText(chip, "sys", fields.system_prompt || "");
    setPaneText(chip, "usr", fields.user_message || "");
    setPaneText(chip, "reply", "");
    if (entry.image) setChipImage(chip, "input", entry.image);
    chipId = id;
  }
  else if (ev === "vlm_response") {
    const id = agent || to;
    const chip = getOrCreateChip(id, "VLM", "vision");
    const fields = entry.fields || {};
    setPaneText(chip, "reply", fields.vlm_reply || "");
    setChipState(chip, entry.error ? "err" : "consensus");
    chipId = id;
  }
  else if (ev === "vlm_error") {
    const id = agent || to;
    const chip = getOrCreateChip(id, "VLM", "vision");
    setChipState(chip, "err");
    setPaneText(chip, "reply", "ERROR: " + (entry.label || ""));
    chipId = id;
  }
  else if (ev === "agent_proposal") {
    const id = agent;
    if (id) {
      const chip = getOrCreateChip(id, "VLM", "vision");
      const fields = entry.fields || {};
      const replyText = fields.reply || fields.vlm_reply || entry.label || "";
      setPaneText(chip, "reply", replyText);
      setChipState(chip, "consensus");
      chipId = id;
      if (replyText) fireWires(id, replyText);
    }
  }
  else if (ev === "agent_executed") {
    const id = agent;
    if (id && STATE.chips[id]) {
      const chip = STATE.chips[id];
      gsap.fromTo(chip, { scale: 1.06 }, { scale: 1, duration: 0.4, ease: "power2.out" });
      chipId = id;
    }
  }
}

function getOrCreateChip(id, icon, layout) {
  if (STATE.chips[id]) return STATE.chips[id];

  const chip = document.createElement("div");
  chip.className = "chip" + (layout === "text" ? " no-imgs" : "");
  chip.dataset.chipId = id;

  const defaultSys = AGENTS[id] || "";

  let body = '<div class="chip-head">' +
      '<span class="chip-icon">' + esc(icon || "?") + '</span>' +
      '<span class="chip-name">' + esc(id) + '</span>' +
      '<span class="chip-ts"></span>' +
    '</div><div class="chip-body">';

  if (layout !== "text") {
    body += '<div class="chip-imgs">' +
      '<div class="chip-img-slot" data-slot="input"><span class="tag">IN</span><span class="ph">--</span><img alt=""/></div>' +
      '<div class="chip-img-slot" data-slot="output"><span class="tag">OUT</span><span class="ph">--</span><img alt=""/></div>' +
      '<div class="chip-cross"></div>' +
      '</div>';
  }

  body += '<div class="chip-pane-label">SYS</div><div class="chip-pane sys"><textarea>' + esc(defaultSys) + '</textarea></div>' +
    '<div class="chip-pane-label">USR</div><div class="chip-pane usr"><textarea></textarea></div>' +
    '<div class="chip-pane-label">REPLY</div><div class="chip-pane reply"><span class="ph">--</span></div>' +
    '<div class="chip-controls">' +
    '<label><input type="checkbox" class="chk-execute"/> execute</label>' +
    '<label><input type="checkbox" class="chk-continue"/> auto continue</label>' +
    '</div>' +
    '</div>';

  chip.innerHTML = body;

  const wireIn = document.createElement("div");
  wireIn.className = "wire-dot wire-in";
  wireIn.dataset.chipId = id;
  chip.appendChild(wireIn);

  const wireOut = document.createElement("div");
  wireOut.className = "wire-dot wire-out";
  wireOut.dataset.chipId = id;
  chip.appendChild(wireOut);

  wireOut.addEventListener("mousedown", (e) => {
    e.stopPropagation();
    e.preventDefault();
    const tmp = document.createElementNS("http://www.w3.org/2000/svg", "path");
    tmp.setAttribute("class", "wire-temp");
    DOM.arrows.appendChild(tmp);
    STATE._draggingWire = { from: id, path: tmp };

    const onMove = (ev) => {
      const cr = DOM.chipLayer.getBoundingClientRect();
      const mx = (ev.clientX - cr.left - STATE.panX) / STATE.zoom;
      const my = (ev.clientY - cr.top - STATE.panY) / STATE.zoom;
      const ox = chip.offsetLeft + chip.offsetWidth;
      const oy = chip.offsetTop + chip.offsetHeight / 2;
      const dx = (mx - ox) * 0.4;
      tmp.setAttribute("d", "M" + ox + "," + oy + " C" + (ox + dx) + "," + oy + " " + (mx - dx) + "," + my + " " + mx + "," + my);
    };

    const onUp = (ev) => {
      document.removeEventListener("mousemove", onMove);
      document.removeEventListener("mouseup", onUp);
      tmp.remove();
      STATE._draggingWire = null;
      const target = document.elementFromPoint(ev.clientX, ev.clientY);
      if (target && target.classList.contains("wire-in")) {
        const toId = target.dataset.chipId;
        if (toId && toId !== id && !STATE.wires.find(w => w.from === id && w.to === toId)) {
          STATE.wires.push({ from: id, to: toId });
          redrawArrows();
        }
      }
    };

    document.addEventListener("mousemove", onMove);
    document.addEventListener("mouseup", onUp);
  });

  const chkContinue = QS(".chk-continue", chip);
  const chkExecute = QS(".chk-execute", chip);
  const sysTa = QS(".chip-pane.sys textarea", chip);
  const usrTa = QS(".chip-pane.usr textarea", chip);

  chkContinue.addEventListener("change", () => {
    const payload = chkContinue.checked
      ? {
          agent: id,
          recipients: ["log"],
          log_event: "agent_start",
          log_label: "start " + id,
          log_fields: {
            system: sysTa.value,
            user: usrTa.value,
            execute: chkExecute.checked,
            auto_continue: true
          }
        }
      : {
          agent: id,
          recipients: ["log"],
          log_event: "agent_stop",
          log_label: "stop " + id,
          log_fields: {}
        };
    fetch(BASE + "/route", {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify(payload)
    }).catch(() => {});
  });

  makeDraggable(chip);

  chip.querySelectorAll(".chip-img-slot").forEach(slot => {
    slot.addEventListener("click", (e) => {
      e.stopPropagation();
      const img = slot.querySelector("img");
      if (img && img.src && img.style.display !== "none") {
        DOM.imgOverlayImg.src = img.src;
        DOM.imgOverlay.style.display = "flex";
      }
    });
  });

  const cross = chip.querySelector(".chip-cross");
  if (cross) initChipCross(cross);

  DOM.chipLayer.appendChild(chip);
  STATE.chips[id] = chip;
  return chip;
}

function makeDraggable(chip) {
  const head = QS(".chip-head", chip);
  let dragging = false, ox = 0, oy = 0;

  head.addEventListener("mousedown", (e) => {
    dragging = true;
    chip.style.position = "absolute";
    ox = e.clientX - chip.offsetLeft;
    oy = e.clientY - chip.offsetTop;
    chip.style.zIndex = 100;
    e.preventDefault();
  });

  document.addEventListener("mousemove", (e) => {
    if (!dragging) return;
    chip.style.left = (e.clientX - ox) + "px";
    chip.style.top = (e.clientY - oy) + "px";
    redrawArrows();
  });

  document.addEventListener("mouseup", () => {
    if (!dragging) return;
    dragging = false;
    chip.style.zIndex = 2;
    chip.classList.add("pinned");
  });

  const ro = new ResizeObserver(() => syncChipSize(chip));
  ro.observe(chip);
}

function syncChipSize(source) {
  if (STATE._syncing) return;
  STATE._syncing = true;
  const w = source.style.width || source.offsetWidth + "px";
  const h = source.style.height || source.offsetHeight + "px";
  for (const c of Object.values(STATE.chips)) {
    if (c === source) continue;
    c.style.width = w;
    c.style.height = h;
  }
  STATE._syncing = false;
  redrawArrows();
}

function initChipCross(cross) {
  const imgs = cross.parentElement;
  let dragging = false;

  cross.addEventListener("mousedown", (e) => {
    dragging = true;
    document.body.style.cursor = "move";
    document.body.style.userSelect = "none";
    e.preventDefault();
    e.stopPropagation();
  });

  document.addEventListener("mousemove", (e) => {
    if (!dragging) return;
    const chip = imgs.closest(".chip");
    const imgsRect = imgs.getBoundingClientRect();
    const xPct = Math.max(20, Math.min(80, ((e.clientX - imgsRect.left) / imgsRect.width) * 100));
    const newH = Math.max(40, Math.min(300, e.clientY - imgsRect.top));
    applyChipCross(xPct, newH);
  });

  document.addEventListener("mouseup", () => {
    if (!dragging) return;
    dragging = false;
    document.body.style.cursor = "";
    document.body.style.userSelect = "";
  });
}

function applyChipCross(xPct, height) {
  STATE.crossX = xPct;
  STATE.crossY = height;
  for (const c of Object.values(STATE.chips)) {
    const imgs = QS(".chip-imgs", c);
    if (!imgs) continue;
    imgs.style.gridTemplateColumns = xPct + "% " + (100 - xPct) + "%";
    imgs.style.height = height + "px";
    const cr = QS(".chip-cross", c);
    if (cr) cr.style.left = xPct + "%";
  }
}

function setChipState(chip, cls) {
  chip.classList.remove("active", "consensus", "err");
  chip.classList.add(cls);
  const tsEl = QS(".chip-ts", chip);
  if (tsEl) tsEl.textContent = new Date().toLocaleTimeString("en-GB", { hour12: false });
  gsap.fromTo(chip, { scale: 1.03 }, { scale: 1, duration: 0.3, ease: "power2.out" });
  redrawArrows();
}

function setPaneText(chip, cls, text) {
  const pane = QS(".chip-pane." + cls, chip);
  if (!pane) return;
  const ta = QS("textarea", pane);
  if (ta) {
    ta.value = text || "";
  } else if (text) {
    pane.textContent = text;
  } else {
    pane.innerHTML = '<span class="ph">--</span>';
  }
}

function setChipImage(chip, slot, filename) {
  const el = QS('.chip-img-slot[data-slot="' + slot + '"] img', chip);
  if (!el) return;
  if (STATE.offlineMode) {
    const blob = STATE.offlineFiles[filename];
    if (!blob) return;
    el.src = URL.createObjectURL(blob);
  } else {
    el.src = STATE.imgBase + filename;
  }
  el.style.display = "block";
  const ph = QS('.chip-img-slot[data-slot="' + slot + '"] .ph', chip);
  if (ph) ph.style.display = "none";
}

function fireWires(sourceId, replyText) {
  for (const w of STATE.wires) {
    if (w.from !== sourceId) continue;
    const tc = STATE.chips[w.to];
    if (!tc) continue;
    const usrTa = QS(".chip-pane.usr textarea", tc);
    if (usrTa) usrTa.value = replyText;

    const key = w.from + ">" + w.to;
    const wirePath = QS('path[data-wire="' + key + '"]', DOM.arrows);
    if (wirePath) {
      wirePath.classList.add("wire-glow");
      setTimeout(() => wirePath.classList.remove("wire-glow"), 1500);
    }

    const rp = (url, body) => fetch(url, { method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(body) }).catch(() => {});
    rp(BASE + "/route", { agent: sourceId, recipients: ["log"], log_event: "agent_wire", log_label: sourceId + ">" + w.to, log_fields: { to: w.to, text: replyText.substring(0, 200) } });

    const chkContinue = QS(".chk-continue", tc);
    if (chkContinue && chkContinue.checked) {
      const chkExecute = QS(".chk-execute", tc);
      const sysTa = QS(".chip-pane.sys textarea", tc);
      rp(BASE + "/route", { agent: w.to, recipients: ["log"], log_event: "agent_stop", log_label: "stop " + w.to, log_fields: {} }).then(() => {
        rp(BASE + "/route", { agent: w.to, recipients: ["log"], log_event: "agent_start", log_label: "wire start " + w.to, log_fields: { system: sysTa ? sysTa.value : "", user: replyText, execute: chkExecute ? chkExecute.checked : false, auto_continue: true } });
      });
    }
  }
}

function redrawArrows() {
  QSA("path:not(.wire-temp)", DOM.arrows).forEach(p => p.remove());
  const sw = DOM.chipLayer.scrollWidth;
  const sh = DOM.chipLayer.scrollHeight;
  DOM.arrows.setAttribute("width", sw);
  DOM.arrows.setAttribute("height", sh);
  DOM.arrows.style.width = sw + "px";
  DOM.arrows.style.height = sh + "px";
  for (const w of STATE.wires) {
    const fc = STATE.chips[w.from];
    const tc = STATE.chips[w.to];
    if (!fc || !tc) continue;
    const x1 = fc.offsetLeft + fc.offsetWidth;
    const y1 = fc.offsetTop + fc.offsetHeight / 2;
    const x2 = tc.offsetLeft;
    const y2 = tc.offsetTop + tc.offsetHeight / 2;
    const dx = (x2 - x1) * 0.4;
    const path = document.createElementNS("http://www.w3.org/2000/svg", "path");
    path.setAttribute("d", "M" + x1 + "," + y1 + " C" + (x1 + dx) + "," + y1 + " " + (x2 - dx) + "," + y2 + " " + x2 + "," + y2);
    path.setAttribute("data-wire", w.from + ">" + w.to);
    path.setAttribute("marker-end", "url(#ah)");
    path.addEventListener("click", () => {
      STATE.wires = STATE.wires.filter(x => !(x.from === w.from && x.to === w.to));
      redrawArrows();
    });
    DOM.arrows.appendChild(path);
  }
}

function dumpLog() {
  const text = STATE.entries.map(e => JSON.stringify(e)).join("\n") + "\n";
  const blob = new Blob([text], { type: "application/x-ndjson" });
  const a = document.createElement("a");
  a.href = URL.createObjectURL(blob);
  a.download = "dashboard_log.jsonl";
  a.click();
}

function onFolderSelect(e) {
  const files = Array.from(e.target.files);
  if (!files.length) return;

  const runs = {};
  for (const f of files) {
    const parts = f.webkitRelativePath.split("/");
    if (f.name === "log.jsonl") {
      const runKey = parts.slice(0, -1).join("/");
      runs[runKey] = runs[runKey] || {};
      runs[runKey].log = f;
    }
    if (parts.includes("images") && f.name.endsWith(".png")) {
      const imgIdx = parts.indexOf("images");
      const runKey = parts.slice(0, imgIdx).join("/");
      runs[runKey] = runs[runKey] || {};
      runs[runKey].images = runs[runKey].images || {};
      runs[runKey].images[f.name] = f;
    }
  }

  const runKeys = Object.keys(runs).filter(k => runs[k].log).sort();
  if (!runKeys.length) {
    DOM.entryCount.textContent = "no log.jsonl found";
    return;
  }

  STATE._offlineRuns = runs;

  if (runKeys.length === 1) {
    DOM.runPicker.style.display = "none";
    loadRun(runKeys[0]);
    return;
  }

  DOM.runPicker.innerHTML = "";
  for (const k of runKeys) {
    const opt = document.createElement("option");
    opt.value = k;
    opt.textContent = k.split("/").pop() || k;
    DOM.runPicker.appendChild(opt);
  }
  DOM.runPicker.style.display = "";
  loadRun(runKeys[runKeys.length - 1]);
  DOM.runPicker.value = runKeys[runKeys.length - 1];
}

function onRunPick() {
  const key = DOM.runPicker.value;
  if (key) loadRun(key);
}

function loadRun(runKey) {
  const run = STATE._offlineRuns[runKey];
  if (!run || !run.log) return;

  STATE.offlineMode = true;
  STATE.entries = [];
  STATE.chips = {};
  STATE.wires = [];
  STATE.pollAfter = 0;
  STATE.offlineFiles = run.images || {};
  DOM.traceBody.innerHTML = "";
  QSA(".chip", DOM.chipLayer).forEach(c => c.remove());
  DOM.cdot.classList.remove("live");
  DOM.entryCount.textContent = "loading...";

  const reader = new FileReader();
  reader.onload = () => {
    const lines = reader.result.split("\n").filter(l => l.trim());
    STATE.replayIdx = 0;
    DOM.scrubber.max = Math.max(0, lines.length - 1);
    DOM.scrubber.value = 0;

    for (const line of lines) {
      try { processEntry(JSON.parse(line)); } catch (_) {}
    }
    const label = runKey.split("/").pop() || runKey;
    DOM.entryCount.textContent = STATE.entries.length + " entries (" + label + ")";
  };
  reader.readAsText(run.log);
}

function onScrub() {
  const idx = parseInt(DOM.scrubber.value, 10);
  highlightEntry(idx);
}

function replayToggle() {
  STATE.replayPlaying = !STATE.replayPlaying;
  EL("btn-play").textContent = STATE.replayPlaying ? "|| PAUSE" : "> PLAY";
  if (STATE.replayPlaying) replayTick();
  else if (STATE.replayTimer) { clearTimeout(STATE.replayTimer); STATE.replayTimer = null; }
}

function replayTick() {
  if (!STATE.replayPlaying) return;
  if (STATE.replayIdx >= STATE.entries.length - 1) {
    STATE.replayPlaying = false;
    EL("btn-play").textContent = "> PLAY";
    return;
  }
  STATE.replayIdx++;
  DOM.scrubber.value = STATE.replayIdx;
  highlightEntry(STATE.replayIdx);
  const delay = Math.max(50, 500 / STATE.replaySpeed);
  STATE.replayTimer = setTimeout(replayTick, delay);
}

function replayPrev() {
  if (STATE.replayIdx > 0) {
    STATE.replayIdx--;
    DOM.scrubber.value = STATE.replayIdx;
    highlightEntry(STATE.replayIdx);
  }
}

function replayNext() {
  if (STATE.replayIdx < STATE.entries.length - 1) {
    STATE.replayIdx++;
    DOM.scrubber.value = STATE.replayIdx;
    highlightEntry(STATE.replayIdx);
  }
}

function replaySetSpeed(s) {
  STATE.replaySpeed = Math.max(0.25, Math.min(16, s));
  DOM.speedLabel.textContent = STATE.replaySpeed + "x";
}

document.addEventListener("DOMContentLoaded", init);
