/**
 * Web lookups for /api/ask, all free:
 *   - Wikipedia (keyless) for fields, basins, formations, companies, places, terms
 *   - OpenAlex for technical and scientific papers (abstracts); keyless, or with the free
 *     OPENALEX_API_KEY secret for a higher limit; Semantic Scholar (keyless) when it's busy
 *   - the well's own page on the regulator's site, when the record links one
 *   - Tavily (optional) for a general web search, only if the TAVILY_API_KEY secret is set.
 *     Tavily's free plan has no card on file, so when its monthly credits run out searches
 *     simply fail; nothing can be billed. A daily cap below keeps well inside it anyway.
 *
 * Every endpoint is fixed here; the question never chooses a URL. Results are cached at
 * the edge for a day, so repeated questions cost nothing.
 */
export interface WebHit { title: string; url: string; text: string; source: string }

const UA = "WellAtlas/0.1 (open-source well map; https://github.com/Clifft-W/wellatlas)";
const DAY = 86400;
const TAVILY_DAILY_CAP = 25; // ~750/month, under Tavily's 1,000 free credits

async function cached<T>(key: string, ttl: number, make: () => Promise<T>): Promise<T> {
  const req = new Request(`https://cache.wellatlas/web/${encodeURIComponent(key)}`);
  const hit = await caches.default.match(req);
  if (hit) return hit.json() as Promise<T>;
  const val = await make();
  await caches.default.put(req, new Response(JSON.stringify(val), { headers: { "cache-control": `max-age=${ttl}` } }));
  return val;
}

async function getJSON(url: string, init: RequestInit = {}, ms = 6000): Promise<any> {
  const r = await fetch(url, { ...init, headers: { "user-agent": UA, accept: "application/json", ...(init.headers || {}) },
    signal: AbortSignal.timeout(ms) });
  if (!r.ok) throw new Error(`${new URL(url).hostname} ${r.status}`);
  return r.json();
}

const DOMAIN = /\b(oil|gas|petroleum|well|drill|formation|basin|field|shale|reservoir|frack|fracturing|pipeline|energy|geolog|play)/i;

export async function wikipedia(q: string): Promise<WebHit[]> {
  return cached(`wiki2:${q}`, DAY, async () => {
    const search = async (term: string) => (await getJSON(`https://en.wikipedia.org/w/api.php?action=query&list=search&srlimit=4&srprop=snippet&format=json&origin=*&srsearch=${encodeURIComponent(term)}`))?.query?.search || [];
    // steer toward the oil and gas sense of a name (e.g. a field named after a person), else plain search
    let found: any[] = DOMAIN.test(q) ? [] : await search(`${q} oil`);
    if (!found.length) found = await search(q);
    // keep pages whose title or snippet is about oil, gas or geology, unless that leaves nothing
    const onTopic = found.filter((x: any) => DOMAIN.test(`${x.title} ${x.snippet}`));
    const ids: number[] = (onTopic.length ? onTopic : found).slice(0, 3).map((x: any) => x.pageid);
    if (!ids.length) return [];
    const e = await getJSON(`https://en.wikipedia.org/w/api.php?action=query&prop=extracts|info&inprop=url&exintro=1&explaintext=1&exchars=1500&format=json&origin=*&pageids=${ids.join("|")}`);
    return ids.map((id) => e?.query?.pages?.[id]).filter((p: any) => p?.extract)
      .map((p: any) => ({ title: `${p.title} (Wikipedia)`, url: p.fullurl, text: p.extract, source: "Wikipedia" }));
  });
}

export async function openalex(q: string, key?: string): Promise<WebHit[]> {
  return cached(`oa:${q}`, DAY, async () => {
    const d = await getJSON(`https://api.openalex.org/works?per-page=3&mailto=wellatlas-project@users.noreply.github.com&search=${encodeURIComponent(q)}&select=display_name,publication_year,doi,id,abstract_inverted_index${key ? `&api_key=${encodeURIComponent(key)}` : ""}`);
    return (d?.results || []).map((w: any) => {
      // abstracts come as word -> positions; rebuild the first ~180 words
      const pos: string[] = [];
      for (const [word, at] of Object.entries((w.abstract_inverted_index || {}) as Record<string, number[]>))
        for (const i of at) if (i < 180) pos[i] = word;
      const text = pos.filter(Boolean).join(" ");
      return text ? { title: `${w.display_name} (${w.publication_year})`, url: w.doi || w.id, text, source: "OpenAlex" } : null;
    }).filter(Boolean) as WebHit[];
  });
}

/** Semantic Scholar (keyless, shared rate limit): paper titles and abstracts or TL;DRs. */
export async function semanticScholar(q: string): Promise<WebHit[]> {
  return cached(`s2:${q}`, DAY, async () => {
    const d = await getJSON(`https://api.semanticscholar.org/graph/v1/paper/search?limit=3&fields=title,year,abstract,tldr,url,externalIds&query=${encodeURIComponent(q)}`);
    return (d?.data || []).map((p: any) => {
      const text = String(p.abstract || p.tldr?.text || "").slice(0, 1500);
      const url = p.externalIds?.DOI ? `https://doi.org/${p.externalIds.DOI}` : p.url;
      return text ? { title: `${p.title} (${p.year ?? "n.d."})`, url, text, source: "Semantic Scholar" } : null;
    }).filter(Boolean) as WebHit[];
  });
}

export async function tavily(q: string, key: string | undefined, ctx: ExecutionContext): Promise<WebHit[]> {
  if (!key) return [];
  return cached(`tv:${q}`, DAY, async () => {
    // best-effort daily cap kept in the edge cache (free); Tavily's own free plan is the hard stop
    const day = new Date().toISOString().slice(0, 10);
    const ck = new Request(`https://cache.wellatlas/tavily-count/${day}`);
    const n = Number((await (await caches.default.match(ck))?.text()) || 0);
    if (n >= TAVILY_DAILY_CAP) return [];
    ctx.waitUntil(caches.default.put(ck, new Response(String(n + 1), { headers: { "cache-control": `max-age=${DAY}` } })));
    const d = await getJSON("https://api.tavily.com/search", {
      method: "POST", headers: { "content-type": "application/json", authorization: `Bearer ${key}` },
      body: JSON.stringify({ query: q, max_results: 4, search_depth: "basic", include_answer: false }),
    }, 9000);
    return (d?.results || []).map((x: any) => ({ title: x.title, url: x.url, text: String(x.content || "").slice(0, 1500), source: "Web" }));
  });
}

/** Text of the regulator's page for this well (only the URL stored in the well's own record). */
export async function agencyPage(url: string | undefined): Promise<WebHit[]> {
  if (!url || !/^https:\/\//.test(url)) return [];
  return cached(`page:${url}`, DAY, async () => {
    const r = await fetch(url, { headers: { "user-agent": UA }, signal: AbortSignal.timeout(6000) });
    if (!r.ok || !(r.headers.get("content-type") || "").includes("html")) return [];
    const html = (await r.text()).slice(0, 120_000); // keep parsing inside the free plan's CPU budget
    const title = /<title[^>]*>([^<]{1,200})/i.exec(html)?.[1]?.trim() || new URL(url).hostname;
    const text = html.replace(/<(script|style)[\s\S]*?<\/\1>/gi, " ").replace(/<[^>]+>/g, " ")
      .replace(/&nbsp;/g, " ").replace(/&amp;/g, "&").replace(/\s+/g, " ").trim().slice(0, 3500);
    return text.length > 80 ? [{ title, url, text, source: "Agency page" }] : [];
  });
}

const STOP = new Set("a an and are as at be by can could did do does for from has have how i in is it its me my of on or should tell than that the their there this to was were what when where which who why will with would well wells about explain".split(" "));
export const keywords = (q: string) => q.toLowerCase().replace(/[^a-z0-9\s-]/g, " ").split(/\s+/).filter((w) => w && !STOP.has(w)).slice(0, 8).join(" ");

/** Ask a small, cheap model whether the record answers the question, and if not, what to look up. */
export async function plan(ai: Ai, model: string, question: string, brief: string): Promise<{ web: boolean; queries: string[]; note?: string }> {
  try {
    const out = (await ai.run(model as any, {
      messages: [{ role: "system", content:
        `Decide if answering needs information beyond this oil/gas well's own record (background on a field, formation, basin, operator, company history, technique, regulation, news, definitions, or anything not in the record).
Reply with JSON only: {"web": true|false, "queries": ["...", "..."]} with at most 2 short search queries (no quotes or site: operators). Include specific names (field, formation, operator, county, state) in queries.` },
        { role: "user", content: `WELL: ${brief}\nQUESTION: ${question}` }],
      max_tokens: 120,
    })) as { response?: unknown };
    // some models return the JSON already parsed
    const raw = out.response;
    const j: any = raw && typeof raw === "object" ? raw
      : (() => { const m = /\{[\s\S]*\}/.exec(String(raw ?? "")); try { return m ? JSON.parse(m[0]) : null; } catch { return null; } })();
    const queries = Array.isArray(j?.queries) ? j.queries.map((q: unknown) => String(q).slice(0, 120)).filter(Boolean).slice(0, 2) : [];
    return { web: !!j?.web && queries.length > 0, queries, note: j ? undefined : `planner said: ${String(raw ?? "").slice(0, 200)}` };
  } catch (e) {
    // planner unavailable: search with the question's key words rather than not at all
    return { web: true, queries: [keywords(question)], note: `planner error: ${String(e).slice(0, 200)}` };
  }
}

export async function gather(queries: string[], tavilyKey: string | undefined, sourceUrl: string | undefined,
  ctx: ExecutionContext, openalexKey?: string): Promise<{ hits: WebHit[]; searched: string[]; errors: string[] }> {
  const jobs: Promise<WebHit[]>[] = [agencyPage(sourceUrl)];
  for (const q of queries) {
    // papers: OpenAlex, or Semantic Scholar when OpenAlex is rate-limited
    const papers = openalex(q, openalexKey).then((h) => (h.length ? h : semanticScholar(q))).catch(() => semanticScholar(q));
    jobs.push(wikipedia(q), papers, tavily(q, tavilyKey, ctx));
  }
  const settled = await Promise.allSettled(jobs);
  const all = settled.flatMap((r) => (r.status === "fulfilled" ? r.value : []));
  const errors = settled.flatMap((r) => (r.status === "rejected" ? [String(r.reason).slice(0, 160)] : []));
  const seen = new Set<string>();
  const hits = all.filter((h) => !seen.has(h.url) && seen.add(h.url)).slice(0, 10);
  const searched = [...new Set(hits.map((h) => h.source))];
  return { hits, searched, errors };
}
