import "./styles.css";
import maplibregl from "maplibre-gl";
import { getWell, loadManifest, loadRegistry, search, type Manifest, type Registry } from "./data";
import { addOverlays, coverageGeoJSON, createMap, groundView, pulseRigs, setBasemap, setTerrain, setVisible, STATUS_KEYS, type Overlay } from "./map";
import { close, setOnClose, showRegion, showSources, showWell } from "./panel";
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
  addEventListener("wellatlas:ground", (e) => {
    const { lat, lon } = (e as CustomEvent).detail;
    terrainOn = true; t3d.checked = true;
    groundView(map, lat, lon);
  });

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

  // clicks: wells first, then coverage regions
  const hover = new maplibregl.Popup({ closeButton: false, closeOnClick: false, offset: 10 });
  for (const layer of ["wells", "rigs"]) {
    map.on("click", layer, (e) => {
      const p = e.features?.[0]?.properties as Record<string, string> | undefined;
      if (p) openWell(p.id, p.src, (e.features![0].geometry as GeoJSON.Point).coordinates as [number, number]);
    });
    map.on("mouseenter", layer, (e) => {
      map.getCanvas().style.cursor = "pointer";
      const p = e.features?.[0]?.properties as Record<string, string>;
      hover.setLngLat(e.lngLat).setHTML(`<b>${esc(p.n || p.id)}</b>${p.o ? `<br>${esc(p.o)}` : ""}`).addTo(map);
    });
    map.on("mouseleave", layer, () => { map.getCanvas().style.cursor = ""; hover.remove(); });
  }
  map.on("click", (e) => {
    if (!o.show.coverage) return;
    if (map.queryRenderedFeatures(e.point, { layers: ["wells", "rigs"].filter((l) => map.getLayer(l)) }).length) return;
    const f = map.queryRenderedFeatures(e.point, { layers: ["coverage-fill"] })[0];
    if (!f) return;
    const p = f.properties as { name: string; region: string | null; iso: string | null };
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
        ? hits.map((h, i) => `<li><button data-i="${i}"><div class="r-name">${esc(h.name || h.id)}</div><div class="r-meta">${esc(h.native_id)} · ${esc(h.operator || "operator not published")} · ${esc(h.region)}</div></button></li>`).join("")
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
