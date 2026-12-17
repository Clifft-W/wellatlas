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
const MODEL = "@cf/meta/m2m100-1.2b";               // fallback: plain machine translation
const LLM = "@cf/meta/llama-3.1-8b-instruct-fast";    // main: keeps proper names, adds their literal meaning
const RULES = (lang: string) => `You put oil and gas well records written in ${lang} into English.
For each input string give its English rendering:
- Proper names (places, oil and gas fields, basins, formations, companies, people, well names) stay exactly as written; if the words have a clear everyday meaning, add it in parentheses, e.g. "Poza Rica (rich pool)", "Vaca Muerta (dead cow)", "Fazenda Pocinho (little-well farm)", "Canto do Amaro (Amaro's corner)". If they have no clear meaning, return the name unchanged.
- Codes, abbreviations and numbers stay as they are.
- Ordinary words and descriptions are translated into plain English.
- Text in a non-Latin script: give the English meaning (for a name, a Latin spelling followed by its meaning in parentheses).
Reply with only a JSON array of strings, the same length and order as the input.`;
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
  return new Request(`https://cache.wellatlas/tr2/${lang}/${(h >>> 0).toString(36)}/${encodeURIComponent(t.slice(0, 80))}`);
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
  const todo: number[] = [];
  await Promise.all(texts.map(async (t, i) => {
    if (!t.trim()) return;
    const hit = await caches.default.match(key(from, t));
    if (hit) out[i] = await hit.text(); else todo.push(i);
  }));
  const keep = (i: number, en: string) => {
    out[i] = en;
    ctx.waitUntil(caches.default.put(key(from, texts[i]), new Response(en, { headers: { "cache-control": `max-age=${MONTH}` } })));
  };
  if (todo.length && used + todo.length <= DAILY_CAP) {
    used += todo.length;
    let done = false;
    try { // one call for the whole batch
      const r = (await ai.run(LLM as any, { messages: [{ role: "system", content: RULES(from) },
        { role: "user", content: JSON.stringify(todo.map((i) => texts[i])) }], max_tokens: 60 * todo.length + 200, temperature: 0 } as any)) as { response?: unknown };
      let arr: unknown = r?.response;
      if (typeof arr === "string") { const m = arr.match(/\[[\s\S]*\]/); arr = m ? JSON.parse(m[0]) : null; }
      if (Array.isArray(arr) && arr.length === todo.length) {
        todo.forEach((i, j) => { const en = String(arr && (arr as unknown[])[j] || "").trim(); if (en) keep(i, en.slice(0, 400)); });
        done = true;
      }
    } catch { /* fall through to plain translation */ }
    if (!done) await Promise.all(todo.map(async (i) => {
      try {
        const r = (await ai.run(MODEL as any, { text: texts[i], source_lang: from, target_lang: "english" } as any)) as { translated_text?: string };
        const en = (r?.translated_text || "").trim();
        if (en) keep(i, en);
      } catch { /* allowance used up or model busy: keep the original */ }
    }));
  }
  ctx.waitUntil(caches.default.put(ck, new Response(String(used), { headers: { "cache-control": "max-age=86400" } })));
  return Response.json({ translations: out }, { headers: { "cache-control": "no-store" } });
}
