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
