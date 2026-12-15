import maplibregl, { type Map as MLMap, type StyleSpecification, type ExpressionSpecification } from "maplibre-gl";
import "maplibre-gl/dist/maplibre-gl.css";
import { Protocol } from "pmtiles";
import { feature } from "topojson-client";
import world from "world-atlas/countries-110m.json";
import usStates from "us-atlas/states-10m.json";
import type { Manifest, Registry, Region } from "./data";
import { DATA_BASE } from "./data";
import { css } from "./util";

maplibregl.addProtocol("pmtiles", new Protocol().tile);

const SAT_ATTR = '<a href="https://s2maps.eu" target="_blank" rel="noopener">Sentinel-2 cloudless - https://s2maps.eu</a> by EOX IT Services GmbH (Contains modified Copernicus Sentinel data 2024)';
const SATELLITE: StyleSpecification = {
  version: 8,
  sources: {
    sat: { type: "raster", tileSize: 256, maxzoom: 14, attribution: SAT_ATTR,
      tiles: ["https://tiles.maps.eox.at/wmts/1.0.0/s2cloudless-2024_3857/default/g/{z}/{y}/{x}.jpg"] },
    // Sharper public imagery where governments publish it openly, faded in as you zoom close
    usgs: { type: "raster", tileSize: 256, minzoom: 10, maxzoom: 16, bounds: [-125, 24, -66.9, 49.5],
      attribution: "US imagery: <a href=\"https://www.usgs.gov/programs/national-geospatial-program/national-map\">USGS The National Map</a> (public domain)",
      tiles: ["https://basemap.nationalmap.gov/arcgis/rest/services/USGSImageryOnly/MapServer/tile/{z}/{y}/{x}"] },
    pdok: { type: "raster", tileSize: 256, minzoom: 10, maxzoom: 19, bounds: [3.2, 50.7, 7.3, 53.6],
      attribution: "NL imagery: <a href=\"https://www.pdok.nl/\">PDOK Luchtfoto</a> (CC BY 4.0)",
      tiles: ["https://service.pdok.nl/hwh/luchtfotorgb/wmts/v1_0/Actueel_orthoHR/EPSG:3857/{z}/{x}/{y}.jpeg"] },
  },
  layers: [
    { id: "space", type: "background", paint: { "background-color": "#0b1620" } },
    { id: "sat", type: "raster", source: "sat", paint: { "raster-saturation": -0.15, "raster-contrast": 0.05 } },
    { id: "sat-us", type: "raster", source: "usgs", minzoom: 10,
      paint: { "raster-opacity": ["interpolate", ["linear"], ["zoom"], 10, 0, 12, 1] } as any },
    { id: "sat-nl", type: "raster", source: "pdok", minzoom: 10,
      paint: { "raster-opacity": ["interpolate", ["linear"], ["zoom"], 10, 0, 12, 1] } as any },
  ],
};
const MAP_STYLE = "https://tiles.openfreemap.org/styles/liberty";

// ISO 3166 numeric ids used by world-atlas, for countries in the registry
const ISO_NUM: Record<string, string> = {
  US: "840", CA: "124", NO: "578", GB: "826", NL: "528", AU: "036", NZ: "554", AR: "032", BR: "076", MX: "484",
  CO: "170", DK: "208", DE: "276", IE: "372", FR: "250", IT: "380", IN: "356", ID: "360", MY: "458", TH: "764",
  NG: "566", EG: "818", ZA: "710", KZ: "398", RU: "643", CN: "156", PE: "604", EC: "218", VE: "862", TT: "780",
};
// US state FIPS codes used by us-atlas
// every state, so any state the registry covers is drawn with its status
const FIPS: Record<string, string> = {
  "US-AL": "01", "US-AK": "02", "US-AZ": "04", "US-AR": "05", "US-CA": "06", "US-CO": "08", "US-CT": "09", "US-DE": "10", "US-DC": "11", "US-FL": "12", "US-GA": "13", "US-HI": "15", "US-ID": "16", "US-IL": "17", "US-IN": "18", "US-IA": "19", "US-KS": "20", "US-KY": "21", "US-LA": "22", "US-ME": "23", "US-MD": "24", "US-MA": "25", "US-MI": "26", "US-MN": "27", "US-MS": "28", "US-MO": "29", "US-MT": "30", "US-NE": "31", "US-NV": "32", "US-NH": "33", "US-NJ": "34", "US-NM": "35", "US-NY": "36", "US-NC": "37", "US-ND": "38", "US-OH": "39", "US-OK": "40", "US-OR": "41", "US-PA": "42", "US-RI": "44", "US-SC": "45", "US-SD": "46", "US-TN": "47", "US-TX": "48", "US-UT": "49", "US-VT": "50", "US-VA": "51", "US-WA": "53", "US-WV": "54", "US-WI": "55", "US-WY": "56",
};
const RANK = ["integrated", "partial", "planned", "paid_only", "not_public", "unknown"];
const best = (a: string, b: string) => (RANK.indexOf(a) <= RANK.indexOf(b) ? a : b);

export const STATUS_KEYS = ["producing", "drilling", "permitted", "shut_in", "plugged", "injection", "other"];
const colorExpr = (): ExpressionSpecification =>
  ["match", ["get", "c"], ...STATUS_KEYS.flatMap((k) => [k, css(`--${k}`)]), "rig", css("--rig"), css("--other")] as unknown as ExpressionSpecification;

export interface Overlay { show: { wells: boolean; rigs: boolean; coverage: boolean } }

/** Countries + US states as GeoJSON, each tagged with the registry region and coverage status. */
export function coverageGeoJSON(reg: Registry, m: Manifest): GeoJSON.FeatureCollection {
  // A region with a healthy real (non-sample) feed is shown as "Live in WellAtlas"
  const live = new Set(m.sample ? [] : Object.entries(m.sources).filter(([, s]) => s.ok && s.count > 0).map(([k]) => k.split(":")[0]));
  reg = { ...reg, regions: reg.regions.map((r) => (live.has(r.id) ? { ...r, status: "integrated" } : r)) };
  const byIso = new Map<string, Region[]>();
  for (const r of reg.regions) if (r.iso) byIso.set(r.iso, [...(byIso.get(r.iso) || []), r]);
  const countries = feature(world as any, (world as any).objects.countries) as unknown as GeoJSON.FeatureCollection;
  const states = feature(usStates as any, (usStates as any).objects.states) as unknown as GeoJSON.FeatureCollection;
  const numToIso = Object.fromEntries(Object.entries(ISO_NUM).map(([a, n]) => [n, a]));
  const fipsToRegion = Object.fromEntries(Object.entries(FIPS).map(([r, f]) => [f, r]));
  const out: GeoJSON.Feature[] = [];
  for (const f of countries.features) {
    const iso = numToIso[String(f.id)];
    if (iso === "US") continue; // drawn per state below
    const regs = iso ? byIso.get(iso) || [] : [];
    const subs = iso ? reg.regions.filter((r) => r.iso?.startsWith(iso + "-")) : [];
    const status = [...regs, ...subs].map((r) => r.status).reduce(best, "unknown");
    out.push({ ...f, properties: { name: (f.properties as any)?.name, iso: iso || null, region: regs[0]?.id || subs[0]?.id || null, cs: status } });
  }
  for (const f of states.features) {
    const rid = fipsToRegion[String(f.id).padStart(2, "0")];
    const r = rid ? reg.regions.find((x) => x.id === rid) : undefined;
    out.push({ ...f, properties: { name: (f.properties as any)?.name, iso: rid || "US", region: r?.id || null, cs: r?.status || "unknown" } });
  }
  return { type: "FeatureCollection", features: out };
}

export function createMap(container: string): MLMap {
  const map = new maplibregl.Map({
    container, style: SATELLITE, center: [-40, 35], zoom: 1.6, maxPitch: 75,
    attributionControl: { compact: true }, hash: "view",
  });
  map.addControl(new maplibregl.NavigationControl({ visualizePitch: true }), "bottom-right");
  map.setMaxPitch(80);
  map.addControl(new maplibregl.ScaleControl({ unit: "imperial" }), "bottom-right");
  return map;
}

export function setBasemap(map: MLMap, which: "satellite" | "map") {
  map.setStyle(which === "satellite" ? SATELLITE : MAP_STYLE, { diff: false });
}

/** (Re)add globe, coverage and well layers. Called on every style.load. */
export function addOverlays(map: MLMap, m: Manifest, cov: GeoJSON.FeatureCollection, o: Overlay) {
  try { map.setProjection({ type: "globe" }); } catch { /* older GPUs: stay flat */ }
  try {
    map.setSky({ "sky-color": "#06101c", "horizon-color": "#28466b", "fog-color": "#0b1620",
      "atmosphere-blend": ["interpolate", ["linear"], ["zoom"], 0, 1, 8, 0.6, 12, 0] } as any);
  } catch { /* sky unsupported */ }

  const vis = (on: boolean) => (on ? "visible" : "none");
  if (!map.getSource("coverage")) map.addSource("coverage", { type: "geojson", data: cov });
  // Instant land outline: shows while imagery loads, or if the imagery host is unreachable
  if (map.getLayer("sat")) {
    map.addLayer({ id: "land", type: "fill", source: "coverage", paint: { "fill-color": "#1c2a33" } }, "sat");
    map.addLayer({ id: "land-edge", type: "line", source: "coverage", paint: { "line-color": "#3c5566", "line-width": 0.5 } }, "sat");
  }
  const covColor = ["match", ["get", "cs"], ...RANK.flatMap((k) => [k, css(`--cov-${k}`)]), css("--cov-unknown")] as unknown as ExpressionSpecification;
  map.addLayer({ id: "coverage-fill", type: "fill", source: "coverage", layout: { visibility: vis(o.show.coverage) },
    paint: { "fill-color": covColor, "fill-opacity": ["case", ["==", ["get", "cs"], "unknown"], 0.18, 0.42] } });
  map.addLayer({ id: "coverage-line", type: "line", source: "coverage", layout: { visibility: vis(o.show.coverage) },
    paint: { "line-color": "#ffffff", "line-opacity": 0.35, "line-width": 0.6 } });

  if (!map.getSource("wells")) {
    if (m.tiles) map.addSource("wells", { type: "vector", url: "pmtiles://" + new URL(DATA_BASE + m.tiles, location.href).href });
    else if (m.geojson) map.addSource("wells", { type: "geojson", data: DATA_BASE + m.geojson });
  }
  if (!map.getSource("wells")) return;
  const sl = m.tiles ? { "source-layer": "wells" } : {};
  const notRig: ExpressionSpecification = ["!=", ["get", "k"], "rig"];
  map.addLayer({ id: "wells-glow", type: "circle", source: "wells", ...sl, filter: notRig, layout: { visibility: vis(o.show.wells) },
    paint: { "circle-color": colorExpr(), "circle-blur": 1, "circle-opacity": 0.45,
      "circle-radius": ["interpolate", ["linear"], ["zoom"], 0, 3, 6, 6, 12, 12] } });
  map.addLayer({ id: "wells", type: "circle", source: "wells", ...sl, filter: notRig, layout: { visibility: vis(o.show.wells) },
    paint: { "circle-color": colorExpr(), "circle-radius": ["interpolate", ["linear"], ["zoom"], 0, 1.4, 6, 2.6, 10, 4.5, 15, 8],
      "circle-stroke-color": "rgba(0,0,0,.55)", "circle-stroke-width": ["interpolate", ["linear"], ["zoom"], 6, 0, 10, 1] } });
  map.addLayer({ id: "rigs-pulse", type: "circle", source: "wells", ...sl, filter: ["==", ["get", "k"], "rig"], layout: { visibility: vis(o.show.rigs) },
    paint: { "circle-color": "rgba(0,0,0,0)", "circle-stroke-color": css("--rig"), "circle-stroke-width": 2, "circle-radius": 8, "circle-stroke-opacity": 0.8 } });
  map.addLayer({ id: "rigs", type: "circle", source: "wells", ...sl, filter: ["==", ["get", "k"], "rig"], layout: { visibility: vis(o.show.rigs) },
    paint: { "circle-color": css("--rig"), "circle-radius": ["interpolate", ["linear"], ["zoom"], 0, 3, 10, 6], "circle-stroke-color": "#fff", "circle-stroke-width": 1.5 } });
  map.addLayer({ id: "selected", type: "circle", source: "wells", ...sl, filter: ["==", ["get", "id"], ""],
    paint: { "circle-color": "rgba(0,0,0,0)", "circle-radius": 13, "circle-stroke-color": "#fff", "circle-stroke-width": 3 } });
}

/** Google Earth-style relief: open elevation tiles (AWS Terrain Tiles, free, keyless) + hillshade. */
// Terrain mesh: capped at z12, the wells tiles' max zoom. With finer terrain tiles, MapLibre stops
// drawing the (overzoomed) well circles at close zoom. z12 elevation still gives ~38 m relief detail.
const DEM = { type: "raster-dem", tiles: ["https://s3.amazonaws.com/elevation-tiles-prod/terrarium/{z}/{x}/{y}.png"],
  encoding: "terrarium", tileSize: 256, maxzoom: 12,
  attribution: "Elevation: <a href=\"https://registry.opendata.aws/terrain-tiles/\">AWS Terrain Tiles</a> (Mapzen, USGS, SRTM and others)" } as const;

export function setTerrain(map: MLMap, on: boolean) {
  try {
    if (on) {
      if (!map.getSource("dem")) map.addSource("dem", DEM as any);
      if (!map.getSource("dem-shade")) map.addSource("dem-shade", { ...DEM, maxzoom: 15 } as any); // shading can be finer
      if (!map.getLayer("hillshade")) {
        const before = map.getLayer("land") ? undefined : map.getStyle().layers.find((l) => l.type === "symbol")?.id;
        map.addLayer({ id: "hillshade", type: "hillshade", source: "dem-shade",
          paint: { "hillshade-exaggeration": 0.35, "hillshade-shadow-color": "#0b1620" } }, map.getLayer("coverage-fill") ? "coverage-fill" : before);
      }
      map.setTerrain({ source: "dem", exaggeration: 1.4 });
    } else {
      map.setTerrain(null);
      if (map.getLayer("hillshade")) map.removeLayer("hillshade");
    }
  } catch (e) { console.warn("terrain unavailable", e); }
}

/** Swoop down to a low, tilted view of a well's surroundings and slowly circle it. */
export function groundView(map: MLMap, lat: number, lon: number) {
  setTerrain(map, true);
  map.flyTo({ center: [lon, lat], zoom: 16.2, pitch: 74, bearing: map.getBearing() - 40, duration: 3500, essential: true });
  if (matchMedia("(prefers-reduced-motion: reduce)").matches) return;
  map.once("moveend", () => {
    let stop = false;
    const halt = () => { stop = true; };
    map.once("mousedown", halt); map.once("touchstart", halt); map.once("wheel", halt);
    const spin = () => { if (stop) return; map.rotateTo(map.getBearing() + 12, { duration: 1500, easing: (t) => t }); map.once("rotateend", spin); };
    spin();
    setTimeout(halt, 30000);
  });
}

export function setVisible(map: MLMap, ids: string[], on: boolean) {
  for (const id of ids) if (map.getLayer(id)) map.setLayoutProperty(id, "visibility", on ? "visible" : "none");
}

/** One purposeful motion: active rigs pulse. Skipped when the user prefers reduced motion. */
export function pulseRigs(map: MLMap) {
  if (matchMedia("(prefers-reduced-motion: reduce)").matches) return;
  const tick = (t: number) => {
    const p = (t % 1800) / 1800;
    if (map.getLayer("rigs-pulse")) {
      map.setPaintProperty("rigs-pulse", "circle-radius", 6 + p * 16);
      map.setPaintProperty("rigs-pulse", "circle-stroke-opacity", 0.9 * (1 - p));
    }
    requestAnimationFrame(tick);
  };
  requestAnimationFrame(tick);
}
