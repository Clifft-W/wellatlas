import anyAscii from "any-ascii";
// Data access: static files (manifest, registry, detail shards, tiles) from
// DATA_BASE, plus the optional Worker API for search and AI. When the API is
// missing (local preview), search falls back to the in-memory GeoJSON.

export const DATA_BASE: string = (import.meta.env.VITE_DATA_BASE as string) || "/data/";
export const API_BASE: string = (import.meta.env.VITE_API_BASE as string) || "/api";


export type Access = "free" | "free_registration" | "paid" | "view_only" | "not_public" | "unknown";
export interface Dataset { kind: string; access: Access; description: string; format?: string; update_frequency?: string; url: string; adapter?: { type: string; todo?: string } }
export interface Missing { kind: string; reason: string; how_to_get: string; price: string; where: string | null }
export interface Region {
  id: string; name: string; level: string; iso: string | null; agency: string; homepage: string | null;
  status: string; verification: string; last_verified: string | null; license?: string;
  verified_from: string[]; datasets: Dataset[]; missing: Missing[];
}
export interface Registry { kinds: Record<string, string>; access_levels: Record<string, string>; regions: Region[]; default_missing: Omit<Missing, "kind"> }
export interface ProdMeta { path: string; buckets: number; wells: number; first_month: number; last_month: number; years: string[];
  columns: { key: string; label: string; unit: string }[]; synced_at: string | null; ok: boolean; error: string | null; period?: "month" | "year"; basis?: "well" | "lease"; missing_years?: string[] }
export interface SourceStatus { path: string; count: number; buckets: number; synced_at: string | null; ok: boolean; error: string | null; prod?: ProdMeta }
export interface Manifest { built_at: string; gz?: boolean; total: number; tiles: string | null; geojson: string | null; sample?: boolean; sources: Record<string, SourceStatus> }
export interface Well {
  id: string; region: string; source: string; native_id: string; lat: number; lon: number;
  name: string | null; operator: string | null; status: string | null; well_type: string | null;
  spud_date: string | null; total_depth: number | null; county: string | null; field_name: string | null;
  kind: string; raw: Record<string, unknown>; labels: Record<string, string>; source_url: string | null; fetched_at?: string;
  category?: string;
  depth_unit?: string;
  related?: Record<string, { kind: string; labels: Record<string, string>; rows: Record<string, unknown>[] }>;
}
export interface Hit { id: string; name: string | null; operator: string | null; native_id: string; region: string; lat: number; lon: number; src?: string }

async function getJSON<T>(url: string): Promise<T> {
  const r = await fetch(url);
  if (!r.ok) throw new Error(`${r.status} ${url}`);
  return r.json() as Promise<T>;
}

// Detail and search files are gzipped when the manifest says so (gz: true); older data is plain JSON.
let EXT = ".json";
export const loadManifest = () => getJSON<Manifest>(DATA_BASE + "manifest.json").then((m) => { EXT = m.gz ? ".json.gz" : ".json"; return m; });
export const loadRegistry = () => getJSON<Registry>(DATA_BASE + "registry.json");

async function sha1Bucket(id: string, buckets: number): Promise<number> {
  const buf = await crypto.subtle.digest("SHA-1", new TextEncoder().encode(id));
  const hex = [...new Uint8Array(buf)].map((b) => b.toString(16).padStart(2, "0")).join("");
  return parseInt(hex.slice(0, 8), 16) % Math.max(1, buckets); // same as ETL shard_of()
}

const shardCache = new Map<string, Promise<Record<string, Well>>>();
export async function getWell(m: Manifest, id: string, srcPath: string): Promise<Well | null> {
  const src = Object.values(m.sources).find((s) => s.path === srcPath);
  if (!src || !src.buckets) return null;
  const b = await sha1Bucket(id, src.buckets);
  const url = `${DATA_BASE}detail/${srcPath}/${b}${EXT}`;
  if (!shardCache.has(url)) shardCache.set(url, fetch(url).then((r) => {
    if (!r.ok) throw new Error(`${r.status} ${url}`);
    return gunzipJSON<Record<string, Well>>(r);
  }));
  return (await shardCache.get(url)!)[id] ?? null;
}

// ---- search: static shards built by the ETL (etl/wellatlas_etl/build.py search_keys) ----
const STOP = new Set(["llc","inc","co","corp","company","corporation","oil","gas","the","and","of","ltd","lp","usa","us",
  "operating","energy","resources","petroleum","exploration","production","partners","well","unit","fed","federal","state","sa","de","la","el","y"]);
// any script -> lowercase ASCII, same tables as the ETL (python anyascii), so "Прудовое" finds "prudovoe"
const fold = (s: string) => anyAscii(s).toLowerCase();
const words = (s: string | null) => fold(s || "").match(/[a-z0-9]+/g) || [];
const compact = (s: string | null) => fold(s || "").replace(/[^0-9a-z]/g, "");

/** Which shard files a query lives in (empty if the query is too vague). Mirrors build.py search_keys(). */
export function searchKeys(q: string): string[] {
  const c = compact(q);
  const keys: string[] = [];
  if (/^[0-9]{6,}$/.test(c)) keys.push("id-" + c.slice(0, 6));            // API / UWI numbers
  if (/^\s*\d+\s*\//.test(q) && c.length >= 3) keys.push("n-" + c.slice(0, 3)); // North Sea names like "6507/7-4"
  return keys;
}
/** Query words to look up, most distinctive (longest) first. */
export function searchWords(q: string): string[] {
  return words(q).filter((x) => x.length >= 2 && /^[a-z]/.test(x) && !STOP.has(x)).sort((a, b) => b.length - a.length);
}

type Row = [string, string | null, string | null, string | null, string, number, number, string];
type Shard = Row[] | { split?: number; common?: number; sample?: Row[] };
const searchCache = new Map<string, Promise<Shard>>();
const shard = (key: string) => {
  if (!searchCache.has(key)) searchCache.set(key, fetch(`${DATA_BASE}search/${key}${EXT}`).then((r) => (r.ok ? gunzipJSON<Shard>(r) : [])).catch(() => []));
  return searchCache.get(key)!;
};
/** Rows for one query word. Big prefixes are split into longer ones (see etl build.write_search).
 *  A word too common to narrow anything down comes back as { common: sample }. */
async function wordRows(w: string): Promise<Row[] | { common: Row[] }> {
  let key = w.slice(0, 3);
  for (let i = 0; i < 12; i++) {
    const s = await shard(key);
    if (Array.isArray(s)) return s;
    if (s.common) return { common: s.sample || [] };
    if (!s.split) return [];
    key = w.length < s.split ? key + "_" : w.slice(0, s.split);
  }
  return [];
}
export async function search(q: string): Promise<Hit[] | null> {
  q = q.trim();
  const keys = searchKeys(q);
  const qw = words(q);
  const c = compact(q);
  let candidates: [string, Row[]][] = [];
  for (const key of keys) candidates.push([key, (await shard(key)) as Row[]]);
  if (!keys.length) {
    const ws = searchWords(q);
    if (!ws.length) return null; // caller shows "type a more specific name"
    let sample: Row[] | null = null;
    for (const w of ws) {
      const r = await wordRows(w);
      if (Array.isArray(r)) { candidates = [["w", r]]; break; }
      sample ??= r.common;
    }
    if (!candidates.length) candidates = [["w", sample || []]];
  }
  const seen = new Set<string>();
  const hits: Row[] = [];
  for (const [key, rows] of candidates) {
    for (const r of Array.isArray(rows) ? rows : []) {
      if (seen.has(r[0])) continue;
      const ok = key.startsWith("id-") ? compact(r[3]).startsWith(c)
        : key.startsWith("n-") ? compact(r[1]).startsWith(c)
        : qw.every((t) => [...words(r[1]), ...words(r[2]), ...words(r[3])].some((h) => h.startsWith(t)));
      if (ok) { seen.add(r[0]); hits.push(r); }
    }
  }
  return hits.slice(0, 25).map(([id, name, operator, native_id, region, lat, lon, src]) =>
    ({ id, name, operator, native_id: native_id || "", region, lat, lon, src }));
}

export interface Answer { answer: string; citations: { title: string; url: string }[]; searched?: string[] }
export async function ask(wellId: string, srcPath: string, question: string, history: { role: string; content: string }[],
  production?: unknown, web = true): Promise<Answer> {
  const r = await fetch(`${API_BASE}/ask`, {
    method: "POST", headers: { "content-type": "application/json" },
    body: JSON.stringify({ wellId, src: srcPath, question, history, production, web }),
  });
  if (!r.ok || !(r.headers.get("content-type") || "").includes("json")) throw new Error("AI service not reachable");
  return r.json();
}

// ---- production: per-well monthly history, stored as gzip files the browser unzips ----
export interface Production { ops: string[]; rows: (string | number | null)[][] }
const prodCache = new Map<string, Promise<Record<string, Production>>>();
async function gunzipJSON<T>(r: Response): Promise<T> {
  // Some servers already unzip .gz files on the way (Content-Encoding); check the gzip magic bytes first
  const buf = new Uint8Array(await r.arrayBuffer());
  if (buf[0] !== 0x1f || buf[1] !== 0x8b) return JSON.parse(new TextDecoder().decode(buf)) as T;
  const text = await new Response(new Blob([buf]).stream().pipeThrough(new DecompressionStream("gzip"))).text();
  return JSON.parse(text) as T;
}
export async function getProduction(meta: ProdMeta, id: string): Promise<Production | null> {
  const b = await sha1Bucket(id, meta.buckets);
  const url = `${DATA_BASE}${meta.path}/${b}.json.gz`;
  if (!prodCache.has(url)) prodCache.set(url, fetch(url).then((r) => (r.ok ? gunzipJSON<Record<string, Production>>(r) : {})));
  return (await prodCache.get(url)!)[id] ?? null;
}
