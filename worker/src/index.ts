/**
 * WellAtlas Worker (Cloudflare free tier).
 *
 *   /            the built web app (Workers Static Assets: free, unlimited)
 *   /data/*      tiles, manifest, registry, detail shards from R2
 *   /api/search  D1 full-text search over name / API / UWI / operator
 *   /api/ask     AI answers about one well, grounded in its record, the
 *                region's source catalog, and indexed document chunks
 */
export interface Env {
  ASSETS: Fetcher;
  DATA: R2Bucket;
  DB: D1Database;
  VECTORS?: VectorizeIndex;
  AI: Ai;
  LLM_MODEL: string;
  EMBED_MODEL: string;
}

const json = (body: unknown, status = 200, extra: Record<string, string> = {}) =>
  new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json", ...extra } });

export default {
  async fetch(req: Request, env: Env, ctx: ExecutionContext): Promise<Response> {
    const url = new URL(req.url);
    try {
      if (url.pathname.startsWith("/data/")) return await serveData(url, req, env, ctx);
      if (url.pathname === "/api/search") return await search(url, env);
      if (url.pathname === "/api/ask" && req.method === "POST") return await ask(req, env);
      if (url.pathname.startsWith("/api/")) return json({ error: "not found" }, 404);
      return env.ASSETS.fetch(req);
    } catch (e) {
      console.error(e);
      return json({ error: "internal error" }, 500);
    }
  },
} satisfies ExportedHandler<Env>;

// ------------------------------------------------------------------ /data
async function serveData(url: URL, req: Request, env: Env, ctx: ExecutionContext) {
  const key = decodeURIComponent(url.pathname.slice("/data/".length));
  if (!key || key.includes("..")) return new Response("bad key", { status: 400 });
  const cache = caches.default;
  const range = req.headers.get("range");
  if (!range) { const hit = await cache.match(req); if (hit) return hit; }
  // PMTiles needs HTTP range requests
  const obj = range
    ? await env.DATA.get(key, { range: parseRange(range) })
    : await env.DATA.get(key);
  if (!obj) return new Response("not found", { status: 404 });
  const h = new Headers();
  obj.writeHttpMetadata(h);
  h.set("etag", obj.httpEtag);
  h.set("accept-ranges", "bytes");
  // manifest/registry change every sync; shards and tiles are replaced wholesale
  h.set("cache-control", /manifest|registry/.test(key) ? "public, max-age=60" : "public, max-age=900");
  if (range && obj.range && "offset" in obj.range) {
    const { offset = 0, length = obj.size } = obj.range as { offset?: number; length?: number };
    h.set("content-range", `bytes ${offset}-${offset + length - 1}/${obj.size}`);
    return new Response(obj.body, { status: 206, headers: h });
  }
  const res = new Response(obj.body, { headers: h });
  ctx.waitUntil(cache.put(req, res.clone()));
  return res;
}
function parseRange(h: string): R2Range {
  const m = /bytes=(\d+)-(\d*)/.exec(h);
  if (!m) return { offset: 0 };
  const start = +m[1];
  return m[2] ? { offset: start, length: +m[2] - start + 1 } : { offset: start };
}

// ------------------------------------------------------------------ /api/search
async function search(url: URL, env: Env) {
  const q = (url.searchParams.get("q") || "").slice(0, 80);
  const terms = q.match(/[\p{L}\p{N}]+/gu) || [];
  if (!terms.length) return json({ results: [] });
  const fts = terms.map((t) => `"${t}"*`).join(" ");
  const { results } = await env.DB.prepare(
    `SELECT w.id, w.name, w.operator, w.native_id, w.region, w.lat, w.lon, replace(w.source, ':', '__') AS src
       FROM wells_fts f JOIN wells w ON w.id = f.id
      WHERE wells_fts MATCH ?1 ORDER BY rank LIMIT 25`).bind(fts).all();
  return json({ results }, 200, { "cache-control": "public, max-age=300" });
}

// ------------------------------------------------------------------ /api/ask
interface Manifest { sources: Record<string, { path: string; buckets: number }> }
interface Region { id: string; name: string; agency: string; datasets: unknown[]; missing: unknown[]; verified_from: string[]; homepage: string | null }

async function r2json<T>(env: Env, key: string): Promise<T | null> {
  const o = await env.DATA.get(key);
  return o ? (o.json() as Promise<T>) : null;
}
async function bucketOf(id: string, n: number) {
  const buf = await crypto.subtle.digest("SHA-1", new TextEncoder().encode(id));
  const hex = [...new Uint8Array(buf)].map((b) => b.toString(16).padStart(2, "0")).join("");
  return parseInt(hex.slice(0, 8), 16) % Math.max(1, n);
}

async function ask(req: Request, env: Env) {
  const body = (await req.json().catch(() => null)) as { wellId?: string; src?: string; question?: string; history?: { role: string; content: string }[] } | null;
  const question = (body?.question || "").trim().slice(0, 600);
  if (!body?.wellId || !body.src || !question) return json({ error: "wellId, src and question are required" }, 400);

  const manifest = await r2json<Manifest>(env, "manifest.json");
  const src = manifest && Object.values(manifest.sources).find((s) => s.path === body.src);
  if (!src) return json({ error: "unknown source" }, 404);
  const shard = await r2json<Record<string, any>>(env, `detail/${src.path}/${await bucketOf(body.wellId, src.buckets)}.json`);
  const well = shard?.[body.wellId];
  if (!well) return json({ error: "unknown well" }, 404);
  const reg = await r2json<{ regions: Region[]; default_missing: unknown }>(env, "registry.json");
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

  const system = `You are WellAtlas's assistant for petroleum engineers and students.
Answer ONLY from the CONTEXT below: the well's published record, its region's source catalog, and document passages.
If the context doesn't contain the answer, say so plainly, then explain where that data could be obtained using the region catalog (including cost).
Never invent production numbers, dates, depths or operators. Quote field names when you use them. Keep answers short and concrete; use units the source uses.`;
  const context = JSON.stringify({
    well: { ...well, raw: well.raw, labels: well.labels },
    region_catalog: region ?? reg?.default_missing,
    document_passages: passages.map((p, i) => ({ n: i + 1, title: p.title, text: p.text })),
  }).slice(0, 24000);
  const history = (body.history || []).slice(-6).map((h) => ({ role: h.role === "assistant" ? "assistant" : "user", content: String(h.content).slice(0, 1500) }));

  const out = (await env.AI.run(env.LLM_MODEL as any, {
    messages: [{ role: "system", content: system }, { role: "system", content: `CONTEXT:\n${context}` }, ...history, { role: "user", content: question }],
    max_tokens: 700,
  })) as { response?: string };

  const citations = [
    well.source_url && { title: region?.agency || "Source record", url: well.source_url },
    ...passages.map((p) => ({ title: p.title, url: p.url })),
    ...(region?.verified_from || []).slice(0, 2).map((u) => ({ title: new URL(u).hostname, url: u })),
  ].filter(Boolean).filter((c: any, i, a: any[]) => a.findIndex((x) => x.url === c.url) === i);

  return json({ answer: out.response?.trim() || "No answer was generated.", citations });
}
