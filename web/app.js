"use strict";
/* Consola de inspección: una sola página, sin dependencias externas (la planta puede no tener Internet). */

// ======================= utilidades =======================
const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => [...root.querySelectorAll(sel)];
const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const num = (v, d = 1) => (v === null || v === undefined || Number.isNaN(v) ? "—" : Number(v).toLocaleString("es", { minimumFractionDigits: d, maximumFractionDigits: d }));
const pct = (v, d = 1) => (v === null || v === undefined ? "—" : `${num(v * 100, d)} %`);
const sc = (v) => (v === null || v === undefined ? "—" : Number(v).toFixed(4));
const when = (iso) => (iso ? new Date(iso).toLocaleString("es", { dateStyle: "short", timeStyle: "medium" }) : "—");
const plural = (n, a, b) => `${n} ${n === 1 ? a : b}`;

async function api(path, opts = {}) {
  const o = { ...opts };
  if (o.json !== undefined) {
    o.body = JSON.stringify(o.json);
    o.headers = { "Content-Type": "application/json", ...(o.headers || {}) };
    delete o.json;
  }
  const r = await fetch(path, o);
  const ct = r.headers.get("content-type") || "";
  const body = ct.includes("json") ? await r.json() : await r.text();
  if (!r.ok) {
    let msg = body && body.detail ? body.detail : body;
    if (Array.isArray(msg)) msg = msg.map((e) => e.msg).join("; ");
    throw new Error(typeof msg === "string" ? msg : `Error ${r.status}`);
  }
  return body;
}
const post = (p, json) => api(p, { method: "POST", json: json ?? {} });
const patch = (p, json) => api(p, { method: "PATCH", json });
const put = (p, json) => api(p, { method: "PUT", json });
const del = (p) => api(p, { method: "DELETE" });

function toast(msg, kind = "") {
  const el = document.createElement("div");
  el.className = `toast ${kind}`;
  el.textContent = msg;
  $("#toasts").append(el);
  setTimeout(() => el.remove(), kind === "bad" ? 9000 : 4500);
}

/** Ejecuta una acción con el botón ocupado y muestra el error si falla. */
async function act(btn, fn, okMsg) {
  if (btn) { btn.disabled = true; btn.classList.add("busy"); }
  try {
    const r = await fn();
    if (okMsg) toast(typeof okMsg === "function" ? okMsg(r) : okMsg, "ok");
    return r;
  } catch (e) {
    toast(e.message, "bad");
    return undefined;
  } finally {
    if (btn) { btn.disabled = false; btn.classList.remove("busy"); }
  }
}

// Motivos por los que un producto no se pudo inspeccionar (vision/pipeline.py)
const REASON = {
  borde: "incompleto en el cuadro (tocaba el borde)",
  forma: "la forma no coincide con el tamaño del SKU (fragmento, tapado o mal segmentado)",
  desenfoque: "imagen movida o desenfocada",
  sin_cuadros: "no hubo ningún cuadro con el producto completo a la vista",
  protrusion: "algo sobresale del contorno del envase",
  "tamaño": "el producto es más chico que el SKU: le falta un pedazo",
  excedente: "el producto es más largo que el SKU",
  obstruido: "la anomalía está donde una mano u otro objeto toca o tapa el producto: no se puede juzgar",
  sin_original: "sin imagen original: recorte de una versión anterior, no se puede regenerar",
};
const reasonText = (r) => (r ? REASON[r] || r : "");
function qualityKv(q) {
  if (!q) return "";
  const parts = [];
  if (q.coverage !== undefined) parts.push(`<dt>Cobertura del contorno</dt><dd>${num(q.coverage * 100, 0)} %${q.fill !== undefined && q.fill < 0.95 ? ` <span class="faint">(${num((1 - q.fill) * 100, 0)} % de la mancha fuera del envase: mano o sombra)</span>` : ""}</dd>`);
  if (q.length_ratio !== undefined || q.area_ratio !== undefined) parts.push(`<dt>Tamaño frente al SKU</dt><dd>${q.length_ratio !== undefined ? `largo ${num(q.length_ratio * 100, 1)} %` : ""}${q.area_ratio !== undefined ? ` · área ${num(q.area_ratio * 100, 1)} %` : ""}</dd>`);
  else if (q.size_ratio !== undefined) parts.push(`<dt>Tamaño frente al SKU</dt><dd>${num(q.size_ratio * 100, 0)} %</dd>`);
  if (q.sharpness !== undefined) parts.push(`<dt>Nitidez</dt><dd>${num(q.sharpness, 0)}</dd>`);
  if (q.gain) parts.push(`<dt>Corrección de luz</dt><dd>× ${q.gain.map((g) => num(g, 2)).join(" / ")}</dd>`);
  if (q.reasons && Object.keys(q.reasons).length) parts.push(`<dt>Cuadros descartados</dt><dd>${Object.entries(q.reasons).map(([k, n]) => `${n} ${esc(k)}`).join(", ")}</dd>`);
  return parts.join("");
}
const DEC = {
  ok: ["Conforme", "ok"], defect: ["Defecto", "bad"], unknown_sku: ["SKU desconocido", "warn"],
  wrong_sku: ["SKU incorrecto", "warn"], no_model: ["Sin modelo", "neutral"], not_inspected: ["No inspeccionado", "neutral"],
};
const decPill = (d) => { const [t, k] = DEC[d] || [d, "neutral"]; return `<span class="pill ${k}">${esc(t)}</span>`; };
const SYN = { corte: "Corte", agujero: "Agujero", explosion: "Explosión", etiqueta_tapada: "Etiqueta tapada" };
const CAM_STATE = { running: ["En marcha", "ok"], connecting: ["Conectando", "warn"], reconnecting: ["Reconectando", "warn"], stopped: ["Detenida", "neutral"], error: ["Error", "bad"] };

// ======================= estado global (WebSocket) =======================
const G = { m: null, skus: [], listeners: new Set() };
function onMetrics(fn) { G.listeners.add(fn); if (G.m) fn(G.m); return () => G.listeners.delete(fn); }

function connectWS() {
  const ws = new WebSocket(`${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/ws/metrics`);
  ws.onmessage = (ev) => { G.m = JSON.parse(ev.data); renderTop(G.m); G.listeners.forEach((f) => f(G.m)); };
  ws.onclose = () => { $("#tb-cam").innerHTML = `<span class="pill bad">Sin conexión con el servidor</span>`; setTimeout(connectWS, 1500); };
}

let lastJobState = {};
function renderTop(m) {
  const c = m.camera;
  const [t, k] = CAM_STATE[c.state] || [c.state, "neutral"];
  $("#tb-cam").innerHTML = `<span class="pill ${k}">${esc(t)}</span>`;
  $("#tb-fps").textContent = c.fps ? num(c.fps) : "—";
  const ml = m.ml;
  $("#tb-ml").innerHTML = ml.extractor_error ? `<span class="pill bad">Error</span>` :
    ml.extractor_ready ? `${ml.device === "cuda" ? "GPU" : "CPU"} · ${plural(ml.models_loaded, "modelo", "modelos")}` : `<span class="pill warn">Cargando</span>`;
  $("#tb-live").innerHTML = m.live.running ? `<span class="pill ok">${m.live.total} productos</span>` : `<span class="faint">detenida</span>`;
  const j = (m.jobs || []).find((x) => x.status === "running" || x.status === "queued") || null;
  const box = $("#tb-job");
  if (j) {
    const code = skuCode(j.sku_id);
    box.innerHTML = `<div class="row" style="justify-content:space-between;font-size:.8rem"><span>Entrenando <b>${esc(code)}</b>: ${esc(j.stage)}</span><span>${Math.round(j.progress * 100)} %</span></div>
      <div class="progress"><div style="width:${j.progress * 100}%"></div></div>`;
  } else box.innerHTML = "";
  // aviso al terminar un entrenamiento
  for (const x of m.jobs || []) {
    const prev = lastJobState[x.id];
    if (prev && prev !== x.status && (x.status === "done" || x.status === "failed")) {
      if (x.status === "done") toast(`Entrenamiento de ${skuCode(x.sku_id)} terminado`, "ok");
      else toast(`Falló el entrenamiento de ${skuCode(x.sku_id)}: ${x.error}`, "bad");
      G.listeners.forEach((f) => f({ ...m, _jobFinished: x }));
    }
    lastJobState[x.id] = x.status;
  }
  const p = m.process;
  $("#rail-foot").innerHTML = `<div><span>Memoria</span><span>${num(p.rss_mb, 0)} MB</span></div><div><span>CPU</span><span>${num(p.cpu_percent, 0)} %</span></div><div><span>Activo hace</span><span>${num(p.uptime_s / 60, 0)} min</span></div>`;
}
const skuCode = (id) => (G.skus.find((s) => s.id === id) || {}).code || `#${id}`;
async function loadSkus() { G.skus = await api("/api/skus"); return G.skus; }

// ======================= componentes =======================
/** Imagen MJPEG que se reconecta y se cierra al salir de la vista (los navegadores limitan conexiones). */
function stream(img, view = "raw") {
  let alive = true;
  const src = () => `/stream.mjpg?view=${view}&t=${Date.now()}`;
  img.onerror = () => alive && setTimeout(() => alive && (img.src = src()), 1200);
  img.src = src();
  return {
    set(v) { view = v; img.src = src(); },
    close() { alive = false; img.onerror = null; img.src = ""; img.removeAttribute("src"); },
  };
}

function dropZone(el, input, onFiles) {
  el.onclick = () => input.click();
  input.onchange = () => { if (input.files.length) onFiles([...input.files]); input.value = ""; };
  el.ondragover = (e) => { e.preventDefault(); el.classList.add("over"); };
  el.ondragleave = () => el.classList.remove("over");
  el.ondrop = (e) => { e.preventDefault(); el.classList.remove("over"); if (e.dataTransfer.files.length) onFiles([...e.dataTransfer.files]); };
}

function modal(html, onClose) {
  const bg = document.createElement("div");
  bg.className = "modal-bg";
  bg.innerHTML = `<div class="modal" role="dialog" aria-modal="true"><button class="x ghost" aria-label="Cerrar">Cerrar</button>${html}</div>`;
  const close = () => { bg.remove(); document.removeEventListener("keydown", key); onClose && onClose(); };
  const key = (e) => e.key === "Escape" && close();
  bg.onclick = (e) => e.target === bg && close();
  $(".x", bg).onclick = close;
  document.addEventListener("keydown", key);
  document.body.append(bg);
  return { el: $(".modal", bg), close };
}

function confirmBox(text) { return window.confirm(text); }

const tip = {
  show(e, html) { const t = $("#tip"); t.innerHTML = html; t.style.display = "block"; tip.move(e); },
  move(e) { const t = $("#tip"); const x = Math.min(e.clientX + 14, innerWidth - t.offsetWidth - 8); t.style.left = `${x}px`; t.style.top = `${e.clientY + 14}px`; },
  hide() { $("#tip").style.display = "none"; },
};

function rate(o) { return o ? `${pct(o.rate)} <span class="faint">(${o.hits}/${o.n})</span>` : `<span class="faint">sin datos</span>`; }

/** Igual que trainer.evaluate() en el servidor: tasas para un umbral, sin reentrenar. */
function evaluate(m, thr) {
  const r = (items, above = true) => {
    if (!items || !items.length) return null;
    const hits = items.filter((it) => (it.score > thr) === above).length;
    return { rate: hits / items.length, hits, n: items.length };
  };
  const synth = {};
  for (const t of Object.keys(SYN)) synth[t] = r((m.synthetic || []).filter((x) => x.type === t));
  return { threshold: thr, false_reject_test: r(m.test_good), false_reject_cv: r(m.oof), recall_real_defects: r(m.defect), synthetic_detection: synth };
}

/**
 * Franja de puntajes: cada muestra es un punto frente al umbral (línea roja arrastrable).
 * Filas: entrenamiento (puntaje fuera de muestra), prueba no vista, defectos reales, sintéticos.
 */
function scoreStrip(el, metrics, thr, { onDrag, onCommit, onPick } = {}) {
  const rows = [
    { key: "oof", label: "Entrenamiento", color: "var(--s1)", items: metrics.oof || [] },
    { key: "test_good", label: "Prueba (no vistas)", color: "var(--s2)", items: metrics.test_good || [] },
    { key: "defect", label: "Defectos reales", color: "var(--s3)", items: metrics.defect || [] },
    { key: "synthetic", label: "Sintéticos", color: "var(--neutral)", hollow: true, items: metrics.synthetic || [] },
  ];
  const all = rows.flatMap((r) => r.items.map((i) => i.score));
  const W = Math.max(360, el.clientWidth || 600), L = 140, R = 16, rowH = 34, T = 26, H = T + rows.length * rowH + 30;
  let xmax = Math.max(thr * 1.6, ...all) * 1.05 || 1;
  const x = (v) => L + (Math.min(v, xmax) / xmax) * (W - L - R);
  const inv = (px) => Math.max(0, ((px - L) / (W - L - R)) * xmax);
  const ticks = [];
  for (let i = 0; i <= 5; i++) ticks.push((xmax * i) / 5);
  const jitter = (i) => ((Math.sin(i * 12.9898) * 43758.5453) % 1 + 1) % 1;
  let dots = "";
  rows.forEach((r, ri) => {
    const cy = T + ri * rowH + rowH / 2;
    dots += `<text x="${L - 12}" y="${cy + 4}" text-anchor="end">${esc(r.label)} (${r.items.length})</text>`;
    dots += `<line x1="${L}" x2="${W - R}" y1="${cy}" y2="${cy}" stroke="var(--line-2)"/>`;
    r.items.forEach((it, i) => {
      const y = cy + (jitter(i + ri * 1000) - 0.5) * (rowH - 14);
      const fill = r.hollow ? "#fff" : r.color;
      dots += `<circle class="dot" data-r="${ri}" data-i="${i}" cx="${x(it.score)}" cy="${y}" r="4.5" fill="${fill}" stroke="${r.hollow ? r.color : "#fff"}" stroke-width="${r.hollow ? 1.6 : 1.5}"/>`;
    });
  });
  el.innerHTML = `<div class="chart"><svg viewBox="0 0 ${W} ${H}" role="img" aria-label="Puntajes de anomalía por muestra frente al umbral">
    <g class="grid">${ticks.map((t) => `<line x1="${x(t)}" x2="${x(t)}" y1="${T}" y2="${H - 26}"/>`).join("")}</g>
    <g class="axis">${ticks.map((t) => `<text x="${x(t)}" y="${H - 10}" text-anchor="middle">${t.toFixed(3)}</text>`).join("")}</g>
    ${dots}
    <g class="thrg"><line class="thr" y1="${T - 4}" y2="${H - 26}"/><rect class="thr-hit" y="${T - 4}" width="18" height="${H - T - 22}"/>
      <rect class="thr-handle" y="${T - 10}" width="14" height="12" rx="3"/><text class="thr-lab" y="${T - 14}" text-anchor="middle" style="fill:var(--bad);font-weight:600"></text></g>
  </svg></div>`;
  const svg = $("svg", el);
  const setThr = (v) => {
    const px = x(v);
    $(".thr", svg).setAttribute("x1", px); $(".thr", svg).setAttribute("x2", px);
    $(".thr-hit", svg).setAttribute("x", px - 9); $(".thr-handle", svg).setAttribute("x", px - 7);
    const lab = $(".thr-lab", svg); lab.setAttribute("x", px); lab.textContent = `umbral ${v.toFixed(4)}`;
  };
  setThr(thr);
  svg.addEventListener("mousemove", (e) => {
    const d = e.target.closest(".dot");
    if (!d) return tip.hide();
    const r = rows[+d.dataset.r], it = r.items[+d.dataset.i];
    tip.show(e, `<b>${esc(r.label)}</b>${r.key === "oof" ? " (puntaje fuera de muestra)" : r.key === "synthetic" ? " (solo verificación)" : ""}<br>Muestra #${it.sample_id}${it.type ? ` · ${esc(SYN[it.type] || it.type)} (sintético)` : ""}<br>Puntaje ${sc(it.score)} · ${it.score > thr ? "sobre" : "bajo"} el umbral`);
  });
  svg.addEventListener("mouseleave", () => tip.hide());
  svg.addEventListener("click", (e) => { const d = e.target.closest(".dot"); if (d && onPick) onPick(rows[+d.dataset.r].items[+d.dataset.i].sample_id); });
  if (onDrag) {
    let drag = false;
    const toV = (e) => { const p = svg.createSVGPoint(); p.x = e.clientX; p.y = e.clientY; return inv(p.matrixTransform(svg.getScreenCTM().inverse()).x); };
    $(".thrg", svg).addEventListener("pointerdown", (e) => { drag = true; svg.setPointerCapture(e.pointerId); e.preventDefault(); });
    svg.addEventListener("pointermove", (e) => { if (!drag) return; thr = toV(e); setThr(thr); onDrag(thr); });
    svg.addEventListener("pointerup", () => { if (drag) { drag = false; onCommit && onCommit(thr); } });
  }
  return { set(v) { thr = v; setThr(v); } };
}

/** Histograma de puntaje/umbral: 1,0 es el umbral de cada producto. */
function ratioHist(el, hist) {
  if (!hist) { el.innerHTML = `<div class="empty">Todavía no hay inspecciones con puntaje.</div>`; return; }
  const W = Math.max(360, el.clientWidth || 700), H = 220, L = 40, B = 28, T = 10, R = 10;
  const e = hist.edges, c = hist.counts, maxC = Math.max(1, ...c), xmax = e[e.length - 1];
  const x = (v) => L + (v / xmax) * (W - L - R), y = (v) => T + (1 - v / maxC) * (H - T - B);
  const bars = c.map((n, i) => {
    const x0 = x(e[i]) + 1, w = Math.max(1, x(e[i + 1]) - x(e[i]) - 2);
    return `<rect class="bar" data-i="${i}" x="${x0}" y="${y(n)}" width="${w}" height="${Math.max(0, H - B - y(n))}" rx="2" fill="${e[i] >= 1 ? "var(--bad)" : "var(--s1)"}"/>
      <rect class="hit" data-i="${i}" x="${x0}" y="${T}" width="${w}" height="${H - B - T}" fill="transparent"/>`;
  }).join("");
  const yt = [0, Math.round(maxC / 2), maxC];
  el.innerHTML = `<div class="chart"><svg viewBox="0 0 ${W} ${H}" role="img" aria-label="Distribución de puntaje relativo al umbral">
    <g class="grid">${yt.map((v) => `<line x1="${L}" x2="${W - R}" y1="${y(v)}" y2="${y(v)}"/>`).join("")}</g>
    <g class="axis">${yt.map((v) => `<text x="${L - 6}" y="${y(v) + 4}" text-anchor="end">${v}</text>`).join("")}
    ${[0, 0.5, 1, 1.5, 2, 2.5, 3].filter((v) => v <= xmax).map((v) => `<text x="${x(v)}" y="${H - 10}" text-anchor="middle">${v.toFixed(1)}</text>`).join("")}</g>
    ${bars}<line class="thr" x1="${x(1)}" x2="${x(1)}" y1="${T}" y2="${H - B}"/>
    <text x="${x(1) + 5}" y="${T + 10}" style="fill:var(--bad);font-weight:600">umbral</text></svg></div>`;
  const svg = $("svg", el);
  svg.addEventListener("mousemove", (ev) => {
    const b = ev.target.closest(".hit");
    if (!b) return tip.hide();
    const i = +b.dataset.i;
    tip.show(ev, `Puntaje/umbral ${e[i].toFixed(2)}–${e[i + 1].toFixed(2)}<br><b>${c[i]}</b> productos`);
  });
  svg.addEventListener("mouseleave", () => tip.hide());
}

// ======================= router =======================
let cleanup = [];
function onLeave(fn) { cleanup.push(fn); }
function every(ms, fn) { fn(); const id = setInterval(fn, ms); onLeave(() => clearInterval(id)); }

const ROUTES = {
  panel: viewPanel, camara: viewCamera, productos: viewSkus, producto: viewSku, probar: viewTest,
  vivo: viewLive, registros: viewRecords, metricas: viewMetrics,
};
async function route() {
  cleanup.forEach((f) => { try { f(); } catch (_) { /* */ } });
  cleanup = [];
  tip.hide();
  const [name, arg] = (location.hash.replace(/^#\/?/, "").split("?")[0] || "panel").split("/");
  const r = ROUTES[name] ? name : "panel";
  $$(".rail a").forEach((a) => a.classList.toggle("on", a.dataset.r === (r === "producto" ? "productos" : r)));
  const v = $("#view");
  v.innerHTML = "";
  try { await ROUTES[r](v, arg); } catch (e) { v.innerHTML = `<div class="note bad">${esc(e.message)}</div>`; }
  window.scrollTo(0, 0);
}
window.addEventListener("hashchange", route);

// ======================= Panel =======================
async function viewPanel(v) {
  await loadSkus();
  const st = await api("/api/stats");
  const cal = await api("/api/calibration");
  const trained = G.skus.filter((s) => s.active_model);
  const steps = [
    [cal.has_belt_reference, "Capturar la banda vacía como referencia", "#/camara"],
    [cal.segmentation.mm_per_px, "Medir la escala (mm por píxel) con un producto de largo conocido", "#/camara"],
    [G.skus.length > 0, "Dar de alta al menos un producto (SKU)", "#/productos"],
    [G.skus.some((s) => s.n_good_train >= s.min_train), "Cargar imágenes sanas de referencia", "#/productos"],
    [trained.length > 0, "Entrenar el modelo del SKU", "#/productos"],
    [st.total > 0, "Probar con imágenes o con una foto de la cámara", "#/probar"],
    [st.reviewed > 0, "Revisar resultados (conforme / defecto) para medir precisión", "#/registros"],
  ];
  v.innerHTML = `
  <div class="view-head"><div><h1>Panel</h1><p>Estado de la línea y lo que falta para operar.</p></div></div>
  <div class="split">
    <div class="stack">
      <div class="panel"><div class="panel-head"><h2>Cámara</h2><a href="#/camara">Calibrar</a></div>
        <div class="video"><img id="pv" alt="Imagen en vivo"><div class="ov" id="pv-ov"></div></div></div>
    </div>
    <div class="stack">
      <div class="panel"><h2>Puesta en marcha</h2>
        <ol class="steps">${steps.map(([d, t, h]) => `<li class="${d ? "done" : ""}">${d ? "Hecho: " : ""}<a href="${h}" style="color:inherit">${esc(t)}</a></li>`).join("")}</ol></div>
      <div class="panel"><h2>Inspecciones registradas</h2>
        <div class="figures">
          <div class="fig"><div class="v">${st.total}</div><div class="l">Total</div></div>
          <div class="fig ok"><div class="v">${st.by_decision.ok || 0}</div><div class="l">Conformes</div></div>
          <div class="fig bad"><div class="v">${(st.total - (st.by_decision.ok || 0))}</div><div class="l">Rechazados</div></div>
          <div class="fig"><div class="v">${st.reviewed}</div><div class="l">Revisados por operador</div></div>
        </div>
        <p class="muted" style="margin-top:8px">Precisión ${pct(st.precision)} · recall ${pct(st.recall)} · falsos rechazos ${pct(st.false_positive_rate)}
        <span class="faint">(medidos solo sobre los ${st.reviewed} registros revisados)</span></p></div>
      <div class="panel"><div class="panel-head"><h2>Productos</h2><a href="#/productos">Administrar</a></div>
        ${G.skus.length ? `<table><thead><tr><th>SKU</th><th class="num">Sanas</th><th>Modelo</th><th class="num">Falso rechazo (prueba)</th></tr></thead><tbody>
        ${G.skus.map((s) => { const e = s.active_model && s.active_model.evaluation; return `<tr class="click" data-h="#/producto/${s.id}"><td><b>${esc(s.code)}</b> <span class="muted">${esc(s.name)}</span></td>
          <td class="num">${s.n_good_train + s.n_good_test}</td><td>${s.active_model ? `v${s.active_model.version}` : `<span class="pill neutral">sin entrenar</span>`}</td>
          <td class="num">${e ? rate(e.false_reject_test) : "—"}</td></tr>`; }).join("")}</tbody></table>`
        : `<div class="empty">No hay productos. <a href="#/productos">Dar de alta el primero</a>.</div>`}</div>
    </div>
  </div>`;
  $$("tr[data-h]", v).forEach((tr) => (tr.onclick = () => (location.hash = tr.dataset.h)));
  const s = stream($("#pv"));
  onLeave(() => s.close());
  onLeave(onMetrics((m) => {
    const c = m.camera, i = c.info || {};
    $("#pv-ov").innerHTML = `<span class="pill plain">${i.width ? `${i.width}×${i.height}` : "—"}</span><span class="pill plain">${num(c.fps)} FPS</span><span class="pill plain">${esc(c.source_id || "")}</span>`;
  }));
}

// ======================= 1. Cámara y calibración =======================
async function viewCamera(v) {
  let cal = await api("/api/calibration");
  v.innerHTML = `
  <div class="view-head"><div><h1>Cámara y calibración</h1>
    <p>Ajuste cómo se separa el producto de la banda blanca. Use la vista "Máscara": el producto debe quedar coloreado completo y la banda limpia.</p></div></div>
  <div class="split">
    <div class="stack">
      <div class="panel">
        <div class="panel-head"><div class="seg" id="vsel"><button data-v="raw" class="on">Imagen</button><button data-v="mask">Máscara y detecciones</button></div>
          <span class="muted" id="dets"></span></div>
        <div class="video"><img id="cv" alt="Cámara"></div>
      </div>
      <div class="panel"><h2>Estado de la cámara</h2><dl class="kv" id="camkv"></dl>
        <details style="margin-top:10px"><summary class="muted">Controles que reporta el driver</summary><pre id="ctrls" style="font-size:.8rem"></pre></details></div>
    </div>
    <div class="stack">
      <div class="panel"><h2>Banda vacía de referencia</h2>
        <p class="muted">Con la banda vacía, capture la referencia: mejora la separación frente a sombras y viñeteado.</p>
        <div class="row" style="margin-top:8px"><span id="refst"></span><span class="spacer"></span>
          <button id="refdel" class="danger small">Quitar</button><button id="refcap" class="primary">Capturar banda vacía</button></div></div>
      <div class="panel"><h2>Segmentación</h2><div class="stack" id="sliders"></div>
        <hr><h3 style="margin:0 0 6px">Control de tamaño (faltantes)</h3>
        <p class="muted">Compara el área y el largo de cada producto con los de su SKU (mediana de sus fotos sanas). Si es más chico que la tolerancia, es defecto «tamaño» aunque la imagen se vea bien: detecta pedazos faltantes por un corte limpio.</p>
        <div class="stack" id="sizebox"></div></div>
      <div class="panel"><h2>Escala</h2>
        <p class="muted">Ponga un solo producto completo en cuadro e ingrese su largo real.</p>
        <div class="row" style="margin-top:8px"><input id="mm" type="number" min="1" step="0.5" placeholder="Largo real en mm" style="width:170px">
          <button id="scale" class="primary">Medir escala</button></div>
        <p id="scalest" class="muted" style="margin-top:6px"></p></div>
      <div class="panel"><h2>Línea de conteo y seguimiento</h2><div class="grid g2" id="liveform"></div>
        <div class="row end" style="margin-top:10px"><button id="livesave" class="primary">Guardar</button></div></div>
      <div class="panel"><h2>Grabar video</h2>
        <div class="row"><input id="recname" placeholder="Nombre (por ejemplo el SKU)" style="flex:1"><button id="recbtn" class="primary">Grabar</button></div>
        <div id="reclist" style="margin-top:10px"></div></div>
    </div>
  </div>`;
  const s = stream($("#cv"));
  onLeave(() => s.close());
  $$("#vsel button").forEach((b) => (b.onclick = () => { $$("#vsel button").forEach((x) => x.classList.toggle("on", x === b)); s.set(b.dataset.v); }));

  const SL = [
    ["threshold", "Sensibilidad de color (más bajo = detecta más)", 2, 60, 0.5],
    ["l_weight", "Peso del brillo (bajo = ignora sombras)", 0, 1.5, 0.05],
    ["min_area_frac", "Área mínima del producto (fracción del cuadro)", 0.002, 0.2, 0.002],
    ["morph_kernel", "Suavizado de la máscara (px)", 1, 31, 2],
    ["border_margin_px", "Margen de borde (px)", 0, 40, 1],
  ];
  $("#sliders").innerHTML = SL.map(([k, l, a, b, st]) => `<div class="slider"><div class="lab"><span>${l}</span></div>
    <input type="range" data-k="${k}" min="${a}" max="${b}" step="${st}" value="${cal.segmentation[k]}"><output data-o="${k}">${cal.segmentation[k]}</output></div>`).join("");
  let tm;
  $$("#sliders input").forEach((inp) => (inp.oninput = () => {
    $(`output[data-o="${inp.dataset.k}"]`).textContent = inp.value;
    clearTimeout(tm);
    tm = setTimeout(async () => {
      try { cal = await put("/api/calibration/segmentation", { [inp.dataset.k]: Number(inp.value) }); } catch (e) { toast(e.message, "bad"); }
    }, 250);
  }));

  const sizeBox = () => {
    const sg = cal.segmentation, tol = sg.size_tolerance, xtol = sg.size_excess_tolerance;
    const refs = cal.size_refs || [];
    const pct = (v) => `${num(v * 100, 1)} %`;
    const mm = (px) => (sg.mm_per_px ? ` <span class="faint">(${num(px * sg.mm_per_px, 0)} mm)</span>` : "");
    $("#sizebox").innerHTML = `<label class="row"><input type="checkbox" id="szon" ${sg.size_check ? "checked" : ""}> Faltante: detectar productos más chicos que su SKU (área o largo)</label>
      <div class="slider"><div class="lab"><span>Faltante máximo, además de lo que varían las sanas (más bajo = más sensible)</span></div>
        <input type="range" id="sztol" min="0.5" max="30" step="0.5" value="${tol * 100}"><output id="sztolo">${num(tol * 100, 1)} %</output></div>
      <label class="row"><input type="checkbox" id="sxon" ${sg.size_excess_check ? "checked" : ""}> Excedente: detectar productos más largos que su SKU</label>
      <div class="slider"><div class="lab"><span>Excedente máximo de largo, además de lo que varían las sanas</span></div>
        <input type="range" id="sxtol" min="0.5" max="30" step="0.5" value="${xtol * 100}"><output id="sxtolo">${num(xtol * 100, 1)} %</output></div>
      ${refs.length ? `<table><thead><tr><th>SKU</th><th>Largo: ref. · sanas · <b>aceptado</b></th><th>Área: ref. · peor sana · <b>mínima aceptada</b></th></tr></thead><tbody>
        ${refs.map((r) => r.area_px ? `<tr><td>${esc(r.sku_code)} <span class="faint">v${r.version} · ${r.n} fotos</span></td>
          <td>${num(r.length_px, 0)} px · ${pct(r.min_length_ratio - 1)} a +${pct(r.max_length_ratio - 1)} ·
            <b>${sg.size_check ? num(r.length_px * (r.min_length_ratio - tol), 0) : "—"} a ${sg.size_excess_check ? num(r.length_px * (r.max_length_ratio + xtol), 0) : "—"} px</b>${mm(r.length_px * (r.max_length_ratio + xtol) - r.length_px)}</td>
          <td>${num(r.area_px, 0)} px² · ${pct(r.min_area_ratio - 1)} · <b>${sg.size_check ? `${num(r.area_px * (r.min_area_ratio - tol), 0)} px²` : "—"}</b>
            ${!r.per_measure ? `<div class="faint">Modelo con la primera versión del control: reentrene para medir el largo por separado (más sensible a cortes).</div>` : ""}</td></tr>`
          : `<tr><td>${esc(r.sku_code)} <span class="faint">v${r.version}</span></td><td colspan="2" class="faint">Sin referencia de tamaño: reentrene el SKU para activar el control.</td></tr>`).join("")}</tbody></table>
        <p class="faint">Los límites parten de lo más extremo que midieron las fotos sanas del SKU y le suman la tolerancia: la variación normal del SKU no se rechaza. El excedente usa sólo el largo, porque una mano o una sombra agrandan el área y el ancho.</p>`
        : `<p class="faint">Ningún SKU con modelo activo.</p>`}`;
    const save = async (body) => { try { cal = await put("/api/calibration/segmentation", body); sizeBox(); } catch (e) { toast(e.message, "bad"); } };
    $("#szon").onchange = () => save({ size_check: $("#szon").checked });
    $("#sxon").onchange = () => save({ size_excess_check: $("#sxon").checked });
    let t2;
    const slide = (id, out, key) => ($(id).oninput = () => { $(out).textContent = `${num(Number($(id).value), 1)} %`; clearTimeout(t2); t2 = setTimeout(() => save({ [key]: Number($(id).value) / 100 }), 400); });
    slide("#sztol", "#sztolo", "size_tolerance");
    slide("#sxtol", "#sxtolo", "size_excess_tolerance");
  };
  sizeBox();

  const refState = () => { $("#refst").innerHTML = cal.has_belt_reference ? `<span class="pill ok">Capturada</span>` : `<span class="pill warn">Sin referencia (se estima la banda desde los bordes)</span>`; $("#refdel").disabled = !cal.has_belt_reference; };
  refState();
  $("#refcap").onclick = async (e) => {
    const r = await act(e.target, () => post("/api/calibration/belt-reference"));
    if (r) { cal = r; refState(); toast(r.warning || "Referencia de banda guardada", r.warning ? "bad" : "ok"); }
  };
  $("#refdel").onclick = async (e) => { const r = await act(e.target, () => del("/api/calibration/belt-reference"), "Referencia quitada"); if (r) { cal = r; refState(); } };

  const scaleSt = () => { const m = cal.segmentation.mm_per_px; $("#scalest").innerHTML = m ? `Escala actual: <b>${num(m, 3)} mm/px</b> · un defecto de 3 mm ocupa ≈ ${num(3 / m, 1)} px` : "Sin escala medida: las medidas se informan en píxeles."; };
  scaleSt();
  $("#scale").onclick = async (e) => {
    const mm = Number($("#mm").value);
    if (!mm) return toast("Ingrese el largo real en milímetros", "bad");
    const r = await act(e.target, () => post("/api/calibration/scale", { real_length_mm: mm }), "Escala guardada");
    if (r) { cal = r; scaleSt(); }
  };

  const LF = [
    ["live", "count_axis", "Dirección de la banda", "select", [["x", "Horizontal (izq. ↔ der.)"], ["y", "Vertical (arriba ↔ abajo)"]]],
    ["live", "count_line_frac", "Posición de la línea (0–1)", "number", 0.05],
    ["live", "count_on", "Decidir y contar", "select", [["line", "Al cruzar la línea"], ["exit", "Al salir del cuadro"], ["live", "En vivo, sin línea (al juntar N cuadros completos)"]]],
    ["live", "live_min_frames", "En vivo: cuadros completos para decidir (N)", "number", 1],
    ["live", "live_leave_frames", "En vivo: si sale incompleto, decidir tras (cuadros)", "number", 1],
    ["live", "inspect_frames_per_track", "Cuadros analizados por producto", "number", 1],
    ["live", "aggregate", "Combinar puntajes por", "select", [["median", "Mediana"], ["max", "Máximo (más estricto)"], ["mean", "Promedio"]]],
    ["tracking", "min_hits", "Cuadros para confirmar un producto", "number", 1],
    ["tracking", "max_age_frames", "Cuadros de tolerancia si se pierde", "number", 1],
  ];
  $("#liveform").innerHTML = LF.map(([sec, k, l, t, o]) => `<label class="f">${l}${t === "select"
    ? `<select data-s="${sec}" data-k="${k}">${o.map(([val, txt]) => `<option value="${val}" ${cal[sec][k] === val ? "selected" : ""}>${txt}</option>`).join("")}</select>`
    : `<input type="number" step="${o}" data-s="${sec}" data-k="${k}" value="${cal[sec][k]}">`}</label>`).join("");
  const liveHint = () => {
    const live = $('#liveform [data-k="count_on"]').value === "live";
    $('#liveform [data-k="live_min_frames"]').closest("label").style.display = live ? "" : "none";
    $('#liveform [data-k="live_leave_frames"]').closest("label").style.display = live ? "" : "none";
    $('#liveform [data-k="count_line_frac"]').closest("label").style.display = live ? "none" : "";
  };
  $('#liveform [data-k="count_on"]').onchange = liveHint;
  liveHint();
  $("#livesave").onclick = async (e) => {
    const body = { live: {}, tracking: {} };
    $$("#liveform [data-k]").forEach((x) => (body[x.dataset.s][x.dataset.k] = x.type === "number" ? Number(x.value) : x.value));
    const r = await act(e.target, () => put("/api/calibration/live", body), "Parámetros guardados");
    if (r) cal = r;
  };

  every(1000, async () => {
    try {
      const d = await api("/api/calibration/detections");
      const full = d.filter((x) => !x.touches_border);
      $("#dets").textContent = d.length ? `${plural(full.length, "producto completo", "productos completos")}${d.length > full.length ? `, ${d.length - full.length} en el borde` : ""}${full[0] ? ` · ${full[0].length_mm ? `${num(full[0].length_mm, 0)}×${num(full[0].width_mm, 0)} mm` : `${num(full[0].length, 0)}×${num(full[0].width, 0)} px`}` : ""}` : "Sin productos en cuadro";
    } catch (_) { /* cámara sin imagen */ }
  });

  const loadRecs = async () => {
    const rs = await api("/api/recordings");
    $("#reclist").innerHTML = rs.length ? `<table><tbody>${rs.slice(0, 8).map((r) => `<tr><td>${esc(r.name)}</td><td class="num muted">${num(r.size_mb, 1)} MB</td><td class="num muted">${esc(r.modified)}</td></tr>`).join("")}</tbody></table>` : `<p class="faint">Sin grabaciones.</p>`;
  };
  loadRecs();
  let rec = false;
  $("#recbtn").onclick = async (e) => {
    const r = await act(e.target, () => (rec ? post("/api/recording/stop") : post("/api/recording/start", { name: $("#recname").value || null })));
    if (r && rec === false) toast("Grabando…"); else if (r) { toast(`Grabación guardada: ${r.frames_written} cuadros`, "ok"); loadRecs(); }
  };
  onLeave(onMetrics((m) => {
    const c = m.camera, i = c.info || {}, l = m.stream_latency;
    const [t, k] = CAM_STATE[c.state] || [c.state, "neutral"];
    $("#camkv").innerHTML = `<dt>Estado</dt><dd><span class="pill ${k}">${t}</span></dd><dt>Fuente</dt><dd>${esc(c.source_id)}</dd>
      <dt>Resolución</dt><dd>${i.width ? `${i.width}×${i.height}` : "—"}</dd><dt>FPS medido / nominal</dt><dd>${num(c.fps)} / ${num(i.nominal_fps)}</dd>
      <dt>Cuadros capturados</dt><dd>${c.frames_total}</dd><dt>Antigüedad del último cuadro</dt><dd>${num(c.last_frame_age_ms, 0)} ms</dd>
      <dt>Latencia captura → imagen (p50 / p95)</dt><dd>${num(l.p50_ms)} / ${num(l.p95_ms)} ms</dd>
      <dt>Fallos de lectura / reconexiones</dt><dd>${c.read_failures_total} / ${c.reconnects_total}</dd><dt>Último error</dt><dd>${esc(c.last_error || "—")}</dd>`;
    $("#ctrls").textContent = JSON.stringify(i.controls || {}, null, 2);
    rec = m.recording.active;
    $("#recbtn").textContent = rec ? "Detener grabación" : "Grabar";
    $("#recbtn").className = rec ? "stop" : "primary";
  }));
}

// ======================= 2. Productos =======================
async function viewSkus(v) {
  await loadSkus();
  v.innerHTML = `
  <div class="view-head"><div><h1>Productos y entrenamiento</h1>
    <p>Cada SKU tiene sus propias imágenes de referencia, su modelo y su umbral. Nunca se compara un producto contra otro SKU.</p></div></div>
  <div class="split">
    <div class="panel">${G.skus.length ? `<div class="tbl-wrap"><table><thead><tr><th>SKU</th><th class="num">Entrenamiento</th><th class="num">Prueba</th><th class="num">Defectos</th>
      <th>Modelo activo</th><th class="num">Umbral</th><th class="num">Falso rechazo medido</th></tr></thead><tbody>
      ${G.skus.map((s) => { const am = s.active_model, e = am && am.evaluation; return `<tr class="click" data-h="#/producto/${s.id}">
        <td><b>${esc(s.code)}</b><br><span class="muted">${esc(s.name)}</span></td><td class="num">${s.n_good_train}</td><td class="num">${s.n_good_test}</td><td class="num">${s.n_defect}</td>
        <td>${s.job ? `<span class="pill info">entrenando</span>` : am ? `v${am.version}${s.samples_since_model ? ` <span class="pill warn">${s.samples_since_model} nuevas</span>` : ""}` : `<span class="pill neutral">sin entrenar</span>`}</td>
        <td class="num">${am ? sc(am.threshold) : "—"}</td><td class="num">${e ? rate(e.false_reject_test) : "—"}</td></tr>`; }).join("")}
      </tbody></table></div>` : `<div class="empty">Todavía no hay productos. Cree el primero con el formulario.</div>`}</div>
    <div class="panel"><h2>Nuevo producto</h2>
      <form id="newsku" class="stack">
        <label class="f">Código SKU<input name="code" required placeholder="por ejemplo MORT-500"></label>
        <label class="f">Nombre<input name="name" required placeholder="Mortadela clásica 500 g"></label>
        <label class="f">Descripción (opcional)<textarea name="description" rows="2"></textarea></label>
        <div class="row end"><button class="primary">Crear producto</button></div>
      </form></div>
  </div>`;
  $$("tr[data-h]", v).forEach((tr) => (tr.onclick = () => (location.hash = tr.dataset.h)));
  $("#newsku").onsubmit = async (e) => {
    e.preventDefault();
    const f = new FormData(e.target);
    const r = await act($("button", e.target), () => post("/api/skus", Object.fromEntries(f)), "Producto creado");
    if (r) location.hash = `#/producto/${r.id}`;
  };
}

async function viewSku(v, id) {
  id = Number(id);
  await loadSkus();
  let sku = await api(`/api/skus/${id}`);
  let model = null;      // versión activa con métricas completas
  let samples = [];
  let filter = { label: "", split: "" };
  const selected = new Set();
  let trainAfter = localStorage.getItem("trainAfter") === "1";

  v.innerHTML = `
  <div class="view-head"><div><a href="#/productos">Productos</a><h1 id="skutitle"></h1><p id="skudesc"></p></div>
    <div class="row"><button id="edit">Editar</button><button id="delsku" class="danger">Eliminar producto</button></div></div>
  <div class="split">
    <div class="stack">
      <div class="panel">
        <div class="tabs" id="addtabs"><button data-t="cam" class="on">Sacar fotos</button><button data-t="up">Subir imágenes</button><button data-t="vid">Desde un video</button></div>
        <div id="addbody"></div>
        <hr>
        <div class="row">
          <span class="muted">Guardar como</span>
          <div class="seg" id="lab"><button data-v="good" class="on">Sano</button><button data-v="defect">Defectuoso</button></div>
          <span class="muted">Uso</span>
          <select id="split"><option value="auto">Automático (80 % entrenar / 20 % probar)</option><option value="train">Entrenamiento</option><option value="test">Prueba</option></select>
          <label class="c"><input type="checkbox" id="trainafter" ${trainAfter ? "checked" : ""}>Entrenar después de cada carga</label>
        </div>
      </div>
      <div class="panel">
        <div class="panel-head"><h2>Muestras</h2>
          <div class="row"><select id="flab"><option value="">Todas</option><option value="good">Sanas</option><option value="defect">Defectuosas</option></select>
            <select id="fsplit"><option value="">Entrenamiento y prueba</option><option value="train">Entrenamiento</option><option value="test">Prueba</option></select></div></div>
        <div class="row" id="bulk" style="margin-bottom:10px;display:none"><b id="nsel"></b><span class="spacer"></span>
          <button class="small" data-b="split:train">Pasar a entrenamiento</button><button class="small" data-b="split:test">Pasar a prueba</button>
          <button class="small" data-b="label:good">Marcar sanas</button><button class="small" data-b="label:defect">Marcar defectuosas</button>
          <button class="small danger" data-b="delete">Eliminar</button><button class="small ghost" id="clearsel">Quitar selección</button></div>
        <div id="gallery"></div>
      </div>
    </div>
    <div class="stack">
      <div class="panel" id="trainpanel"></div>
      <div class="panel" id="evalpanel"></div>
      <div class="panel" id="versions"></div>
    </div>
  </div>`;

  // ---- cabecera ----
  const head = () => { $("#skutitle").textContent = `${sku.code} · ${sku.name}`; $("#skudesc").textContent = sku.description || ""; };
  head();
  $("#edit").onclick = () => {
    const m = modal(`<h2>Editar producto</h2><form class="stack" style="margin-top:12px"><label class="f">Nombre<input name="name" value="${esc(sku.name)}"></label>
      <label class="f">Descripción<textarea name="description" rows="3">${esc(sku.description)}</textarea></label><div class="row end"><button class="primary">Guardar cambios</button></div></form>`);
    $("form", m.el).onsubmit = async (e) => {
      e.preventDefault();
      const r = await act($("button.primary", m.el), () => patch(`/api/skus/${id}`, Object.fromEntries(new FormData(e.target))), "Cambios guardados");
      if (r) { sku = r; head(); m.close(); }
    };
  };
  $("#delsku").onclick = async (e) => {
    if (!confirmBox(`¿Eliminar ${sku.code} con todas sus muestras y modelos? Los registros de inspección se conservan.`)) return;
    const r = await act(e.target, () => del(`/api/skus/${id}`), "Producto eliminado");
    if (r) location.hash = "#/productos";
  };

  // ---- opciones de carga ----
  let label = "good";
  $$("#lab button").forEach((b) => (b.onclick = () => { label = b.dataset.v; $$("#lab button").forEach((x) => x.classList.toggle("on", x === b)); $("#split").disabled = label === "defect"; }));
  $("#trainafter").onchange = (e) => { trainAfter = e.target.checked; localStorage.setItem("trainAfter", trainAfter ? "1" : "0"); };
  const opts = () => ({ label, split: label === "defect" ? "test" : $("#split").value, train_after: trainAfter });
  const afterLoad = async (r, n) => {
    if (r.job) toast(`${n} · entrenamiento iniciado`, "ok"); else toast(n, "ok");
    await refresh();
  };

  // ---- pestañas de carga ----
  let camStream = null;
  const closeCam = () => { if (camStream) { camStream.close(); camStream = null; } };
  onLeave(closeCam);
  const TABS = {
    cam() {
      $("#addbody").innerHTML = `<div class="video"><img id="capv" alt="Cámara"><div class="flash" id="flash"></div><div class="ov" id="capov"></div></div>
        <div class="row" style="margin-top:10px"><span class="muted" id="capdet">Coloque el producto completo en cuadro.</span><span class="spacer"></span>
        <button id="cap" class="primary big">Sacar foto</button></div>
        <p class="faint" style="margin-top:6px">Atajo: barra espaciadora. Cada foto guarda cada producto completo detectado. Varíe un poco la posición y el giro entre fotos.</p>`;
      camStream = stream($("#capv"), "mask");
      const shoot = async () => {
        const btn = $("#cap");
        if (!btn || btn.disabled) return;
        const r = await act(btn, () => post(`/api/skus/${id}/samples/capture`, opts()));
        if (r) {
          $("#flash").classList.remove("go"); void $("#flash").offsetWidth; $("#flash").classList.add("go");
          await afterLoad(r, `${plural(r.created.length, "muestra guardada", "muestras guardadas")} (${r.created[0].split === "train" ? "entrenamiento" : "prueba"})${r.skipped_border ? `, ${r.skipped_border} en el borde ignorada` : ""}`);
        }
      };
      $("#cap").onclick = shoot;
      const key = (e) => { if (e.code === "Space" && !["INPUT", "TEXTAREA", "SELECT"].includes(document.activeElement.tagName)) { e.preventDefault(); shoot(); } };
      document.addEventListener("keydown", key);
      onLeave(() => document.removeEventListener("keydown", key));
      TABS._off = () => document.removeEventListener("keydown", key);
      const poll = setInterval(async () => {
        if (!$("#capdet")) return clearInterval(poll);
        try {
          const d = await api("/api/calibration/detections");
          const full = d.filter((x) => !x.touches_border).length;
          $("#capdet").innerHTML = full ? `<span class="pill ok">${plural(full, "producto completo", "productos completos")}</span>` : d.length ? `<span class="pill warn">El producto toca el borde</span>` : `<span class="pill neutral">Sin producto en cuadro</span>`;
        } catch (_) { /* */ }
      }, 700);
      onLeave(() => clearInterval(poll));
      TABS._poll = poll;
    },
    up() {
      $("#addbody").innerHTML = `<div class="drop" id="drop"><b>Arrastre imágenes aquí</b> o haga clic para elegirlas<br><small>PNG, JPG, BMP. Se detecta el producto en cada imagen igual que en la inspección.</small></div>
        <input type="file" id="files" accept="image/*" multiple hidden>
        <label class="c" style="margin-top:10px"><input type="checkbox" id="whole">La imagen ya es un recorte del producto (no buscar el producto en la banda)</label>
        <div id="upres" style="margin-top:10px"></div>`;
      dropZone($("#drop"), $("#files"), async (files) => {
        const fd = new FormData();
        files.forEach((f) => fd.append("files", f));
        const o = opts();
        fd.append("label", o.label); fd.append("split", o.split); fd.append("train_after", o.train_after); fd.append("whole_image", $("#whole").checked);
        $("#upres").innerHTML = `<div class="note">Procesando ${plural(files.length, "imagen", "imágenes")}…</div>`;
        const r = await act(null, () => api(`/api/skus/${id}/samples/upload`, { method: "POST", body: fd }));
        if (!r) { $("#upres").innerHTML = ""; return; }
        $("#upres").innerHTML = `<div class="note ${r.errors.length ? "warn" : "ok"}">${plural(r.created.length, "muestra creada", "muestras creadas")}.
          ${r.errors.length ? `<br>${r.errors.length} sin producto válido:<br>${r.errors.map((x) => `${esc(x.file)}: ${esc(x.error)}`).join("<br>")}` : ""}</div>`;
        await afterLoad(r, `${plural(r.created.length, "muestra creada", "muestras creadas")}`);
      });
    },
    async vid() {
      const recs = await api("/api/recordings");
      $("#addbody").innerHTML = `<div class="grid g2">
        <label class="f">Grabación existente<select id="vrec"><option value="">— elegir —</option>${recs.map((r) => `<option>${esc(r.name)}</option>`).join("")}</select></label>
        <label class="f">O subir un video<input type="file" id="vfile" accept="video/*"></label>
        <label class="f">Tomar 1 de cada N cuadros<input type="number" id="vn" value="10" min="1"></label>
        <label class="f">Máximo de cuadros a usar<input type="number" id="vmax" value="60" min="1" max="1000"></label>
        <label class="f">Diferencia mínima entre cuadros (0 = no filtrar)<input type="number" id="vchg" value="3" min="0" step="0.5"></label>
        <label class="f">Fracción final del video para prueba<input type="number" id="vtail" value="0.2" min="0" max="0.8" step="0.05"></label></div>
        <p class="faint" style="margin-top:6px">Los cuadros consecutivos son casi iguales: el filtro de diferencia evita llenar el banco de copias. Si la prueba sale del mismo video, el resultado lo advierte.</p>
        <div class="row end" style="margin-top:8px"><button id="vgo" class="primary">Extraer muestras</button></div><div id="vres" style="margin-top:10px"></div>`;
      $("#vgo").onclick = async (e) => {
        const fd = new FormData();
        const f = $("#vfile").files[0];
        if (f) fd.append("file", f); else if ($("#vrec").value) fd.append("recording", $("#vrec").value); else return toast("Elija una grabación o suba un video", "bad");
        const o = opts();
        fd.append("every_n", $("#vn").value); fd.append("max_frames", $("#vmax").value); fd.append("label", o.label);
        fd.append("test_tail_frac", o.label === "good" ? $("#vtail").value : 0); fd.append("min_change", $("#vchg").value); fd.append("train_after", o.train_after);
        const r = await act(e.target, () => api(`/api/skus/${id}/samples/video`, { method: "POST", body: fd }));
        if (!r) return;
        const s = r.stats;
        $("#vres").innerHTML = `<div class="note ok">${s.frames_read} cuadros leídos · ${s.samples} muestras (${s.train} entrenamiento, ${s.test} prueba) ·
          descartados: ${s.similar} parecidos, ${s.border} en el borde, ${s.no_product} sin producto</div>`;
        await afterLoad(r, `${s.samples} muestras extraídas del video`);
      };
    },
  };
  const showTab = (t) => {
    closeCam();
    if (TABS._off) { TABS._off(); TABS._off = null; }
    if (TABS._poll) { clearInterval(TABS._poll); TABS._poll = null; }
    $$("#addtabs button").forEach((b) => b.classList.toggle("on", b.dataset.t === t));
    TABS[t]();
  };
  $$("#addtabs button").forEach((b) => (b.onclick = () => showTab(b.dataset.t)));
  showTab("cam");

  // ---- entrenamiento ----
  const renderTrain = () => {
    const j = sku.job, need = sku.min_train;
    const ready = sku.n_good_train >= need;
    const am = sku.active_model;
    $("#trainpanel").innerHTML = `<div class="panel-head"><h2>Entrenamiento</h2>${am ? `<span class="pill ok">Modelo v${am.version} activo</span>` : `<span class="pill neutral">Sin modelo</span>`}</div>
      <div class="figures">
        <div class="fig"><div class="v">${sku.n_good_train}</div><div class="l">Sanas · entrenamiento</div></div>
        <div class="fig"><div class="v">${sku.n_good_test}</div><div class="l">Sanas · prueba</div><div class="d">miden el falso rechazo</div></div>
        <div class="fig"><div class="v">${sku.n_defect}</div><div class="l">Defectuosas reales</div><div class="d">miden el recall</div></div>
      </div>
      ${j ? `<div style="margin-top:12px"><div class="row" style="justify-content:space-between"><span>${esc(j.stage)}</span><b>${Math.round(j.progress * 100)} %</b></div>
        <div class="progress"><div style="width:${j.progress * 100}%"></div></div></div>` : ""}
      ${!ready ? `<div class="note warn" style="margin-top:12px">Faltan ${need - sku.n_good_train} imágenes sanas de entrenamiento (mínimo ${need}; recomendado 30 o más con variaciones de posición).</div>` : ""}
      ${ready && sku.n_good_test === 0 ? `<div class="note warn" style="margin-top:12px">No hay imágenes sanas de prueba: no se podrá medir el falso rechazo con imágenes no vistas.</div>` : ""}
      ${am && sku.samples_since_model ? `<div class="note" style="margin-top:12px">${plural(sku.samples_since_model, "muestra nueva", "muestras nuevas")} desde el último modelo.</div>` : ""}
      <div class="row end" style="margin-top:12px"><button id="train" class="primary big" ${!ready || j ? "disabled" : ""}>${am ? "Reentrenar ahora" : "Entrenar ahora"}</button></div>`;
    const b = $("#train");
    if (b) b.onclick = async (e) => { const r = await act(e.target, () => post(`/api/skus/${id}/train`, { activate: true }), "Entrenamiento iniciado"); if (r) refresh(); };
  };

  // ---- evaluación del modelo activo y umbral ----
  const renderEval = () => {
    const el = $("#evalpanel");
    if (!model) { el.innerHTML = `<h2>Resultado del modelo</h2><div class="empty">Entrene el modelo para ver cómo separa las muestras sanas de las defectuosas.</div>`; return; }
    const m = model.metrics, sm = model.summary;
    const ovr = sku.threshold_override !== null && sku.threshold_override !== undefined;
    const margin = sku.threshold_margin ?? sku.default_margin;
    el.innerHTML = `<div class="panel-head"><h2>Resultado del modelo v${model.version}</h2><span class="muted">${when(model.finished_at)}</span></div>
      <p class="muted">Cada punto es una muestra. Arrastre la línea roja para mover el umbral: las tasas se recalculan con los puntajes guardados.</p>
      <div id="strip" style="margin:6px 0"></div>
      <div class="legend"><span><i style="background:var(--s1)"></i>Entrenamiento</span><span><i style="background:var(--s2)"></i>Prueba</span><span><i style="background:var(--s3)"></i>Defectos reales</span><span><i style="background:#fff;border:1.6px solid var(--neutral)"></i>Sintéticos</span></div>
      <hr><div id="evalnums"></div><hr>
      <div class="grid g2">
        <label class="f">Margen sobre el cuantil ${num(sm.threshold_quantile * 100, 0)} % de sanas (por defecto ${num(sku.default_margin * 100, 0)} %)
          <div class="row"><input id="margin" type="number" step="1" value="${num(margin * 100, 0).replace(",", ".")}" style="width:90px"> %<button id="msave" class="small">Aplicar margen</button></div></label>
        <label class="f">Umbral fijo (anula el margen)
          <div class="row"><input id="ovr" type="number" step="0.0001" value="${ovr ? sku.threshold_override : ""}" placeholder="${sc(model.threshold)}" style="width:110px"><button id="osave" class="small">Fijar</button>${ovr ? `<button id="oclr" class="small ghost">Quitar</button>` : ""}</div></label>
      </div>
      <dl class="kv" style="margin-top:12px"><dt>Umbral base (cuantil de sanas fuera de muestra)</dt><dd>${sc(model.threshold_base)}</dd>
        <dt>Umbral efectivo</dt><dd><b id="thrnow">${sc(model.threshold)}</b> ${ovr ? `<span class="pill warn plain">fijo</span>` : ""}</dd>
        <dt>Banco de memoria</dt><dd>${sm.bank_size} parches · ${sm.device === "cuda" ? "GPU" : "CPU"}</dd><dt>Tiempo de entrenamiento</dt><dd>${num(sm.train_seconds)} s</dd>
        <dt>Inferencia por imagen</dt><dd>${sm.infer_ms_per_image ? `${num(sm.infer_ms_per_image)} ms` : "—"}</dd>
        <dt>Tamaño de referencia del SKU</dt><dd>${sm.ref_size ? `${num(sm.ref_size[0], 0)} × ${num(sm.ref_size[1], 0)} px <span class="faint">(se ajusta este rectángulo a cada producto)</span>` : `<span class="faint">sin ajuste (modelo anterior o pocas fotos con original)</span>`}</dd>
        <dt>Control de tamaño</dt><dd>${sm.size_ref ? `área ${num(sm.size_ref.area_px, 0)} px² · largo ${num(sm.size_ref.length_px, 0)} px · sanas: largo ${sm.size_ref.min_length_ratio !== undefined ? `${num((sm.size_ref.min_length_ratio - 1) * 100, 1)} % a +${num((sm.size_ref.max_length_ratio - 1) * 100, 1)} %` : "—"}, área hasta ${num(((sm.size_ref.min_area_ratio ?? sm.size_ref.min_ratio) - 1) * 100, 1)} % <span class="faint">(tolerancia en Cámara › Segmentación)</span>` : `<span class="faint">sin referencia: reentrene para activarlo</span>`}</dd></dl>
      ${(sm.excluded || []).length ? `<div class="note warn" style="margin-top:10px">${sm.excluded.length} muestras no se usaron: ${Object.entries(sm.excluded.reduce((a, e) => ((a[e.reason] = (a[e.reason] || 0) + 1), a), {})).map(([k, n]) => `${n} ${esc(reasonText(k))}`).join("; ")}.${sm.excluded.some((e) => e.reason === "sin_original") ? " Vuelva a cargarlas desde la cámara o el archivo original para que cuenten." : ""}</div>` : ""}`;
    const nums = (thr) => {
      const e = evaluate(m, thr);
      const warn = [];
      if (sm.test_shares_source_with_train) warn.push("Las imágenes de prueba salen de la misma fuente (video) que las de entrenamiento: el falso rechazo medido puede ser optimista.");
      if (e.false_reject_test && e.false_reject_test.n < 20) warn.push(`Solo ${e.false_reject_test.n} imágenes de prueba: la tasa medida tiene mucha incertidumbre.`);
      $("#evalnums").innerHTML = `<div class="figures">
        <div class="fig ${e.false_reject_test && e.false_reject_test.rate > 0.02 ? "bad" : "ok"}"><div class="v">${e.false_reject_test ? pct(e.false_reject_test.rate) : "—"}</div><div class="l">Falso rechazo · prueba no vista</div><div class="d">${e.false_reject_test ? `${e.false_reject_test.hits} de ${e.false_reject_test.n} sanas rechazadas` : "sin imágenes de prueba"}</div></div>
        <div class="fig"><div class="v">${e.false_reject_cv ? pct(e.false_reject_cv.rate) : "—"}</div><div class="l">Falso rechazo · validación cruzada</div><div class="d">optimista: el umbral sale de aquí</div></div>
        <div class="fig"><div class="v">${e.recall_real_defects ? pct(e.recall_real_defects.rate) : "—"}</div><div class="l">Defectos reales detectados</div><div class="d">${e.recall_real_defects ? `${e.recall_real_defects.hits} de ${e.recall_real_defects.n}` : "no hay defectos reales cargados"}</div></div>
      </div>
      <p style="margin-top:10px"><span class="tag-syn">SINTÉTICO</span> <span class="muted">Detección de defectos simulados (solo verifica sensibilidad; no es precisión real):</span></p>
      <table style="margin-top:4px"><tbody>${Object.entries(e.synthetic_detection).map(([k, o]) => `<tr><td>${SYN[k]}</td><td class="num">${rate(o)}</td></tr>`).join("")}</tbody></table>
      ${warn.map((w) => `<div class="note warn" style="margin-top:8px">${esc(w)}</div>`).join("")}`;
      const t = $("#thrnow"); if (t) t.textContent = sc(thr);
    };
    nums(model.threshold);
    scoreStrip($("#strip"), m, model.threshold, {
      onDrag: nums,
      onCommit: async (thr) => {
        const r = await act(null, () => patch(`/api/skus/${id}`, { threshold_override: Number(thr.toFixed(5)) }), `Umbral fijado en ${sc(thr)}`);
        if (r) refresh();
      },
      onPick: (sid) => openSample(sid),
    });
    $("#msave").onclick = async (e) => { const r = await act(e.target, () => patch(`/api/skus/${id}`, { threshold_margin: Number($("#margin").value) / 100, clear_override: true }), "Margen aplicado"); if (r) refresh(); };
    $("#osave").onclick = async (e) => { const val = Number($("#ovr").value); if (!val) return toast("Ingrese un umbral", "bad"); const r = await act(e.target, () => patch(`/api/skus/${id}`, { threshold_override: val }), "Umbral fijado"); if (r) refresh(); };
    const oc = $("#oclr"); if (oc) oc.onclick = async (e) => { const r = await act(e.target, () => patch(`/api/skus/${id}`, { clear_override: true }), "Umbral fijo quitado"); if (r) refresh(); };
  };

  // ---- versiones ----
  const renderVersions = async () => {
    const vs = await api(`/api/skus/${id}/models`);
    $("#versions").innerHTML = `<h2>Versiones del modelo</h2>${vs.length ? `<table><thead><tr><th>Versión</th><th>Estado</th><th class="num">Imágenes</th><th class="num">Falso rechazo</th><th></th></tr></thead><tbody>
      ${vs.map((x) => `<tr><td>v${x.version}<br><span class="faint">${when(x.created_at)}</span></td>
        <td>${x.active ? `<span class="pill ok">Activa</span>` : x.status === "ready" ? `<span class="pill neutral">Lista</span>` : x.status === "failed" ? `<span class="pill bad" title="${esc(x.error)}">Falló</span>` : `<span class="pill info">Entrenando</span>`}</td>
        <td class="num">${x.n_train ?? "—"}</td><td class="num">${x.evaluation ? rate(x.evaluation.false_reject_test) : "—"}</td>
        <td class="num">${x.status === "ready" && !x.active ? `<button class="small" data-act="${x.id}">Activar</button>` : ""}</td></tr>`).join("")}</tbody></table>`
      : `<p class="faint">Ninguna todavía. Cada entrenamiento crea una versión nueva; las anteriores se conservan.</p>`}`;
    $$("[data-act]", $("#versions")).forEach((b) => (b.onclick = async () => { const r = await act(b, () => post(`/api/models/${b.dataset.act}/activate`), "Versión activada"); if (r) refresh(); }));
  };

  // ---- galería ----
  const renderGallery = () => {
    const g = $("#gallery");
    $("#bulk").style.display = selected.size ? "flex" : "none";
    $("#nsel").textContent = `${selected.size} seleccionadas`;
    if (!samples.length) { g.innerHTML = `<div class="empty">Sin muestras con este filtro. Saque fotos, suba imágenes o extraiga cuadros de un video.</div>`; return; }
    g.innerHTML = `<div class="gallery">${samples.map((x) => `<div class="tile ${selected.has(x.id) ? "sel" : ""}" data-id="${x.id}">
      <input type="checkbox" ${selected.has(x.id) ? "checked" : ""} aria-label="Seleccionar">
      <img loading="lazy" src="${x.crop_url}" alt="Muestra ${x.id}">
      <div class="meta"><span class="pill ${x.label === "good" ? "ok" : "bad"} plain">${x.label === "good" ? "Sana" : "Defecto"}</span>
        <span class="faint">${x.split === "train" ? "entren." : "prueba"}</span>${!x.has_source ? `<span class="faint" title="Sin imagen original: no se usa al entrenar">ⓘ</span>` : ""}
        <span class="sc ${x.over_threshold ? "over" : ""}" title="Puntaje con el modelo activo">${x.score !== undefined ? sc(x.score) : ""}</span></div></div>`).join("")}</div>
      <p class="faint" style="margin-top:8px">${samples.length} muestras. Puntaje en rojo: supera el umbral (una sana en rojo sería un falso rechazo).</p>`;
    $$(".tile", g).forEach((t) => {
      const sid = Number(t.dataset.id);
      $("input", t).onclick = (e) => { e.stopPropagation(); if (e.target.checked) selected.add(sid); else selected.delete(sid); renderGallery(); };
      t.onclick = () => openSample(sid);
    });
  };
  $("#flab").onchange = (e) => { filter.label = e.target.value; loadSamples(); };
  $("#fsplit").onchange = (e) => { filter.split = e.target.value; loadSamples(); };
  $("#clearsel").onclick = () => { selected.clear(); renderGallery(); };
  $$("#bulk [data-b]").forEach((b) => (b.onclick = async () => {
    const [action, value] = b.dataset.b.split(":");
    if (action === "delete" && !confirmBox(`¿Eliminar ${selected.size} muestras?`)) return;
    const r = await act(b, () => post(`/api/skus/${id}/samples/bulk`, { ids: [...selected], action, value }), (x) => `${x.affected} muestras actualizadas`);
    if (r) { selected.clear(); refresh(); }
  }));
  const loadSamples = async () => {
    const q = new URLSearchParams(Object.entries(filter).filter(([, x]) => x));
    samples = await api(`/api/skus/${id}/samples?${q}`);
    renderGallery();
  };

  const openSample = async (sid) => {
    let x = samples.find((s) => s.id === sid);
    if (!x) { const all = await api(`/api/skus/${id}/samples`); x = all.find((s) => s.id === sid); }
    if (!x) return toast("La muestra ya no existe", "bad");
    const m = modal(`<h2>Muestra #${x.id}</h2><p class="muted">${esc(x.source)} · ${esc(x.source_name)} · ${when(x.created_at)}</p>
      <div class="grid g2" style="margin-top:12px">
        <figure style="margin:0"><img src="${x.crop_url}" alt="Recorte"><figcaption class="faint">Recorte normalizado (lo que ve el modelo)</figcaption></figure>
        <figure style="margin:0"><img id="heat" src="/api/samples/${x.id}/heat.jpg?t=${Date.now()}" alt="Mapa de anomalía"><figcaption class="faint" id="heatcap">Mapa de anomalía con el modelo activo${x.split === "train" ? " (muestra de entrenamiento: está en el banco, su mapa es bajo por construcción)" : ""}</figcaption></figure>
      </div>
      ${x.has_source ? `<figure style="margin:12px 0 0"><img src="/api/samples/${x.id}/source.jpg" alt="Imagen original" style="max-height:340px"><figcaption class="faint">Imagen original con el producto detectado</figcaption></figure>` : ""}
      <dl class="kv" style="margin-top:12px"><dt>Etiqueta / uso</dt><dd>${x.label === "good" ? "Sana" : "Defectuosa"} · ${x.split === "train" ? "entrenamiento" : "prueba"}</dd>
        <dt>Puntaje (al entrenar)</dt><dd>${x.score !== undefined ? `${sc(x.score)} ${x.over_threshold ? `<span class="pill bad">sobre el umbral</span>` : ""}` : "—"}</dd>
        <dt>Tamaño</dt><dd>${x.length_px ? `${num(x.length_px, 0)} × ${num(x.width_px, 0)} px` : "—"}</dd><dt>Grupo de origen</dt><dd>${esc(x.group)}</dd>
        ${qualityKv(x.quality)}${!x.has_source ? `<dt>Procesamiento</dt><dd><span class="pill warn plain">sin original</span> <span class="faint">no se usa al entrenar</span></dd>` : ""}</dl>
      <div class="row end" style="margin-top:14px">
        ${x.label === "good" ? `<button data-p='{"split":"${x.split === "train" ? "test" : "train"}"}'>Pasar a ${x.split === "train" ? "prueba" : "entrenamiento"}</button><button data-p='{"label":"defect"}'>Marcar defectuosa</button>` : `<button data-p='{"label":"good"}'>Marcar sana</button>`}
        <button class="danger" id="sdel">Eliminar</button></div>`);
    $$("[data-p]", m.el).forEach((b) => (b.onclick = async () => { const r = await act(b, () => patch(`/api/samples/${x.id}`, JSON.parse(b.dataset.p)), "Muestra actualizada"); if (r) { m.close(); refresh(); } }));
    $("#sdel", m.el).onclick = async (e) => { const r = await act(e.target, () => del(`/api/samples/${x.id}`), "Muestra eliminada"); if (r) { m.close(); refresh(); } };
  };

  const refresh = async () => {
    sku = await api(`/api/skus/${id}`);
    model = sku.active_model ? await api(`/api/models/${sku.active_model.id}`) : null;
    renderTrain(); renderEval(); renderVersions(); loadSamples();
  };
  await refresh();
  // progreso del entrenamiento en vivo
  onLeave(onMetrics((m) => {
    if (m._jobFinished && m._jobFinished.sku_id === id) return refresh();
    const j = (m.jobs || []).find((x) => x.sku_id === id && (x.status === "running" || x.status === "queued"));
    if (j || sku.job) { sku.job = j || null; renderTrain(); }
  }));
}

// ======================= 3. Probar con imágenes =======================
async function viewTest(v) {
  await loadSkus();
  const withModel = G.skus.filter((s) => s.active_model);
  v.innerHTML = `
  <div class="view-head"><div><h1>Probar con imágenes</h1><p>Inspeccione imágenes sueltas o una foto de la cámara con el modelo activo. Cada resultado queda en Registros para revisarlo.</p></div></div>
  ${withModel.length ? "" : `<div class="note warn" style="margin-bottom:16px">No hay ningún SKU con modelo entrenado. <a href="#/productos">Entrene uno primero</a>.</div>`}
  <div class="split">
    <div class="panel"><div class="row">
      <span class="muted">SKU</span>
      <select id="mode"><option value="auto">Identificar automáticamente</option>${withModel.map((s) => `<option value="${s.id}">${esc(s.code)} · ${esc(s.name)}</option>`).join("")}</select>
      <label class="c"><input type="checkbox" id="whole">Las imágenes ya son recortes del producto</label></div>
      <div class="tabs" style="margin-top:14px" id="ttabs"><button data-t="up" class="on">Subir imágenes</button><button data-t="cam">Foto de la cámara</button></div>
      <div id="tbody"></div></div>
    <div class="panel"><h2>Cómo leer el resultado</h2>
      <ul class="steps"><li>El puntaje de anomalía se compara con el umbral del SKU. La barra marca el umbral en el centro.</li>
        <li>El mapa de calor señala dónde difiere el producto de las referencias sanas; el contorno blanco es lo que supera el umbral.</li>
        <li>"SKU desconocido": no se parece lo suficiente a ningún SKU entrenado. "SKU incorrecto": no es el SKU elegido.</li>
        <li>Marque cada resultado como conforme o defecto: con eso se miden precisión y recall reales.</li></ul></div>
  </div>
  <div id="results" class="stack" style="margin-top:16px"></div>`;
  const params = () => { const m = $("#mode").value; return m === "auto" ? { sku_mode: "auto" } : { sku_mode: "fixed", sku_id: Number(m) }; };
  let camS = null;
  onLeave(() => camS && camS.close());
  const T = {
    up() {
      $("#tbody").innerHTML = `<div class="drop" id="drop"><b>Arrastre imágenes aquí</b> o haga clic para elegirlas</div><input type="file" id="files" accept="image/*" multiple hidden>`;
      dropZone($("#drop"), $("#files"), async (files) => {
        const fd = new FormData();
        files.forEach((f) => fd.append("files", f));
        const p = params();
        fd.append("sku_mode", p.sku_mode); if (p.sku_id) fd.append("sku_id", p.sku_id); fd.append("whole_image", $("#whole").checked);
        $("#results").innerHTML = `<div class="note">Analizando ${plural(files.length, "imagen", "imágenes")}…</div>`;
        const r = await act(null, () => api("/api/inspect/images", { method: "POST", body: fd }));
        if (r) showResults(r); else $("#results").innerHTML = "";
      });
    },
    cam() {
      $("#tbody").innerHTML = `<div class="video"><img id="tcv" alt="Cámara"></div><div class="row end" style="margin-top:10px"><button id="tshot" class="primary big">Sacar foto e inspeccionar</button></div>`;
      camS = stream($("#tcv"));
      $("#tshot").onclick = async (e) => { const r = await act(e.target, () => post("/api/inspect/camera", params())); if (r) showResults(r); };
    },
  };
  $$("#ttabs button").forEach((b) => (b.onclick = () => { if (camS) { camS.close(); camS = null; } $$("#ttabs button").forEach((x) => x.classList.toggle("on", x === b)); T[b.dataset.t](); }));
  T.up();

  function showResults(r) {
    const n = r.images.reduce((a, i) => a + i.products.length, 0);
    $("#results").innerHTML = `<div class="row"><h2>Resultado</h2><span class="muted">${plural(r.images.length, "imagen", "imágenes")} · ${plural(n, "producto", "productos")} · sesión #${r.session_id}</span>
      ${r.errors && r.errors.length ? `<span class="pill warn">${r.errors.length} archivos no eran imágenes</span>` : ""}</div>
      ${r.images.map((im) => `<div class="panel"><div class="panel-head"><h3>${esc(im.file)}</h3><span class="muted">${num(im.ms, 0)} ms</span></div>
        <div class="result"><div><img src="${im.annotated_url}" alt="Imagen anotada"></div>
        <div class="stack">${im.products.length ? im.products.map(prodCard).join("") : `<div class="empty">No se detectó ningún producto. Revise la calibración o marque "ya son recortes".</div>`}</div></div></div>`).join("")}`;
    bindReview($("#results"));
  }
}

function prodCard(p) {
  const ratio = p.score !== null && p.score !== undefined && p.threshold ? p.score / p.threshold : null;
  const w = ratio === null ? 0 : Math.min(100, ratio * 50);
  const best = (p.candidates || [])[0];
  return `<div class="prod ${p.decision === "ok" ? "ok" : p.decision === "defect" ? "defect" : ""}">
    <div class="row">${decPill(p.decision)}<b>${esc(p.sku_code || "—")}</b><span class="spacer"></span><span class="muted">puntaje ${sc(p.score)} / umbral ${sc(p.threshold)}</span></div>
    ${p.reason ? `<div class="note ${p.decision === "defect" ? "bad" : "warn"}" style="margin:6px 0">${esc(reasonText(p.reason))}</div>` : ""}
    ${ratio !== null ? `<div class="ratio" title="El centro es el umbral"><div style="width:${w}%;background:${ratio > 1 ? "var(--bad)" : "var(--ok)"}"></div></div>` : ""}
    ${p.crop_url ? `<div class="pair"><figure><img src="${p.crop_url}" alt="Recorte"><figcaption>Recorte</figcaption></figure><figure><img src="${p.heat_url}" alt="Mapa"><figcaption>Mapa de anomalía</figcaption></figure></div>` : ""}
    <dl class="kv"><dt>Similitud con el SKU</dt><dd>${p.sku_similarity !== null && p.sku_similarity !== undefined ? num(p.sku_similarity, 3) : "—"}${best ? ` <span class="faint">(mín. esperado ${num(best.min_expected, 3)})</span>` : ""}</dd>
      ${(p.candidates || []).length > 1 ? `<dt>Otros SKU</dt><dd>${p.candidates.slice(1, 3).map((c) => `${esc(c.sku_code)} ${num(c.similarity, 3)}`).join(", ")}</dd>` : ""}
      <dt>Tamaño</dt><dd>${p.length_mm ? `${num(p.length_mm, 0)} × ${num(p.width_mm, 0)} mm` : p.length_px ? `${num(p.length_px, 0)} × ${num(p.width_px, 0)} px` : "—"}</dd>${qualityKv(p.quality)}</dl>
    ${p.inspection_id ? reviewRow(p.inspection_id, null, !!p.crop_url && !!p.sku_id) : ""}</div>`;
}

function reviewRow(id, review, canDataset) {
  return `<div class="row" data-rev="${id}"><span class="muted">El producto real está:</span>
    <button class="small ${review === "good" ? "go" : ""}" data-v="good">Conforme</button><button class="small ${review === "defect" ? "stop" : ""}" data-v="defect">Con defecto</button>
    ${canDataset ? `<span class="spacer"></span><button class="small ghost" data-ds="good">Agregar a referencias sanas</button><button class="small ghost" data-ds="defect">Agregar como defecto</button>` : ""}</div>`;
}
function bindReview(root) {
  $$("[data-rev]", root).forEach((row) => {
    const id = row.dataset.rev;
    $$("[data-v]", row).forEach((b) => (b.onclick = async () => {
      const cur = b.classList.contains("go") || b.classList.contains("stop");
      const r = await act(b, () => patch(`/api/inspections/${id}`, { review: cur ? null : b.dataset.v }));
      if (r) { $$("[data-v]", row).forEach((x) => x.classList.remove("go", "stop")); if (r.review) $(`[data-v="${r.review}"]`, row).classList.add(r.review === "good" ? "go" : "stop"); }
    }));
    $$("[data-ds]", row).forEach((b) => (b.onclick = async () => {
      await act(b, () => post(`/api/inspections/${id}/to-dataset`, { label: b.dataset.ds, split: b.dataset.ds === "good" ? "auto" : "test" }),
        b.dataset.ds === "good" ? "Agregado a las referencias sanas: reentrene el SKU para usarlo" : "Agregado como defecto real (se usa para medir recall)");
    }));
  });
}

// ======================= 4. En vivo =======================
async function viewLive(v) {
  await loadSkus();
  const withModel = G.skus.filter((s) => s.active_model);
  v.innerHTML = `
  <div class="view-head"><div><h1>Inspección en vivo</h1><p>Cada producto se sigue mientras cruza el cuadro, se analiza en varios cuadros y se cuenta una sola vez al cruzar la línea.</p></div>
    <div class="row"><select id="lmode"><option value="auto">Identificar SKU automáticamente</option>${withModel.map((s) => `<option value="${s.id}">Solo ${esc(s.code)}</option>`).join("")}</select>
      <button id="lbtn" class="go big">Iniciar</button></div></div>
  ${withModel.length ? "" : `<div class="note warn" style="margin-bottom:16px">Ningún SKU tiene modelo. <a href="#/productos">Entrene uno</a> antes de iniciar.</div>`}
  <div class="split">
    <div class="stack"><div class="panel"><div class="video"><img id="lv" alt="Vista en vivo"><div class="ov" id="lov"></div></div></div>
      <div class="panel"><h2>Últimos productos</h2><div id="recent"></div></div></div>
    <div class="stack">
      <div class="panel"><h2>Sesión</h2><div id="counts"></div></div>
      <div class="panel"><h2>Rendimiento medido</h2><dl class="kv" id="perf"></dl></div>
    </div>
  </div>`;
  const s = stream($("#lv"), "live");
  onLeave(() => s.close());
  let running = false;
  $("#lbtn").onclick = async (e) => {
    if (running) { const r = await act(e.target, () => post("/api/live/stop"), (x) => `Sesión detenida: ${x.total} productos`); return r; }
    const m = $("#lmode").value;
    const r = await act(e.target, () => post("/api/live/start", m === "auto" ? { sku_mode: "auto" } : { sku_mode: "fixed", sku_id: Number(m) }), (x) => `Sesión #${x.session_id} iniciada`);
    if (r) s.set("live");
  };
  onLeave(onMetrics((m) => {
    const l = m.live;
    running = l.running;
    $("#lbtn").textContent = running ? "Detener" : "Iniciar";
    $("#lbtn").className = `${running ? "stop" : "go"} big`;
    $("#lmode").disabled = running;
    $("#lov").innerHTML = running ? `<span class="pill plain">Sesión #${l.session_id}</span><span class="pill plain">${num(l.fps)} FPS procesados</span>` : `<span class="pill plain">Detenida: imagen de la cámara</span>`;
    const c = l.counts || {};
    $("#counts").innerHTML = `<div class="figures"><div class="fig"><div class="v big">${l.total ?? 0}</div><div class="l">Productos contados</div></div>
      <div class="fig ok"><div class="v big">${c.ok || 0}</div><div class="l">Conformes</div></div>
      <div class="fig bad"><div class="v big">${(l.total || 0) - (c.ok || 0)}</div><div class="l">Rechazados</div>
      <div class="d">${["defect", "unknown_sku", "wrong_sku", "no_model", "not_inspected"].filter((k) => c[k]).map((k) => `${DEC[k][0]}: ${c[k]}`).join(" · ") || "&nbsp;"}</div></div></div>
      ${l.lost_uncounted ? `<div class="note warn" style="margin-top:10px">${l.lost_uncounted} productos se perdieron antes de decidirse (no se contaron).</div>` : ""}
    ${Object.keys(l.not_inspected_reasons || {}).length ? `<div class="note warn" style="margin-top:10px">Sin inspeccionar: ${Object.entries(l.not_inspected_reasons).map(([k, n]) => `${n} por ${esc(reasonText(k))}`).join("; ")}.${l.not_inspected_reasons.borde || l.not_inspected_reasons.sin_cuadros ? " Si el producto casi no entra completo en el cuadro, suba la cámara: debería ocupar como mucho 60 % del ancho." : ""}</div>` : ""}
      ${slowGpu(m)}
      ${l.last_error ? `<div class="note bad" style="margin-top:10px">${esc(l.last_error)}</div>` : ""}`;
    const fl = l.frame_latency || {}, dl = l.decision_latency || {}, il = l.infer_latency || {};
    $("#perf").innerHTML = l.session_id ? `<dt>Cuadros procesados / salteados</dt><dd>${l.frames_processed} / ${l.frames_skipped}</dd><dt>Análisis realizados / descartados por cola llena</dt><dd>${l.inferences} / ${l.inference_dropped ?? 0}</dd>
      <dt>Latencia por cuadro (p50 / p95)</dt><dd>${num(fl.p50_ms)} / ${num(fl.p95_ms)} ms</dd><dt>Inferencia por producto (p50 / p95)</dt><dd>${num(il.p50_ms)} / ${num(il.p95_ms)} ms</dd>
      <dt>Captura → decisión guardada (p50 / p95)</dt><dd>${num(dl.p50_ms)} / ${num(dl.p95_ms)} ms</dd>` : `<dt>Sin sesión</dt><dd>—</dd>`;
    const rec = (l.recent || []).slice().reverse();
    $("#recent").innerHTML = rec.length ? `<table><thead><tr><th>Hora</th><th>Producto</th><th>SKU</th><th>Decisión</th><th class="num">Puntaje / umbral</th><th class="num">Cuadros</th></tr></thead><tbody>
      ${rec.map((x) => `<tr><td>${x.t}</td><td>#${x.track_id}</td><td>${esc(x.sku_id ? skuCode(x.sku_id) : "—")}</td><td>${decPill(x.decision)}${x.reason ? ` <span class="faint" title="${esc(reasonText(x.reason))}">${esc(x.reason)}</span>` : ""}</td><td class="num">${sc(x.score)} / ${sc(x.threshold)}</td><td class="num">${x.n_frames}</td></tr>`).join("")}</tbody></table>`
      : `<p class="faint">Todavía no se contó ningún producto en esta sesión.</p>`;
  }));
}

// Aviso de análisis lento: casi siempre la GPU limitada por el modo de energía de la notebook
function slowGpu(m) {
  const il = (m.live || {}).infer_latency || {}, g = (m.ml || {}).gpu;
  if ((m.ml || {}).device !== "cuda") return "";   // análisis en CPU: el estado de la GPU no influye
  const capped = g && g.power_cap && g.max_clock_mhz && g.clock_mhz < 0.5 * g.max_clock_mhz && g.util_pct > 50;
  if (!(il.count >= 3 && il.p50_ms > 400) && !capped) return "";
  return `<div class="note bad" style="margin-top:10px"><b>Análisis lento</b>: ${num(il.p50_ms, 0)} ms por cuadro (normal en este equipo ≈ 130 ms). Los productos se quedan en «analizando».
    ${g ? `<br>GPU ${esc(g.name)}: ${num(g.clock_mhz, 0)} de ${num(g.max_clock_mhz, 0)} MHz, estado ${esc(g.pstate)}, límite ${num(g.power_limit_w, 0)} W${g.power_cap ? " (<b>limitada por energía</b>)" : ""}${g.thermal_slowdown || g.hw_slowdown ? " (<b>por temperatura</b>)" : ""}, ${num(g.temp_c, 0)} °C.` : ""}
    <br>Conecte el cargador, ponga Windows en «Mejor rendimiento» y el modo de rendimiento del fabricante, y en el Panel de control de NVIDIA elija «Preferir rendimiento máximo».</div>`;
}

// ======================= Registros =======================
async function viewRecords(v) {
  await loadSkus();
  const f = { sku_id: "", decision: "", kind: "", review: "", session_id: "" };
  const hq = new URLSearchParams(location.hash.split("?")[1] || "");
  for (const k of Object.keys(f)) if (hq.get(k)) f[k] = hq.get(k);
  let offset = 0;
  const LIM = 50;
  v.innerHTML = `
  <div class="view-head"><div><h1>Registros de inspección</h1><p>Un registro por producto. Revíselos para medir el desempeño real del sistema.</p></div>
    <a class="btn" id="csv" href="#">Exportar CSV</a></div>
  <div class="panel"><div class="row" id="filters">
    <select data-f="sku_id"><option value="">Todos los SKU</option>${G.skus.map((s) => `<option value="${s.id}">${esc(s.code)}</option>`).join("")}</select>
    <select data-f="decision"><option value="">Todas las decisiones</option>${Object.entries(DEC).map(([k, [t]]) => `<option value="${k}">${t}</option>`).join("")}</select>
    <select data-f="kind"><option value="">Imágenes y en vivo</option><option value="images">Pruebas con imágenes</option><option value="live">En vivo</option></select>
    <select data-f="review"><option value="">Revisados y sin revisar</option><option value="none">Sin revisar</option><option value="good">Revisados: conformes</option><option value="defect">Revisados: con defecto</option></select>
    <input data-f="session_id" type="number" placeholder="Sesión #" style="width:100px">
    <span class="spacer"></span><span class="muted" id="total"></span></div>
    <div class="tbl-wrap" style="margin-top:12px"><table><thead><tr><th></th><th>Fecha</th><th>Sesión</th><th>SKU</th><th>Decisión</th><th class="num">Puntaje</th><th class="num">Puntaje / umbral</th><th class="num">Cuadros</th><th>Revisión</th></tr></thead><tbody id="rows"></tbody></table></div>
    <div class="row end" style="margin-top:10px"><button id="prev" class="small">Anteriores</button><span class="muted" id="page"></span><button id="next" class="small">Siguientes</button></div></div>`;
  $$("#filters [data-f]").forEach((el) => { el.value = f[el.dataset.f]; el.onchange = () => { f[el.dataset.f] = el.value; offset = 0; load(); }; });
  const qs = () => new URLSearchParams(Object.entries(f).filter(([, x]) => x));
  const load = async () => {
    const r = await api(`/api/inspections?${qs()}&limit=${LIM}&offset=${offset}`);
    $("#csv").href = `/api/inspections/export.csv?${qs()}`;
    $("#total").textContent = `${r.total} registros`;
    $("#page").textContent = r.total ? `${offset + 1}–${Math.min(offset + LIM, r.total)}` : "";
    $("#prev").disabled = offset === 0; $("#next").disabled = offset + LIM >= r.total;
    $("#rows").innerHTML = r.items.length ? r.items.map((x) => `<tr class="click" data-id="${x.id}"><td>${x.crop_url ? `<img class="th" src="${x.crop_url}" alt="" loading="lazy">` : ""}</td>
      <td>${when(x.created_at)}</td><td>#${x.session_id} <span class="faint">${x.session_kind === "live" ? "en vivo" : "imágenes"}</span></td><td>${esc(x.sku_code || "—")}</td><td>${decPill(x.decision)}${x.reason ? ` <span class="faint">${esc(x.reason)}</span>` : ""}</td>
      <td class="num">${sc(x.score)}</td><td class="num">${x.ratio !== null ? num(x.ratio, 2) : "—"}</td><td class="num">${x.n_frames}</td>
      <td>${x.review ? `<span class="pill ${x.review === "good" ? "ok" : "bad"} plain">${x.review === "good" ? "Conforme" : "Con defecto"}</span>${(x.review === "defect") !== ["defect", "unknown_sku", "wrong_sku", "no_model", "not_inspected"].includes(x.decision) ? ` <span class="pill warn plain">error</span>` : ""}` : `<span class="faint">pendiente</span>`}</td></tr>`).join("")
      : `<tr><td colspan="9"><div class="empty">Sin registros con estos filtros.</div></td></tr>`;
    $$("#rows tr[data-id]").forEach((tr) => (tr.onclick = () => openRecord(r.items.find((x) => x.id === Number(tr.dataset.id)))));
  };
  $("#prev").onclick = () => { offset = Math.max(0, offset - LIM); load(); };
  $("#next").onclick = () => { offset += LIM; load(); };
  const openRecord = (x) => {
    const m = modal(`<h2>Registro #${x.id}</h2><p class="muted">${when(x.created_at)} · sesión #${x.session_id} · producto #${x.track_id}</p>
      <div class="row" style="margin:10px 0">${decPill(x.decision)}<b>${esc(x.sku_code || "—")}</b></div>
      ${x.reason ? `<div class="note warn">${esc(reasonText(x.reason))}</div>` : ""}
      ${x.crop_url ? `<div class="pair"><figure><img src="${x.crop_url}" alt="Recorte"><figcaption>Recorte</figcaption></figure><figure><img src="${x.heat_url}" alt="Mapa"><figcaption>Mapa de anomalía (contorno blanco: sobre el umbral)</figcaption></figure></div>` : ""}
      <dl class="kv" style="margin-top:12px"><dt>Puntaje / umbral</dt><dd>${sc(x.score)} / ${sc(x.threshold)}</dd>
        <dt>Puntajes por cuadro</dt><dd>${(x.frame_scores || []).map((s) => Number(s).toFixed(4)).join(", ") || "—"}</dd>
        <dt>Similitud con el SKU / margen con el segundo</dt><dd>${num(x.sku_similarity, 3)} / ${num(x.sku_margin, 3)}</dd>
        <dt>Tamaño</dt><dd>${x.length_px ? `${num(x.length_px, 0)} × ${num(x.width_px, 0)} px` : "—"}</dd><dt>Latencia</dt><dd>${num(x.latency_ms)} ms</dd>
        <dt>Versión de modelo</dt><dd>${x.model_version_id ?? "—"}</dd>${qualityKv(x.quality)}</dl>
      <hr>${reviewRow(x.id, x.review, !!x.crop_url && !!x.sku_id)}`, load);
    bindReview(m.el);
  };
  await load();
}

// ======================= Métricas =======================
async function viewMetrics(v) {
  await loadSkus();
  let f = { sku_id: "", kind: "" };
  v.innerHTML = `
  <div class="view-head"><div><h1>Métricas y validación</h1><p>Todo lo que aparece aquí está medido: con las revisiones del operador, con imágenes de prueba no vistas o con conteos manuales.</p></div>
    <div class="row"><select id="msku"><option value="">Todos los SKU</option>${G.skus.map((s) => `<option value="${s.id}">${esc(s.code)}</option>`).join("")}</select>
      <select id="mkind"><option value="">Imágenes y en vivo</option><option value="images">Pruebas con imágenes</option><option value="live">En vivo</option></select></div></div>
  <div id="mbody" class="stack"></div>
  <div class="grid g2" style="margin-top:16px">
    <div class="panel"><div class="panel-head"><h2>Identificación de SKU</h2><button id="skuval" class="primary">Medir con imágenes de prueba</button></div><div id="skuvalres"><p class="muted">Clasifica las imágenes sanas de prueba de cada SKU (no usadas para entrenar) contra todos los modelos activos.</p></div></div>
    <div class="panel"><h2>Conteo: sistema frente a conteo manual</h2><p class="muted">Cuente a mano los productos de una sesión en vivo e ingréselo: así se mide la exactitud del conteo.</p><div id="sessions" style="margin-top:8px"></div></div>
  </div>`;
  $("#msku").onchange = (e) => { f.sku_id = e.target.value; load(); };
  $("#mkind").onchange = (e) => { f.kind = e.target.value; load(); };
  const load = async () => {
    const st = await api(`/api/stats?${new URLSearchParams(Object.entries(f).filter(([, x]) => x))}`);
    const c = st.confusion;
    $("#mbody").innerHTML = `<div class="panel"><h2>Desempeño medido con la revisión del operador</h2>
      ${st.reviewed ? "" : `<div class="note warn">Ningún registro revisado todavía: no hay precisión ni recall medidos. Revise resultados en <a href="#/registros?review=none">Registros</a>.</div>`}
      <div class="figures" style="margin-top:10px">
        <div class="fig"><div class="v">${pct(st.precision)}</div><div class="l">Precisión</div><div class="d">de los rechazados, cuántos tenían defecto</div></div>
        <div class="fig"><div class="v">${pct(st.recall)}</div><div class="l">Recall</div><div class="d">de los defectuosos, cuántos se rechazaron</div></div>
        <div class="fig ${st.false_positive_rate > 0.02 ? "bad" : ""}"><div class="v">${pct(st.false_positive_rate)}</div><div class="l">Falso rechazo</div><div class="d">sanos rechazados</div></div>
        <div class="fig ${st.false_negative_rate > 0 ? "bad" : ""}"><div class="v">${pct(st.false_negative_rate)}</div><div class="l">Defectos no detectados</div><div class="d">defectuosos aceptados</div></div>
        <div class="fig"><div class="v">${st.reviewed} <span style="font-size:1rem" class="muted">de ${st.total}</span></div><div class="l">Registros revisados</div></div>
      </div>
      <div class="grid g2" style="margin-top:14px">
        <div><h3>Matriz de confusión</h3><table class="conf" style="margin-top:8px"><thead><tr><th></th><th>Sistema: rechazó</th><th>Sistema: aceptó</th></tr></thead><tbody>
          <tr><th>Real: con defecto</th><td><b>${c.tp}</b><br><small>bien rechazados</small></td><td><b style="color:var(--bad)">${c.fn}</b><br><small>defectos que pasaron</small></td></tr>
          <tr><th>Real: conforme</th><td><b style="color:var(--bad)">${c.fp}</b><br><small>falsos rechazos</small></td><td><b>${c.tn}</b><br><small>bien aceptados</small></td></tr></tbody></table></div>
        <div><h3>Decisiones</h3><table style="margin-top:8px"><tbody>${Object.entries(st.by_decision).map(([k, n]) => `<tr><td>${decPill(k)}</td><td class="num">${n}</td><td class="num muted">${pct(n / st.total)}</td></tr>`).join("") || `<tr><td class="faint">sin datos</td></tr>`}</tbody></table>
          ${st.latency_ms ? `<p class="muted" style="margin-top:10px">Latencia por producto: p50 ${num(st.latency_ms.p50)} ms · p95 ${num(st.latency_ms.p95)} ms</p>` : ""}</div>
      </div></div>
      <div class="panel"><h2>Puntaje relativo al umbral</h2><p class="muted">Todas las inspecciones; 1,0 es el umbral de cada SKU. Productos cerca de 1,0 son los dudosos.</p><div id="hist" style="margin-top:8px"></div></div>
      <div class="panel"><h2>Por SKU</h2><table><thead><tr><th>SKU</th>${Object.keys(DEC).map((k) => `<th class="num">${DEC[k][0]}</th>`).join("")}</tr></thead><tbody>
        ${Object.entries(st.by_sku).map(([s, d]) => `<tr><td><b>${esc(s)}</b></td>${Object.keys(DEC).map((k) => `<td class="num">${d[k] || ""}</td>`).join("")}</tr>`).join("") || `<tr><td class="faint" colspan="7">sin datos</td></tr>`}</tbody></table></div>`;
    ratioHist($("#hist"), st.score_ratio_hist);
    const ss = await api("/api/sessions?limit=20");
    const live = ss.filter((x) => x.kind === "live");
    $("#sessions").innerHTML = live.length ? `<table><thead><tr><th>Sesión</th><th class="num">Sistema</th><th class="num">Manual</th><th class="num">Diferencia</th></tr></thead><tbody>
      ${live.map((x) => `<tr><td>#${x.id} <span class="faint">${when(x.started_at)}</span></td><td class="num">${x.total}</td>
        <td class="num"><input type="number" min="0" data-sess="${x.id}" value="${x.manual_count ?? ""}" style="width:80px"></td>
        <td class="num">${x.count_error === null ? "—" : x.count_error === 0 ? `<span class="pill ok plain">0</span>` : `<span class="pill bad plain">${x.count_error > 0 ? "+" : ""}${x.count_error}</span>`}</td></tr>`).join("")}</tbody></table>
      ${st.counting_accuracy !== null ? `<p style="margin-top:8px">Exactitud de conteo medida: <b>${pct(st.counting_accuracy)}</b> <span class="faint">(${st.counting.length} sesiones)</span></p>` : ""}`
      : `<p class="faint">Aún no hay sesiones en vivo.</p>`;
    $$("[data-sess]").forEach((inp) => (inp.onchange = async () => { const r = await act(null, () => patch(`/api/sessions/${inp.dataset.sess}`, { manual_count: Number(inp.value) }), "Conteo manual guardado"); if (r) load(); }));
  };
  $("#skuval").onclick = async (e) => {
    const r = await act(e.target, () => api("/api/validation/sku-identification"));
    if (!r) return;
    if (!r.n) { $("#skuvalres").innerHTML = `<div class="note warn">${esc(r.message)}</div>`; return; }
    const cols = [...r.skus, "desconocido"];
    $("#skuvalres").innerHTML = `<div class="figures"><div class="fig"><div class="v">${pct(r.accuracy)}</div><div class="l">Exactitud</div><div class="d">${r.n} imágenes de prueba</div></div>
      <div class="fig"><div class="v">${pct(r.unknown_rate)}</div><div class="l">Declaradas desconocidas</div></div></div>
      ${r.skus.length < 2 ? `<div class="note warn" style="margin-top:8px">Con un solo SKU entrenado solo se mide si se lo reconoce, no si se lo confunde con otro.</div>` : ""}
      <table class="conf" style="margin-top:10px"><thead><tr><th>Real ↓ / Predicho →</th>${cols.map((c) => `<th>${esc(c)}</th>`).join("")}</tr></thead><tbody>
      ${r.skus.map((t) => `<tr><th>${esc(t)}</th>${cols.map((p) => `<td>${(r.confusion[t] || {})[p] || 0}</td>`).join("")}</tr>`).join("")}</tbody></table>`;
  };
  await load();
}

// ======================= inicio =======================
connectWS();
loadSkus().catch(() => {}).finally(route);
