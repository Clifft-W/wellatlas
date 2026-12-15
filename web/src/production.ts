// Production tab: monthly oil/gas/water chart, lifetime totals, and every reported row.
import type { ProdMeta, Production } from "./data";
import { esc } from "./util";

const SERIES = [
  { key: "oil", label: "Oil", unit: "bbl", color: "#1f9d55" },
  { key: "gas", label: "Gas", unit: "mcf", color: "#d9482b" },
  { key: "water", label: "Water", unit: "bbl", color: "#2f7fd8" },
] as const;
type Ix = { oil: number; gas: number; water: number; days: number };
const indexOf = (meta: ProdMeta): Ix => {
  const f = (k: string) => meta.columns.findIndex((c) => c.key === k);
  return { oil: f("oil"), gas: f("gas"), water: f("water"), days: f("days") };
};
// Monthly sources store yyyymm; yearly ones (New Mexico) store yyyy00.
const ymLabel = (ym: number) => ym % 100 === 0 ? String(ym / 100) : `${Math.floor(ym / 100)}-${String(ym % 100).padStart(2, "0")}`;
const thisYear = new Date().getFullYear();
const fmt = (v: number) => v.toLocaleString(undefined, { maximumFractionDigits: 0 });

export interface ProdSummary { first: string; last: string; months: number; totals: Record<string, number>;
  annual: Record<string, Record<string, number>>; recent: Record<string, unknown>[]; formations: string[];
  units: Record<string, string>; period: string; basis: string }

/** Monthly totals across sidetracks and formations. */
function monthly(p: Production, ix: Ix) {
  const m = new Map<number, { oil: number; gas: number; water: number; days: number }>();
  const v = (r: (string | number | null)[], i: number) => (i >= 0 ? (r[i] as number) || 0 : 0);
  for (const r of p.rows) {
    const ym = r[0] as number;
    const t = m.get(ym) || { oil: 0, gas: 0, water: 0, days: 0 };
    t.oil += v(r, ix.oil); t.gas += v(r, ix.gas); t.water += v(r, ix.water);
    t.days = Math.max(t.days, v(r, ix.days));
    m.set(ym, t);
  }
  return [...m.entries()].sort((a, b) => a[0] - b[0]);
}

export function summarize(p: Production, meta: ProdMeta): ProdSummary {
  const mon = monthly(p, indexOf(meta));
  const totals = { oil: 0, gas: 0, water: 0 };
  const annual: Record<string, Record<string, number>> = {};
  for (const [ym, t] of mon) {
    totals.oil += t.oil; totals.gas += t.gas; totals.water += t.water;
    const y = String(Math.floor(ym / 100));
    const a = (annual[y] ||= { oil: 0, gas: 0, water: 0, months: 0 });
    a.oil += t.oil; a.gas += t.gas; a.water += t.water; a.months += 1;
  }
  return { first: ymLabel(mon[0][0]), last: ymLabel(mon[mon.length - 1][0]), months: mon.length, totals, annual,
    recent: mon.slice(-12).map(([ym, t]) => ({ month: ymLabel(ym), ...t })),
    formations: [...new Set(p.rows.map((r) => String(r[2])))],
    units: Object.fromEntries(meta.columns.filter((c) => c.unit).map((c) => [c.key, c.unit])),
    period: meta.period || "month",
    // "lease": the volumes are the whole lease's, shared by every well on it (e.g. Kansas)
    basis: meta.basis === "lease" ? "lease totals (every well on the lease shows the same volumes; not this well alone)" : "this well" };
}

export function renderProduction(el: HTMLElement, p: Production | null, meta: ProdMeta, sourceName: string) {
  if (!p || !p.rows.length) {
    el.innerHTML = `<p class="note">No production has been reported for this well in ${esc(sourceName)}'s files
      (${esc(ymLabel(meta.first_month))} to ${esc(ymLabel(meta.last_month))}). Wells that were never completed,
      plugged before ${esc(meta.years[0])}, or used only for injection have no production reports.</p>`;
    return;
  }
  const s = summarize(p, meta);
  const mon = monthly(p, indexOf(meta));
  const yearly = meta.period === "year";
  const per = yearly ? "year" : "month";
  // units come from the source (Alberta reports m³ and e³m³; US states bbl and mcf)
  const unit = (k: string, d: string) => meta.columns.find((c) => c.key === k)?.unit || d;
  const U = { oil: unit("oil", "bbl"), gas: unit("gas", "mcf"), water: unit("water", "bbl") };
  const series = SERIES.map((x) => ({ ...x, unit: U[x.key] }));
  const label = (ym: number) => ymLabel(ym) + (yearly && ym / 100 === thisYear ? " (to date)" : "");
  // hide columns that are empty for this well (e.g. sidetrack/status in North Dakota's files)
  const show = meta.columns.map((_, i) => i === 0 || p.rows.some((r) => r[i] !== null && r[i] !== ""));
  const peak = mon.reduce((a, b) => (b[1].oil > a[1].oil ? b : a));
  const lease = meta.basis === "lease";
  const cum = lease ? "Lease cumulative" : "Cumulative";
  el.innerHTML = `
    <dl class="facts">
      <div><dt>${cum} oil</dt><dd class="mono">${fmt(s.totals.oil)} ${U.oil}</dd></div>
      <div><dt>${cum} gas</dt><dd class="mono">${fmt(s.totals.gas)} ${U.gas}</dd></div>
      <div><dt>${cum} water</dt><dd class="mono">${fmt(s.totals.water)} ${U.water}</dd></div>
      <div><dt>Reported</dt><dd class="mono">${esc(s.first)} to ${esc(s.last)}</dd></div>
      <div><dt>Peak oil ${per}</dt><dd class="mono">${esc(label(peak[0]))}: ${fmt(peak[1].oil)} ${U.oil}</dd></div>
      <div><dt>${esc(meta.columns[2]?.label || "Formations")}</dt><dd>${esc(s.formations.join(", ") || "Not reported")}</dd></div>
    </dl>
    ${lease ? `<p class="note"><b>Lease totals, not this well alone.</b> ${esc(sourceName)} reports production by lease, so every well on a lease shows the same volumes. The table names each lease and how many wells reported.</p>` : ""}
    <div class="chart-head"><h3>${yearly ? "Yearly" : "Monthly"} volumes</h3>
      <div class="seg small" role="radiogroup" aria-label="Scale">
        <button role="radio" aria-checked="true" data-scale="log">Log</button><button role="radio" aria-checked="false" data-scale="lin">Linear</button></div></div>
    <div class="legend-row">${series.map((x) => `<span><i style="background:${x.color}"></i>${x.label} (${x.unit}/${per})</span>`).join("")}</div>
    <div class="fig prod-fig"><svg role="img" aria-label="${yearly ? "Yearly" : "Monthly"} oil, gas and water production"></svg><div class="tip" hidden></div></div>
    ${yearly ? `<p class="note">${esc(sourceName)} publishes yearly totals per well for the latest three years; WellAtlas keeps each year as it arrives. Monthly volumes and older years: see Data gaps.</p>` : ""}
    ${meta.missing_years?.length ? `<p class="note"><b>Not loaded:</b> reports received in ${esc(meta.missing_years.join(", "))}. The source file couldn't be downloaded on the last sync, so totals may be low.</p>` : ""}
    <div class="chart-head"><h3>${yearly ? "Every year" : "Every report"} <span class="count">${p.rows.length}</span></h3>
      <button class="linkish" id="prod-csv">Copy as CSV</button></div>
    <div class="scroll prod-table"><table class="ds"><thead><tr>${meta.columns.map((c, i) => show[i] ?
      `<th>${esc(c.label)}${c.unit ? ` <small>(${esc(c.unit)})</small>` : ""}</th>` : "").join("")}</tr></thead><tbody>${
      p.rows.slice().reverse().slice(0, 600).map((r) => `<tr>${r.map((v, i) => show[i] ?
        `<td>${esc(i === 0 ? ymLabel(v as number) : i === 4 ? p.ops[v as number] : v ?? "")}</td>` : "").join("")}</tr>`).join("")}</tbody></table>
      ${p.rows.length > 600 ? `<p class="note">Showing the 600 most recent of ${p.rows.length} reports. Copy as CSV includes all of them.</p>` : ""}</div>`;

  const svg = el.querySelector<SVGSVGElement>("svg")!;
  const tip = el.querySelector<HTMLElement>(".tip")!;
  let scale: "log" | "lin" = "log";
  const draw = () => {
    const W = svg.clientWidth, H = svg.clientHeight, L = 54, R = 8, T = 8, B = 26;
    if (!W) return;
    const x0 = mon[0][0], toIdx = (ym: number) => Math.floor(ym / 100) * 12 + (ym % 100) - 1;
    const span = Math.max(1, toIdx(mon[mon.length - 1][0]) - toIdx(x0));
    const pad = yearly ? 24 : 0;
    const xs = (ym: number) => L + pad + ((toIdx(ym) - toIdx(x0)) / span) * (W - L - R - 2 * pad);
    const vals = mon.flatMap(([, t]) => SERIES.map((sr) => t[sr.key])).filter((v) => v > 0);
    const max = Math.max(1, ...vals);
    const min = scale === "log" ? Math.max(1, Math.min(...vals)) : 0;
    const ys = (v: number) => scale === "log"
      ? T + (1 - (Math.log10(Math.max(v, min)) - Math.log10(min)) / Math.max(1e-9, Math.log10(max) - Math.log10(min))) * (H - T - B)
      : T + (1 - v / max) * (H - T - B);
    const ticks = scale === "log"
      ? Array.from({ length: Math.floor(Math.log10(max)) - Math.floor(Math.log10(min)) + 1 }, (_, i) => 10 ** (Math.floor(Math.log10(min)) + i)).filter((v) => v >= min)
      : [0, max / 2, max];
    const y0 = Math.floor(x0 / 100), y1 = Math.floor(mon[mon.length - 1][0] / 100);
    const step = Math.max(1, Math.ceil((y1 - y0 + 1) / Math.max(2, Math.floor(W / 70))));
    const years = Array.from({ length: y1 - y0 + 1 }, (_, i) => y0 + i).filter((y) => (y - y0) % step === 0);
    const path = (key: "oil" | "gas" | "water") => {
      let d = "", pen = false;
      for (const [ym, t] of mon) {
        const v = t[key];
        if (scale === "log" && v <= 0) { pen = false; continue; }
        d += `${pen ? "L" : "M"}${xs(ym).toFixed(1)},${ys(v).toFixed(1)}`; pen = true;
      }
      return d;
    };
    svg.innerHTML = `
      ${ticks.map((v) => `<line x1="${L}" x2="${W - R}" y1="${ys(v)}" y2="${ys(v)}" class="grid"/>
        <text x="${L - 6}" y="${ys(v) + 4}" text-anchor="end" class="ax">${v >= 1e6 ? `${v / 1e6}M` : v >= 1e3 ? `${v / 1e3}k` : fmt(v)}</text>`).join("")}
      ${years.map((y) => `<text x="${xs(y * 100 + (yearly ? 0 : 1))}" y="${H - 8}" text-anchor="middle" class="ax">${y}</text>`).join("")}
      ${SERIES.map((sr) => `<path d="${path(sr.key)}" fill="none" stroke="${sr.color}" stroke-width="1.6" stroke-linejoin="round"/>`).join("")}
      ${yearly ? SERIES.map((sr) => mon.filter(([, t]) => t[sr.key] > 0 || scale === "lin").map(([ym, t]) =>
        `<circle cx="${xs(ym)}" cy="${ys(t[sr.key])}" r="3.5" fill="${sr.color}"/>`).join("")).join("") : ""}
      <line class="cursor" y1="${T}" y2="${H - B}" x1="-10" x2="-10"/>`;
    svg.onpointermove = (e) => {
      const bx = svg.getBoundingClientRect();
      const px = e.clientX - bx.left;
      const near = mon.reduce((a, b) => (Math.abs(xs(b[0]) - px) < Math.abs(xs(a[0]) - px) ? b : a));
      const cx = xs(near[0]);
      const c = svg.querySelector<SVGLineElement>(".cursor")!;
      c.setAttribute("x1", String(cx)); c.setAttribute("x2", String(cx));
      tip.hidden = false;
      tip.style.left = `${Math.min(cx + 10, W - 170)}px`;
      tip.innerHTML = `<b>${label(near[0])}</b>${series.map((sr) => `<br><i style="background:${sr.color}"></i>${sr.label}: ${fmt(near[1][sr.key])} ${sr.unit}`).join("")}${near[1].days ? `<br>${near[1].days} days produced` : ""}`;
    };
    svg.onpointerleave = () => { tip.hidden = true; };
  };
  new ResizeObserver(draw).observe(svg);
  el.querySelectorAll<HTMLButtonElement>("[data-scale]").forEach((b) => (b.onclick = () => {
    scale = b.dataset.scale as "log" | "lin";
    el.querySelectorAll("[data-scale]").forEach((x) => x.setAttribute("aria-checked", String(x === b)));
    draw();
  }));
  el.querySelector<HTMLButtonElement>("#prod-csv")!.onclick = async (e) => {
    const q = (v: unknown) => { const t = String(v ?? ""); return /[",\n]/.test(t) ? `"${t.replace(/"/g, '""')}"` : t; };
    const csv = [meta.columns.map((c) => q(c.unit ? `${c.label} (${c.unit})` : c.label)).join(","),
      ...p.rows.map((r) => r.map((v, i) => q(i === 0 ? ymLabel(v as number) : i === 4 ? p.ops[v as number] : v)).join(","))].join("\n");
    const btn = e.currentTarget as HTMLButtonElement;
    try { await navigator.clipboard.writeText(csv); btn.textContent = "Copied"; }
    catch { btn.textContent = "Couldn't copy"; }
    setTimeout(() => (btn.textContent = "Copy as CSV"), 1800);
  };
}
