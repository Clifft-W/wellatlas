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
export interface SourceStatus { path: string; count: number; buckets: number; synced_at: string | null; ok: boolean; error: string | null }
export interface Manifest { built_at: string; total: number; tiles: string | null; geojson: string | null; sample?: boolean; sources: Record<string, SourceStatus> }
export interface Well {
  id: string; region: string; source: string; native_id: string; lat: number; lon: number;
  name: string | null; operator: string | null; status: string | null; well_type: string | null;
  spud_date: string | null; total_depth: number | null; county: string | null; field_name: string | null;
  kind: string; raw: Record<string, unknown>; labels: Record<string, string>; source_url: string | null; fetched_at: string;
}
export interface Hit { id: string; name: string | null; operator: string | null; native_id: string; region: string; lat: number; lon: number; src?: string }

async function getJSON<T>(url: string): Promise<T> {
  const r = await fetch(url);
  if (!r.ok) throw new Error(`${r.status} ${url}`);
  return r.json() as Promise<T>;
}

export const loadManifest = () => getJSON<Manifest>(DATA_BASE + "manifest.json");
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
  const url = `${DATA_BASE}detail/${srcPath}/${b}.json`;
  if (!shardCache.has(url)) shardCache.set(url, getJSON<Record<string, Well>>(url));
  return (await shardCache.get(url)!)[id] ?? null;
}

let apiDown = false;
export async function search(q: string, local: Hit[]): Promise<Hit[]> {
  q = q.trim();
  if (q.length < 2) return [];
  if (!apiDown) {
    try {
      const r = await fetch(`${API_BASE}/search?q=${encodeURIComponent(q)}`);
      if (r.ok && (r.headers.get("content-type") || "").includes("json")) return (await r.json()).results as Hit[];
      apiDown = true;
    } catch { apiDown = true; }
  }
  const needle = q.toLowerCase();
  return local.filter((h) => [h.name, h.operator, h.native_id].some((v) => v && v.toLowerCase().includes(needle))).slice(0, 25);
}

export interface Answer { answer: string; citations: { title: string; url: string }[] }
export async function ask(wellId: string, srcPath: string, question: string, history: { role: string; content: string }[]): Promise<Answer> {
  const r = await fetch(`${API_BASE}/ask`, {
    method: "POST", headers: { "content-type": "application/json" },
    body: JSON.stringify({ wellId, src: srcPath, question, history }),
  });
  if (!r.ok || !(r.headers.get("content-type") || "").includes("json")) throw new Error("AI service not reachable");
  return r.json();
}
