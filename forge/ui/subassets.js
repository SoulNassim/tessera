// Sub-assets and 2D rigs on the asset page (forge/subassets.py, forge/rig2d.py).
//
// A parent asset (a character's splash art) lists its sub-assets (top-down sprite, icon, 2D rig) as a strip of cards;
// a sub-asset links back to its parent and starts new images from the parent's picked image unless switched off.
// A sub-asset lives in the parent's own folder, or in a section of its own (chibis/aria.md, `parent:` in its
// header): then it is an ordinary asset of that section, styled by its pillars, and only linked to the parent.
// A folder can list slots every new asset in it gets. A `rig2d` sub-asset cuts its parts sheet into parts and shows
// them assembled: drag a part to place it on its parent, click a part's picture to set the joint it turns around.

let ctx;
let rig = null;      // the rig being edited: { asset, sheet, parts, images, dirty, selected }
const pictures = {}; // part image elements, by URL
let pendingNote = "";  // said once in the panel after the page redraws (after a cut)

const slug = (s) => String(s || "").toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "");

export function initSubassets(context) {
  ctx = context;
  document.addEventListener("click", onClick);
  document.addEventListener("change", onChange);
  document.addEventListener("input", onInput);
}

// ---------- parent and sub-assets ----------

export function parentCrumb(a) {
  if (!a.parent) return "";
  if (a.parent.missing) return `<span class="sub-crumb missing" title="This page names ${ctx.esc(a.parent.path)} as its original, but it isn't there any more">${ctx.icon("chev-left")}Original missing</span>`;
  return `<button type="button" class="sub-crumb" data-open="${ctx.esc(a.parent.path)}" title="${a.parent.linked ? `The original. This version lives in its own section and is linked to it` : `Back to ${ctx.esc(a.parent.title)}`}">${ctx.icon("chev-left")}${ctx.esc(a.parent.title)}${a.parent.linked ? `<small>Original</small>` : ""}</button>`;
}

// Folders a sub-asset can be kept in: the sections and their subsections.
function folderChoices() {
  const out = [];
  const walk = (nodes, depth) => (nodes || []).forEach((n) => { out.push({ path: n.path, label: `${depth ? "— " : ""}${n.title || n.path}` }); if (depth < 1) walk(n.children, depth + 1); });
  walk(ctx.state.overview?.sections, 0);
  return out;
}

function whereSelect(name, value, ownLabel) {
  const choices = folderChoices();
  const known = !value || choices.some((c) => c.path === value);
  return `<select name="${name}" title="In the asset's own folder, or in a section of its own (linked to the asset)">
    <option value="">${ctx.esc(ownLabel)}</option>
    ${known ? "" : `<option value="${ctx.esc(value)}" selected>${ctx.esc(value)}</option>`}
    ${choices.map((c) => `<option value="${ctx.esc(c.path)}" ${c.path === value ? "selected" : ""}>${ctx.esc(c.label)}</option>`).join("")}</select>`;
}

export function useParentToggle(a) {
  if (!a.parent) return "";
  const on = a.meta.use_parent !== false;
  const pic = a.parent.winner && /\.(png|jpe?g|webp)$/i.test(a.parent.winner);
  return `<label class="sub-parent-toggle${pic ? "" : " off"}" title="${pic ? "New images are sent the parent's picked image, so this stays the same character" : "The parent has no picked image yet"}">
    <input type="checkbox" data-use-parent="${ctx.esc(a.path)}" ${on ? "checked" : ""} ${pic ? "" : "disabled"}>
    ${pic ? `<img src="${ctx.esc(ctx.thumbUrl(a.parent.winner, 80))}" alt="">` : ""}
    <span>Start from ${ctx.esc(a.parent.title)}'s picked image${pic ? "" : " (none picked yet)"}</span></label>`;
}

export function subassetBlock(a) {
  if (a.parent) return "";
  const kids = a.subassets || [];
  const have = new Set(kids.map((k) => k.path.split("/").pop().replace(/\.md$/, "")));
  const missing = (a.slots || []).filter((s) => !have.has(slug(s.name)));
  const folder = a.path.includes("/") ? a.path.slice(0, a.path.lastIndexOf("/")) : "";
  const card = (k) => `<button type="button" class="sub-card${k.winner ? "" : " empty"}${k.linked ? " linked" : ""}" data-open="${ctx.esc(k.path)}" title="${ctx.esc(k.path)}${k.linked ? " (kept in its own section)" : ""}">
      ${k.linked ? `<span class="sub-where">${ctx.icon("layers")}${ctx.esc(k.section.split("/").pop())}</span>` : ""}<span class="sub-img">${k.winner && /\.(png|jpe?g|webp|gif)$/i.test(k.winner) ? `<img src="${ctx.esc(ctx.thumbUrl(k.winner, 240))}" alt="" loading="lazy">` : ctx.kindArt(k.kind)}</span>
      <span class="sub-text"><strong>${ctx.esc(k.title)}</strong><small>${ctx.esc(ctx.kindLabel(k.kind))}${k.winner ? "" : " · not made yet"}</small></span></button>`;
  return `<div class="sub-head"><h2 class="block-title" id="out-subassets">Sub-assets</h2>
      <span class="grow"></span>
      ${missing.length ? `<button type="button" class="mini" data-subasset-slots="${ctx.esc(a.path)}" title="${ctx.esc(missing.map((s) => s.name).join(", "))}">Add the folder's ${missing.length} slot${missing.length === 1 ? "" : "s"}</button>` : ""}
      <button type="button" class="ghost mini" data-slot-edit="${ctx.esc(folder)}" title="Sub-assets every new asset in this folder gets">Folder slots…</button></div>
    <p class="hint-line sub-hint">${kids.length ? "Other forms of this asset for the game. They start from its picked image, so they stay on-model." : "Other forms of this asset for the game, such as a top-down sprite, an icon or a 2D rig for bone animation. They start from its picked image."}</p>
    <div class="sub-strip">${kids.map(card).join("")}
      <button type="button" class="sub-card add" data-subasset-add="${ctx.esc(a.path)}"><span class="sub-plus" aria-hidden="true">+</span><span class="sub-text"><strong>Add sub-asset</strong><small>A sprite, icon, rig…</small></span></button></div>`;
}

async function addDialog(parent) {
  const kinds = (await ctx.studioOptions()).kinds.filter((k) => k !== "kit");
  ctx.openDialog(`
    <form class="dlg" id="subAssetForm">
      <h2>New sub-asset</h2>
      <p>Another form of this asset for the game. Its new images start from the parent's picked image.</p>
      <label>Name<input name="name" maxlength="60" placeholder="Top-down sprite" autofocus></label>
      <div class="dlg-field"><span>Kind</span>${ctx.kindTags(kinds, "")}</div>
      <label>What it looks like <small>(optional: <code>{parent}</code> is the parent's name)</small><textarea name="prompt" rows="3" placeholder="{parent} as a small top-down 2D sprite, seen from above"></textarea></label>
      <label>Where it lives <small>(a section of its own gets that section's pillars, e.g. a Chibis section with the chibi look)</small>${whereSelect("section", "", "Inside this asset")}</label>
      <p class="form-why" id="saWhy" hidden></p>
      <div class="row"><button type="button" class="ghost" data-close>Cancel</button><button class="primary">Create</button></div>
    </form>`);
  ctx.$("#subAssetForm").addEventListener("submit", async (event) => {
    event.preventDefault();
    const data = Object.fromEntries(new FormData(event.target));
    const why = ctx.$("#saWhy");
    if (!String(data.name || "").trim()) { why.textContent = "Give it a name first."; why.hidden = false; return; }
    if (!data.kind) { why.textContent = "Pick what kind of asset it is."; why.hidden = false; return; }
    try {
      const { path } = await ctx.api("/api/studio/subassets", { method: "POST", body: { parent, ...data } });
      ctx.closeDialog();
      ctx.go({ type: "doc", path });
    } catch (err) { why.textContent = err.message; why.hidden = false; }
  });
}

async function slotDialog(folder) {
  const { slots, kinds } = await ctx.api(`/api/overview/folder/slots?path=${encodeURIComponent(folder)}`);
  const usable = kinds.filter((k) => k !== "kit");
  const row = (s = {}) => `<div class="slot-row">
      <input name="name" maxlength="60" placeholder="Top-down sprite" value="${ctx.esc(s.name || "")}">
      <select name="kind">${usable.map((k) => `<option value="${k}" ${k === (s.kind || "character") ? "selected" : ""}>${ctx.esc(ctx.kindLabel(k))}</option>`).join("")}</select>
      <input name="prompt" placeholder="{parent} as …  (optional)" value="${ctx.esc(s.prompt || "")}">
      ${whereSelect("section", s.section || "", "In the asset")}
      <button type="button" class="link-btn" data-slot-remove title="Remove">✕</button></div>`;
  ctx.openDialog(`
    <form class="dlg slot-dlg" id="slotForm">
      <h2>Folder slots</h2>
      <p>Every new asset in <code>${ctx.esc(folder || "the project root")}</code> and the folders below it gets these sub-assets as empty pages. Nothing is generated until you ask. For a gacha roster: a top-down sprite, an icon and a 2D rig (kind <b>2D rig</b>).</p>
      <p class="hint-line">Keep a slot in a section of its own (a <b>Chibis</b> section, say) and every version lands there, styled by that section's pillars and linked to its original, which it is still drawn from.</p>
      <div id="slotRows">${(slots.length ? slots : [{}]).map(row).join("")}</div>
      <button type="button" class="ghost mini" data-slot-row>+ Add a slot</button>
      <p class="form-why" id="slotWhy" hidden></p>
      <div class="row"><button type="button" class="ghost" data-close>Cancel</button><button class="primary">Save</button></div>
    </form>`);
  const form = ctx.$("#slotForm");
  form.addEventListener("click", (event) => {
    if (event.target.closest("[data-slot-row]")) ctx.$("#slotRows").insertAdjacentHTML("beforeend", row());
    const remove = event.target.closest("[data-slot-remove]");
    if (remove) remove.closest(".slot-row").remove();
  });
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const rows = [...form.querySelectorAll(".slot-row")].map((r) => ({ name: r.querySelector("[name=name]").value.trim(), kind: r.querySelector("[name=kind]").value, prompt: r.querySelector("[name=prompt]").value.trim(), section: r.querySelector("[name=section]").value })).filter((s) => s.name);
    try {
      await ctx.api("/api/overview/folder/slots", { method: "PUT", body: { path: folder, slots: rows } });
      ctx.closeDialog();
      ctx.toast(rows.length ? `New assets here get ${rows.length} sub-asset${rows.length === 1 ? "" : "s"}` : "No folder slots");
      ctx.renderView();
    } catch (err) { const why = ctx.$("#slotWhy"); why.textContent = err.message; why.hidden = false; }
  });
}

// ---------- 2D rig ----------

export function rig2dPanel(a) {
  if (a.kind !== "rig2d") return "";
  queueMicrotask(() => loadRig(a));
  return `<div class="level-kit rig2d-panel" id="rig2dPanel" data-rig-asset="${ctx.esc(a.path)}"><div class="field-label">${ctx.icon("bones")} 2D rig</div>
    <p class="hint-line">${a.winner ? "Loading the rig…" : "Generate a parts sheet (every body part apart on a white background) and pick the best one. Tessera then cuts it into parts, for free."}</p></div>`;
}

async function loadRig(a) {
  const box = document.getElementById("rig2dPanel");
  if (!box || box.dataset.rigAsset !== a.path) return;
  let saved = null;
  try { saved = (await ctx.api(`/api/studio/rig2d?path=${encodeURIComponent(a.path)}`)).rig; } catch { /* no rig yet */ }
  const note = pendingNote;
  pendingNote = "";
  rig = saved ? { asset: a.path, winner: a.winner, sheet: saved.sheet, parts: saved.parts.map((p) => ({ ...p })), images: saved.images, files: saved, dirty: false, selected: null, stamp: Date.now() } : { asset: a.path, winner: a.winner, parts: [] };
  drawPanel(note);
}

function drawPanel(note = "") {
  const box = document.getElementById("rig2dPanel");
  if (!box || !rig) return;
  const has = rig.parts.length > 0;
  const stale = has && rig.winner && rig.sheet && rig.sheet !== rig.winner;
  const pic = (p) => `${ctx.fileUrl(rig.images[p.name])}?v=${rig.stamp}`;
  box.innerHTML = `<div class="field-label">${ctx.icon("bones")} 2D rig${has ? ` · ${rig.parts.length} parts` : ""}</div>
    ${note ? `<p class="hint-line">${ctx.esc(note)}</p>` : ""}
    ${!rig.winner ? `<p class="hint-line">Generate a parts sheet (every body part apart on a white background) and pick the best one. Tessera then cuts it into parts, for free.</p>` : ""}
    ${stale ? `<p class="hint-line">The picked sheet changed since these parts were cut.</p>` : ""}
    <div class="mat-actions"><button type="button" class="${has ? "mini" : "primary"}" data-rig-cut="${ctx.esc(rig.asset)}" data-rig-image="${ctx.esc(rig.winner || "")}" ${rig.winner ? "" : "disabled"}>${ctx.icon("scissors")}${has ? "Cut again" : "Cut into parts"}</button>
      ${has ? `<button type="button" class="primary mini" data-rig-save ${rig.dirty ? "" : "disabled"}>${rig.dirty ? "Save rig" : "Saved"}</button>
      <a class="ghost btn-link mini" href="${ctx.esc(ctx.fileUrl(rig.files.rig_json))}" download>rig.json</a>
      ${rig.files.spine ? `<a class="ghost btn-link mini" href="${ctx.esc(ctx.fileUrl(rig.files.spine))}" download title="Spine 4.1 JSON; the part images are in images/ beside it">Spine JSON</a>` : ""}` : ""}</div>
    ${has ? `<div class="rig-edit">
      <div class="rig-stage"><canvas id="rigCanvas" width="320" height="400" aria-label="The parts assembled"></canvas><small>Drag a part to place it on its parent.</small></div>
      <div class="rig-parts">${rig.parts.map((p, i) => `<div class="rig-part${rig.selected === i ? " on" : ""}" data-rig-row="${i}">
        <span class="rig-thumb" data-rig-pivot="${i}" title="Click where this part turns (its joint)"><img src="${ctx.esc(pic(p))}" alt="" draggable="false"><i style="left:${(p.pivot[0] / p.w) * 100}%;top:${(p.pivot[1] / p.h) * 100}%"></i></span>
        <input data-rig-field="name" data-i="${i}" value="${ctx.esc(p.name)}" aria-label="Part name">
        <select data-rig-field="parent" data-i="${i}" aria-label="Hangs from"><option value="">(root)</option>${rig.parts.filter((q) => q !== p).map((q) => `<option ${q.name === p.parent ? "selected" : ""}>${ctx.esc(q.name)}</option>`).join("")}</select>
        <input type="number" data-rig-field="z" data-i="${i}" value="${p.z}" step="1" title="Draw order: higher is in front" aria-label="Draw order"></div>`).join("")}</div></div>` : ""}`;
  if (has) drawRig();
}

function world() {
  const by = Object.fromEntries(rig.parts.map((p) => [p.name, p]));
  const pos = {};
  const place = (p, depth = 0) => {
    if (pos[p.name]) return pos[p.name];
    const parent = by[p.parent];
    if (!parent || depth > 50) return (pos[p.name] = [0, 0]);
    const at = place(parent, depth + 1);
    return (pos[p.name] = [at[0] + p.attach[0] - parent.pivot[0], at[1] + p.attach[1] - parent.pivot[1]]);
  };
  rig.parts.forEach((p) => place(p));
  return pos;
}

function picture(url) {
  if (!pictures[url]) {
    pictures[url] = new Image();
    pictures[url].onload = () => drawRig();
    pictures[url].src = url;
  }
  return pictures[url];
}

function layout() {
  const pos = world();
  let x0 = Infinity, y0 = Infinity, x1 = -Infinity, y1 = -Infinity;
  for (const p of rig.parts) {
    const [x, y] = pos[p.name];
    x0 = Math.min(x0, x - p.pivot[0]); y0 = Math.min(y0, y - p.pivot[1]);
    x1 = Math.max(x1, x - p.pivot[0] + p.w); y1 = Math.max(y1, y - p.pivot[1] + p.h);
  }
  const canvas = document.getElementById("rigCanvas");
  const scale = Math.min((canvas.width - 24) / Math.max(1, x1 - x0), (canvas.height - 24) / Math.max(1, y1 - y0));
  const ox = (canvas.width - (x1 - x0) * scale) / 2 - x0 * scale, oy = (canvas.height - (y1 - y0) * scale) / 2 - y0 * scale;
  return { pos, scale, ox, oy, canvas };
}

function drawRig() {
  const canvas = document.getElementById("rigCanvas");
  if (!canvas || !rig?.parts.length) return;
  const { pos, scale, ox, oy } = rig.view = rig.drag ? { ...rig.view, pos: world() } : layout();
  const g = canvas.getContext("2d");
  g.clearRect(0, 0, canvas.width, canvas.height);
  const order = rig.parts.map((p, i) => [p, i]).sort((a, b) => a[0].z - b[0].z);
  for (const [p, i] of order) {
    const [x, y] = pos[p.name];
    const img = picture(`${ctx.fileUrl(rig.images[p.name])}?v=${rig.stamp}`);
    const left = ox + (x - p.pivot[0]) * scale, top = oy + (y - p.pivot[1]) * scale;
    if (img.complete && img.naturalWidth) g.drawImage(img, left, top, p.w * scale, p.h * scale);
    if (rig.selected === i) { g.strokeStyle = "#f59e0b"; g.lineWidth = 1.5; g.strokeRect(left, top, p.w * scale, p.h * scale); }
  }
  g.fillStyle = "#f59e0b";
  for (const p of rig.parts) {
    const [x, y] = pos[p.name];
    g.beginPath(); g.arc(ox + x * scale, oy + y * scale, 2.5, 0, Math.PI * 2); g.fill();
  }
}

function hit(event) {
  const { pos, scale, ox, oy, canvas } = rig.view;
  const r = canvas.getBoundingClientRect();
  const mx = (event.clientX - r.left) * (canvas.width / r.width), my = (event.clientY - r.top) * (canvas.height / r.height);
  const order = rig.parts.map((p, i) => [p, i]).sort((a, b) => b[0].z - a[0].z);
  for (const [p, i] of order) {
    const [x, y] = pos[p.name];
    const left = ox + (x - p.pivot[0]) * scale, top = oy + (y - p.pivot[1]) * scale;
    if (mx >= left && mx <= left + p.w * scale && my >= top && my <= top + p.h * scale) return { i, mx, my };
  }
  return null;
}

document.addEventListener("pointerdown", (event) => {
  if (event.target.id !== "rigCanvas" || !rig?.view) return;
  const found = hit(event);
  rig.selected = found ? found.i : null;
  if (found && rig.parts[found.i].parent) {
    rig.drag = { i: found.i, x: found.mx, y: found.my };
    event.target.setPointerCapture(event.pointerId);
  }
  document.querySelectorAll(".rig-part").forEach((row) => row.classList.toggle("on", Number(row.dataset.rigRow) === rig.selected));
  drawRig();
});

document.addEventListener("pointermove", (event) => {
  if (!rig?.drag || event.target.id !== "rigCanvas") return;
  const { canvas, scale } = rig.view;
  const r = canvas.getBoundingClientRect();
  const mx = (event.clientX - r.left) * (canvas.width / r.width), my = (event.clientY - r.top) * (canvas.height / r.height);
  const p = rig.parts[rig.drag.i];
  p.attach = [p.attach[0] + (mx - rig.drag.x) / scale, p.attach[1] + (my - rig.drag.y) / scale];
  rig.drag.x = mx; rig.drag.y = my;
  dirty();
  drawRig();
});

document.addEventListener("pointerup", () => {
  if (!rig?.drag) return;
  rig.drag = null;
  drawRig();
});

function dirty() {
  if (rig.dirty) return;
  rig.dirty = true;
  const save = document.querySelector("[data-rig-save]");
  if (save) { save.disabled = false; save.textContent = "Save rig"; }
}

// ---------- events ----------

async function onClick(event) {
  const t = event.target.closest("[data-subasset-add],[data-subasset-slots],[data-slot-edit],[data-rig-cut],[data-rig-save],[data-rig-pivot]");
  if (!t || t.disabled) return;
  if (t.dataset.subassetAdd) return addDialog(t.dataset.subassetAdd);
  if (t.dataset.slotEdit !== undefined) return slotDialog(t.dataset.slotEdit);
  if (t.dataset.subassetSlots) {
    t.disabled = true;
    try {
      const { created } = await ctx.api("/api/studio/subassets/slots", { method: "POST", body: { parent: t.dataset.subassetSlots } });
      ctx.toast(`Added ${created.length} sub-asset${created.length === 1 ? "" : "s"}`);
      return ctx.renderView();
    } catch (err) { t.disabled = false; return ctx.toast(err.message, true); }
  }
  if (t.dataset.rigPivot !== undefined) {
    const p = rig.parts[Number(t.dataset.rigPivot)];
    const r = t.getBoundingClientRect();
    const old = p.pivot;
    p.pivot = [Math.round(((event.clientX - r.left) / r.width) * p.w), Math.round(((event.clientY - r.top) / r.height) * p.h)];
    // Keep the part where it is on screen: move its attach point with the joint, and its children's stay put.
    if (p.parent) p.attach = [p.attach[0] + p.pivot[0] - old[0], p.attach[1] + p.pivot[1] - old[1]];
    t.querySelector("i").style.cssText = `left:${(p.pivot[0] / p.w) * 100}%;top:${(p.pivot[1] / p.h) * 100}%`;
    dirty();
    return drawRig();
  }
  if (t.dataset.rigCut) {
    t.disabled = true;
    t.innerHTML = `<span class="spinner"></span> Cutting…`;
    try {
      const { rig: saved } = await ctx.api("/api/studio/rig2d/cut", { method: "POST", body: { asset: t.dataset.rigCut, image: t.dataset.rigImage || rig?.winner } });
      pendingNote = saved.named_by === "tess" ? "Tess named the parts and guessed the joints. Check them below." : `${saved.note || "No model looked at the sheet"}: name the parts and pick what each hangs from.`;
      await ctx.renderView();  // the Parts section below shows the new pieces too
    } catch (err) { ctx.toast(err.message, true); drawPanel(); }
    return;
  }
  if (t.dataset.rigSave !== undefined) {
    t.disabled = true;
    try {
      const { rig: saved } = await ctx.api("/api/studio/rig2d", { method: "PUT", body: { asset: rig.asset, rig: { sheet: rig.sheet, parts: rig.parts } } });
      rig = { ...rig, parts: saved.parts.map((p) => ({ ...p })), images: saved.images, files: saved, dirty: false };
      ctx.toast("Rig saved, Spine export updated");
      drawPanel();
    } catch (err) { t.disabled = false; ctx.toast(err.message, true); }
  }
}

async function onChange(event) {
  const t = event.target;
  if (t.dataset?.useParent) {
    try {
      await ctx.api("/api/studio/asset", { method: "PATCH", body: { path: t.dataset.useParent, fields: { use_parent: t.checked ? "" : false } } });
      ctx.toast(t.checked ? "New images start from the parent's picture" : "New images no longer use the parent's picture");
    } catch (err) { t.checked = !t.checked; ctx.toast(err.message, true); }
    return;
  }
  if (t.dataset?.rigField === "name" && rig) return drawPanel();  // the parent menus list the new name
  if (t.dataset?.rigField === "parent") {
    const p = rig.parts[Number(t.dataset.i)];
    p.parent = t.value || null;
    const parent = rig.parts.find((q) => q.name === p.parent);
    if (parent) p.attach = [parent.w / 2, parent.h / 2];
    dirty();
    drawRig();
  }
}

function onInput(event) {
  const t = event.target;
  if (!t.dataset?.rigField || t.dataset.rigField === "parent" || !rig) return;
  const p = rig.parts[Number(t.dataset.i)];
  if (t.dataset.rigField === "z") p.z = Number(t.value) || 0;
  if (t.dataset.rigField === "name") {
    const old = p.name, name = t.value.trim();
    if (!name || rig.parts.some((q) => q !== p && q.name === name)) return;
    p.name = name;
    rig.images[name] = rig.images[old];
    for (const q of rig.parts) if (q.parent === old) q.parent = name;
  }
  dirty();
  drawRig();
}
