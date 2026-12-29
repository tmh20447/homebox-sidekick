"use strict";
// All text goes in through textContent, so nothing in an email or receipt can run as code.
const $ = s => document.querySelector(s), main = $("main"), nav = $("nav");
function h(tag, props = {}, ...kids) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(props)) {
    if (k.startsWith("on")) e.addEventListener(k.slice(2), v);
    else if (k in e && k !== "list") e[k] = v; else e.setAttribute(k, v);
  }
  e.append(...kids.flat().filter(x => x !== null && x !== undefined && x !== false));
  return e;
}
let timer;
function say(t) { const m = $("#msg"); m.textContent = t; m.hidden = false; clearTimeout(timer); timer = setTimeout(() => m.hidden = true, 6000); }
async function api(path, body) {
  const o = body === undefined ? {} : { method: "POST", headers: { "x-sidekick": "1" }, body };
  if (body && !(body instanceof FormData)) { o.headers["content-type"] = "application/json"; o.body = JSON.stringify(body); }
  let r; try { r = await fetch(path, o); } catch { throw Error("Can't reach the server."); }
  const d = await r.json().catch(() => ({}));
  if (!r.ok) throw Error(typeof d.detail === "string" ? d.detail : "Something went wrong.");
  return d;
}
const form = o => { const f = new FormData(); for (const k in o) f.append(k, o[k]); return f; };
async function busy(btn, fn) { btn.disabled = true; try { await fn(); } catch (e) { say(e.message); } finally { btn.disabled = false; } }
const field = (label, input, cls = "") => h("label", { className: cls }, label, input);
const picker = (text, opts, fn, cls = "") => { const l = h("label", { className: "btn " + cls }, text, h("input", { type: "file", ...opts, onchange: async e => { const fs = [...e.target.files]; e.target.value = ""; if (!fs.length) return; l.style.opacity = .5; try { await fn(fs); } catch (x) { say(x.message); } l.style.opacity = 1; } })); return l; };
const FILES = "image/jpeg,image/png,image/webp,application/pdf";
const money = n => "$" + Number(n).toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 });

let tab = "review", poll, items = [], locs = [], gap = "receipt", hbUrl = "";
const TABS = { review: "Receipts", missing: "Missing info", setup: "Setup" };
function show(t) {
  tab = t; clearTimeout(poll);
  nav.replaceChildren(...Object.entries(TABS).map(([k, v]) => h("button", { textContent: v, onclick: () => show(k), ...(k === t ? { "aria-current": "page" } : {}) })));
  main.replaceChildren(h("p", { className: "dim" }, "Loading…"));
  ({ review, missing, setup })[t]().catch(e => { if (tab === t) main.replaceChildren(h("div", { className: "card bad" }, e.message)); });
}

/* ---- receipts ---- */
async function review() {
  const send = async fs => { for (const f of fs) await api("/api/receipts", form({ file: f })); say("Reading it now."); await refresh(); };
  const list = h("div"), auto = h("div"), seen = new Map();
  try { [locs, items] = await Promise.all([api("/api/locations"), api("/api/items")]); } catch (e) { say(e.message); }
  if (tab !== "review") return;
  main.replaceChildren(h("div", { className: "card" }, h("h2", {}, "Add a receipt"),
    h("p", { className: "dim" }, "Claude fills in the details. Nothing is saved to HomeBox until you approve it."),
    h("div", { className: "row" }, picker("Take a photo", { accept: "image/*", capture: "environment" }, send, "go"), picker("Choose files", { accept: FILES, multiple: true }, send))), list, auto);
  const rec = await api("/api/recent"); if (!hbUrl) hbUrl = (await api("/api/status")).homebox_url;
  if (rec.length) auto.append(h("div", { className: "card" }, h("h2", {}, "Added from Gmail"), rec.map(r => h("p", {}, h("a", { href: `${hbUrl}/item/${r.id}`, target: "_blank", rel: "noopener", style: "color:inherit" }, r.name), h("span", { className: "dim" }, ` ${money(r.price)} · ${r.vendor} · ${r.date}${r.receipt ? " · Receipts, " + r.receipt : ""}`)))));
  async function refresh() {
    clearTimeout(poll);
    const ds = await api("/api/drafts"); if (tab !== "review") return;
    // Only redraw cards that changed, so edits in progress survive the refresh.
    for (const [id, c] of seen) if (!ds.some(d => d.id === id)) { c.el.remove(); seen.delete(id); }
    [...ds].reverse().forEach(d => { const key = d.status + d.error, old = seen.get(d.id); if (old && old.key === key) return; const el = card(d, refresh); old ? old.el.replaceWith(el) : list.prepend(el); seen.set(d.id, { key, el }); });
    let none = list.querySelector("#none");
    if (!ds.length && !none) list.append(h("p", { id: "none", className: "dim" }, "Nothing to review."));
    if (ds.length && none) none.remove();
    if (ds.some(d => d.status === "processing" || d.status === "saving")) poll = setTimeout(() => refresh().catch(e => say(e.message)), 2500);
  }
  await refresh();
}
function card(d, refresh) {
  const c = h("div", { className: "card" }), src = d.source === "gmail" ? "From Gmail" : "Uploaded";
  c.append(h("h2", {}, d.data.vendor || d.title), h("p", { className: "dim" }, `${src} · ${d.created.slice(0, 10)}`, d.data.order ? ` · Order ${d.data.order}` : ""));
  const drop = h("button", { textContent: "Discard", onclick: e => busy(e.target, async () => { await api(`/api/drafts/${d.id}/dismiss`, {}); await refresh(); }) });
  const view = h("a", { className: "btn", href: `/api/drafts/${d.id}/file`, target: "_blank", rel: "noopener" }, "View original");
  if (d.status === "processing") { c.append(h("p", {}, "Reading…")); return c; }
  if (d.status === "saving") { c.append(h("p", {}, "Saving…")); return c; }
  if (d.status === "error") {
    c.append(h("p", { className: "bad" }, d.error), h("div", { className: "row" }, h("button", { className: "go", textContent: "Try again", onclick: e => busy(e.target, async () => { await api(`/api/drafts/${d.id}/retry`, {}); await refresh(); }) }), view, drop));
    return c;
  }
  const x = d.data;
  if (x.currency && !/^(usd|\$)$/i.test(x.currency)) c.append(h("p", { className: "bad" }, `Prices are in ${x.currency}, not dollars.`));
  const vendor = h("input", { value: x.vendor }), date = h("input", { type: "date", value: x.date });
  const loc = h("select", {}, h("option", { value: "" }, "No location"), locs.map(l => h("option", { value: l.id }, l.name))); loc.value = x.location;
  c.append(h("div", { className: "grid" }, field("Store", vendor), field("Purchase date", date), field("Location for new items", loc)));
  if (!x.items.length) c.append(h("p", {}, "No products found on this one."));
  const rows = x.items.map(it => {
    const inc = h("input", { type: "checkbox", checked: it.include }), i = {};
    const inp = (k, o = {}) => i[k] = h("input", { value: it[k] || "", ...o });
    const tgt = h("select", {}, h("option", { value: "" }, "Create a new item"), items.map(t => h("option", { value: t.id }, "Update: " + t.name)));
    tgt.value = it.target; if (tgt.selectedIndex < 0) tgt.value = "";
    const over = h("input", { type: "checkbox", checked: !!it.overwrite }), overL = h("label", { className: "check wide" }, over, "Replace details HomeBox already has"), note = h("p", { className: "dim wide" });
    const sync = () => { overL.hidden = !tgt.value; const t = items.find(t => t.id === tgt.value); note.hidden = !t; if (t) note.textContent = `In HomeBox now: ${t.purchasePrice ? money(t.purchasePrice) : "no price"}${t.purchaseFrom ? ", " + t.purchaseFrom : ""}${t.location ? ", in " + t.location : ""}. Only blanks get filled unless you tick the box.`; };
    tgt.onchange = sync;
    const g = h("div", { className: "grid" }, field("Name", inp("name"), "wide"), field("Save as", tgt, "wide"), note, overL,
      field("Price each", inp("purchasePrice", { type: "number", step: "0.01", min: "0" })), field("Quantity", inp("quantity", { type: "number", min: "1", step: "1" })),
      field("Brand", inp("manufacturer")), field("Model", inp("modelNumber")), field("Serial", inp("serialNumber")), field("Warranty ends", inp("warrantyExpires", { type: "date" })));
    sync(); inc.onchange = () => g.hidden = !inc.checked; g.hidden = !inc.checked;
    c.append(h("div", { className: "line" }, h("label", { className: "check" }, inc, h("b", {}, it.name || "Item")), it.receipt ? h("p", { className: "dim" }, `Goes under ${it.receipt} in your receipts collection, if HomeBox has one.`) : null, it.saved ? h("p", { className: "dim" }, "Partly saved already; it won't be duplicated.") : null, g));
    return () => ({ ...it, ...Object.fromEntries(Object.entries(i).map(([k, e]) => [k, e.value])), include: inc.checked, target: tgt.value, overwrite: over.checked });
  });
  c.append(h("div", { className: "row" }, x.items.length ? h("button", { className: "go", textContent: "Save to HomeBox", onclick: e => busy(e.target, async () => {
    try { const r = await api(`/api/drafts/${d.id}/save`, { vendor: vendor.value, date: date.value, location: loc.value, items: rows.map(f => f()) }); say(`Saved ${r.saved} item${r.saved === 1 ? "" : "s"} to HomeBox.`); items = await api("/api/items"); }
    finally { await refresh(); } }) }) : null, view, drop));
  return c;
}

/* ---- missing info ---- */
async function missing(fresh) {
  [items] = await Promise.all([api("/api/items" + (fresh === true ? "?fresh=true" : "")), hbUrl ? 0 : api("/api/status").then(s => hbUrl = s.homebox_url)]);
  if (tab !== "missing") return;
  const list = h("div"), count = g => items.filter(i => i.missing.includes(g)).length;
  const search = h("input", { type: "search", placeholder: "Search items", ariaLabel: "Search items", oninput: () => draw() });
  const sel = h("select", { ariaLabel: "What is missing", onchange: () => { gap = sel.value; draw(); } }, ["price", "photo", "receipt", "manual"].map(g => h("option", { value: g }, `No ${g} (${count(g)})`)), h("option", { value: "" }, `All items (${items.length})`));
  sel.value = gap;
  main.replaceChildren(h("div", { className: "card" }, h("h2", {}, "Fill in the gaps"), h("div", { className: "grid" }, sel, search), h("button", { textContent: "Refresh from HomeBox", onclick: e => busy(e.target, () => missing(true)) })), list);
  function draw() {
    const q = search.value.toLowerCase(), hit = items.filter(i => (!gap || i.missing.includes(gap)) && i.name.toLowerCase().includes(q)).sort((a, b) => b.purchasePrice - a.purchasePrice || a.name.localeCompare(b.name));
    list.replaceChildren(...hit.slice(0, 100).map(i => h("div", { className: "card" }, h("button", { className: "item", onclick: e => edit(e.target.closest(".card"), i) }, h("b", {}, i.name), h("span", { className: "dim" }, i.purchasePrice ? money(i.purchasePrice) : "No price")))),
      hit.length > 100 ? h("p", { className: "dim" }, `Showing 100 of ${hit.length}. Search to narrow it down.`) : hit.length ? "" : h("p", { className: "dim" }, "Nothing missing here."));
  }
  draw();
}
function edit(c, i) {
  const f = {}, inp = (k, o = {}) => f[k] = h("input", { value: (k.endsWith("Date") || k.endsWith("Expires") ? (i[k] || "").slice(0, 10) : i[k]) || "", ...o });
  const up = (kind, accept) => picker(`Add ${kind}`, { accept }, async ([x]) => { await api(`/api/items/${i.id}/attach`, form({ kind, file: x })); i.missing = i.missing.filter(g => g !== kind); say(`Added the ${kind}.`); edit(c, i); });
  const done = () => missing();
  const g = h("div", { className: "grid" }, field("Price each", inp("purchasePrice", { type: "number", step: "0.01", min: "0" })), field("Purchase date", inp("purchaseDate", { type: "date" })), field("Store", inp("purchaseFrom")), field("Brand", inp("manufacturer")), field("Model", inp("modelNumber")), field("Serial", inp("serialNumber")), field("Warranty ends", inp("warrantyExpires", { type: "date" })));
  c.replaceChildren(h("h2", {}, i.name), h("p", { className: "dim" }, i.missing.length ? "Missing: " + i.missing.join(", ") : "Nothing missing", i.location ? ` · ${i.location}` : ""),
    h("div", { className: "row" }, picker("Fill from a photo of the label", { accept: FILES }, async ([x]) => { say("Reading it…"); const r = await api("/api/read-label", form({ file: x })); let n = 0; for (const k in r) if (r[k] && !Number(f[k].value) && (!f[k].value || k === "purchasePrice")) { f[k].value = r[k]; n++; } say(n ? `Filled ${n} blank${n > 1 ? "s" : ""}. Check, then save.` : "Nothing new to fill in."); })), g,
    h("div", { className: "row" }, h("button", { className: "go", textContent: "Save details", onclick: e => busy(e.target, async () => { const r = await api(`/api/items/${i.id}/fields`, form(Object.fromEntries(Object.entries(f).map(([k, x]) => [k, x.value || (k === "purchasePrice" ? 0 : "")])))); say(r.changed.length ? "Saved to HomeBox." : "Nothing changed."); await done(); }) }), h("a", { className: "btn", href: `${hbUrl}/item/${i.id}`, target: "_blank", rel: "noopener" }, "Open in HomeBox"), h("button", { textContent: "Close", onclick: done })),
    h("div", { className: "row line" }, up("photo", "image/*"), up("receipt", FILES), up("manual", FILES)),
    i.missing.length ? h("div", { className: "row" }, i.missing.map(m => h("button", { textContent: `Doesn't need a ${m}`, onclick: e => busy(e.target, async () => { await api(`/api/items/${i.id}/skip`, form({ gap: m })); i.missing = i.missing.filter(x => x !== m); edit(c, i); }) }))) : null);
}

/* ---- setup ---- */
async function setup() {
  const s = await api("/api/status"); if (tab !== "setup") return;
  const job = n => { const j = s.jobs[n]; return j ? h("p", { className: j.error ? "bad" : "dim" }, `Last run ${j.at.slice(0, 16).replace("T", " ")}: ` + (j.error || `${j.count} ${{ gmail: "found", move: "moved" }[n] || "sent"}`)) : h("p", { className: "dim" }, "Hasn't run yet."); };
  const run = (n, t, ok) => h("button", { textContent: t, onclick: e => busy(e.target, async () => { const r = await api("/api/run/" + n, {}); say(r.error || ok(r.count)); if (n !== "test-alert") await setup(); }) });
  const box = (t, on, ...k) => h("div", { className: "card" }, h("h2", {}, t), h("p", { className: on ? "" : "bad" }, on ? "On" : "Not set up"), ...k);
  main.replaceChildren(...[
    h("div", { className: "card" }, h("h2", {}, "HomeBox"), h("p", { className: s.homebox.ok ? "" : "bad" }, s.homebox.text), s.password ? null : h("p", { className: "bad" }, "No APP_PASSWORD is set, so anyone on your network can use this page.")),
    box("Claude", s.claude, h("p", { className: "dim" }, `${s.model} · ${s.ai_used} of ${s.ai_limit} reads used today`)),
    box("Gmail", s.gmail.length > 0, s.gmail.map(a => h("p", {}, a)), h("p", {}, s.auto ? "Purchases are added to HomeBox automatically, tagged Auto-added." : "Purchases wait for your review."), h("p", { className: "dim" }, `Search: ${s.gmail_query} · every ${s.gmail_minutes} minutes · ${s.min_price ? "from " + money(s.min_price) + " up" : "any price"}`), job("gmail"), s.gmail.length ? run("gmail", "Check Gmail now", n => n ? `${n} found.` : "No new purchases.") : null),
    s.receipts ? box("Receipts collection", true, h("p", {}, `Groceries, subscriptions and other receipts from Gmail go to ${s.receipts}, and don't count toward your inventory's value.`), h("p", { className: "dim" }, "Moving old ones copies them there and archives the originals. Nothing is deleted."), job("move"), run("move", "Move old receipts", () => "Moving them now. This can take a minute.")) : null,
    box("Warranty alerts", s.alerts, h("p", { className: "dim" }, `${s.warranty_days.join(", ")} days before a warranty ends, daily after ${s.alert_hour}:00`), job("warranty"), s.alerts ? h("div", { className: "row" }, run("warranty", "Check now", n => n ? `${n} sent.` : "Nothing is ending soon."), run("test-alert", "Send a test", () => "Sent.")) : null)].filter(Boolean));
}
show("review");
