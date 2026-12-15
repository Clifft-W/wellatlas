/**
 * Street-level view around a well, from free sources only:
 *   - Panoramax: open, keyless street-level imagery (360° and flat photos), mostly Europe so far
 *   - Mapillary: much wider coverage (including oilfield roads), when the Worker has a free
 *     client token (MAPILLARY_TOKEN secret); the token is a public client token by design
 *   - Google Street View: a plain link that opens Google Maps at the spot (no API, no cost)
 * 360° photos open in Pannellum, bundled with the app (no third-party script at runtime).
 */
import { API_BASE } from "./data";
import { esc } from "./util";

export interface StreetPic { id: string; lat: number; lon: number; dist: number; date: string; img: string; thumb: string;
  pano: boolean; page: string; source: "Panoramax" | "Mapillary"; embed?: string }

const R = 6371000;
const meters = (a: [number, number], b: [number, number]) => {
  const [la1, lo1, la2, lo2] = [a[0], a[1], b[0], b[1]].map((x) => (x * Math.PI) / 180);
  const h = Math.sin((la2 - la1) / 2) ** 2 + Math.cos(la1) * Math.cos(la2) * Math.sin((lo2 - lo1) / 2) ** 2;
  return 2 * R * Math.asin(Math.sqrt(h));
};
const bbox = (lat: number, lon: number, m: number) => {
  const dLat = m / 111320, dLon = m / (111320 * Math.max(0.1, Math.cos((lat * Math.PI) / 180)));
  return [lon - dLon, lat - dLat, lon + dLon, lat + dLat].map((x) => x.toFixed(6)).join(",");
};

async function panoramax(lat: number, lon: number, radius: number): Promise<StreetPic[]> {
  const r = await fetch(`https://api.panoramax.xyz/api/search?limit=20&bbox=${bbox(lat, lon, radius)}`, { signal: AbortSignal.timeout(8000) });
  if (!r.ok) return [];
  const d = await r.json();
  return (d.features || []).map((f: any) => {
    const [plon, plat] = f.geometry?.coordinates || [];
    const a = f.assets || {};
    return { id: f.id, lat: plat, lon: plon, dist: meters([lat, lon], [plat, plon]), date: String(f.properties?.datetime || "").slice(0, 10),
      img: a.hd?.href || a.sd?.href, thumb: a.thumb?.href || a.sd?.href,
      pano: Number(f.properties?.["pers:interior_orientation"]?.field_of_view) === 360,
      page: `https://api.panoramax.xyz/#focus=pic&pic=${encodeURIComponent(f.id)}`, source: "Panoramax" as const };
  }).filter((p: StreetPic) => p.img && Number.isFinite(p.lat));
}

let tokenP: Promise<string | null> | null = null;
const mapillaryToken = () => (tokenP ??= fetch(`${API_BASE}/config`).then((r) => (r.ok ? r.json() : {})).then((c: any) => c.mapillary || null).catch(() => null));

async function mapillary(lat: number, lon: number, radius: number): Promise<StreetPic[]> {
  const token = await mapillaryToken();
  if (!token) return [];
  const r = await fetch(`https://graph.mapillary.com/images?limit=20&fields=id,computed_geometry,captured_at,is_pano,thumb_1024_url,thumb_256_url&bbox=${bbox(lat, lon, radius)}`,
    { headers: { authorization: `OAuth ${token}` }, signal: AbortSignal.timeout(8000) });
  if (!r.ok) return [];
  const d = await r.json();
  return (d.data || []).map((x: any) => {
    const [plon, plat] = x.computed_geometry?.coordinates || [];
    return { id: x.id, lat: plat, lon: plon, dist: meters([lat, lon], [plat, plon]), date: x.captured_at ? new Date(x.captured_at).toISOString().slice(0, 10) : "",
      img: x.thumb_1024_url, thumb: x.thumb_256_url, pano: !!x.is_pano, page: `https://www.mapillary.com/app/?pKey=${x.id}`,
      embed: `https://www.mapillary.com/embed?image_key=${x.id}&style=photo`, source: "Mapillary" as const };
  }).filter((p: StreetPic) => p.img && Number.isFinite(p.lat));
}

/** Nearest pictures within ~1.5 km, widening the search if nothing is close. */
export async function nearbyPics(lat: number, lon: number): Promise<{ pics: StreetPic[]; mapillary: boolean }> {
  const hasMly = !!(await mapillaryToken());
  for (const radius of [300, 1500]) {
    const got = (await Promise.allSettled([mapillary(lat, lon, radius), panoramax(lat, lon, radius)]))
      .flatMap((x) => (x.status === "fulfilled" ? x.value : []));
    if (got.length) return { pics: got.sort((a, b) => a.dist - b.dist).slice(0, 8), mapillary: hasMly };
  }
  return { pics: [], mapillary: hasMly };
}

export const googleStreetView = (lat: number, lon: number) =>
  `https://www.google.com/maps/@?api=1&map_action=pano&viewpoint=${lat.toFixed(6)},${lon.toFixed(6)}`;

export function streetHtml(lat: number, lon: number) {
  return `<div class="street">
    <p class="note">Street-level photos near this well from free, open sources. Coverage on lease roads is patchy, so the nearest photo may be some distance away.</p>
    <div class="street-actions">
      <a class="btn" href="${googleStreetView(lat, lon)}" target="_blank" rel="noopener">Open in Google Street View ↗</a>
      <button class="btn ghost" id="ground-view">Ground view (3D)</button>
    </div>
    <div id="street-box"><p class="note">Looking for photos nearby…</p></div></div>`;
}

export async function renderStreet(box: HTMLElement, lat: number, lon: number) {
  const { pics, mapillary: hasMly } = await nearbyPics(lat, lon);
  if (!box.isConnected) return;
  const more = hasMly ? "" : `<p class="note">Mapillary (wider coverage, including many oilfield roads) isn't connected in this deployment yet.</p>`;
  if (!pics.length) {
    box.innerHTML = `<p class="note">No open street-level photos within 1.5 km. Google Street View may still have coverage (button above).</p>${more}`;
    return;
  }
  const dist = (m: number) => (m < 1000 ? `${Math.round(m)} m` : `${(m / 1000).toFixed(1)} km`);
  box.innerHTML = `<div id="pano" class="pano"></div><p class="note" id="pano-cap"></p>
    <div class="thumbs">${pics.map((p, i) => `<button class="thumb" data-i="${i}" title="${esc(`${p.source} · ${dist(p.dist)} away`)}"><img src="${esc(p.thumb || p.img)}" alt="" loading="lazy"/><span>${esc(dist(p.dist))}${p.pano ? " · 360°" : ""}</span></button>`).join("")}</div>${more}`;
  let viewer: any = null;
  const show = async (i: number) => {
    const p = pics[i];
    const el = box.querySelector<HTMLElement>("#pano")!;
    viewer?.destroy?.(); viewer = null;
    box.querySelector("#pano-cap")!.innerHTML = `${esc(p.source)} photo, ${esc(dist(p.dist))} from the well${p.date ? `, taken ${esc(p.date)}` : ""}. <a href="${esc(p.page)}" target="_blank" rel="noopener">Open on ${esc(p.source)} ↗</a>`;
    if (p.embed) { el.innerHTML = `<iframe src="${esc(p.embed)}" title="Mapillary street-level view" allowfullscreen loading="lazy"></iframe>`; return; }
    if (p.pano) {
      await import("pannellum/build/pannellum.css");
      await import("pannellum/build/pannellum.js");
      el.innerHTML = "";
      viewer = (window as any).pannellum.viewer(el, { type: "equirectangular", panorama: p.img, autoLoad: true, crossOrigin: "anonymous", showZoomCtrl: true });
    } else {
      el.innerHTML = `<img src="${esc(p.img)}" alt="Street-level photo near the well" />`;
    }
  };
  box.querySelector(".thumbs")!.addEventListener("click", (e) => {
    const b = (e.target as HTMLElement).closest<HTMLButtonElement>("button[data-i]");
    if (b) show(Number(b.dataset.i));
  });
  show(0);
}
