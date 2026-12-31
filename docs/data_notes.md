# Data notes: Census trade data

Findings from exploring the first snapshot (run `20261122T005147Z`, pulled Nov 22, 2026).
These decide how the cleaning step works and what the README must say.

## Coverage

- 106,870 rows: imports and exports for 8 products, January 2020 to September 2026.
- All 81 months are present for every product and flow (no gaps between months).
- No missing values and no duplicate rows (flow + product + country + month).
- Latest published month at pull time: September 2026 (about 7 weeks before the pull).

## Not every "country" is a country

20 of the 240 country codes are groups, not countries:

| Code pattern | Meaning | Example |
|---|---|---|
| `-` | Total for all countries | TOTAL FOR ALL COUNTRIES |
| `#XXX` | Region | `5XXX` = Asia |
| `00##` | Trade bloc | `0003` = European Union, `0027` = ASEAN |

Summing without removing them counts the same imports several times (e.g. Taiwan also
appears inside Asia, APEC and Pacific Rim). Country-level KPIs use only `row_type = country`.

## Reconciliation passes exactly

After removing groups, individual countries add up exactly to the official
"TOTAL FOR ALL COUNTRIES" row in all 1,296 product x month x flow combinations.
This becomes an automated check on every run.

## Zero rows and missing rows

- 31% of country rows are $0.
- Some country-months have no row at all (e.g. rare gases from Russia in several 2022 months).
- Both mean nothing was traded. Year-over-year rules need every country-month, so the
  cleaning step fills missing months with zero explicitly.

## Transport mode

- Imports by value: air 89.9%, vessel 5.4%, other (truck, rail, pipeline, mail) 4.7%.
- Air + vessel is below the total in about 21% of rows. "Other" = total - air - vessel
  (never negative in this data).
- 58% of all "other" value comes from Mexico, 12% from Malaysia, 12% from Canada.
- Rare gases are the exception: 43% moves by "other" (Canada is the top supplier).
- Mode records how goods entered the U.S., while country is the country of origin, so goods
  made in Asia but trucked in from Mexico count as "other".

## Limitation: U.S. imports only show direct U.S. trade

Backtest check on the 2022 neon disruption (rare gases, HS 280429):

- Russia: imports to the U.S. drop to zero from mid-2022. The early-warning rules would catch this.
- Ukraine: imports to the U.S. did not drop. They stayed small and lumpy, and spiked in late 2022.

The real neon disruption hit chipmakers in Asia and Europe, which bought most of Ukraine's
neon. U.S. import data only shows goods entering the U.S. directly, so disruptions further
upstream in other countries' supply chains may not appear. This must be stated in the README.

Small, lumpy products also need a minimum value threshold before an early-warning rule fires.

## Concentration snapshot (U.S. imports, Oct 2025 to Sep 2026)

| Product | Total | Top suppliers |
|---|---|---|
| Processors (854231) | $38.0B | Taiwan 40%, Malaysia 18%, Israel 15% |
| Memory (854232) | $7.4B | South Korea 33%, Taiwan 31%, Japan 16% |
| Other ICs (854239) | $7.5B | Taiwan 35%, Malaysia 13%, South Korea 10% |
| Chipmaking equipment (848620) | $8.3B | Netherlands 25%, Japan 23%, South Korea 12% |
| Silicon wafers (381800) | $2.0B | Japan 33%, Taiwan 25%, South Korea 10% |
| Amplifiers (854233) | $0.8B | Taiwan 24%, Malaysia 18%, Philippines 14% |
| Polysilicon (280461) | $0.15B | Malaysia 49%, Taiwan 25%, Germany 17% |
| Rare gases (280429) | $0.14B | Canada 51%, Qatar 26%, Portugal 6% |

## Findings from the second pull (SUMMARY_LVL and DF added)

- **Census labels the overall total as "DET"** (detail), not as a grouping. Only regions and
  trade blocs are "CGP". Our label check had the wrong rule and was updated; all rows now
  agree. No data was affected: our own labels (from code patterns) were already right.
- **Exports come split by origin (DF):** "-" = all origins, 1 = made in the U.S.,
  2 = foreign goods passing through and re-exported. Verified every run: U.S.-made +
  re-exported = all origins (648 of 648 export product-months). Imports have no such split
  and are labeled "all". **For totals, always filter to origin = "all"**, or exports are
  counted three times.
- **Bug caught by the reconciliation check:** imports had an empty origin, and pandas
  drops rows with an empty grouping value by default, so the country rows for every import
  month vanished from the sum (648 groups failed). Fixed by labeling imports "all"; a
  regression test now covers it.
- **LAST_UPDATE is unusable:** Census returns "0" for every row, so it was removed from the
  pull. Data freshness will come from our own snapshots instead: the first snapshot in
  which a month appears is when it became available to us.

## Federal Reserve source (G.17 via FRED)

- **Series:** capacity utilization (`CAPUTLG3344S`, %), production index (`IPG3344S`) and
  capacity index (`CAPG3344S`), monthly and seasonally adjusted, from January 2020.
- **Coverage limitation:** these cover NAICS 3344, "semiconductor **and other electronic
  component** manufacturing", which also includes items such as circuit boards and
  capacitors. A chips-only series (NAICS 334413) exists only as a yearly figure (from the
  Bureau of Labor Statistics), too slow for a monthly monitor. Read the Fed numbers as
  "U.S. electronic component fabs", not chip fabs alone, and only U.S. plants.
- **Why FRED:** the Fed is retiring its own Data Download Program and points users to FRED,
  which republishes the G.17 data.
- **Publishes earlier than Census:** in Nov 2026, FRED already had October data while Census
  trade data ended in September.
- **Revisions:** the Fed revises recent months in every release and does a larger annual
  revision, so revision tracking will be exercised more here than with Census. FRED also
  keeps every past version of each number, which could later give exact first-publication
  dates for measuring detection latency.
- **Built-in consistency check:** utilization = production ÷ capacity × 100, recalculated
  every run.
- **First real pull (Nov 28, 2026):** 82 months per series, Jan 2020 – Oct 2026; all checks
  passed; utilization equals production ÷ capacity × 100 exactly in all 82 months.
- **Index re-scale found on the first pull:** FRED listed the production and capacity indexes
  as 2017=100 in October 2026 but 2022=100 on Nov 24, 2026; the Fed re-scaled the whole
  history (e.g. September 2026 production went from about 198.6 to 131.6). Utilization (a
  percentage) is unaffected. The config now records 2022=100, and every pull warns if FRED's
  units differ from the config.
- **What the numbers show:** utilization averaged 89.7% in 2021 (peak 92.2% in July 2021,
  during the chip shortage); yearly averages have been 78–80% since 2023. October 2026: 80.3%, with
  capacity still growing every month.

## SEC company filings (EDGAR company facts)

- **Companies:** Micron (target), Intel, Analog Devices, MACOM (complementary chipmakers),
  Applied Materials, KLA (equipment suppliers). SEC IDs are looked up from tickers every
  run and the SEC's company name is checked against the config.
- **Access:** no key; every request must carry a name and email (SEC_USER_AGENT in .env).
- **Inventory** uses the same label (InventoryNet) for all six companies.
- **Revenue and cost of goods sold use different labels across companies, and two
  companies switched labels partway through the history:** Applied Materials used
  "Revenues" until early 2021; ADI used "CostOfRevenue" until 2021; MACOM uses "Revenues";
  KLA uses "CostOfRevenue". So the label rule must work per quarter, with an ordered list of
  acceptable labels, recording which one was used.
- **Write-downs:** only Micron reports inventory write-downs as a separate number.
- **Repeats:** a filing repeats earlier periods for comparison: 190 of 314 inventory rows
  (Nov 2026) are repeats of a quarter-end already reported.
- **Corrections:** one found: Micron's inventory at 2020-09-03 was first filed as $5.607B
  and later as $5.373B (from the April 2021 filing on). Cause not verified.
- **Period lengths are mixed:** revenue and cost come as 3-, 6-, 9- and 12-month figures;
  there is no separate fourth-quarter filing, so Q4 = annual minus the first nine months
  (to be marked as calculated).
- **Not filed yet ≠ missing:** e.g. Applied Materials' fiscal year ended in October 2026,
  but its annual report usually comes in December.

## First real revision results (pulls of Dec 22, 2026)

- **Census trade:** October 2026 arrived as a new month (2,915 records). No revisions: all
  215,985 records from the Nov 24 pull were identical. All 7 checks pass (82 months,
  308,402 clean rows).
- **Federal Reserve:** November 2026 arrived as a new month. **10 revisions**, to June–October
  for utilization and production; capacity was not revised, so the utilization revisions
  come from production. The largest: **September 2026 utilization +0.88 points** (production
  index +1.48); the other months moved by −0.02 to −0.24. Units were unchanged, so no review
  was opened. All 5 checks pass, including utilization = production ÷ capacity in all 83
  months.
- **Pull delay vs. detection latency:** first_seen.csv records Census October as first seen on
  Dec 22, 2026, the date of our pull, while Census likely published it in early December.
  Most of that gap is our own pull delay, not the source's. A scheduled run (planned:
  GitHub Actions) would cut it to about a day; the report should separate "source
  published" from "we picked it up".

## Census concordance: product codes (HS) -> industries (NAICS)

- **Source:** Census "Concordance files for Data Users", one zip per year
  (https://www.census.gov/foreign-trade/schedules/b/{year}/sbsdf.zip). The 2026 zip has
  iconcord.txt (20,393 import codes) and econcord.txt (9,779 export codes), plus layout
  files. Its own readme names the files IMP-CODE.TXT / EXP-CODE.TXT, which is out of date.
- **Format:** fixed-width text; positions come from imp-stru.txt / exp-stru.txt
  (e.g. NAICS = characters 266-271). The adapter reads them from the layout each run.
- **Our products (2026 file):**

  | Product | Imports | Exports | In the Fed's industry (3344)? |
  |---|---|---|---|
  | Processors, memory, amplifiers, other ICs | 334413 | 334413 | Yes |
  | Chipmaking equipment (848620) | 333242 machinery | 333242 | No |
  | Rare gases (280429) | 325120 industrial gases | 325120 | No |
  | Polysilicon (280461) | 331410 nonferrous metal refining | 331410 | No |
  | Doped wafers (381800) | 334413 semiconductors | **325998 other chemicals** | Imports only |

- No product is split across industries within a direction (the 90% rule isn't needed).
- 274 of 30,172 codes (none of ours) have broad industry codes such as "1121XX" (live
  animals): Census's placeholder for a broader category. Reported as a warning.
- Decisions on doped wafers and on split products: see docs/decision_log.md.

## Join 1: trade + industry + Fed capacity (Dec 24, 2026)

- 308,402 rows in and out; trade total unchanged ($1,240,704,499,864); every row found its
  industry; the Fed applies to 206,886 rows (chips, and doped-wafer imports) and covers all
  82 trade months (Jan 2020 to Oct 2026; the Fed's November has no trade month yet).
- Example: memory chip imports from Taiwan, Sep 2026: $238M, industry 334413, chip-industry
  utilization 79.3%.
- Caveat: the 2026 concordance is used for every month back to 2020. Product codes are
  occasionally reassigned between years; ours map to the same industries in the 2026 file,
  and revision tracking on the concordance would show a change.
- 1,563 concordance codes outside our products point to more than one industry; the join
  only checks the codes it uses.

## SEC onboarded with its approved rules (Dec 24, 2026)

- 3 metrics (inventory, revenue, cost of goods sold) x 6 companies = 18 quarterly series,
  498 rows, from 25 downloaded labels (4 mapped, 21 ignored).
- Checked against Micron's own announcement of Dec 17, 2026: revenue $63.61B (fiscal Q1
  2027 = calendar 2026Q4), $54.23B for the prior quarter and $13.64B a year earlier, all
  matching. The $54.23B quarter is CALCULATED (full year minus 9 months), so the check also
  confirms the Q4 method. Gross margin from our revenue and cost of goods is about 87%,
  matching Micron's.
- The inventory parts (raw materials + work in process + finished goods) add up exactly to
  InventoryNet for Micron, Intel, ADI and MACOM, but fall 15-19% short for KLA and ~35%
  short for Applied Materials, which report another kind of inventory (mainly spare parts)
  under company-specific labels we don't download. Another reason InventoryNet, the only
  complete total, is the inventory label.

## Join 2: company filings + market trade (Dec 24, 2026)

- 498 SEC rows become 166 company-quarters (6 companies); every company found its product;
  company totals unchanged; quarterly trade equals the sum of its months (imports $314.9B,
  exports $423.4B over 27 complete quarters). 2019Q4 (before the trade data starts) and
  2026Q4 (October only so far) are flagged and left empty.
- What the trade columns mean: the U.S. imports and exports of the product a company makes
  or supplies, from every company. Census doesn't say whose chips cross the border, so this
  is the company's MARKET, not its own shipments. Micron, for example, makes much of its
  DRAM abroad, so its own imports are part of the memory-chip number, alongside Samsung's,
  SK Hynix's and others'. A chipmaker using this would join its own shipment data here (see
  the README, "Extending this to in-house data").
- First look, read straight off the joined table (not an analysis yet): U.S. memory-chip
  imports rose from $0.47B in 2025Q3 to $3.39B in 2026Q3 (about 7x), while Micron's
  inventory went from $8.4B to $10.4B. These are DOLLARS: memory prices rose sharply in the
  same period (Micron's own revenue grew about 5x), so this is not necessarily 7x more chips.
  Census also reports weights, which could separate price from volume; that belongs in the
  KPI step.

## First KPI values (12 months to Oct 2026; computed Dec 28, 2026)

Read off data/kpis/kpi_summary.md; not yet an analysis, and the latest month can still be
revised by Census (revision tracking will show it).
- No product has one supplier above 51% (rare gases: Canada 50.8%); finished chips are
  spread across Taiwan, Korea and Malaysia.
- The U.S. imports more memory than it exports (68.6% import dependence); it exports more
  polysilicon and rare gases than it imports.
- Chip-industry utilization 80.0% in Nov 2026, +0.7 points vs a year ago.
- October warnings include near-zero imports of polysilicon from Malaysia (49% share before)
  and of rare gases from Qatar (26%), both Medium risk; a single month at zero can also be a
  late or revised Census figure, which is why the backtest and revision tracking matter.
- Days of inventory (each company's latest quarter): KLA 236, MACOM 152, ADI 141, Intel 126,
  Applied Materials 122, Micron 118 (down from 124 a year earlier).

## Rare gases (280429) are mostly helium, not neon (found Dec 30, 2026)

- HS 2804.29 is "rare gases other than argon". The U.S. tariff schedule splits it into
  helium (2804.29.0010) and other rare gases (2804.29.0050), so it includes neon, krypton
  and xenon but also helium.
- In dollars it is mostly helium: the top suppliers (12 months to Feb 2022) are Qatar 33%,
  Canada 23%, Germany 13%, Ukraine 10%, Russia 9%; Qatar and Algeria are helium exporters.
- Our label said "neon, krypton, xenon": wrong. Renamed to "Rare gases except argon
  (mostly helium; includes neon)". The chokepoint "Canada 50.8%, Medium" is mostly helium.
- Ukraine ships neon, not helium, so its row is close to neon on its own. Separating neon
  everywhere would need the 10-digit codes (not pulled; optional).
- 43% of this code moves by truck, rail or pipeline (Canada), so its air + vessel shipping
  weight misses much of the volume.

## What volume data the trade pull has (checked Dec 30, 2026)

- We pull shipping **weight** by air and by vessel (kg), not by truck, rail or pipeline.
  Air + vessel cover 87-99% of the value of the chip codes, equipment, polysilicon and
  wafers, but only 57% of rare gases.
- Weight is a rough stand-in for units: a kilo of chips can be a few expensive processors
  or many cheap ones.
- Census also offers **quantity** in each product's own unit (GEN_QY1_MO for imports,
  QTY_1_MO for exports). We don't pull it yet, and it is not yet checked whether it is
  available and in one unit at our 6-digit level.

