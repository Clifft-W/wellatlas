# WellAtlas

**A Google Earth for oil and gas wells.** It's a 3D globe of public well data from government regulators around the world. Click any well to see every field the regulator publishes, ask an AI assistant about it, and get an honest list of the data that's missing: why it's missing, where to get it, and what it costs.

Runs entirely on free tiers: Cloudflare Workers/R2/D1/Vectorize/Workers AI, GitHub Actions, OpenFreeMap, and EOX Sentinel-2 imagery.

## What it does

- **Globe of wells.** Satellite or street basemap, wells colored by status, pulsing markers for active rigs. Uses MapLibre GL with globe projection and PMTiles vector tiles, so millions of points stay fast.
- **Every published field.** The pipeline never drops a column. Each well keeps its full raw record and the agency's own field labels, and the "All fields" tab shows everything, searchable.
- **Data gaps, explained.** For every data type (locations, headers, production, completions, documents, logs, frac chemicals, rigs) each well shows one of three things: *In WellAtlas*, *Free at source but not loaded yet* (with link), or *Missing* (with reason, how to get it, cost, and where).
- **Coverage map.** Toggle "Data coverage" to color every country or US state by what's publicly available. Click a region for its agency, datasets, update frequency and missing data.
- **AI assistant.** Answers come only from the well's record, its region's source catalog, and indexed public documents, with citations. It's told never to invent numbers.
- **Freshness you can see.** The status bar shows how many feeds are live and when they last synced. If a source fails, the app says so and keeps the previous copy.

## Architecture

```mermaid
flowchart LR
  subgraph GH[GitHub Actions: hourly, free on public repos]
    A[Adapters: ArcGIS REST, CSV, ...] --> B[Normalize + keep raw fields]
    B --> C[tippecanoe: wells.pmtiles]
    B --> D[Detail shards: JSON]
    B --> E[search.sql: FTS5]
    F[docs queue] --> G[PDF text, chunks, embeddings]
  end
  C & D --> R2[(Cloudflare R2)]
  E --> D1[(D1 search)]
  G --> V[(Vectorize)]
  R2 & D1 & V --> W[Cloudflare Worker: /data, /api/search, /api/ask]
  AI[Workers AI] --> W
  W --> UI[Web app: MapLibre globe]
```

| Folder | What's in it |
|---|---|
| `registry/sources.json` | **The coverage catalog.** One entry per region: agency, datasets, access level, update frequency, and missing data with reason, how to get it, price and link. Every fact cites the page it was checked against. |
| `etl/` | Python pipeline: `sync` (fetch), `build` (tiles, shards, search, manifest), `docs` (AI document index). 37 tests. |
| `web/` | TypeScript + Vite front end: globe, dossier panel, coverage view, search, AI chat. |
| `worker/` | Cloudflare Worker: serves the app, R2 data (with range requests for PMTiles), D1 search, AI answers. |

## Cost: $0

| Service | Free allowance used |
|---|---|
| Cloudflare Workers | 100k requests/day; static assets are free |
| R2 | 10 GB-month storage, free egress |
| D1 | 5 GB total, 500 MB per database, 5M rows read/day |
| Vectorize | free monthly query allowance |
| Workers AI | free daily allocation |
| GitHub Actions | unlimited minutes on **public** repos (an hourly sync would use up a private repo's free minutes) |
| Basemaps | OpenFreeMap (no key, no limits); EOX Sentinel-2 cloudless (free for non-commercial use with attribution) |

## Set up (about 30 minutes)

1. **Cloudflare account** (free): `npx wrangler login`, then:
   ```bash
   npx wrangler r2 bucket create wellatlas-data
   npx wrangler d1 create wellatlas              # paste the id into worker/wrangler.toml
   npx wrangler vectorize create wellatlas-docs --dimensions=768 --metric=cosine
   npx wrangler vectorize create-metadata-index wellatlas-docs --property-name=well_id --type=string
   ```
2. **GitHub repo (public)**: push this folder, then add these secrets: `CF_ACCOUNT_ID`, `CF_API_TOKEN` (Workers, D1, R2, Vectorize and Workers AI edit), `R2_ACCESS_KEY_ID`, `R2_SECRET_ACCESS_KEY`.
3. Run **Actions → Sync public well data → Run workflow**. After that it runs hourly.
4. Push to `main`, and CI builds and deploys the Worker to `wellatlas.<you>.workers.dev`.

### Local development
```bash
pip install -e "./etl[dev]" && python -m pytest etl      # tests
python etl/scripts/make_sample.py                        # synthetic preview data (clearly labeled)
cd web && npm install && npm run dev                     # http://localhost:5173
```
To preview real data locally: run `python -m wellatlas_etl sync && python -m wellatlas_etl build` inside `etl/`, then `ln -s ../../data/out web/public/data`.

## Adding a region

1. Research the regulator. Add or extend its entry in `registry/sources.json` with `verified_from` URLs.
2. If it publishes ArcGIS REST, add an adapter block: `{"type": "arcgis", "url": ".../FeatureServer/0", "fields": "auto"}`. Field mapping is automatic, and every raw field is kept anyway.
3. For anything else, write `etl/wellatlas_etl/adapters/<type>.py` with `read_layer(region, source, cfg)` that yields `Well` objects, and register it in `adapters/__init__.py`.
4. `python -m pytest etl`: the registry quality tests check that every entry is complete and every missing-data item explains how to get the data.

## Current coverage (catalogued 2026-12-10)

| Region | Free well-level data | Main gap |
|---|---|---|
| North Dakota | Locations (hourly), basic headers, rigs | Production, well files and logs: NDIC subscription, $175/yr |
| Texas | Wellbores (weekly), locations (nightly), imaged records | Production is by lease, not by well |
| Oklahoma | RBDMS wells (nightly) | Production is kept by the Oklahoma Tax Commission |
| Colorado | Well spots (daily), production summaries | none known |
| New Mexico, Montana | Well data (needs more research) | |
| Alberta | ST37 well list (monthly), Petrinex production | Historical snapshots cost $10 each |
| British Columbia | Well index, production, drilling, directional surveys | Other items by request |
| Norway | Every wellbore (NLOD licence), WDSS PDFs | Production is by field; logs are in DISKOS |
| United Kingdom | Offshore and England onshore wells; BGS onshore well data | NSTA doesn't publish Scotland, Wales or NI onshore |
| Netherlands | Admin data, logs and cores after 5 years | Confidential for 5 years |
| Australia (offshore) | NOPIMS reports, logs, core photos | Not everything is digitized yet |
| New Zealand | Well list, reports (free RealMe login) | Released after 5 years or when the permit ends |
| Argentina | Per-well monthly production, wells, frac data | none known |
| Brazil | ANP well table, per-well production | Log file access terms not yet researched |
| Mexico | Unclear since the CNH was dissolved in 2025 | Registries are moving to SENER/CNE |
| Everywhere else | Field-level fallback (GEM GOGET), OpenStreetMap wells | Usually held by national oil companies; commercial databases are quote-only |

Live feeds today: **North Dakota wells (about 44,000, refreshed hourly)** and **North Dakota active rigs**. Colorado's map service started requiring a login in December 2026, so it needs the shapefile download instead. Every other region above is catalogued with its source verified, and its adapter is the next step. The app labels each one "Free source found, loading soon" until it's live.

## Data use

WellAtlas links to each publisher's records and shows their data with attribution. It doesn't mirror sources whose terms forbid redistribution, such as subscription-only NDIC data or commercial databases. Requests are rate-limited and identify the project in the User-Agent. The Texas RRC, for example, asks users not to hammer its query systems.
