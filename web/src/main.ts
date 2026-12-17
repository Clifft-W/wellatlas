import "./styles.css";
import maplibregl from "maplibre-gl";
import { getWell, loadManifest, loadRegistry, search, type Manifest, type Registry } from "./data";
import { addOverlays, coverageGeoJSON, createMap, pulseRigs, setBasemap, setTerrain, setVisible, STATUS_KEYS, type Overlay } from "./map";
import { close, setOnClose, showRegion, showSources, showWell } from "./panel";
import { openStreetView } from "./streetview";
import { tvText } from "./i18n";
import { ago, COVERAGE_LABEL, css, esc, STATUS_LABEL } from "./util";

const $ = <T extends HTMLElement>(id: string) => document.getElementById(id) as T;
const statusEl = $("status"), statusText = $("status-text");

async function boot() {
  let m: Manifest, reg: Registry;
  try {
    [m, reg] = await Promise.all([loadManifest(), loadRegistry()]);
  } catch (e) {
    statusEl.classList.add("err");
    statusText.textContent = "Couldn't load well data. The data host may be down.";
    console.error(e);
    return;
  }
  const cov = coverageGeoJSON(reg, m);
  const o: Overlay = { show: { wells: true, rigs: true, coverage: false } };
  const map = createMap("map");
  (window as any).wellatlasMap = map; // handy for debugging from the console
  let terrainOn = false;
  map.on("style.load", () => { addOverlays(map, m, cov, o); select(currentId); if (terrainOn) setTerrain(map, true); });
  pulseRigs(map);

  // status bar
  const feeds = Object.values(m.sources);
  const failed = feeds.filter((s) => !s.ok).length;
  const newest = feeds.map((s) => s.synced_at).filter(Boolean).sort().pop() || m.built_at;
  statusEl.classList.add(failed ? "err" : "ok");
  statusText.textContent = `${m.total.toLocaleString()} wells & rigs · ${feeds.length - failed} of ${feeds.length} feeds live · updated ${ago(newest)}`;
  $("sources-btn").onclick = () => showSources(m, reg);
  if (m.sample) $("sample-banner").hidden = false;

  // legend
  const legend = $("legend");
  const drawLegend = () => {
    legend.classList.toggle("cov", o.show.coverage);
    legend.innerHTML = o.show.coverage
      ? Object.entries(COVERAGE_LABEL).map(([k, l]) => `<span><i style="background:${css(`--cov-${k}`)}"></i>${esc(l)}</span>`).join("")
      : [...STATUS_KEYS, "rig"].map((k) => `<span><i style="background:${css(`--${k}`)}"></i>${esc(STATUS_LABEL[k])}</span>`).join("");
  };
  drawLegend();

  // layer toggles
  document.querySelectorAll<HTMLButtonElement>("[data-base]").forEach((b) => (b.onclick = () => {
    document.querySelectorAll("[data-base]").forEach((x) => x.setAttribute("aria-checked", String(x === b)));
    setBasemap(map, b.dataset.base as "satellite" | "map");
  }));
  const bind = (id: string, key: keyof Overlay["show"], layers: string[]) => {
    const el = $<HTMLInputElement>(id);
    el.onchange = () => { o.show[key] = el.checked; setVisible(map, layers, el.checked); drawLegend(); };
  };
  bind("t-wells", "wells", ["wells", "wells-glow"]);
  bind("t-rigs", "rigs", ["rigs", "rigs-pulse"]);
  bind("t-coverage", "coverage", ["coverage-fill", "coverage-line"]);
  const t3d = $<HTMLInputElement>("t-3d");
  t3d.onchange = () => {
    terrainOn = t3d.checked;
    setTerrain(map, terrainOn);
    map.easeTo({ pitch: terrainOn ? Math.max(map.getPitch(), 60) : 0, duration: 1200 });
  };

  // selection
  let currentId = "";
  const select = (id: string) => { currentId = id; if (map.getLayer("selected")) map.setFilter("selected", ["==", ["get", "id"], id]); };
  setOnClose(() => select(""));
  const openWell = async (id: string, src: string, ll?: [number, number]) => {
    select(id);
    const w = await getWell(m, id, src).catch(() => null);
    if (!w) { statusText.textContent = "That well's details couldn't be loaded."; return; }
    showWell(w, src, reg, m);
    const target = ll || [w.lon, w.lat];
    map.flyTo({ center: target, zoom: Math.max(map.getZoom(), 11), padding: { right: innerWidth > 600 ? 460 : 0, bottom: innerWidth > 600 ? 0 : innerHeight * 0.6, top: 0, left: 0 }, essential: true });
  };

  // Hover: pick the well nearest the pointer (not whichever dot MapLibre reports first), wait for the
  // pointer to settle before showing it, and keep the card up while the pointer stays near that well.
  // In dense fields this stops the card flickering between neighbours.
  const hover = new maplibregl.Popup({ closeButton: false, closeOnClick: false, offset: 12, maxWidth: "280px", className: "hover-card" });
  const wellLayers = () => ["wells", "rigs"].filter((l) => map.getLayer(l) && map.getLayoutProperty(l, "visibility") !== "none");
  const nearest = (pt: maplibregl.Point, r: number) => {
    const fs = map.queryRenderedFeatures([[pt.x - r, pt.y - r], [pt.x + r, pt.y + r]], { layers: wellLayers() });
    let best: maplibregl.MapGeoJSONFeature | null = null, bd = Infinity;
    const ids = new Set<string>();
    for (const f of fs) {
      const id = String(f.properties?.id); if (ids.has(id)) continue; ids.add(id);
      const c = map.project((f.geometry as GeoJSON.Point).coordinates as [number, number]);
      const d = (c.x - pt.x) ** 2 + (c.y - pt.y) ** 2;
      if (d < bd) { bd = d; best = f; }
    }
    return { f: best, n: ids.size, d: Math.sqrt(bd) };
  };
  let shownId = "", pendingId = "", showT = 0, hideT = 0, raf = 0, lastPt: maplibregl.Point | null = null;
  const show = (f: maplibregl.MapGeoJSONFeature, n: number) => {
    const p = f.properties as Record<string, string>;
    const c = (f.geometry as GeoJSON.Point).coordinates as [number, number];
    shownId = String(p.id);
    const reg0 = String(p.id).split(":")[0];
    hover.setLngLat(c).setHTML(`<b>${esc(p.n ? tvText(p.n, reg0) : p.id)}</b>${p.o ? `<br>${esc(tvText(p.o, reg0))}` : ""}${p.c ? `<br><span class="hc-st"><i style="background:${css(`--${p.c === "rig" ? "rig" : p.c}`)}"></i>${esc(STATUS_LABEL[p.c] || p.c)}</span>` : ""}${n > 1 ? `<br><span class="hc-more">+${n - 1} more under the pointer · zoom in or click</span>` : ""}`).addTo(map);
  };
  const onMove = () => {
    raf = 0;
    if (!lastPt || svMode) return;
    const { f, n, d } = nearest(lastPt, 10);
    map.getCanvas().style.cursor = f ? "pointer" : "";
    if (!f) { // keep the card a moment so small wobbles don't close it
      pendingId = ""; clearTimeout(showT);
      if (shownId && !hideT) hideT = window.setTimeout(() => { hover.remove(); shownId = ""; hideT = 0; }, 350);
      return;
    }
    clearTimeout(hideT); hideT = 0;
    const id = String(f.properties?.id);
    if (id === shownId) return;
    if (shownId && d > 6) return; // a card is up: only switch when the pointer is right on another well
    if (id !== pendingId) {
      pendingId = id; clearTimeout(showT);
      showT = window.setTimeout(() => { const again = lastPt && nearest(lastPt, 10); if (again?.f && String(again.f.properties?.id) === id) show(again.f, again.n); }, shownId ? 120 : 180);
    }
  };
  map.on("mousemove", (e) => { lastPt = e.point; if (!raf) raf = requestAnimationFrame(onMove); });
  map.getCanvas().addEventListener("mouseleave", () => { lastPt = null; clearTimeout(showT); hover.remove(); shownId = ""; });
  map.on("movestart", () => { clearTimeout(showT); hover.remove(); shownId = ""; });

  // Street View mode: like dragging Google Earth's figure onto the map, click any spot (or well) to look around
  let svMode = false;
  const svBtn = $<HTMLButtonElement>("sv-btn"), svHint = $("sv-hint");
  const setSv = (on: boolean) => {
    svMode = on; svBtn.setAttribute("aria-pressed", String(on)); svHint.hidden = !on;
    map.getCanvas().style.cursor = on ? "crosshair" : ""; if (on) hover.remove();
  };
  svBtn.onclick = () => setSv(!svMode);
  addEventListener("keydown", (e) => { if (e.key === "Escape" && svMode) setSv(false); });

  // clicks: Street View mode first, then the nearest well, then coverage regions
  map.on("click", (e) => {
    const { f } = nearest(e.point, 8);
    if (svMode) {
      setSv(false);
      const p = f?.properties as Record<string, string> | undefined;
      const c = f ? (f.geometry as GeoJSON.Point).coordinates : [e.lngLat.lng, e.lngLat.lat];
      openStreetView(c[1], c[0], p ? p.n || p.id : "");
      return;
    }
    if (f) {
      const p = f.properties as Record<string, string>;
      openWell(p.id, p.src, (f.geometry as GeoJSON.Point).coordinates as [number, number]);
      return;
    }
    if (!o.show.coverage) return;
    const cf = map.queryRenderedFeatures(e.point, { layers: ["coverage-fill"] })[0];
    if (!cf) return;
    const p = cf.properties as { name: string; region: string | null; iso: string | null };
    showRegion(p.name, reg.regions.find((r) => r.id === p.region), reg, m);
  });

  // search: static shard files, no database
  const q = $<HTMLInputElement>("q"), results = $("results");
  let timer = 0, seq = 0;
  q.oninput = () => {
    clearTimeout(timer);
    timer = window.setTimeout(async () => {
      const mine = ++seq;
      const found = await search(q.value);
      if (mine !== seq) return; // a newer query was typed while this one loaded
      const hits = found || [];
      results.hidden = q.value.trim().length < 2;
      results.innerHTML = found === null
        ? `<li class="empty">Type a name, operator, or an API/UWI number (at least 6 digits).</li>`
        : hits.length
        ? hits.map((h, i) => `<li><button data-i="${i}"><div class="r-name">${esc(h.name ? tvText(h.name, h.region) : h.id)}</div><div class="r-meta">${esc(h.native_id)} · ${esc(h.operator || "operator not published")} · ${esc(h.region)}</div></button></li>`).join("")
        : `<li class="empty">No wells match "${esc(q.value)}" in loaded regions.</li>`;
      results.onclick = (e) => {
        const b = (e.target as HTMLElement).closest<HTMLButtonElement>("button[data-i]");
        if (!b) return;
        const h = hits[+b.dataset.i!];
        results.hidden = true;
        openWell(h.id, h.src || "", [h.lon, h.lat]);
      };
    }, 180);
  };
  q.onkeydown = (e) => { if (e.key === "Escape") { results.hidden = true; q.blur(); } };
  void close;
}

boot();
