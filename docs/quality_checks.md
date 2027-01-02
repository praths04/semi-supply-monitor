# Data quality checks

Every pipeline run checks the data before anything is written. If any check **fails**, the
clean table is not written, so a bad pull can never reach the report. Each run's results
are saved to `data/clean/<source>_checks_report.md` (readable) and
`data/clean/<source>_checks.json` (for programs).

Most checks are **universal**: the code (`src/checks.py`) is the same for any source, and
the source's config file (`sources/<source>.yaml`) says which columns and rules to use. A
few are **specific** to how Census publishes data and live in the Census adapter
(`src/adapters/census.py`). Each config lists the checks that run for that source.

## The checks

| Check | What it asks | How it works | Fails when | Universal? |
|---|---|---|---|---|
| `no_duplicate_records` | Is every record in the data only once? | Looks for repeated combinations of the key columns (flow, product, country, month, origin) | Any record appears twice | Universal (config gives the key) |
| `countries_add_up_to_total` | Do the individual countries add up to the official total? | For each flow × product × month × origin, sums the country rows and compares them with Census's own total row | The sum differs by more than $0, or a total row is missing | Universal for any source that publishes its own totals (config gives the columns) |
| `complete_coverage` | Is anything missing? | Counts the months for every flow × product combination, from the first month to the latest, and checks every product in the config is there | A month, a product or a flow is missing | Universal (config gives the expected products) |
| `missing_months_filled` | Were gaps filled correctly? | A country with no row in a month traded nothing, so it gets a zero row marked `is_filled` | Reports the count; never fails | Universal; the config says whether gaps mean zero (trade) or stay empty (company filings) |
| `transport_split_consistent` | Do the transport numbers make sense? | Checks total − air − vessel is never negative (the remainder is truck, rail, mail, etc.) | Air + vessel is more than the total (warns) | Census only |
| `labels_match_census` | Do our row labels agree with Census's? | We label rows (country / total / region / trade bloc) from their codes; Census labels them DET (country or total) or CGP (group). The two must agree | Any row disagrees | Census only |
| `origins_add_up` | Does the export split add up? | For every export product-month: made in the U.S. + re-exported = all origins | Any product-month doesn't add up | Census exports only |
| `no_missing_values` | Are required numbers ever empty? | Counts empty values in the columns the config lists as required | Any required value is empty | Universal (config lists the columns) |
| `values_in_range` | Are any values impossible? | Checks each value against the config's allowed range, e.g. utilization between 0% and 100% | Any value outside its range | Universal (config gives the ranges) |
| `utilization_matches_ratio` | Do the three Fed series agree? | Utilization is defined as production ÷ capacity × 100, so it's recalculated from the other two every month | A gap of more than 0.1 percentage points | Fed only |

### Which checks each source runs

| Check | Census trade | Fed capacity |
|---|---|---|
| no_duplicate_records | ✓ | ✓ |
| countries_add_up_to_total | ✓ | (no totals published) |
| complete_coverage | ✓ | ✓ |
| missing_months_filled | ✓ (gaps = zero trade) | (gaps stay empty) |
| no_missing_values | | ✓ |
| values_in_range | | ✓ |
| labels_match_census, origins_add_up, transport_split_consistent | ✓ | |
| utilization_matches_ratio | | ✓ |

## Revision tracking (`src/compare_snapshots.py`)

Every pull re-downloads the full history and is saved as a dated snapshot. Comparing an
older snapshot with a newer one puts every record in one class:

| Class | Meaning | Is it a problem? |
|---|---|---|
| unchanged | Same values in both pulls | No |
| revised | Census changed a value in an already published month | No, but it is reported: a past number the report used has changed |
| new_record | Census added a record to an already published month | No, reported like a revision |
| new_month | Records for a month Census just published | No, this is normal |
| removed | A record in the older pull is missing from the newer one | Warning: Census rarely deletes, so check the newer pull for data loss |

Only like is compared with like: when an older pull lacks a column or split the newer one
has (e.g. the export origin split), the extra detail is left out instead of being counted
as revisions.

The same script records **when each month first appeared** in our pulls
(`data/revisions/<source>/first_seen.csv`). This is the basis for data freshness and detection
latency.

**First result (Nov 2026):** three pulls from Nov 22-24 compared; 106,870 of 106,870 records
identical, as expected with no Census release in between. This also confirmed that exports
pulled before the origin split equal the new "all origins" rows exactly.

## Unit tests

Universal checks: `tests/test_checks.py`. Census adapter and the full cleaning step:
`tests/test_census_adapter.py`. Shared tiny tables: `tests/helpers.py`.

The checks above run on the real data. The unit tests check the **checks themselves**: each
one builds a tiny made-up table where the right answer is known, often broken on purpose,
and confirms the check catches it. Run them with `python -m pytest tests/`.

| Test | What it proves |
|---|---|
| Labels: countries, totals, regions, blocs | Row codes are labeled correctly |
| Labels compared with Census's own label | The label check passes when labels agree and fails when one is changed |
| Reconciliation passes when countries add up | No false alarms |
| Reconciliation fails when a value is wrong | A changed number is caught, and the right month is reported |
| Reconciliation fails when the total row is missing | A missing official total is caught |
| Duplicates are caught | A repeated record is caught |
| Completeness catches a missing product | A product with no data is caught |
| Completeness catches a missing month | A gap between months is caught |
| Missing months filled with zero and marked | Gaps get zeros, filled rows are marked, real rows are untouched |
| Gaps left empty when the config says so | For sources like company filings, a missing period is not turned into zero |
| Clean keeps only countries and adds the lookup | Totals, regions and blocs are removed; product names and companies are added; results follow the config's check order |
| Imports with an empty origin still reconcile | The empty-origin bug (found Nov 2026) can't come back |
| Origin check catches a broken split | A U.S.-made number that doesn't add up is caught |

### Fed tests (`tests/test_fed_adapter.py`)

The FRED API is replaced by a fake in these tests, so they need no network or key.

| Test | What it proves |
|---|---|
| Consistent pull passes every check | No false alarms on good data |
| Utilization that doesn't match production ÷ capacity fails | An inconsistent series is caught |
| Impossible utilization fails the range check | A value above 100% is caught even when the three series agree |
| Missing value fails and is not filled with zero | FRED's missing marker is caught, and never turned into a 0 |
| Missing series fails completeness | A series that didn't download is caught |
| FRED response is parsed, including the missing marker | Dates become months; "." becomes empty |
| Gaps are never zero-filled for the Fed | No rows are invented for a monthly index |

### Revision tests (`tests/test_compare_snapshots.py`)

| Test | What it proves |
|---|---|
| Identical pulls are all unchanged | No false alarms |
| Changed value is a revision with the right change | A changed number is caught, with the correct dollar change |
| Newly published month is not a revision | New months are reported as new, not as revisions |
| Late addition to a published month is a revision | A record that appears later in an old month is caught |
| Disappearing record is flagged | Data loss produces a warning |
| Pull without origin compares with pull that has it | Our own change to the pull does not create false revisions |

### SEC download tests (`tests/test_sec_adapter.py`)

The SEC is replaced by a fake shaped like the real responses, so no network is needed.

| Test | What it proves |
|---|---|
| Tickers resolve to SEC IDs | Each ticker maps to the right company ID |
| Wrong company behind a ticker stops the pull | A ticker that now belongs to a different company is caught |
| Unknown ticker stops the pull | |
| Keeps only candidate labels, in dollars, since the start date | Per-share values, unrelated labels and old periods are dropped |
| Both labels kept when a company switches labels | Nothing is lost when a company renames a number mid-history |
| Period start kept for flows, empty for balances | Revenue (a 3-month flow) vs inventory (a point in time) stay distinguishable |
| Fetch builds one table and spaces out requests | One request per company plus the ticker list |

### SEC quarters tests (`tests/test_sec_quarters.py`)

A made-up company with a September–August fiscal year (like Micron's), where every right
answer is known. Rules come from a test-only draft (`tests/sec_draft_rules.py`), not the
approved config.

| Test | What it proves |
|---|---|
| Fiscal quarters land in calendar quarters by their middle | Sep–Nov → Q4, Dec–Feb → Q1, and so on |
| Q4 is full year minus 9 months, marked calculated | No separate Q4 filing is needed |
| Repeated figure keeps the latest value and the first-filed date | Repeats in later filings don't create duplicates |
| Correction uses the latest value and is flagged | Like Micron's Sep 2020 inventory |
| Inventory is paired with its quarter's revenue | Matched by the same end date |
| Inventory without a matching period falls back to 45 days | |
| First label wins; agreeing labels pass / disagreeing labels fail | The label order and the 0.5% agreement rule |
| New label is a warning; ignored labels are not | |
| Quarters must add up to the 9-month figure | Catches a wrong quarter being picked |
| Full clean runs every check | |
| A company still reporting is not "missing" | Not filed yet ≠ a gap |
| Q4 across two labels: calculated when they agree in at least 2 periods, empty + review with less evidence, empty + failed check when they disagree | Like ADI in fiscal 2020 |

**Trial on real filings (Nov 2026, draft rules):** 492 company-quarter values; every check
passes except an expected warning (14 labels not yet sorted into "metric" or "ignore").
82 of 82 nine-month figures equal their three quarters; ADI's 2020Q3 cost of goods sold
($503M) was calculated across its two labels after they agreed in 5 of 5 overlapping periods.

Quarterly periods are covered in `tests/test_checks.py` (completeness and gap filling with
quarters).

### Concordance tests (`tests/test_concordance.py`)

Tiny zips in Census's real format (fixed-width lines plus a layout file), and one test on
the real 2026 file when it has been downloaded (skipped otherwise, e.g. on GitHub).

| Test | What it proves |
|---|---|
| Layout file is read, including single positions | "266-271 NAICS" and "261 USDA" both understood |
| Fields follow the layout even when Census moves them | Industry codes are still read right if a field shifts |
| Missing field in layout stops the pull | No silent garbage |
| Unexpected file names stop the pull | The zip's contents changing is caught |
| Good table passes every check | No false alarms |
| Missing product fails | One of our 8 products missing from a direction is caught |
| Product split across industries warns | The trigger for the 90% rule |
| Invalid industry code: fail for ours, warn for others | e.g. Census's broad "1121XX" codes for live animals |
| Falls back to last year's file and says so; stops if neither exists | |
| Revision tracking flags an industry change | e.g. equipment moving from 333242 to another industry |
| Real 2026 mapping for our products | Chips → 334413, equipment → 333242, gases → 325120, polysilicon → 331410, doped wafers → 334413 (imports) / 325998 (exports) |

### Profiler tests (`tests/test_profiler.py`)

The profiler builds the only description of a source's data the onboarding assistant sees.

| Test | What it proves |
|---|---|
| **No data value appears in the profile** | The privacy guarantee: distinctive text and numbers never leak |
| Only marked field-name columns show their entries | SEC's `tag` labels shown; everything else hidden |
| Shapes replace every letter and digit | "5830" → 9999, "2026-10" → 9999-99 |
| Dates are recognised from their shape | 9999-99 → YYYY-MM |
| Numbers are described without their values | Whole/negative/zero share only; no min, max or examples |
| Long text is described as free text | Descriptions get no shapes |
| Candidate keys are the smallest unique combinations | |
| Field-name columns aren't free text and can be part of a key | Found on real SEC data |
| Columns added by the pipeline aren't profiled | `pulled_at` |
| Blank entries show as blank | |

### Proposer tests (`tests/test_assistant.py`)

The proposer sends a source's profile to Claude and gets back proposed data rules. These
tests use a fake Claude, so they make no API call and cost nothing.

| Test | What it proves |
|---|---|
| **The request never contains data values** | The privacy guarantee holds for what is actually sent, not just the profile |
| **The request ignores our hand-written rules** (all 4 sources) | Deleting every rule from a config doesn't change the request, so the answer key never reaches Claude |
| Claude sees every check for every source | The same full list each time, not the few written for that source (keeps the grade honest) |
| Every check in the code has a description | A new check can't be added without telling Claude what it does |
| A sound proposal has no problems | |
| A made-up column is flagged | Caught by Python before a person sees it |
| A check from another source is flagged | e.g. an SEC check proposed for Fed data |
| Field names must exist in the profile | |
| An unfinished answer is thrown out | Claude stopped early (ran out of room, or refused) |
| Cost uses the price per million tokens | |
| A full run saves the audit file and writes no config | Exactly what was sent and received is on record |

### Review step tests (`tests/test_approve.py`)

A person reviews Claude's proposal rule by rule. These tests use scripted answers and a tiny
Fed-like table; no call to Claude is made.

| Test | What it proves |
|---|---|
| **Approving everything never touches the answer key** | Rules for Census / Fed / concordance go to a separate file; our hand-written configs are unchanged |
| An edit needs a valid value and a reason | A mistyped range is refused; Claude's original value is kept on record |
| A needed rule can't be rejected; a rejection needs a reason | e.g. the key must be edited, not removed |
| Cancel writes nothing | No rules file, no review record, no decision log entry |
| A source with no rules gets them written into its config | The SEC case: access settings kept, each rule marked "AI-proposed, approved by reviewer" |
| Range evidence shows the actual spread by label | e.g. utilization 76 to 92, so the reviewer can add the 0-100 cap |
| Key evidence counts duplicates | |
| **The review never calls Claude** | Evidence stays with the person |
| A labelled profile shows label names but no values | The Fed's metric names are shown; its numbers are not |
| A mistyped answer at the end asks again | Found on the first real review: typing `a` at the save prompt re-ran the trial silently |
| Key evidence names a column the key doesn't need | Fed: "metric isn't needed: series_id + month is already unique" |
| A check that can't run is reported and the others still run | |

### Grading tests (`tests/test_grade.py`)

The grading scores Claude's proposals against our hand-written rules. These tests use
made-up proposals whose grade is known.

| Test | What it proves |
|---|---|
| Same columns in another order match | Order doesn't matter for a key |
| A key with an unneeded column is close | The Fed run of Dec 23 (series_id + month + metric) |
| A key missing a column is a miss | e.g. a Census key without flow |
| **A rule our config lacks is "beyond", not wrong** | Our answer key isn't perfect; a person judges these |
| **Ranges are compared by what they allow, not how they are written** | "Utilization 0-100, nothing negative anywhere" = ours |
| Ranges that let through what ours forbids are a miss | The raw-data run of Dec 22: no utilization cap |
| Stricter ranges are close | |
| Checks report picked, missed and added | |
| A check that can't run for the source is a miss | Census run added a concordance check |
| **A rule whose check fails on the real data becomes a miss** | Census: "every country every month" looks close but fails |
| **The answer key is frozen and ignores config changes** | Census got two adopted rules; the exam didn't change |
| Value columns with the main measure are close | |
| A reference table has no date column | The concordance |
| **The report never gives half points** | Close is reported separately |
| Older runs get their profile stage from what was sent | Raw vs labelled runs are compared fairly |

### Join tests (`tests/test_join.py`)

Joins keep every row of the base table and only add columns. These tests use tiny made-up
tables with the real join config (`joins/trade_capacity.yaml`).

| Test | What it proves |
|---|---|
| Every row gets its industry, and the Fed only where it applies | Chips get the Fed's numbers; equipment and chemicals don't |
| Doped wafers get the Fed's numbers when imported, not when exported | The per-direction mapping (decision of Dec 22) |
| **A product with two industries stops the join** | Otherwise its rows would be duplicated |
| A split in a product we don't trade doesn't matter | 1,563 real concordance codes point to two industries; none are ours |
| A product missing from the concordance stops the join | |
| A missing Fed month fails only where the Fed applies | |
| **Rows and totals checks catch a join that multiplies rows** | The safety net works even if the first guard were removed |
| A failed check writes no joined table | |

### Join checks (run on every join)

| Check | What it catches |
|---|---|
| one_value_per_match | A lookup with two answers for one match (would multiply rows) |
| every_row_matched | A product with no industry |
| covers_periods | A month where the Fed applies but has no numbers |
| rows_unchanged | Rows gained or lost by the join |
| totals_unchanged | Trade dollars (or company figures) changed by the join |
| quarters_add_up_to_months | Quarterly trade doesn't equal the sum of its months |
| incomplete_quarters_left_empty | Lists quarters without all 3 months (flagged, never filled) |

### SEC onboarding tests (`tests/test_sec_rounds.py`)

SEC is onboarded in two rounds: round 1 maps labels to metrics, round 2 reviews the other
rules on the quarters built with those labels. Made-up filings, scripted answers, no call
to Claude.

| Test | What it proves |
|---|---|
| SEC starts in the labels round and moves on once labels are approved | Round 2 profiles the quarters table, not the raw filings |
| The label request asks only for the mapping and sends no values | Field names and the metrics wanted; no numbers or dates |
| Label problems are found before the review | Unknown, placed twice, neither mapped nor ignored, a metric with no labels |
| Approving the labels writes them into the config | Each marked "AI-proposed, approved by reviewer"; access settings kept |
| **The evidence shows agreement and companies with no data** | "MU reported both labels for 1 period: they agree"; "NO DATA for ADI, ..." |
| **Two labels that disagree fail the trial run** | labels_agree catches it before anything is saved |
| An edited metric needs known labels and a reason | |
| Cancel writes nothing | |
| Round two reviews the rules on the quarters built with the approved labels | Round 1 is kept; span each_series comes from the person's setting |
| (setup) The tests use the SEC config as it was before onboarding | Found Dec 24: once the real rules were approved, tests that read the live config broke |

### Company join tests (`tests/test_join_quarters.py`)

The second join: one row per company-quarter, next to its product's market trade flows
added up from months. Tiny made-up tables with the real config (`joins/company_market.yaml`).

| Test | What it proves |
|---|---|
| One row per company-quarter, a column per metric | 3 metric rows become 1 row |
| **Months are added up into quarters, counting only "all" origins** | Exports aren't double-counted (U.S.-made + re-exported rows are left out) |
| Fed utilization is the average of the three months, where it applies | None for equipment |
| Companies sharing a product get the same market | Applied Materials and KLA |
| **A quarter with fewer than three months is flagged and left empty** | One month never passes for a quarter |
| A company without a product stops the join | |
| A metric reported twice for one quarter stops the join | |
| Totals and quarter sums are checked | |
| The company-to-product lookup matches the one used to label trade | The two copies can't drift apart |

### Join proposer tests (`tests/test_join_assistant.py`)

Claude proposes a join; Python runs it and compares the resulting table with our
hand-written join's table. Tiny made-up tables, a fake Claude, no API call.

| Test | What it proves |
|---|---|
| **The request has the goal but no values and no answer key** | Names that exist only in our joins are never sent |
| A perfect proposal produces our table | The grader's "match" |
| **Matching the industry on the product alone is caught by the checks** | The doped-wafers trap |
| Forgetting the "all origins" filter gives different numbers | Exports double-counted: a miss |
| The same values under another name are close | |
| Extra columns are close | |
| A missing Fed condition puts numbers where they don't apply | A miss |
| A join that can't run is a miss | |
| A recipe that can't be read is a miss | Not YAML, no base, or a table not offered for this join |
| The answer format is small | The first, detailed format was refused by the API as too large (Dec 27) |
| The quarter column can have another name on each side | Found on the first real exam: like SQL ON s.calendar_quarter = t.quarter |
| Totals can name the column the metrics came from | totals [value] = inventory + revenue + cogs |
| Dropping a descriptive base column is close | role left out; every number the same |
| The answer key is frozen | docs/join_answer_key.json, Dec 27 |
| A proposal is saved with what was sent and its cost | |

### KPI tests (`tests/test_kpis.py`)

The KPIs in kpis/kpis.yaml, on tiny made-up tables where every answer is known.

| Test | What it proves |
|---|---|
| Concentration is the top country's share over 12 months | 60 of 100 from Taiwan -> 60%, next Korea 40% |
| No concentration until there are 12 months | |
| **Only "all" origins and country rows are counted** | No double-counted exports, no regional totals |
| Days of inventory = inventory / cost of goods x 91 | Micron 2026Q3: 131.4 days |
| Utilization change is against the same month a year earlier | |
| A warning needs three kinds of signal to agree | A collapse in dollars, kilos and share warns; the same dollars with steady kilos (2 kinds) don't |
| A warning says which kinds agreed and why | Kinds listed, with each number vs its 12-month level |
| A kind from the 2 months before still counts | Kilos falling 2 months before the dollars count toward the 3 |
| Moderate drops under the threshold don't warn | 50% below normal is under 60% |
| Weight and price need enough air and vessel | Half the value by air or ship: weight can't count |
| Tiny countries don't trigger warnings | Under 5% share |
| Risk tiers | High / Medium / Low, by the rules in the config |
| **A collapse can't lower a country's own risk tier** | Found on real data: Qatar, rare gases |

### Backtest tests (`tests/test_backtest.py`)

| Test | What it proves |
|---|---|
| The live warnings are the backtest's chosen row | The report's warnings equal the backtest's "3 kinds at 60%" exactly (also checked on the real data: 665 identical). Before the switch, the backtest's dollar rules also reproduced the old Rules A/B: all 1,030 identical |
| Dollar shock fires on a drop, surge on a jump | Flat data fires nothing |
| Weight shock fires when kilos fall but dollars don't | |
| Price jump fires when each kilo costs much more | Same dollars, half the kilos |
| Share drop fires when others grow and this country doesn't | |
| Weight rules skip pairs without enough air and vessel | Under 80% of value by air + vessel: no weight rules |
| A country under the minimum share is not watched | The 5% blind spot |
| Two rules of the same kind count as one kind | Rule A + Rule B is one signal (dollars), not two |
| Agreement counts kinds from the 2 months before | Weight in April + dollars in June = 2 kinds in June |
| A drop in the start month is caught with lag zero | |
| The threshold decides whether a moderate drop is caught | 40% below: caught at 30%, not at 50% or 70% |
| Warnings outside the catch window do not count | The month before the start; 4 months after |
| A warning on a control event is a false alarm, not a catch | |
| An event is caught if any of its products is | |
| Alerts a month count months with no warnings | |
| Import change explains a miss | |
| The real events file is complete | 8 events (1 control), each with sources and an expectation; 7 rules |
| The backtest does not change the live settings | |

### SEC coverage tests (`tests/test_sec_coverage.py`)

| Test | What it proves |
|---|---|
| Passes when every series starts on time | All 6 companies x 3 metrics from 2020 Q1 (true on the real data: 18 of 18) |
| Warns about a late start and a missing series | complete_coverage counts each series from its own first quarter, so it can't see these |

### Monthly report tests (`tests/test_report.py`)

| Test | What it proves |
|---|---|
| Every story in the templates fills without errors | A typo in reports/templates.yaml fails the tests, not the report |
| The story is chosen in order | stopped, then surge, then fewer kilos at higher prices, then falling |
| The demand-boom rule needs all three conditions | A surge, share at least its 12-month level, dollars above a year earlier |
| The demand-boom label stays off while not live | It failed its backtest (Jan 2, 2027), so the report keeps saying "surge" |
| A stop gets the zero sentence with backup suppliers | "Imports stopped in December: $0 ...", with the next suppliers named |
| Country names read naturally | "South Korea", "the Netherlands" |
| Streaks count consecutive months | The "Month N" badge |
| New and cleared compare with last month | |
| Verification status rules | Hidden while steady; back if more kinds agree, or if it cleared and fired again |
| A verified warning moves to the Verified tab | |
| A verified warning that got worse comes back with a note | |
| Lumpy suppliers get a note; a steady supplier doesn't | 6+ of the last 24 months with no imports (months before the data starts don't count: a bug the test found) |
| Every warning has 24 months of chart data | |
| Market shares and top suppliers | |
| Freshness splits the latency | Days waiting for Census, days ours |
| First pulled reads the snapshots | A month already in our very first pull shows "not recorded"; Finder's hidden .DS_Store file is skipped (it crashed the first run on a Mac, Dec 31) |
| Revisions since the previous pull are listed | "Fed capacity: 3 values in 2 earlier months"; a source never compared says so |
| An old comparison is not shown as the latest | If the newest pull hasn't been compared, no stale revisions are shown |
| The report says which sources were not refreshed | From data/run_notes.json; no file means nothing to say |
| The page carries every warning and escapes text | Text from the data can't break out of the page's script |

### Pipeline and website tests (`tests/test_run_all.py`)

| Test | What it proves |
|---|---|
| The plan runs every source, then joins, KPIs and report, in order | Sources without a health check (concordance) skip that step |
| Report only rebuilds just the report | For edits to verified.yaml |
| A newer published month counts as new; nothing new when we have the latest; no data yet counts as new | The daily check |
| Main stops quietly when nothing is new | Nothing runs, nothing is published |
| All steps run in order when each succeeds | |
| A failed step stops the run | Nothing after it runs, nothing is published |
| A first pull with nothing to compare carries on | |
| A new change to review stops before the report; an old open review doesn't stop a new run | Human review stays in the loop without blocking forever |
| New warnings make an issue and old ones don't | |
| A review issue says how to review | |
| The site keeps past months and links the latest | The archive grows month by month; links to the decision log |
| The report links to the decision files | |
| The workflow uses only secrets named in .env.example | No stray or misspelled secret names |

The whole test suite also passes on a fresh copy without the data folder, as GitHub's
computers have it (checked Jan 1, 2027).

### SEC fallback tests (in `tests/test_run_all.py`)

| Test | What it proves |
|---|---|
| A blocked SEC pull keeps the last clean data and carries on | SEC's other steps are skipped; the note records the step and the last pull date |
| No fallback without a last clean table | A first-ever SEC failure still stops the run |
| A failed clean still stops the run | Bad data is never waved through |
| Only SEC may fall back | Census and Fed failures must stop the run |

### Verification tests (`tests/test_verify_from_issue.py`)

| Test | What it proves |
|---|---|
| The form is read field by field | GitHub's issue-form layout is parsed correctly |
| A collaborator's check is recorded with their login and date | The file's guidance comments are kept |
| A second check is added after the first | |
| A stranger cannot hide a warning | Only owner, members and collaborators are accepted |
| Bad or missing fields are explained, not recorded | |
| Text in the note cannot break the file | Quotes, colons and fake YAML in a note stay inside the note |
| The verify workflow rebuilds with an option the pipeline has | The two workflows agree |
| The form fields match what the script reads | Renaming a field in the form fails the tests |

### Question server tests (`tests/test_mcp_server.py`)

| Test | What it proves |
|---|---|
| Every answer says where its numbers come from | Data month, Census release and pull date on every answer |
| Latest warnings lists the shown cards | Verified ones are counted, not listed; cleared ones named |
| A warning is found by any part of its name or code | "memory" / "malay", an HS6 code, and verified cards too |
| No match or several matches lists the choices | Claude gets the options instead of a guess |
| Series gives the card's 24 months | The same numbers as the chart |
| Series leaves out kilos where the weight rules don't apply | Under 80% air + vessel coverage, with the reason |
| Series only covers pairs in this month's report | Nothing beyond what the public report shows |
| Explain rule knows the seven rules and the KPIs | And its rule list matches src/kpis.py, so they can't drift apart |
| Search decisions is newest first and capped | 5 entries, 1,500 characters each |
| No report yet gives a plain message | Instead of a crash |
| The server is read-only | No file changes after every tool runs; no write, network or subprocess code in the module |
| Every tool call is logged | |
| The MCP server offers six read-only tools | Over the real MCP library; the tests-only file argument is hidden from Claude |

### Review tool tests (`tests/test_review_changes.py`)

Each test builds two fake pulls in a temporary folder; the real project is never touched.

| Test | What it proves |
|---|---|
| Same factor every month is described as a re-scale | The pattern hint is right, and says "you decide" |
| No change is described as a reworded label | |
| Uneven change is flagged for investigation | |
| Accepting a re-scale updates only that line and closes | Exactly one config line changes; other series untouched; decision logged |
| Investigate writes evidence and keeps the review open | CSV of every shared month, links to past versions; config untouched |
| Skip changes nothing and keeps it open | |
| Definition change needs a note | Can't accept "what it measures changed" without saying what |
| Same change seen again is not added twice | Repeated pulls don't pile up duplicate reviews |
| First ever pull has nothing to compare | Says so instead of failing |

### Concordance checks (run on every pull)

| Check | What it asks | Fails when |
|---|---|---|
| `industry_codes_valid` | Does every code have a 6-digit industry code? | One of **our** products has an invalid code (others only warn) |
| `our_products_present` | Are all 8 products in both the import and export lists? | Any is missing |
| `one_industry_per_product` | Do all 10-digit codes under one of our products point to the same industry? | Warns if not: the 90% rule then applies |

## Restructuring check (Phase 2, Nov 2026)

When the code was split into config + universal checks + adapter, the new code was run on
the same snapshot as the old code. Result: all 303,750 clean rows identical cell by cell,
every check with the same result, and the same revision comparison (106,870 unchanged).

## Issues these checks have caught

| Date | Check | What happened | Fix |
|---|---|---|---|
| Nov 2026 | `countries_add_up_to_total` | 648 import groups failed: imports have no origin split, and pandas drops rows with an empty grouping value, so their countries vanished from the sum | Imports labeled origin "all"; regression test added |
| Nov 2026 | `labels_match_census` | 2,590 rows disagreed: Census labels the overall total DET, and our rule assumed it was a group | Rule corrected; no data was affected |
| 2026-12-24 | Unit tests + first real SEC clean | Once SEC's rules were approved, 9 tests that read the live config broke; and the first clean passed all 8 checks but couldn't write the table (parquet can't store the checks' working notes) | Tests now use the config as it was before onboarding; clean drops the working notes before writing; a test writes a clean SEC table |
| 2026-12-27 | Join proposer, first real exam | All 3 company_market proposals graded miss, but the causes were ours: the join engine assumed a quarter column has the same name on both sides; totals couldn't name the column SEC's metrics came from; the grader treated a dropped descriptive column as a miss, stricter than the agreed rule | Engine and grader fixed, tests added; the SAME 6 proposals re-graded (no new calls): all close |
| 2027-01-02 | Backtest label check | The planned "possible demand boom" label would have relabeled Ukraine neon (May 2022), a real disruption, as demand | Label kept off, as agreed before the test; the check stays in docs/backtest.md |
