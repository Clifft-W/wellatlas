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
const halo = { "text-color": "#f4f1ea", "text-halo-color": "rgba(8,14,20,.85)", "text-halo-width": 1.4 };
const font = ["Noto Sans Regular"];
const LABEL_LAYERS: any[] = [
  { id: "lbl-border", type: "line", source: "ofm", "source-layer": "boundary", filter: ["all", ["==", ["get", "admin_level"], 2], ["!=", ["get", "maritime"], 1]],
    paint: { "line-color": "rgba(255,255,255,.55)", "line-width": ["interpolate", ["linear"], ["zoom"], 1, 0.4, 8, 1.4] } },
  { id: "lbl-state", type: "line", source: "ofm", "source-layer": "boundary", minzoom: 3, filter: ["all", ["==", ["get", "admin_level"], 4], ["!=", ["get", "maritime"], 1]],
    paint: { "line-color": "rgba(255,255,255,.3)", "line-dasharray": [2, 2], "line-width": 0.8 } },
  { id: "lbl-road", type: "line", source: "ofm", "source-layer": "transportation", minzoom: 9,
    filter: ["in", ["get", "class"], ["literal", ["motorway", "trunk", "primary", "secondary"]]],
    paint: { "line-color": "rgba(255,226,170,.45)", "line-width": ["interpolate", ["linear"], ["zoom"], 9, 0.6, 14, 2] } },
  { id: "lbl-road-name", type: "symbol", source: "ofm", "source-layer": "transportation_name", minzoom: 12,
    layout: { "symbol-placement": "line", "text-field": ["coalesce", ["get", "name:en"], ["get", "name_en"], ["get", "name"]], "text-font": font, "text-size": 11 }, paint: halo },
  { id: "lbl-water", type: "symbol", source: "ofm", "source-layer": "water_name", minzoom: 2,
    layout: { "text-field": ["coalesce", ["get", "name:en"], ["get", "name_en"], ["get", "name"]], "text-font": font, "text-size": 12, "text-letter-spacing": 0.1 },
    paint: { ...halo, "text-color": "#bfe3ff" } },
  { id: "lbl-place", type: "symbol", source: "ofm", "source-layer": "place",
    filter: ["in", ["get", "class"], ["literal", ["country", "state", "city", "town", "village"]]],
    layout: { "text-field": ["coalesce", ["get", "name:en"], ["get", "name_en"], ["get", "name"]], "text-font": font,
      "text-size": ["match", ["get", "class"], "country", 14, "state", 12, "city", 13, 11],
      "text-transform": ["match", ["get", "class"], ["country", "state"], "uppercase", "none"] },
    minzoom: 1, paint: halo },
];
const SATELLITE: StyleSpecification = {
  version: 8,
  glyphs: "https://tiles.openfreemap.org/fonts/{fontstack}/{range}.pbf",
  sources: {
    sat: { type: "raster", tileSize: 256, maxzoom: 14, attribution: SAT_ATTR,
      tiles: ["https://tiles.maps.eox.at/wmts/1.0.0/s2cloudless-2024_3857/default/g/{z}/{y}/{x}.jpg"] },
    // Sharper public imagery where governments publish it openly, faded in as you zoom close
    usgs: { type: "raster", tileSize: 256, minzoom: 10, maxzoom: 16, bounds: [-125, 24, -66.9, 49.5],
      attribution: "US imagery: <a href=\"https://www.usgs.gov/programs/national-geospatial-program/national-map\">USGS The National Map</a> (public domain)",
      tiles: ["https://basemap.nationalmap.gov/arcgis/rest/services/USGSImageryOnly/MapServer/tile/{z}/{y}/{x}"] },
    // Place names, borders and roads over the photos, from OpenFreeMap (free, keyless vector tiles of OpenStreetMap)
    ofm: { type: "vector", url: "https://tiles.openfreemap.org/planet",
      attribution: '<a href="https://openfreemap.org" target="_blank">OpenFreeMap</a> © <a href="https://www.openstreetmap.org/copyright" target="_blank">OpenStreetMap</a> contributors' },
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
    ...LABEL_LAYERS,
  ],
};
const MAP_STYLE = "https://tiles.openfreemap.org/styles/liberty";

// ISO 3166 numeric ids used by world-atlas (every country)
const ISO_NUM: Record<string, string> = { AD: "020", AE: "784", AF: "004", AG: "028", AI: "660", AL: "008", AM: "051", AO: "024", AQ: "010", AR: "032", AS: "016", AT: "040", AU: "036", AW: "533", AX: "248", AZ: "031", BA: "070", BB: "052", BD: "050", BE: "056", BF: "854", BG: "100", BH: "048", BI: "108", BJ: "204", BL: "652", BM: "060", BN: "096", BO: "068", BQ: "535", BR: "076", BS: "044", BT: "064", BV: "074", BW: "072", BY: "112", BZ: "084", CA: "124", CC: "166", CD: "180", CF: "140", CG: "178", CH: "756", CI: "384", CK: "184", CL: "152", CM: "120", CN: "156", CO: "170", CR: "188", CU: "192", CV: "132", CW: "531", CX: "162", CY: "196", CZ: "203", DE: "276", DJ: "262", DK: "208", DM: "212", DO: "214", DZ: "012", EC: "218", EE: "233", EG: "818", EH: "732", ER: "232", ES: "724", ET: "231", FI: "246", FJ: "242", FK: "238", FM: "583", FO: "234", FR: "250", GA: "266", GB: "826", GD: "308", GE: "268", GF: "254", GG: "831", GH: "288", GI: "292", GL: "304", GM: "270", GN: "324", GP: "312", GQ: "226", GR: "300", GS: "239", GT: "320", GU: "316", GW: "624", GY: "328", HK: "344", HM: "334", HN: "340", HR: "191", HT: "332", HU: "348", ID: "360", IE: "372", IL: "376", IM: "833", IN: "356", IO: "086", IQ: "368", IR: "364", IS: "352", IT: "380", JE: "832", JM: "388", JO: "400", JP: "392", KE: "404", KG: "417", KH: "116", KI: "296", KM: "174", KN: "659", KP: "408", KR: "410", KW: "414", KY: "136", KZ: "398", LA: "418", LB: "422", LC: "662", LI: "438", LK: "144", LR: "430", LS: "426", LT: "440", LU: "442", LV: "428", LY: "434", MA: "504", MC: "492", MD: "498", ME: "499", MF: "663", MG: "450", MH: "584", MK: "807", ML: "466", MM: "104", MN: "496", MO: "446", MP: "580", MQ: "474", MR: "478", MS: "500", MT: "470", MU: "480", MV: "462", MW: "454", MX: "484", MY: "458", MZ: "508", NA: "516", NC: "540", NE: "562", NF: "574", NG: "566", NI: "558", NL: "528", NO: "578", NP: "524", NR: "520", NU: "570", NZ: "554", OM: "512", PA: "591", PE: "604", PF: "258", PG: "598", PH: "608", PK: "586", PL: "616", PM: "666", PN: "612", PR: "630", PS: "275", PT: "620", PW: "585", PY: "600", QA: "634", RE: "638", RO: "642", RS: "688", RU: "643", RW: "646", SA: "682", SB: "090", SC: "690", SD: "729", SE: "752", SG: "702", SH: "654", SI: "705", SJ: "744", SK: "703", SL: "694", SM: "674", SN: "686", SO: "706", SR: "740", SS: "728", ST: "678", SV: "222", SX: "534", SY: "760", SZ: "748", TC: "796", TD: "148", TF: "260", TG: "768", TH: "764", TJ: "762", TK: "772", TL: "626", TM: "795", TN: "788", TO: "776", TR: "792", TT: "780", TV: "798", TW: "158", TZ: "834", UA: "804", UG: "800", UM: "581", US: "840", UY: "858", UZ: "860", VA: "336", VC: "670", VE: "862", VG: "092", VI: "850", VN: "704", VU: "548", WF: "876", WS: "882", YE: "887", YT: "175", ZA: "710", ZM: "894", ZW: "716" };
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
  reg = { ...reg, regions: reg.regions.map((r) => (live.has(r.id) ? { ...r, status: r.status === "not_public" ? "partial" : "integrated" } : r)) };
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
    fadeDuration: 0,              // no cross-fade while tiles swap: steadier while moving
    clickTolerance: 4,            // a slightly shaky click still counts as a click, not a tiny drag
    pitchWithRotate: false,       // right-drag turns the globe; tilt only with Ctrl/two fingers, so it doesn't tip by accident
    maxTileCacheZoomLevels: 6,
  });
  // Calmer, more predictable movement: gentler wheel zoom and a short, damped glide after a drag
  map.scrollZoom.setWheelZoomRate(1 / 220);
  map.scrollZoom.setZoomRate(1 / 80);
  map.dragPan.enable({ linearity: 0.25, easing: (t) => 1 - (1 - t) ** 3, deceleration: 3000, maxSpeed: 1000 });
  map.touchZoomRotate.disableRotation();  // pinch zooms without also spinning the globe
  // phones: start with the credits folded into the (i) button so they don't cover the map controls
  if (matchMedia("(max-width: 600px)").matches) map.once("load", () =>
    map.getContainer().querySelector(".maplibregl-ctrl-attrib")?.classList.remove("maplibregl-compact-show"));
  map.keyboard.enable();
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
  map.addLayer({ id: "wells-glow", type: "circle", source: "wells", ...sl, filter: notRig, minzoom: 11, layout: { visibility: vis(o.show.wells) },
    paint: { "circle-color": colorExpr(), "circle-blur": 1, "circle-opacity": 0.45,
      "circle-radius": ["interpolate", ["linear"], ["zoom"], 11, 6, 15, 12] } });
  map.addLayer({ id: "wells", type: "circle", source: "wells", ...sl, filter: notRig, layout: { visibility: vis(o.show.wells) },
    paint: { "circle-color": colorExpr(), "circle-radius": ["interpolate", ["linear"], ["zoom"], 0, 1.4, 6, 2.6, 10, 4.5, 15, 8],
      "circle-stroke-color": "rgba(0,0,0,.55)", "circle-stroke-width": ["interpolate", ["linear"], ["zoom"], 6, 0, 10, 1] } });
  map.addLayer({ id: "rigs-pulse", type: "circle", source: "wells", ...sl, filter: ["==", ["get", "k"], "rig"], layout: { visibility: vis(o.show.rigs) },
    paint: { "circle-color": "rgba(0,0,0,0)", "circle-stroke-color": css("--rig"), "circle-stroke-width": 2, "circle-radius": 8, "circle-stroke-opacity": 0.8 } });
  map.addLayer({ id: "rigs", type: "circle", source: "wells", ...sl, filter: ["==", ["get", "k"], "rig"], layout: { visibility: vis(o.show.rigs) },
    paint: { "circle-color": css("--rig"), "circle-radius": ["interpolate", ["linear"], ["zoom"], 0, 3, 10, 6], "circle-stroke-color": "#fff", "circle-stroke-width": 1.5 } });
  map.addLayer({ id: "selected", type: "circle", source: "wells", ...sl, filter: ["==", ["get", "id"], ""],
    paint: { "circle-color": "rgba(0,0,0,0)", "circle-radius": 13, "circle-stroke-color": "#fff", "circle-stroke-width": 3 } });
  // place names stay readable above dense well fields
  for (const id of ["lbl-road-name", "lbl-water", "lbl-place"]) if (map.getLayer(id)) map.moveLayer(id);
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

export function setVisible(map: MLMap, ids: string[], on: boolean) {
  for (const id of ids) if (map.getLayer(id)) map.setLayoutProperty(id, "visibility", on ? "visible" : "none");
}

/** One purposeful motion: active rigs pulse. Skipped when the user prefers reduced motion.
 *  Every paint change forces a full redraw of the globe, so the pulse runs at ~12 frames a second,
 *  only while a rig is actually on screen, the map is still and the tab is visible. Before this it
 *  redrew millions of well dots 60 times a second forever, which made dragging feel heavy. */
export function pulseRigs(map: MLMap) {
  if (matchMedia("(prefers-reduced-motion: reduce)").matches) return;
  let inView = false;
  const check = () => {
    try {
      inView = !!map.getLayer("rigs") && map.getLayoutProperty("rigs", "visibility") !== "none"
        && map.queryRenderedFeatures({ layers: ["rigs"] }).length > 0;
    } catch { inView = false; }
  };
  map.on("moveend", check);
  map.on("sourcedata", (e) => { if ((e as any).sourceId === "wells" && (e as any).isSourceLoaded) check(); });
  setInterval(check, 4000);
  const t0 = performance.now();
  setInterval(() => {
    if (!inView || document.hidden || map.isMoving() || !map.getLayer("rigs-pulse")) return;
    const p = ((performance.now() - t0) % 1800) / 1800;
    map.setPaintProperty("rigs-pulse", "circle-radius", 6 + p * 16);
    map.setPaintProperty("rigs-pulse", "circle-stroke-opacity", 0.9 * (1 - p));
  }, 83);
}
