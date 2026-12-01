// Just enough of Scriptable's API to run the two scripts under Node: widgets are recorded as a
// tree (and can be drawn as HTML for a screenshot), tables as rows, alerts answered from a list.
// Network goes through `fetchImpl` (default: global fetch; set NODE_USE_ENV_PROXY=1 behind a proxy).
import { mkdtempSync, readFileSync, writeFileSync, existsSync } from "node:fs";
import { join } from "node:path";
import { tmpdir } from "node:os";

export function makeEnv(opts = {}) {
  const rec = { widget: null, tables: [], notifications: [], opened: [], copied: [], alerts: [], log: [] };
  const answers = (opts.alertAnswers || []).slice();
  const docs = opts.docsDir || mkdtempSync(join(tmpdir(), "scriptable-"));
  const keychain = new Map(Object.entries(opts.keychain || {}));
  const fetchImpl = opts.fetchImpl || ((u, o) => fetch(u, o));

  class Color { constructor(hex, alpha = 1) { this.hex = hex; this.alpha = alpha; } }
  class Rect { constructor(x, y, w, h) { Object.assign(this, { x, y, width: w, height: h }); } }
  class DrawContext {
    constructor() { this.ops = []; this.fill = null; this.size = new Size(100, 100); }
    setFillColor(c) { this.fill = c; }
    fillRect(r) { this.ops.push({ rect: r, color: this.fill }); }
    fillEllipse(r) { this.ops.push({ rect: r, color: this.fill, round: true }); }
    getImage() { return { drawn: true, size: this.size, ops: this.ops.slice() }; }
  }
  class Size { constructor(w, h) { this.width = w; this.height = h; } }
  class LinearGradient { constructor() { this.colors = []; this.locations = []; } }
  const Font = {};
  for (const [k, weight, mono] of [["systemFont", 400], ["mediumSystemFont", 500], ["boldSystemFont", 700],
    ["regularMonospacedSystemFont", 400, true], ["boldMonospacedSystemFont", 700, true]]) {
    Font[k] = size => ({ size, weight, mono: !!mono });
  }
  const node = (type, extra = {}) => ({ type, children: [], ...extra });
  function container(type) {
    const n = node(type, { layout: type === "widget" ? "v" : "h" });
    n.addText = t => { const x = node("text", { text: String(t), font: Font.systemFont(14), textColor: null }); x.rightAlignText = () => { x.align = "right"; }; x.leftAlignText = () => { }; x.centerAlignText = () => { }; n.children.push(x); return x; };
    n.addStack = () => { const x = container("stack"); n.children.push(x); return x; };
    n.addSpacer = len => { n.children.push(node("spacer", { len: len === undefined ? null : len })); };
    n.addImage = img => { const x = node("image", { img }); n.children.push(x); return x; };
    n.setPadding = (...p) => { n.padding = p; };
    n.layoutVertically = () => { n.layout = "v"; };
    n.layoutHorizontally = () => { n.layout = "h"; };
    for (const k of ["centerAlignContent", "topAlignContent", "bottomAlignContent"]) n[k] = () => { };
    return n;
  }
  const ListWidget = function () { return container("widget"); };

  class UITableCell { constructor(title, subtitle, button) { Object.assign(this, { title, subtitle, button: !!button, widthWeight: 1 }); } rightAligned() { this.align = "right"; } leftAligned() { } centerAligned() { } }
  class UITableRow {
    constructor() { this.cells = []; this.height = 44; }
    addText(t, s) { const c = new UITableCell(t, s); this.cells.push(c); return c; }
    addButton(t) { const c = new UITableCell(t, null, true); this.cells.push(c); return c; }
  }
  class UITable {
    constructor() { this.rows = []; rec.tables.push(this); }
    addRow(r) { this.rows.push(r); }
    removeAllRows() { this.rows = []; }
    reload() { this.snapshot = this.rows.slice(); }
    async present() { }
  }
  class Alert {
    constructor() { this.actions = []; this.fields = []; this.values = []; }
    addAction(t) { this.actions.push(t); }
    addDestructiveAction(t) { this.actions.push(t); }
    addCancelAction(t) { this.cancel = t; }
    addTextField(p, v) { this.fields.push(v || ""); }
    textFieldValue(i) { return this.values[i] ?? this.fields[i]; }
    async presentAlert() { return this._answer(); }
    async presentSheet() { return this._answer(); }
    _answer() {
      rec.alerts.push({ title: this.title, message: this.message, actions: this.actions });
      const a = answers.length ? answers.shift() : -1;
      if (a && typeof a === "object") { this.values = a.values || []; return a.index ?? 0; }
      return a;
    }
  }
  class Request {
    constructor(url) { this.url = url; this.method = "GET"; this.headers = {}; this.timeoutInterval = 60; }
    async loadJSON() {
      const r = await fetchImpl(this.url, { method: this.method, headers: this.headers, body: this.method === "GET" ? undefined : this.body });
      return r.json();
    }
    async loadString() { const r = await fetchImpl(this.url, { method: this.method, headers: this.headers, body: this.body }); return r.text(); }
  }
  class Notification { async schedule() { rec.notifications.push({ title: this.title, body: this.body }); } }
  const FileManager = {
    local: () => ({
      documentsDirectory: () => docs, joinPath: (a, b) => join(a, b), fileExists: p => existsSync(p),
      readString: p => readFileSync(p, "utf8"), writeString: (p, s) => writeFileSync(p, s),
    }),
  };
  FileManager.iCloud = FileManager.local;
  const Keychain = { contains: k => keychain.has(k), get: k => keychain.get(k), set: (k, v) => keychain.set(k, v), remove: k => keychain.delete(k) };
  const env = {
    Color, Size, Rect, DrawContext, LinearGradient, Font, ListWidget, UITable, UITableRow, Alert, Request, Notification, FileManager, Keychain,
    Safari: { open: u => rec.opened.push(u) }, Pasteboard: { copy: s => rec.copied.push(s) },
    Script: { name: () => opts.name || "Elysium", setWidget: w => { rec.widget = w; }, complete: () => { } },
    config: { runsInWidget: !!opts.runsInWidget, runsInApp: !opts.runsInWidget, widgetFamily: opts.widgetFamily || (opts.runsInWidget ? "medium" : null) },
    args: { widgetParameter: opts.widgetParameter ?? null, queryParameters: opts.queryParameters || {} },
    console: { log: (...a) => rec.log.push(a.join(" ")), error: (...a) => rec.log.push(a.join(" ")) },
  };
  return { env, rec, docs, keychain };
}

// Runs a built script. `expose` lists names to hand back instead of running main().
export async function runScript(file, opts = {}) {
  const { env, rec, docs, keychain } = makeEnv(opts);
  let src = readFileSync(file, "utf8");
  const g = globalThis;
  g.__ELYSIUM_NO_MAIN__ = !!opts.expose;
  if (opts.expose) src += `\nreturn { ${opts.expose.join(", ")} };`;
  const AsyncFunction = Object.getPrototypeOf(async function () { }).constructor;
  const fn = new AsyncFunction(...Object.keys(env), src);
  try {
    const exposed = await fn(...Object.values(env));
    return { rec, exposed, docs, keychain };
  } finally { g.__ELYSIUM_NO_MAIN__ = false; }
}

// ----------------------------- widget → HTML -----------------------------------
const SIZES = { small: [170, 170], medium: [364, 170], large: [364, 382], extraLarge: [748, 382] };
export function widgetHtml(w, family = "medium") {
  const [W, H] = SIZES[family] || SIZES.medium;
  const esc = s => String(s).replace(/&/g, "&amp;").replace(/</g, "&lt;");
  const draw = (n, axis) => {
    if (n.type === "spacer") return n.len === null ? `<div style="flex:1 1 0"></div>` : `<div style="flex:0 0 ${n.len}px"></div>`;
    if (n.type === "image") {
      const sz = n.imageSize || (n.img && n.img.size) || { width: 20, height: 20 };
      const ops = ((n.img && n.img.ops) || []).map(o => `<rect x="${o.rect.x}" y="${o.rect.y}" width="${o.rect.width}" height="${o.rect.height}" fill="${o.color ? o.color.hex : "#fff"}" fill-opacity="${o.color ? o.color.alpha : 1}"/>`).join("");
      return `<svg style="flex:0 0 auto" width="${sz.width}" height="${sz.height}" viewBox="0 0 ${n.img && n.img.size ? n.img.size.width : sz.width} ${n.img && n.img.size ? n.img.size.height : sz.height}">${ops}</svg>`;
    }
    if (n.type === "text") {
      const f = n.font || {};
      return `<div style="flex:0 1 auto;min-width:0;${n.align === "right" ? "text-align:right;" : ""}white-space:nowrap;overflow:hidden;text-overflow:ellipsis;font-size:${f.size}px;font-weight:${f.weight};${f.mono ? "font-family:ui-monospace,Menlo,monospace;" : ""}color:${n.textColor ? n.textColor.hex : "#fff"}">${esc(n.text)}</div>`;
    }
    const v = n.layout === "v";
    const size = n.size && n.size.width ? `flex:0 0 ${n.size.width}px;width:${n.size.width}px;` : "";
    const pad = n.padding ? `padding:${n.padding.join("px ")}px;` : "";
    return `<div style="display:flex;flex-direction:${v ? "column" : "row"};align-items:${v ? "stretch" : "center"};min-width:0;${size}${pad}">${n.children.map(c => draw(c, v ? "v" : "h")).join("")}</div>`;
  };
  const bg = w.backgroundGradient ? `linear-gradient(${w.backgroundGradient.colors.map(c => c.hex).join(",")})` : (w.backgroundColor ? w.backgroundColor.hex : "#222");
  const pad = (w.padding || [16, 16, 16, 16]).join("px ") + "px";
  return `<div style="width:${W}px;height:${H}px;border-radius:22px;overflow:hidden;background:${bg};padding:${pad};box-sizing:border-box;display:flex;flex-direction:column;font-family:-apple-system,system-ui,sans-serif">${w.children.map(c => draw(c, "v")).join("")}</div>`;
}

export function tableText(t) {
  return (t.snapshot || t.rows).map(r => r.cells.map(c => (c.button ? "[" + c.title + "]" : c.title) + (c.subtitle ? " (" + c.subtitle + ")" : "")).join(" | ")).join("\n");
}
