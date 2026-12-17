/**
 * /api/translate: English for well records published in other languages.
 *
 * The web app translates common field names and status values itself (web/src/i18n.ts) and only
 * sends what its dictionary doesn't know (mostly names, places and free text). Each string is
 * translated once with Workers AI (m2m100) and kept in the edge cache for 30 days.
 *
 * Staying free: Workers AI on the Free plan has a daily neuron allowance and simply stops (it can't
 * bill) when that is used up; a best-effort daily cap below keeps translation from eating the
 * allowance the AI assistant needs. When either limit is hit, the original text is shown as-is.
 */
const MODEL = "@cf/meta/m2m100-1.2b";
const MONTH = 30 * 86400;
const DAILY_CAP = 4000;       // strings per day sent to the model (cache hits are free and unlimited)
const MAX_TEXTS = 40, MAX_LEN = 240;
// m2m100 language names WellAtlas may need
const LANGS = new Set(["spanish", "portuguese", "french", "italian", "german", "dutch", "danish", "norwegian", "swedish", "polish",
  "romanian", "russian", "ukrainian", "arabic", "persian", "turkish", "chinese", "japanese", "korean", "indonesian", "malay",
  "thai", "vietnamese", "hungarian", "czech", "slovak", "bulgarian", "serbian", "croatian", "greek", "albanian", "georgian",
  "azerbaijani", "kazakh", "uzbek", "hebrew", "hindi", "urdu", "bengali", "burmese", "mongolian", "lithuanian", "latvian"]);

const key = (lang: string, t: string) => {
  let h = 0;
  for (let i = 0; i < t.length; i++) h = (Math.imul(31, h) + t.charCodeAt(i)) | 0;
  return new Request(`https://cache.wellatlas/tr/${lang}/${(h >>> 0).toString(36)}/${encodeURIComponent(t.slice(0, 80))}`);
};

export async function translate(req: Request, ai: Ai, ctx: ExecutionContext): Promise<Response> {
  const body = (await req.json().catch(() => ({}))) as { texts?: unknown; from?: unknown };
  const from = String(body.from || "").toLowerCase();
  const texts = (Array.isArray(body.texts) ? body.texts : []).slice(0, MAX_TEXTS).map((t) => String(t ?? "").slice(0, MAX_LEN));
  const out: (string | null)[] = texts.map(() => null);
  if (!LANGS.has(from) || !texts.length) return Response.json({ translations: out });

  const day = new Date().toISOString().slice(0, 10);
  const ck = new Request(`https://cache.wellatlas/tr-count/${day}`);
  let used = Number((await (await caches.default.match(ck))?.text()) || 0);
  await Promise.all(texts.map(async (t, i) => {
    if (!t.trim()) return;
    const k = key(from, t);
    const hit = await caches.default.match(k);
    if (hit) { out[i] = await hit.text(); return; }
    if (used >= DAILY_CAP) return;
    used++;
    try {
      const r = (await ai.run(MODEL as any, { text: t, source_lang: from, target_lang: "english" } as any)) as { translated_text?: string };
      const en = (r?.translated_text || "").trim();
      if (!en) return;
      out[i] = en;
      ctx.waitUntil(caches.default.put(k, new Response(en, { headers: { "cache-control": `max-age=${MONTH}` } })));
    } catch { /* allowance used up or model busy: keep the original */ }
  }));
  ctx.waitUntil(caches.default.put(ck, new Response(String(used), { headers: { "cache-control": "max-age=86400" } })));
  return Response.json({ translations: out }, { headers: { "cache-control": "no-store" } });
}
