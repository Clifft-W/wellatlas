import type { Manifest, Missing, Region, Registry, Well, Dataset } from "./data";
import { openStreetView, renderStreet, streetHtml } from "./streetview";
import { ask, getProduction } from "./data";
import { renderProduction, summarize, type ProdSummary } from "./production";
import { fillTranslations, labelEn, tv, tvText } from "./i18n";
import { ago, COVERAGE_LABEL, css, esc, fmtValue, safeUrl, STATUS_LABEL, valueHtml } from "./util";

const panel = document.getElementById("panel")!;
let onClose: () => void = () => {};
export const setOnClose = (fn: () => void) => (onClose = fn);

function open(html: string) {
  panel.innerHTML = html;
  panel.hidden = false;
  panel.querySelector<HTMLButtonElement>(".p-close")!.onclick = close;
}
export function close() { panel.hidden = true; panel.innerHTML = ""; onClose(); }
document.addEventListener("keydown", (e) => { if (e.key === "Escape" && !panel.hidden) close(); });

const link = (u: string | null | undefined, text?: string) => {
  const s = safeUrl(u);
  return s ? `<a href="${esc(s)}" target="_blank" rel="noopener">${esc(text || new URL(s).hostname)}</a>` : "";
};
const accessBadge = (a: Dataset["access"] | "have" | "none") => {
  const map: Record<string, [string, string]> = {
    have: ["have", "In WellAtlas"], free: ["free", "Free at source"], free_registration: ["free", "Free with sign-up"],
    view_only: ["free", "View online only"], paid: ["paid", "Paid"], not_public: ["none", "Not public"],
    unknown: ["none", "Unknown"], none: ["none", "No source found"],
  };
  const [cls, label] = map[a] || map.unknown;
  return `<span class="badge ${cls}">${label}</span>`;
};
const missingDl = (m: Omit<Missing, "kind">) => `<dl>
  <dt>Why</dt><dd>${esc(m.reason)}</dd>
  <dt>How to get</dt><dd>${esc(m.how_to_get)}</dd>
  <dt>Cost</dt><dd>${esc(m.price)}</dd>
  ${m.where ? `<dt>Where</dt><dd>${link(m.where, m.where)}</dd>` : ""}</dl>`;

function tabs(names: [string, string, number?][], body: Record<string, () => string>, after?: (tab: string) => void) {
  const bar = panel.querySelector<HTMLElement>(".tabs")!;
  const pb = panel.querySelector<HTMLElement>(".p-body")!;
  bar.innerHTML = names.map(([k, label, n], i) =>
    `<button role="tab" data-t="${k}" aria-selected="${i === 0}">${esc(label)}${n !== undefined ? `<span class="count">${n}</span>` : ""}</button>`).join("");
  const show = (k: string) => {
    bar.querySelectorAll("button").forEach((b) => b.setAttribute("aria-selected", String(b.dataset.t === k)));
    pb.innerHTML = body[k]();
    pb.scrollTop = 0;
    after?.(k);
    fillTranslations(pb);
  };
  bar.onclick = (e) => { const b = (e.target as HTMLElement).closest("button"); if (b?.dataset.t) show(b.dataset.t); };
  show(names[0][0]);
}

// ---------------------------------------------------------------- well dossier
export function showWell(w: Well, srcPath: string, reg: Registry, m: Manifest) {
  const region = reg.regions.find((r) => r.id === w.region);
  const srcStatus = Object.values(m.sources).find((s) => s.path === srcPath);
  if (srcStatus?.prod) w = { ...w, related: { ...(w.related || {}), __prod: { kind: "production", labels: {}, rows: [] } } };
  const cat = w.category || (w.kind === "rig" ? "rig" : categoryOf(w.status));
  const rawKeys = Object.keys(w.raw);
  const gaps = gapList(w, region, reg);
  const nGaps = gaps.filter((g) => g.state !== "have").length;

  open(`<div class="p-head">
    <button class="p-close" aria-label="Close panel">×</button>
    <div class="p-kicker">${esc(w.id)}</div>
    <h2 class="p-title">${w.name ? tv(w.name, w.region, "name") : "Unnamed well"}</h2>
    <div class="chips">
      <span class="chip status" style="background:${css(`--${cat}`)}" title="${esc(w.status || "")}">${esc(w.status ? tvText(w.status, w.region) : STATUS_LABEL[cat])}</span>
      <span class="chip">${esc(region?.name || w.region)}</span>
      ${w.kind === "rig" ? `<span class="chip">Drilling rig</span>` : ""}
    </div></div>
    <div class="tabs" role="tablist"></div><div class="p-body"></div>`);
  fillTranslations(panel.querySelector<HTMLElement>(".p-head")!);

  const fact = (label: string, v: unknown, mono = false, kind?: "value" | "name" | "operator") =>
    `<div><dt>${label}</dt><dd class="${v === null || v === undefined || v === "" ? "na" : mono ? "mono" : ""}">${
      v === null || v === undefined || v === "" ? "Not published" : kind ? tv(v, w.region, kind) : esc(v)}</dd></div>`;

  const overview = () => `<dl class="facts">
      ${fact("Operator", w.operator, false, "operator")}${fact("Status", w.status, false, "value")}
      ${fact("Well type", w.well_type, false, "value")}${fact("Spud date", w.spud_date, true)}
      ${fact("Total depth", w.total_depth != null ? `${w.total_depth.toLocaleString(undefined, { maximumFractionDigits: 1 })}${w.depth_unit ? " " + w.depth_unit : ""}` : null, true)}${fact("County / area", w.county, false, "name")}
      ${fact("Field", w.field_name, false, "name")}${fact("Source ID", w.native_id, true)}
      ${fact("Latitude", w.lat.toFixed(6), true)}${fact("Longitude", w.lon.toFixed(6), true)}
    </dl>
    <p class="note">${rawKeys.length} fields published by the source. ${nGaps ? `${nGaps} data types are missing or not loaded yet. See <b>Data gaps</b>.` : ""}</p>
    <div class="src-line">Source: ${esc(region?.agency || w.source)}. ${link(w.source_url, "View at source")}<br>
      ${srcStatus?.synced_at ? `Last synced ${esc(ago(srcStatus.synced_at))}` : ""}${
      srcStatus && !srcStatus.ok ? `<br><b style="color:${css("--rig")}">Last refresh failed:</b> ${esc(srcStatus.error)}. Showing the previous copy.` : ""}</div>`;

  const allFields = () => `<input class="filter" id="ff" type="search" placeholder="Filter ${rawKeys.length} fields" />
    <table class="raw"><tbody>${rawKeys.map((k) => {
      const v = fmtValue(w.raw[k]);
      const label = labelEn(k, w.region, w.labels[k]);
      const raw = w.raw[k];
      const isText = typeof raw === "string" && !/^https?:\/\//.test(raw);
      return `<tr data-k="${esc((label + " " + k + " " + v + " " + (isText ? tvText(raw, w.region) : "")).toLowerCase())}"><td>${esc(label)}${label !== k ? `<small>${esc(k)}</small>` : ""}</td>${
        v ? `<td>${isText ? tv(raw, w.region) : valueHtml(raw)}</td>` : `<td class="empty">blank in source</td>`}</tr>`;
    }).join("")}</tbody></table>`;

  const gapsView = () => `<p class="note">Every type of well data, what WellAtlas has for this well, and how to get what's missing.</p>` +
    gaps.map((g) => `<div class="gap"><div class="gap-head"><b>${esc(reg.kinds[g.kind]?.split(":")[0] || g.kind)}</b>${accessBadge(g.state)}</div>
      ${g.state === "have" ? `<p class="note" style="margin:0">Loaded from ${esc(region?.agency || "source")}.${g.missing ? " Partly: see below." : ""}</p>` : ""}
      ${g.dataset && g.state !== "have" ? `<p class="note" style="margin:0 0 6px">${esc(g.dataset.description)}${g.dataset.update_frequency ? `. Updated ${esc(g.dataset.update_frequency)}` : ""}. ${link(g.dataset.url, "Get it here")}${
        g.dataset.adapter?.todo ? `<br><i>Not loaded into WellAtlas yet: ${esc(g.dataset.adapter.todo)}</i>` : ""}</p>` : ""}
      ${g.missing ? missingDl(g.missing) : ""}</div>`).join("");

  const rel = Object.entries(w.related || {}).filter(([k]) => k !== "__prod");
  const nRows = rel.reduce((n, [, t]) => n + t.rows.length, 0);
  const records = () => `<p class="note">Every related table the source publishes for this well. ${nRows.toLocaleString()} rows.</p>` +
    rel.map(([name, t]) => {
      const cols = Object.keys(t.labels).filter((c) => t.rows.some((r) => r[c] !== null && r[c] !== undefined && r[c] !== ""));
      const long = cols.some((c) => t.rows.some((r) => String(r[c] ?? "").length > 160));
      return `<details class="rec" ${t.rows.length <= 25 ? "open" : ""}><summary><b>${esc(name)}</b> <span class="count">${t.rows.length}</span></summary>${
        long ? t.rows.map((r) => `<div class="longtext">${cols.map((c) => `<p><b>${esc(labelEn(c, w.region, t.labels[c]))}:</b> ${valueHtml(r[c])}</p>`).join("")}</div>`).join("")
        : `<div class="scroll"><table class="ds"><thead><tr>${cols.map((c) => `<th>${esc(labelEn(c, w.region, t.labels[c]))}</th>`).join("")}</tr></thead><tbody>${
          t.rows.map((r) => `<tr>${cols.map((c) => `<td>${valueHtml(r[c])}</td>`).join("")}</tr>`).join("")}</tbody></table></div>`}</details>`;
    }).join("");
  const prodMeta = srcStatus?.prod;
  const production = () => `<div id="prod"><p class="note">Loading production history…</p></div>`;
  tabs([["overview", "Overview"], ...(prodMeta ? [["production", "Production"] as [string, string]] : []),
        ["fields", "All fields", rawKeys.length], ...(rel.length ? [["records", "Records", nRows] as [string, string, number]] : []),
        ["gaps", "Data gaps", nGaps], ["street", "Street View"], ["ask", "Ask AI"]],
    { overview, production, fields: allFields, records, gaps: gapsView, ask: () => askView(w), street: () => streetHtml(w.lat, w.lon) },
    (t) => {
      if (t === "fields") {
        const inp = panel.querySelector<HTMLInputElement>("#ff")!;
        inp.oninput = () => panel.querySelectorAll<HTMLTableRowElement>("tr[data-k]").forEach((tr) =>
          (tr.hidden = !tr.dataset.k!.includes(inp.value.toLowerCase())));
      }
      if (t === "street") {
        renderStreet(panel.querySelector<HTMLElement>("#street-box")!, w.lat, w.lon)
          .catch(() => { const b = panel.querySelector<HTMLElement>("#street-box"); if (b) b.innerHTML = `<p class="note">Street-level photos couldn't be loaded right now.</p>`; });
        panel.querySelector<HTMLButtonElement>("#open-sv")!.onclick = () => openStreetView(w.lat, w.lon, w.name || w.native_id);
      }
      if (t === "ask") wireAsk(w, srcPath, prodMeta ? () => getProduction(prodMeta, w.id).then((p) => (p ? summarize(p, prodMeta) : null)) : undefined);
      if (t === "production" && prodMeta) {
        const box = panel.querySelector<HTMLElement>("#prod")!;
        getProduction(prodMeta, w.id)
          .then((p) => { if (box.isConnected) renderProduction(box, p, prodMeta, region?.agency || "the source"); })
          .catch(() => { box.innerHTML = `<p class="note">Production history couldn't be loaded. Try again in a moment.</p>`; });
      }
    });
}

const categoryOf = (s: string | null) => {
  const x = (s || "").toLowerCase();
  if (/plug|abandon|dry/.test(x)) return "plugged";
  if (/inject|disposal/.test(x)) return "injection";
  if (/shut|inactive|suspend|idle/.test(x)) return "shut_in";
  if (/drill|spud/.test(x)) return "drilling";
  if (/permit|licen|location/.test(x)) return "permitted";
  if (/produc|active/.test(x)) return "producing";
  return "other";
};

interface Gap { kind: string; state: "have" | Dataset["access"] | "none"; dataset?: Dataset; missing?: Omit<Missing, "kind"> }
function gapList(w: Well, region: Region | undefined, reg: Registry): Gap[] {
  const have = new Set(["locations", "headers", ...(w.kind === "rig" ? ["rigs"] : []),
    ...Object.values(w.related || {}).map((t) => t.kind)]);
  const out: Gap[] = [];
  for (const kind of Object.keys(reg.kinds)) {
    if (kind === "rigs" && w.kind !== "rig") continue;
    if (have.has(kind)) { out.push({ kind, state: "have", missing: region?.missing.find((x) => x.kind === kind) }); continue; }
    const ds = region?.datasets.find((d) => d.kind === kind);
    const miss = region?.missing.find((x) => x.kind === kind);
    if (ds || miss) out.push({ kind, state: ds ? ds.access : "paid", dataset: ds, missing: miss });
    else out.push({ kind, state: "none", missing: reg.default_missing });
  }
  const order = { have: 9 } as Record<string, number>;
  return out.sort((a, b) => (order[a.state] || 0) - (order[b.state] || 0));
}

// ---------------------------------------------------------------- AI tab
const chats = new Map<string, { role: "user" | "assistant"; content: string; cites?: { title: string; url: string }[]; searched?: string[] }[]>();
let webOn = true;
function askView(w: Well) {
  const log = chats.get(w.id) || [];
  return `<div class="chat" id="chat">${log.length ? "" : `<p class="note">Ask anything about this well. The assistant answers from this well's published record, its region's source catalog and any indexed documents. When those don't cover a question (a field's history, a formation, an operator, a technique), it looks things up on Wikipedia, in research papers (OpenAlex) and on the regulator's page, and cites each source. It says so when it can't confirm something, but check anything important against the cited source.</p>
    <div class="suggest">${["Summarize this well", "What data is missing and how do I get it?", "Who operates it and what's its status?", "Explain every field in plain English"]
      .map((s) => `<button data-q="${esc(s)}">${esc(s)}</button>`).join("")}</div>`}
    ${log.map(msgHtml).join("")}</div>
    <form class="ask-form" id="askf"><input id="askq" placeholder="Ask about ${esc(w.name || "this well")}" autocomplete="off" /><button class="btn">Ask</button></form>
    <label class="web-toggle"><input type="checkbox" id="askweb" ${webOn ? "checked" : ""}/> Search the web when the record doesn't have the answer</label>`;
}
const msgHtml = (x: { role: string; content: string; cites?: { title: string; url: string }[]; searched?: string[] }) =>
  `<div class="msg ${x.role === "user" ? "user" : "bot"}">${esc(x.content)}${x.searched?.length ? `<div class="cites">Looked up: ${esc(x.searched.join(", "))}</div>` : ""}${x.cites?.length ? `<div class="cites">Sources: ${x.cites.map((c) => link(c.url, c.title)).join(" · ")}</div>` : ""}</div>`;

function wireAsk(w: Well, srcPath: string, prod?: () => Promise<ProdSummary | null>) {
  const form = panel.querySelector<HTMLFormElement>("#askf")!;
  const input = panel.querySelector<HTMLInputElement>("#askq")!;
  const chat = panel.querySelector<HTMLElement>("#chat")!;
  const webBox = panel.querySelector<HTMLInputElement>("#askweb");
  if (webBox) webBox.onchange = () => { webOn = webBox.checked; };
  const send = async (q: string) => {
    if (!q.trim()) return;
    const log = chats.get(w.id) || [];
    log.push({ role: "user", content: q });
    chats.set(w.id, log);
    chat.querySelector(".suggest")?.remove(); chat.querySelector(".note")?.remove();
    chat.insertAdjacentHTML("beforeend", msgHtml(log[log.length - 1]) + `<div class="msg bot" id="pending">${webOn ? "Reading the record, and searching if it needs to…" : "Reading the record…"}</div>`);
    input.value = ""; form.querySelector("button")!.disabled = true;
    try {
      const production = prod ? await prod().catch(() => null) : undefined;
      const a = await ask(w.id, srcPath, q, log.slice(0, -1).map(({ role, content }) => ({ role, content })), production, webOn);
      log.push({ role: "assistant", content: a.answer, cites: a.citations, searched: a.searched });
    } catch {
      log.push({ role: "assistant", content: "The AI service isn't connected in this deployment. When the Cloudflare Worker is deployed with Workers AI (free tier), answers appear here." });
    }
    chat.querySelector("#pending")?.remove();
    chat.insertAdjacentHTML("beforeend", msgHtml(log[log.length - 1]));
    form.querySelector("button")!.disabled = false;
    chat.lastElementChild?.scrollIntoView({ block: "nearest" });
  };
  form.onsubmit = (e) => { e.preventDefault(); send(input.value); };
  chat.onclick = (e) => { const b = (e.target as HTMLElement).closest<HTMLButtonElement>("button[data-q]"); if (b) send(b.dataset.q!); };
}

// ---------------------------------------------------------------- region card
export function showRegion(name: string, region: Region | undefined, reg: Registry, m: Manifest) {
  const status = region?.status || "unknown";
  const live = region ? Object.entries(m.sources).filter(([k]) => k.startsWith(region.id + ":")) : [];
  open(`<div class="p-head"><button class="p-close" aria-label="Close panel">×</button>
    <div class="p-kicker">${esc(region?.id || "Coverage")}</div>
    <h2 class="p-title">${esc(region?.name || name)}</h2>
    <div class="chips"><span class="chip status" style="background:${css(`--cov-${status}`)}">${esc(COVERAGE_LABEL[status])}</span>
    ${region ? `<span class="chip">Checked ${esc(region.last_verified || "never")}</span>` : ""}</div></div>
    <div class="p-body">${region ? regionBody(region, live, reg) : `<h3>No public source found yet</h3>${missingDl(reg.default_missing)}`}</div>`);
}

function regionBody(r: Region, live: [string, { count: number; synced_at: string | null; ok: boolean; error: string | null }][], reg: Registry) {
  return `<p class="note"><b>${esc(r.agency)}</b> ${link(r.homepage, "website")}${r.license ? `. Licence: ${esc(r.license)}` : ""}</p>
    ${live.length ? `<h3>Live in WellAtlas</h3>${live.map(([k, s]) => `<p class="note">${esc(k)}: ${s.count.toLocaleString()} records, synced ${esc(ago(s.synced_at))}${s.ok ? "" : `. <b>Last refresh failed</b>: ${esc(s.error)}`}</p>`).join("")}` : ""}
    <h3>What the source publishes</h3>
    ${r.datasets.length ? `<table class="ds"><thead><tr><th>Data</th><th>Access</th><th>Updates</th></tr></thead><tbody>${r.datasets.map((d) =>
      `<tr><td>${esc(reg.kinds[d.kind]?.split(":")[0] || d.kind)}<br><span class="note">${esc(d.description)}. ${link(d.url, "link")}</span></td><td>${accessBadge(d.access)}</td><td>${esc(d.update_frequency || "")}</td></tr>`).join("")}</tbody></table>`
      : `<p class="note">Nothing confirmed yet.</p>`}
    ${r.missing.length ? `<h3>What's missing, and how to get it</h3>${r.missing.map((x) => `<div class="gap"><div class="gap-head"><b>${esc(reg.kinds[x.kind]?.split(":")[0] || x.kind)}</b></div>${missingDl(x)}</div>`).join("")}` : ""}
    ${r.verified_from.length ? `<div class="src-line">Facts checked against: ${r.verified_from.map((u) => link(u)).join(", ")}</div>` : `<div class="src-line">This entry hasn't been researched yet.</div>`}`;
}

// ---------------------------------------------------------------- sources list
export function showSources(m: Manifest, reg: Registry) {
  const rows = Object.entries(m.sources).sort();
  const planned = reg.regions.filter((r) => !rows.some(([k]) => k.startsWith(r.id + ":")));
  open(`<div class="p-head"><button class="p-close" aria-label="Close panel">×</button><div class="p-kicker">Built ${esc(ago(m.built_at))}</div>
    <h2 class="p-title">Data sources</h2><div class="chips"><span class="chip">${m.total.toLocaleString()} points</span><span class="chip">${rows.length} live feeds</span></div></div>
    <div class="p-body"><h3>Live feeds</h3><table class="ds"><thead><tr><th>Feed</th><th>Records</th><th>Synced</th></tr></thead><tbody>${rows.map(([k, s]) =>
      `<tr><td>${esc(k)}${s.ok ? "" : `<br><span class="note" style="color:${css("--rig")}">${esc(s.error)}</span>`}</td><td>${s.count.toLocaleString()}</td><td>${esc(ago(s.synced_at))}</td></tr>`).join("")}</tbody></table>
    <h3>Catalogued, not loaded yet</h3>${planned.map((r) => `<p class="note"><b>${esc(r.name)}</b>: ${esc(COVERAGE_LABEL[r.status])}</p>`).join("")}</div>`);
}
