/**
 * WellAtlas Worker (Cloudflare free tier).
 *
 *   /            the built web app (Workers Static Assets: free, unlimited)
 *   /data/*      tiles, manifest, registry, detail + search shards from R2
 *   /api/translate  English for records published in other languages (translate.ts)
 *   /api/ask     AI answers about one well, grounded in its record, the
 *                region's source catalog, indexed document chunks, and (when the
 *                record can't answer) free web lookups: see websearch.ts
 *
 * Staying free: R2 is the only billable service. Every R2 read goes through
 * the edge cache first (free), and a request makes at most 3 R2 reads, so the
 * Workers Free cap of 100,000 requests/day bounds reads to ~9.3M/month, under
 * R2's 10M free Class B ops. Search is static files, so there is no database.
 */
export interface Env {
  ASSETS: Fetcher;
  DATA: R2Bucket;
  VECTORS?: VectorizeIndex;
  AI: Ai;
  LLM_MODEL: string;
  EMBED_MODEL: string;
  PLANNER_MODEL?: string;
  TAVILY_API_KEY?: string; // optional secret: general web search (free plan, no card)
  OPENALEX_API_KEY?: string; // optional secret: free OpenAlex key (higher rate limit)
  MAPILLARY_TOKEN?: string; // optional: free Mapillary *client* token (public by design) for street-level photos
}

import { gather, keywords, plan, type WebHit } from "./websearch";
import { translate } from "./translate";

const json = (body: unknown, status = 200, extra: Record<string, string> = {}) =>
  new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json", ...extra } });

export default {
  async fetch(req: Request, env: Env, ctx: ExecutionContext): Promise<Response> {
    const url = new URL(req.url);
    try {
      if (url.pathname.startsWith("/data/")) return await serveData(url, req, env, ctx);
      if (url.pathname === "/api/ask" && req.method === "POST") return await ask(req, env, ctx);
      if (url.pathname === "/api/translate" && req.method === "POST") return await translate(req, env.AI, ctx);
      if (url.pathname === "/api/config") return json({ mapillary: env.MAPILLARY_TOKEN || null }, 200, { "cache-control": "max-age=300" });
      if (url.pathname.startsWith("/api/")) return json({ error: "not found" }, 404);
      return env.ASSETS.fetch(req);
    } catch (e) {
      console.error(e);
      return json({ error: "internal error" }, 500);
    }
  },
} satisfies ExportedHandler<Env>;

// ------------------------------------------------------------------ /data
const TTL = (key: string) => (/manifest|registry/.test(key) ? 120 : 1800);

async function serveData(url: URL, req: Request, env: Env, ctx: ExecutionContext) {
  const key = decodeURIComponent(url.pathname.slice("/data/".length));
  if (!key || key.includes("..") || key.startsWith("_meta/")) return new Response("not found", { status: 404 });
  const range = parseRange(req.headers.get("range"));
  // Ranged reads (PMTiles) are cached under a synthetic URL per byte range
  const cacheKey = new Request(`https://cache.wellatlas/${encodeURIComponent(key)}${range ? `?r=${range.offset}-${range.length ?? ""}` : ""}`);
  const cache = caches.default;
  let res = await cache.match(cacheKey);
  if (!res) {
    const obj = await env.DATA.get(key, range ? { range } : undefined); // the only R2 read
    if (!obj) return new Response("not found", { status: 404, headers: { "cache-control": "public, max-age=60" } });
    const h = new Headers();
    obj.writeHttpMetadata(h);
    h.set("etag", obj.httpEtag);
    h.set("cache-control", `public, max-age=${TTL(key)}`);
    if (range) h.set("x-total-size", String(obj.size));
    res = new Response(obj.body, { headers: h });
    ctx.waitUntil(cache.put(cacheKey, res.clone()));
  }
  if (!range) {
    const out = new Response(res.body, res);
    out.headers.set("accept-ranges", "bytes");
    return out;
  }
  const total = res.headers.get("x-total-size") || "*";
  const buf = await res.arrayBuffer();
  const h = new Headers(res.headers);
  h.set("content-range", `bytes ${range.offset}-${range.offset + buf.byteLength - 1}/${total}`);
  h.delete("x-total-size");
  return new Response(buf, { status: 206, headers: h });
}
function parseRange(h: string | null): { offset: number; length?: number } | null {
  const m = h && /bytes=(\d+)-(\d*)/.exec(h);
  if (!m) return null;
  const start = +m[1];
  return m[2] ? { offset: start, length: +m[2] - start + 1 } : { offset: start };
}

/** JSON from R2 through the edge cache (used by /api/ask). */
async function cachedJSON<T>(env: Env, ctx: ExecutionContext, key: string): Promise<T | null> {
  const cacheKey = new Request(`https://cache.wellatlas/${encodeURIComponent(key)}`);
  const hit = await caches.default.match(cacheKey);
  if (hit) return hit.json() as Promise<T>;
  const obj = await env.DATA.get(key);
  if (!obj) return null;
  const text = key.endsWith(".gz")
    ? await new Response(obj.body.pipeThrough(new DecompressionStream("gzip"))).text()
    : await obj.text();
  ctx.waitUntil(caches.default.put(cacheKey, new Response(text, {
    headers: { "content-type": "application/json", "cache-control": `public, max-age=${TTL(key)}` } })));
  return JSON.parse(text) as T;
}

// ------------------------------------------------------------------ /api/ask
interface Manifest { gz?: boolean; sources: Record<string, { path: string; buckets: number }> }
interface Region { id: string; name: string; agency: string; datasets: unknown[]; missing: unknown[]; verified_from: string[]; homepage: string | null }

async function bucketOf(id: string, n: number) {
  const buf = await crypto.subtle.digest("SHA-1", new TextEncoder().encode(id));
  const hex = [...new Uint8Array(buf)].map((b) => b.toString(16).padStart(2, "0")).join("");
  return parseInt(hex.slice(0, 8), 16) % Math.max(1, n);
}

async function ask(req: Request, env: Env, ctx: ExecutionContext) {
  const body = (await req.json().catch(() => null)) as { wellId?: string; src?: string; question?: string;
    history?: { role: string; content: string }[]; production?: unknown; web?: boolean } | null;
  const question = (body?.question || "").trim().slice(0, 600);
  if (!body?.wellId || !body.src || !question) return json({ error: "wellId, src and question are required" }, 400);

  const manifest = await cachedJSON<Manifest>(env, ctx, "manifest.json");
  const src = manifest && Object.values(manifest.sources).find((s) => s.path === body.src);
  if (!src) return json({ error: "unknown source" }, 404);
  const shard = await cachedJSON<Record<string, any>>(env, ctx, `detail/${src.path}/${await bucketOf(body.wellId, src.buckets)}.json${manifest.gz ? ".gz" : ""}`);
  const well = shard?.[body.wellId];
  if (!well) return json({ error: "unknown well" }, 404);
  const reg = await cachedJSON<{ regions: Region[]; default_missing: unknown }>(env, ctx, "registry.json");
  const region = reg?.regions.find((r) => r.id === well.region);

  // Document passages indexed for this well (empty until docs are ingested)
  let passages: { text: string; title: string; url: string }[] = [];
  if (env.VECTORS) {
    try {
      const emb = (await env.AI.run(env.EMBED_MODEL as any, { text: [question] })) as unknown as { data: number[][] };
      const hits = await env.VECTORS.query(emb.data[0], { topK: 6, returnMetadata: "all", filter: { well_id: body.wellId } });
      passages = hits.matches.filter((m) => m.score > 0.55).map((m) => m.metadata as any);
    } catch (e) { console.warn("vector search skipped", e); }
  }

  // Web lookups, only when a small model judges the record can't answer (saves free AI and search quota)
  let web: WebHit[] = [];
  let searched: string[] = [];
  let lookup: { queries: string[]; note?: string; errors?: string[] } | undefined;
  if (body.web !== false) {
    const r = well.raw || {};
    const brief = [well.name, well.operator && `operator ${well.operator}`, well.field_name && `field ${well.field_name}`,
      well.county, region?.name, well.status, well.well_type].filter(Boolean).join("; ").slice(0, 400);
    const p = await plan(env.AI, env.PLANNER_MODEL || "@cf/meta/llama-3.1-8b-instruct-fast", question, brief || Object.keys(r).slice(0, 10).join(", "));
    lookup = { queries: p.web ? p.queries : [], note: p.note };
    if (p.web) {
      const g = await gather(p.queries, env.TAVILY_API_KEY, well.source_url, ctx, env.OPENALEX_API_KEY);
      web = g.hits; searched = g.searched; lookup.errors = g.errors;
    }
  }

  const system = `You are WellAtlas's assistant for petroleum engineers and students.
Use the CONTEXT: first the well's published record, its region's source catalog and document passages (authoritative), then WEB_RESULTS (background from Wikipedia, research paper abstracts, the agency's page${env.TAVILY_API_KEY ? " and a web search" : ""}).
Production volumes are in production_summary (oil and water in bbl, gas in mcf), computed from the agency's reports; check its "basis" field before calling them this well's own volumes.
Cite web facts inline as [W1], [W2] matching WEB_RESULTS numbers; never cite a [W#] that isn't listed. If the record and the web disagree, trust the record and say they disagree.
Research abstracts describe one study, often a simulation, lab sample or single well: say what kind of study it is, and don't present its numbers as typical for a formation or field unless the source itself says they are typical or representative. Prefer encyclopedia or regulator sources for "typical" values; if only one study's numbers exist, say that and that they may not be representative.
If neither contains the answer, say plainly that you couldn't confirm it, then explain where the data could be obtained using the region catalog (including cost). Don't guess.
Never invent production numbers, dates, depths or operators. Quote field names when you use them. Keep answers short and concrete; use units the source uses.`;
  // Related tables: full history text, up to 25 rows of everything else (keeps tokens, and free AI quota, small)
  const related: Record<string, unknown> = {};
  for (const [name, t] of Object.entries((well.related || {}) as Record<string, { rows: unknown[]; labels: Record<string, string> }>)) {
    if (name === "Core photos") { related[name] = `${t.rows.length} core photos (links in the Records tab)`; continue; }
    related[name] = { columns: t.labels, rows: name === "Wellbore history" ? t.rows : t.rows.slice(0, 25), total_rows: t.rows.length };
  }
  const context = JSON.stringify({
    well: { ...well, related: undefined, raw: well.raw, labels: well.labels },
    related_tables: related,
    // Monthly production totals the app computed from the agency's own production files (annual totals + last 12 months)
    production_summary: body.production ? JSON.stringify(body.production).slice(0, 6000) : "No production feed for this source",
    region_catalog: region ?? reg?.default_missing,
    document_passages: passages.map((p, i) => ({ n: i + 1, title: p.title, text: p.text })),
  }).slice(0, 26000);
  const history = (body.history || []).slice(-6).map((h) => ({ role: h.role === "assistant" ? "assistant" : "user", content: String(h.content).slice(0, 1500) }));
  const answer = async () => {
    const webBlock = web.length ? `WEB_RESULTS:\n${web.map((h, i) => `[W${i + 1}] ${h.title} (${h.source}) ${h.url}\n${h.text.slice(0, 1400)}`).join("\n\n")}`.slice(0, 9000) : "WEB_RESULTS: none";
    return (await env.AI.run(env.LLM_MODEL as any, {
      messages: [{ role: "system", content: system }, { role: "system", content: `CONTEXT:\n${context}\n\n${webBlock}` }, ...history, { role: "user", content: question }],
      max_tokens: 700,
    })) as { response?: string };
  };
  let out = await answer();
  // Second chance: the planner thought the record was enough but the answer couldn't confirm it.
  if (body.web !== false && !web.length && /couldn'?t confirm|could not confirm|not (?:in|included in|available in|contain)|doesn'?t (?:contain|include|say)/i.test(out.response || "")) {
    const terms = [keywords(question), [well.field_name, well.county, region?.name].filter(Boolean).join(" ")].filter(Boolean);
    const g = await gather([terms.join(" ").slice(0, 120)], env.TAVILY_API_KEY, well.source_url, ctx, env.OPENALEX_API_KEY);
    if (g.hits.length) {
      web = g.hits; searched = g.searched;
      lookup = { ...(lookup || { queries: [] }), queries: [terms.join(" ").slice(0, 120)], errors: g.errors, note: "searched after the record couldn't answer" };
      out = await answer();
    }
  }

  const citations = [
    well.source_url && { title: region?.agency || "Source record", url: well.source_url },
    ...passages.map((p) => ({ title: p.title, url: p.url })),
    // only the web sources the answer actually cites
    ...web.map((h, i) => ({ title: `W${i + 1}: ${h.title}`, url: h.url })).filter((_, i) => (out.response || "").includes(`[W${i + 1}]`)),
    ...(region?.verified_from || []).slice(0, 2).map((u) => ({ title: new URL(u).hostname, url: u })),
  ].filter(Boolean).filter((c: any, i, a: any[]) => a.findIndex((x) => x.url === c.url) === i);

  return json({ answer: out.response?.trim() || "No answer was generated.", citations, searched, lookup });
}
