# WellAtlas

**A Google Earth for oil and gas wells.** It's a 3D globe of public well data from government regulators around the world. Click any well to see every field the regulator publishes, ask an AI assistant about it, and get an honest list of the data that's missing: why it's missing, where to get it, and what it costs.

Runs entirely on free tiers (Cloudflare Workers, R2, Vectorize and Workers AI; GitHub Actions; OpenFreeMap; EOX Sentinel-2 imagery), with hard guards that keep it there. See [How it stays at $0](#how-it-stays-at-0).


### English everywhere

Regulators publish in their own languages. WellAtlas translates field names and common status and type values (Portuguese, Spanish) with a built-in dictionary, and everything else (names, fields, free text, OpenStreetMap names in Arabic, Russian, Chinese...) with Workers AI's m2m100 model through `/api/translate`. The original is always shown beside the English, and text in another script also gets a pronounceable Latin spelling. Translations are cached at the edge for 30 days; a daily cap keeps them inside the free Workers AI allowance, and when it's used up the original text is shown.

### Street View

The **Street View** button (bottom right) works like dropping Google Earth's figure on the map: click it, then click any spot or well. A full-screen, walkable Google Street View opens (Google's free keyless embed), with open community photos (Panoramax, and Mapillary when a free token is set) as a second tab and a link to the same spot in Google Earth 3D. Lease roads are often not covered; then the nearest imagery is on the closest public road.

## What it does

- **Globe of wells.** Satellite or street basemap, wells colored by status, pulsing markers for active rigs. Uses MapLibre GL with globe projection and PMTiles vector tiles, so millions of points stay fast.
- **Production history.** Per well where regulators publish it: Colorado (monthly since 1999, with sales, flaring, pressures, gravity), North Dakota, Montana, Alberta, British Columbia, the Netherlands, US Gulf of America offshore (monthly since 1996), New Mexico, New York and Ohio (yearly); and lease or unit totals for Kansas and Michigan, labeled as such. Shown as a chart with lifetime totals and as a full table you can copy as CSV.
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
    B --> E[Search shards: static JSON]
    F[docs queue] --> G[PDF text, chunks, embeddings]
  end
  C & D & E --> P[Publisher: upload changed files only, budget-checked]
  P --> R2[(Cloudflare R2)]
  G --> V[(Vectorize)]
  R2 & V --> W[Cloudflare Worker: /data cached, /api/ask]
  AI[Workers AI] --> W
  W --> UI[Web app: MapLibre globe]
```

| Folder | What's in it |
|---|---|
| `registry/sources.json` | **The coverage catalog.** One entry per region: agency, datasets, access level, update frequency, and missing data with reason, how to get it, price and link. Every fact cites the page it was checked against. |
| `etl/` | Python pipeline: `sync` (fetch), `build` (tiles, shards, search, manifest), `publish` (budget-checked upload), `docs` (AI document index). 40 tests. |
| `web/` | TypeScript + Vite front end: globe, dossier panel, coverage view, search, AI chat. |
| `worker/` | Cloudflare Worker: serves the app, R2 data through the edge cache (including PMTiles range requests), and AI answers. |

## How it stays at $0

R2 storage is the only service here that bills past its free tier. Everything else on the Workers Free plan simply returns errors until the next day. So the guards focus on R2:

| Risk | Guard |
|---|---|
| R2 writes (Class A, 1M free/month) | `wellatlas_etl.publish` compares each file's MD5 with what's already stored and uploads **only changed files**, with single PUTs (no multipart). Shards are written deterministically, so unchanged wells cost nothing. |
| A bug or huge new source | A usage ledger in the bucket counts every write this month. A run that would pass **half of the free tier** (500,000 of 1,000,000 writes), or 15,000 writes in one run, uploads nothing. The bucket listing is cached in the bucket itself (one write a run instead of ~140 paid LIST calls) and refreshed with a full listing weekly. If the ledger can't be read, nothing uploads. A run may also use only today's even share of what's left, or anything above a 1,000-a-day reserve for the rest of the month, so a big load can't freeze the map until the 1st. |
| R2 storage (10 GB free) | Publishing stops if the data would exceed 5 GB. |
| R2 reads (Class B, 10M free/month) | Every read goes through Cloudflare's edge cache first. A Worker request makes at most 3 R2 reads, and the Workers Free plan stops at 100,000 requests a day, so even worst-case traffic stays under 9.3M reads a month. |
| Database limits | There is no database. Search is pre-built static files. |
| Workers AI / Vectorize | Free plan: past the daily allowance, requests fail rather than bill. |

**Keep the Cloudflare account on the Workers Free plan.** Upgrading removes the request cap that the read guarantee relies on. For extra peace of mind, add an R2 budget alert in the dashboard (R2 → Billing → Add Budget Alert).

## Set up (about 30 minutes)

1. **Cloudflare account** (free): `npx wrangler login`, then:
   ```bash
   npx wrangler r2 bucket create wellatlas-data
   npx wrangler vectorize create wellatlas-docs --dimensions=768 --metric=cosine
   npx wrangler vectorize create-metadata-index wellatlas-docs --property-name=well_id --type=string
   ```
2. **GitHub repo (public)**: push this folder, then add these secrets: `CF_ACCOUNT_ID`, `CF_API_TOKEN` (Workers Scripts, R2, Vectorize edit; Workers AI and Account Settings read), `R2_ACCESS_KEY_ID`, `R2_SECRET_ACCESS_KEY`.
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
| North Dakota (**live**) | Every well, active rigs, **monthly production per well since May 2015** | Pre-2015 production is PDF-only; well files $100/yr, logs $500/yr subscriptions |
| California (**live**) | Every well in CalGEM's WellSTAR (daily): lease, operator, field, status, type, spud date | Monthly production is in WellSTAR's bulk download (not loaded yet) |
| Utah (**live**) | Every well (nightly) with lifetime cumulative oil, gas and water, and **monthly production per well, wellbore and formation since 1984** (~20,300 wells) | none known |
| Wyoming (**live**) | Every well in WOGCC's well header download (WSGS copy, periodic) | Current statuses and production per well are in WOGCC's Data Explorer |
| Kansas (**live**) | Every well KGS tracks (~520,000, nightly) with lease, operator, field, formations, dates, depth, initial production | Monthly oil and gas by lease 2000–present (~90,000 wells), shown on each well as its whole lease's totals |
| Louisiana (**live**) | Every well in SONRIS (~247,000, daily) with field, parish, status, depths, perforations, sands, unit, and links to the well profile and scanned documents | Production is by lease/unit in SONRIS reports |
| New York (**live**) | All ~46,000 wells in DEC's well database with operator, status, type and depths | Yearly oil/gas/water per well 1985–present from DEC (data.ny.gov) |
| Alabama (**live**) | Every OGB-permitted well (~16,000, incl. coalbed methane) with operator, field, pool, unit, status, type, dates, depths and Board orders | Monthly production only through the OGB's online search |
| Tennessee (**live**, via DOE NETL) | ~16,700 TDEC wells from NETL's WELLS compilation | TDEC's own map service refuses automated requests (403); production is in TDEC's viewer |
| South Dakota (**live**) | Every DANR oil and gas well (~2,100) with **monthly production per well since 1954** | none known |
| Virginia (**live**) | ~10,800 DGO wells (active, pending, undrilled, plugged, disposal) | Production is in DGO's reporting system |
| Arizona (**live**) | Every AZOGCC well (~1,200) | Production reports not loaded |
| Maryland, Nevada, Oregon, Washington, Idaho, North Carolina (**live**, via DOE NETL) | The few hundred oil and gas wells each state has, from NETL's WELLS compilation | Not a live state feed |
| Nova Scotia (**live**) | Every offshore well (CNSOPB, ~210) and onshore petroleum well (~130) | Production is by field |
| Northwest Territories and Arctic (**live**) | Federal frontier wells (~1,360) and OROGO wells (~690) from GNWT | Production is by field |
| Ireland (**live**) | Every offshore exploration well (~170) | Well reports through the PAD portal |
| Newfoundland and Labrador (**live**) | Every offshore well and re-entry (~860, incl. Hibernia, Terra Nova, White Rose, Hebron) and onshore well (~40) with operator, rig, depths, dates, status, links | Production is in C-NLOER's monthly spreadsheets |
| Yukon (**live**) | Every oil and gas well (~76) with UWI, licensee, status, dates | none known |
| European seas (**live**, via EMODnet) | Every offshore well national authorities report to the EU (~2,700): Italy (~2,000, Adriatic gas), Spain, Croatia, Poland, France, Portugal, Greece, Cyprus, Malta, Faroe Islands, Montenegro, Latvia | Onshore wells and production stay with each national agency; Germany's offshore wells aren't licensed for redistribution |
| Kenya, Tanzania (**live**) | Every exploration well drilled (~85 and ~92) with operator, rig, dates, depths, reservoir, result and status, from maps shared on ArcGIS Online (not official feeds) | Production and newest wells |
| Nigeria (Ogoniland, **live**) | Shell's 218 Ogoniland wells from UNEP's 2011 assessment | Everything else in Nigeria is OpenStreetMap only |
| Countries and seas with no public well data (OpenStreetMap wells and platforms via QLever, plus Wikidata oil and gas fields; refreshed daily by osm.yml) | Saudi Arabia, Iraq, Iran, Kuwait, UAE, Qatar, Oman, Russia, Kazakhstan, Azerbaijan, Turkmenistan, most of Africa, Trinidad and Tobago, Venezuela, Ecuador, China, India, Indonesia, Malaysia and ~60 more: wells volunteers have traced on OpenStreetMap (© OpenStreetMap contributors, ODbL). Open seas with no public data (Persian Gulf, Caspian, Gulf of Guinea, South China Sea, Bohai, Java Sea, Mumbai High, Sakhalin, Pechora, Trinidad, Guyana and more) show OpenStreetMap's oil and gas platforms | National oil companies and regulators don't publish well lists, so there are no official IDs, depths, status or production; coverage depends on what volunteers have mapped |
| Kentucky (**live**) | ~162,000 mapped KGS wells (of ~194,000 records) with permit, operator, result, plugging, depths, formations, pool | Yearly production is only in KGS's interactive search; ~32,000 records have no usable location |
| Illinois (**live**) | Every hole ISGS tracks (~207,000) with operator, status, completion date, depth and formation at TD, which logs/cores/samples exist, and a link to ISGS's per-well summary | Illinois has no statewide per-well production reporting |
| Florida (**live**) | Every DEP well permit (~1,500) with casing, cores, tests, perforations, plugs and log inventory, and **monthly production per well since 1954** | none known |
| Arkansas (**live**) | ~34,000 mapped AOGC wells (via the Arkansas GIS Office) with operator, type, status, field, pool, depth | GIS copy is refreshed occasionally; AOGC's own database refuses cloud downloads |
| US federal offshore (**live**) | Every releasable BSEE borehole in the Gulf of America (~55,600), Pacific (~1,700) and Alaska (~170) OCS: operator, area/block, lease, field, status, type, MD/TVD, water depth, surface and bottom-hole coordinates | Monthly production per completion (OGOR-A) 1996–present for ~29,700 Gulf wells; earlier years are lease-level only; logs by request |
| Missouri (**live**) | ~10,000 non-confidential MoDNR wells with operator, lease, type, status, dates, depth, formation, field and record links | Production is published as yearly totals only |
| Mississippi (**live**) | ~25,000 MSOGB wells (July 2025 snapshot via MARIS) with API, name, type, status | Operator, dates, depths and production only in MSOGB's online search |
| Nebraska (**live**) | Every NOGCC well (~22,600, file updated daily) with operator, type, status, county, field, legal location, elevations | Production is by lease only, so it isn't attached to wells |
| Indiana (**live**) | ~76,000 IGWS/DNR petroleum wells with operator, lease, status, county, injection and frac flags | No API, dates or depths in the public layer; production via DNR/PDMS |
| Alaska (**live**) | ~11,300 AOGCC wells (exploration, development, injection, disposal, gas storage, geothermal) with API, permit, class and status | AOGCC's bulk production extracts refuse cloud downloads |
| New Zealand (**live**) | Every NZP&M petroleum well (~1,300) with UWI, permit, operator, purpose, status, result, dates, depth | Production is published by field only |
| Brazil (**live**) | Every E&P well in ANP's collection (~31,300, onshore and offshore incl. pre-salt) with operator, basin, block, field, type, result, situation, dates, depths, rig and data inventory, and **monthly oil, gas and water per well, 2005–2023** | Production since 2024 is only in ANP's interactive CDP query |
| Denmark (**live**) | ~300 released GEUS exploration/appraisal wellbores with result and a link to free data | Production wells and per-well production not matched yet |
| Colombia (**live**) | ~27,700 wells in ANH's geovisor with UWI, name, basin and surface/bottom coordinates | Operator, status and depths only in SGC's EPIS/BIP; production by field only |
| Ontario (**live**) | Every OPDS petroleum, salt and storage well (~27,300, incl. Lake Erie) with licence, operator, type, mode, depths, dates, legal location | Production by pool via the OGSR Library |
| Ohio (**live**) | Every locatable well in ODNR's RBDMS (~239,000) with owner, status, formations, Utica/Marcellus flags, and **yearly oil, gas and brine per well since 2010** | Production before 2010 isn't published as files |
| West Virginia (**live**, wells via DOE NETL) | ~254,000 wells from NETL's WELLS compilation of WVDEP's 2016 extract, WVGES Wellfinder and federal data: API, operator, status, type, depths; **monthly gas, oil and water per well from WVDEP's yearly reports, 2010 on** | WVDEP's own current well layer refuses cloud servers, so permits since 2016 may be missing; 1985–2009 production files are old Excel workbooks not loaded |
| Michigan (**live**) | Every oil, gas and mineral well surface location (~93,000, nightly) with operator, type, status, depths, field, PRU | Monthly production per production reporting unit 1997–present (~19,800 wells), shown on each well as its unit's totals |
| Manitoba (**live**) | Every well licence (~12,000) with status and a link to its scanned technical file | Full well database is an Oracle export on request |
| Texas (**live**) | Every well RRC maps (~1.4 million, incl. permitted and cancelled locations) with lease, operator, field, dates and depth from the Statewide API Data; refreshed weekly to keep load on RRC light | Production is reported by lease, not by well; imaged records are view-only on RRC's site |
| Oklahoma (**live**) | Every well in OCC's RBDMS file (nightly), with links to each well's scanned records | Production is kept by the Oklahoma Tax Commission (free lookup by lease, no bulk file) |
| Colorado (**live**) | Every well (daily file) and **every monthly production report since 1999** | none known |
| New Mexico (**live**) | Every well in OCD's database (nightly), with links to each well's details page and scanned well files; **yearly production per well since 2024** (from New Mexico Tech's GO-TECH file, daily) | Monthly volumes and older years are only in OCD's FTP database extracts (free, but OCD doesn't publish the server address) |
| Pennsylvania (**live**) | Every well DEP has a record for (daily), incl. conventional vs unconventional, formations, pads | Production only via DEP's free report form (CSV export, no bulk file); 200,000+ pre-permit wells have no record |
| Montana (**live**) | Every well (daily) and **monthly production per well and formation since 1986** | Scanned well files are per well in Data Miner (no bulk download) |
| Alberta (**live**) | Every well licence from AER's ST37 (monthly) with drilling events and production strings; **monthly production per well from Petrinex since Jan 2022** (kept as it grows) | Production before 2022 is sold by AER ($10 per well, $750 for all of Alberta) |
| British Columbia (**live**) | Every permitted well (daily) and **monthly production per zone since 1954** | Drilling, completion and frac files are free but not loaded yet |
| Norway (**live**) | Every wellbore plus 9 related tables (NLOD licence) | Production is by field; log curves are in DISKOS |
| United Kingdom (**live**) | Every offshore wellbore and England onshore wells; BGS onshore well data | Production is by field; NSTA doesn't publish Scotland, Wales or NI onshore |
| Netherlands (**live**) | Every borehole on NLOG (~6,700, onshore and offshore) with owner, type, result, status, dates, depths, field, link to NLOG; **monthly production per borehole since 2003** | Logs and cores stay confidential for 5 years |
| Saskatchewan (**live**) | Every vertical, horizontal and directional well (~151,000, daily) with licence, licensee, status, dates, completion type, pool | Production per well is in IRIS lookups |
| Australia (offshore) | NOPIMS reports, logs, core photos | Not everything is digitized yet |
| New Zealand | Well list, reports (free RealMe login) | Released after 5 years or when the permit ends |
| Argentina (**live**) | Every well reported under SEN Resolution 319 (~85,600, incl. Vaca Muerta) with company, area, field, formation, basin, depth, lift method, dates, state | The official portal was unreachable, so wells come from a public copy of SEN's file; monthly production per well (Capítulo IV) not loaded yet |
| Brazil | ANP well table, per-well production | Log file access terms not yet researched |
| Mexico (**live**) | Every well in the national hydrocarbons well map (~34,100, onshore, shallow and deep water) with field, state, classification, hydrocarbon type, state, drilling dates, depths, trajectory and whether documents are available | Per-well production's new home after the CNH was dissolved isn't confirmed; SENER's CSVs refuse cloud servers |
| Everywhere else | Field-level fallback (GEM GOGET), OpenStreetMap wells | Usually held by national oil companies; commercial databases are quote-only |

Live feeds today (about **5,900,000 wells** from 88 feeds, refreshed about every 1–2 hours; GitHub runs scheduled jobs on a best-effort basis): **North Dakota** (every well + active rigs), **Colorado** (every well, from ECMC's daily file), **Oklahoma** (every well in OCC's RBDMS file), **New Mexico** (every well in OCD's database), **Pennsylvania** (every well DEP has a record for), **Montana**, **Alberta**, **British Columbia**, **Texas** (every well RRC maps, refreshed weekly), **California**, **Utah**, **Wyoming**, **Kansas**, **Louisiana**, **Saskatchewan**, **the Netherlands**, **Ohio**, **Michigan**, **Manitoba**, **Norway** (every wellbore plus 9 related tables: history, documents, casing, drill-stem tests, log inventory, formation tops, cores, core photos, mud), the **UK** (every offshore wellbore plus England's onshore wells), **New York**, **Illinois**, **Kentucky**, **Alabama**, **Arkansas**, **Florida**, **Mississippi**, **Missouri**, **Nebraska**, **Indiana**, **Alaska**, **US federal offshore** (Gulf of America, Pacific and Alaska OCS), **Ontario**, **Australia**, **Brazil**, **Colombia**, **New Zealand**, **Denmark**, **Argentina**, **Mexico**, **South Dakota**, **Virginia**, **Arizona**, **West Virginia**, **Tennessee**, **Maryland**, **Nevada**, **Oregon**, **Washington**, **Idaho**, **North Carolina**, **Ireland**, **Nova Scotia**, **Newfoundland and Labrador**, **Yukon**, **the Northwest Territories and Arctic islands**, and offshore wells in **Italy, Spain, Croatia, Poland, France, Portugal, Greece, Cyprus, Malta, the Faroe Islands, Montenegro and Latvia**. New feeds roll out over a few days because uploads are paced (see below).

## Data use

WellAtlas links to each publisher's records and shows their data with attribution. It doesn't mirror sources whose terms forbid redistribution, such as subscription-only NDIC data or commercial databases. Requests are rate-limited and identify the project in the User-Agent. The Texas RRC, for example, asks users not to hammer its query systems.
