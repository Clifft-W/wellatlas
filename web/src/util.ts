export const esc = (v: unknown): string =>
  String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]!);

export const safeUrl = (u: string | null | undefined): string | null =>
  u && /^https?:\/\//i.test(u) ? u : null;

export function ago(iso: string | null | undefined): string {
  if (!iso) return "never";
  const s = (Date.now() - new Date(iso).getTime()) / 1000;
  if (!isFinite(s)) return "unknown";
  if (s < 90) return "just now";
  if (s < 5400) return `${Math.round(s / 60)} min ago`;
  if (s < 129600) return `${Math.round(s / 3600)} h ago`;
  return `${Math.round(s / 86400)} days ago`;
}

export const STATUS_LABEL: Record<string, string> = {
  producing: "Producing", drilling: "Drilling", permitted: "Permitted", shut_in: "Shut in / inactive",
  plugged: "Plugged & abandoned", injection: "Injection / disposal", other: "Other / unknown", rig: "Active rig",
};
export const COVERAGE_LABEL: Record<string, string> = {
  integrated: "Live in WellAtlas", partial: "Partly free", planned: "Free source found, loading soon",
  paid_only: "Paid only", not_public: "Not public", unknown: "No public source found yet",
};
export const css = (name: string) => getComputedStyle(document.documentElement).getPropertyValue(name).trim();

export function fmtValue(v: unknown): string {
  if (v === null || v === undefined || v === "") return "";
  if (v === 253402214400000) return "none recorded"; // ArcGIS "9999-12-31" placeholder date
  if (typeof v === "number" && v > 1e11 && v < 4.2e12) {
    // ArcGIS epoch-ms dates: show readable date, keep raw value too
    return `${new Date(v).toISOString().slice(0, 10)}  (${v})`;
  }
  return typeof v === "object" ? JSON.stringify(v) : String(v);
}

/** Render a value, turning web links into clickable links (escaped). */
export function valueHtml(v: unknown): string {
  const t = fmtValue(v);
  return /^https?:\/\/\S+$/i.test(t)
    ? `<a href="${esc(t)}" target="_blank" rel="noopener">${esc(t.replace(/^https?:\/\//, "").slice(0, 60))}${t.length > 68 ? "…" : ""}</a>`
    : esc(t);
}
