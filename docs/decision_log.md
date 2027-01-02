# Decision log

Every decision a person made about something the pipeline couldn't judge on its own.
Entries are appended by src/review_changes.py, or added by hand for decisions made outside
the tool (marked "made in discussion"). Entries are never edited.

## 2026-12-21: concordance / doped wafers (381800) industry mapping (made in discussion)

- Situation: Census's official concordance maps doped wafers to industry 334413
  (semiconductors) for imports, but to 325998 (other chemical products) for exports.
- Options considered: (1) use the official mapping as is; (2) treat exports as
  semiconductors too; (3) leave doped wafers out of the Fed comparison.
- Decision: 1. Use the official mapping as is. The Fed (NAICS 3344) comparison applies to
  imports, which carry the supply-risk KPIs (concentration, early-warning rules, value per
  kg, transport mix); exports only feed the two-way trade view.
- Why: the concordance is the answer key the AI's join proposals are checked against.
  Overriding it would weaken that check, could hide a future Census change, and could
  overstate semiconductor exports (the single export code also covers chemical compounds).

## 2026-12-21: concordance / products split across industries: the 90% rule (made in discussion)

- Situation: a 6-digit product can contain 10-digit codes that point to different
  industries.
- Decision: measure each industry's share of the product's trade value (from a 10-digit
  pull); assign the whole product to one industry only if it holds 90% or more, marked
  "assigned by majority (x%)". Below 90%, a person decides: assign to the majority anyway, or
  pull that product at 10-digit level from then on and split it.
- Status: not needed for the 2026 file (every product maps to one industry per direction);
  the one_industry_per_product check warns if that changes.

## 2026-11-29: onboarding assistant / what the AI may see (made in discussion)

- Decision: the assistant sees a metadata-only profile of a source (column names, types,
  % empty, distinct counts, shapes such as 9999-99), never data values. One exception:
  columns a person marks in the source's config as holding field names. For SEC this is
  the "tag" column (InventoryNet, CostOfRevenue, ...), because SEC stores its field names
  in a column; without them the assistant could not propose the label mapping.
- Also decided (Dec 2026): evidence for approval decisions (e.g. whether two labels agree)
  is computed in Python and shown only to the person, never sent to the AI.
- Enforced by: tests/test_profiler.py (the privacy test fails if any data value appears in
  the profile).

## 2026-12-22: onboarding assistant / how the proposer works (made in discussion)

- Model: Claude Sonnet 5.5 through Anthropic's official Python package; the answer must
  follow a fixed format, with a value, a reason and a confidence for every rule.
- Claude sees every check the pipeline has, for any source, described without naming a
  source. It has to work out which fit, instead of being handed the few written for this
  source, so the grade against our hand-written configs means more. Python flags a check
  that can't run for the source.
- The practice exam covers three sources with hand-written rules: Census, Fed and the
  concordance (a reference table with no dates, a different kind of data). SEC is the
  real job.
- Not proposed by the assistant: access settings, products, companies, Census row types
  and origin labels; a person decides those.
- Enforced by: tests/test_assistant.py.

## 2026-12-23: onboarding assistant / the review step (made in discussion)

- What the assistant profiles: the data after the adapter's prepare step, for sources
  where that step only adds labels from the source's setup (Fed: each series' metric name
  and units; Census: our row-type and origin labels; concordance: the 6-digit code). Those
  label columns are shown by name, like SEC's tag; every number stays hidden. They come
  from the "where to get it" setup a person does before onboarding, not from the answer
  key. SEC stays raw: its quarters can't be built until the label mapping is approved.
- Only a column marked labels_to_map (SEC's tag) is mapped to metrics; other label
  columns are just readable names.
- Approvals are recorded as "reviewer", never a name or email (the log is public).
- Approved rules for sources we wrote by hand (Census, Fed, concordance) go to a separate
  file in data/assistant_runs/, never into the answer-key configs. A source with no rules
  yet (SEC) gets them written into its config.
- Grading (step 4) uses Claude's original proposal, so the reviewer's fixes don't inflate
  its score.
- Enforced by: tests/test_approve.py.


## 2026-12-23: fed_capacity / data rules reviewed (onboarding assistant)

- Proposed by claude-sonnet-5-5 from a metadata-only profile; reviewed by reviewer.
- 9 approved, 0 edited, 0 rejected.
- Trial run: 5 of 5 checks passed.
- Saved to: data/assistant_runs/fed_capacity/approved_20261224T021929Z.yaml

## 2026-12-23: onboarding assistant / how proposals are graded (made in discussion)

- Each graded source (Census, Fed, concordance) is proposed 3 times, because Claude's
  answers vary a little between runs.
- Four results per rule: match, close, miss, and "beyond" (a rule our config doesn't have).
  Beyond is not counted as right or wrong: our answer key isn't perfect, so a person judges
  those.
- The score is matches out of graded rules. Close is reported separately, not as half a
  point, because any weight would be arbitrary.
- Claude's original proposals are graded, never the reviewed versions.
- Results: docs/assistant_eval.md (generated, public). Enforced by: tests/test_grade.py.

## 2026-12-23: onboarding assistant / practice exam follow-ups (made in discussion)

- Grading judges rules by their effect: ranges by what they allow for each group of rows;
  every proposal trial-run on the real data, and a rule that differs from ours and makes
  its check fail becomes a miss; a check that can't run for the source is a miss.
- The answer key is frozen in docs/answer_key.json (Dec 23, before any suggestion was
  adopted). The grader reads only that file; changing it is a logged decision.
- Adopted from the assistant's "beyond" suggestions, into sources/census_trade.yaml only:
  no trade value or weight can be negative; total, air and vessel values can never be empty.
  Real Census clean: all 9 checks pass.
- Concordance value_columns: graded as a miss, with a note that our answer key uses the
  setting for revision tracking (naics) while Claude was told it means numeric measures.
- The review now flags key columns that aren't needed (e.g. Fed: metric).

## 2026-12-24: joins / the first join, trade + capacity (made in discussion)

- Order: join Census and Fed now (both clean), then SEC, then join SEC in.
- The joined table keeps every Census row and adds columns: industry, and the Fed's
  utilization, production and capacity where the industry starts with 3344, flagged
  fed_applies. No totals yet; that is the KPI step.
- Checks against join mistakes on every run; nothing is written if one fails.
- Written by hand (joins/trade_capacity.yaml), so it can be the answer key when the
  onboarding assistant proposes this join. The SEC join will be its real job, approved by a
  person.
- Export totals must use origin == "all" (noted in the README).

## 2026-12-24: SEC / onboarding in two rounds, and the settings a person decides (made in discussion)

- Round 1: Claude sees the downloaded field names (no values) and proposes which mean
  inventory, revenue and cost of goods sold, in priority order, and which to ignore. The
  person reviews one metric at a time, with evidence from the real filings (who reports
  each label, which companies a metric covers, whether two labels agree where a company
  reported both), then a trial run of the label checks.
- Round 2: the usual review of the other rules, on the quarters built with the approved
  labels (including Q4 = full year minus the first 9 months, marked calculated).
- Decided by a person, not proposed: the metrics wanted; two labels agree within 0.5% (a
  starting point, to revisit with evidence from real filings); a Q4 across two labels needs
  at least 2 earlier quarters of agreement; a company's series counts from its own first
  quarter (completeness_span: each_series).
- frequency moved out of the SEC access settings: it is a rule, proposed in round 2.


## 2026-12-24: sec_filings round 1 (label mapping) / data rules reviewed (onboarding assistant)

- Proposed by claude-sonnet-5-5 from a metadata-only profile; reviewed by reviewer.
- 4 approved, 0 edited, 0 rejected.
- Trial run: 4 of 4 checks passed.
- Saved to: sources/sec_filings.yaml

## 2026-12-24: sec_filings / data rules reviewed (onboarding assistant)

- Proposed by claude-sonnet-5-5 from a metadata-only profile; reviewed by reviewer.
- 9 approved, 0 edited, 0 rejected.
- Trial run: 7 of 7 checks passed.
- Saved to: sources/sec_filings.yaml

## 2026-12-24: SEC / no_new_labels added to the approved checks (made in discussion)

- The assistant's round-2 proposal (approved) left out no_new_labels. Added by the reviewer:
  today every label is mapped or ignored, but if a company switches to a label we have never
  seen, this warning is how we find out, before that company's numbers silently drop out of
  the monthly report.

## 2026-12-24: joins / the order of work, and the company join (made in discussion)

- Order: (1) the company join, written by hand, becoming answer key #2; (2) the join
  proposer: Claude proposes joins from metadata and is graded on BOTH hand-written joins
  (a two-question exam instead of one); (3) KPIs and the monthly report. This keeps the
  original plan (the assistant helps with joins) and makes its test stronger.
- The company join: one row per company per calendar quarter; monthly trade added up into
  quarters, only for quarters with all 3 months; origin "all" only; imports and exports as
  separate columns; Fed utilization as the 3-month average where it applies.
- Company -> product: the existing lookup, moved into joins/company_market.yaml by ticker;
  a test keeps it in line with src/config.py.
- The trade columns are named market_* and documented as the company's market, not its own
  shipments (public data can't separate them; a company would add its own).

## 2026-12-27: joins / how the join proposer works (made in discussion)

- Claude sees metadata-only profiles of the tables it may use, what the join engine can do,
  and a goal a person writes (joins/goals.yaml). The goal states WHAT the joined table must
  answer and business facts that can't be read from metadata (the Fed's series cover
  industry 3344; which product each company makes); never HOW to join.
- The company -> product list is given as a fact; Claude decides whether and how to use it.
- Grading by effect first: Python runs the proposed join on the real data with all the join
  checks and compares the resulting table with our hand-written join's table (match /
  close / miss); a part-by-part breakdown explains differences.
- Both hand-written joins frozen in docs/join_answer_key.json. 3 runs per join, as for the
  data-rules exam.
- Change, same day: the first answer format (a detailed form for every part of a join) was
  refused by the API ("the compiled grammar is too large"; nothing was charged). Claude now
  writes the join as a YAML recipe in the engine's own format, plus a reason and confidence
  per part; Python reads and checks it, and a recipe it can't read is a miss.

## 2026-12-27: joins / grader and engine fixed after the first join exam (made in discussion)

- First run: trade_capacity 3 close (only the industry column named differently; Claude
  matched on flow + hs6 and added the 3344 condition), company_market 3 miss.
- The company_market misses were traced to OUR code, not Claude's recipes: (1) the join
  engine assumed the quarter column has the same name on both sides (Claude matched
  calendar_quarter to its own "quarter", valid like SQL ON a.x = b.y); (2) totals couldn't
  name the column SEC's metrics come from ("value"), a fair reading of our format
  description; (3) the grader called a dropped descriptive column (role) a miss, stricter
  than the agreed rule (only different numbers are a miss).
- These were fixed AFTER seeing the results. Acceptable only because they are bugs and an
  unclear description, not a moved finish line: the answer keys, the comparison of numbers
  and the definitions of match / close / miss are unchanged. The same 6 proposals were
  re-graded with no new calls: 6 of 6 close; every number matched ours.

## 2026-12-28: KPIs / definitions and settings (made in discussion)

- KPIs defined in kpis/kpis.yaml, computed by src/kpis.py into one tidy table
  (data/kpis/kpi_values.parquet); each KPI carries its own "as of" period.
- Concentration and dependence over the last 12 months (one month is too noisy; sourcing
  decisions look at a year).
- Days of inventory = inventory / cost of goods sold x 91: cost against cost, because
  inventory is valued at cost; in days so companies of different sizes compare.
- Rule B starts at "more than 50% below the 12-month average", to be tuned in a backtest
  against the 2021 chip shortage and the 2022 neon disruption. Both rules only watch
  countries with at least 5% of a product's imports over the previous 12 months.
- Chokepoint risk as tiers, not a 0-100 score (any weights would be arbitrary): High =
  share >= 50% and an active warning; Medium = share >= 50%, or a warning on a country with
  >= 25%; Low otherwise. The tier uses the share BEFORE the month, like the warnings, so a
  sudden collapse can't lower a country's own tier (found on real data: Qatar, rare gases).
- Trade KPIs use origin "all" and country rows only.

## 2026-12-30: Backtest / events and definitions (made in discussion)

- Four real disruptions, chosen and approved before the backtest was built, each with
  sources and a start month (kpis/backtest_events.yaml): Ukraine neon halt (rare gases from
  Ukraine, 2022-03), Malaysia lockdown (three chip codes from Malaysia, 2021-06), Shanghai
  lockdown (four chip codes from China, 2022-04), Renesas Naka fire (processors from Japan,
  2021-03; expected in advance NOT to be caught, because Japan is under the 5% minimum).
- Left out: the 2021 chip shortage as a whole (demand-driven; imports rose, so there is no
  drop to test).
- Caught = a warning on the event's product x country in the start month or the 3 months
  after it; the lag is the months from the start to that warning. Alert load = average
  warnings a month over every month the rules can run (Jan 2021 on).
- Rule B is shown at 30, 40, 50, 60 and 70%; the person picks the threshold from the table.
- Transparency note: while writing the events file I looked at the monthly values around
  the events (to check the product codes and shares). The events, start months and the
  definition of "caught" were not changed after that; they are exactly the ones approved.

## 2026-12-30: Backtest result and what follows (made in discussion)

- Result at every Rule B threshold (30-70%): 1 of 4 events caught, and that one weakly
  (amplifiers from Malaysia, Rule A, while imports in the window were up 10%). In dollars,
  imports from the affected country ROSE 10-60% during every event, so rules that look for
  falling imports had nothing to see. The threshold changed only the alert load.
- Decision: don't pick a threshold yet. Instead test several kinds of rule (dollars,
  shipping weight, price per kilo, share) through the same backtest and choose from one
  table. The candidate rules are written down and approved BEFORE they are run, like the
  events, so a rule can't "win" by being invented after seeing the results.
- 280429 relabeled "Rare gases except argon (mostly helium; includes neon)": the code
  includes helium, which is most of its dollars (docs/data_notes.md).

## 2026-12-30: Backtest round 2 / what was pre-registered (made in discussion)

- Approved before running: 4 more events (Russia's noble-gas export licensing 2022-06;
  Ho Chi Minh City lockdown 2021-07; U.S. 50% tariff on Chinese chips, polysilicon and
  wafers 2025-01; Taiwan earthquake 2024-04 as a CONTROL, where a warning is a false alarm),
  7 candidate rules (dollar decline/shock, weight decline/shock, price per kg jump, share
  drop, surge), thresholds 30-70%, and agreement levels N = 1, 2, 3 kinds of signal (rule
  A and rule B are one kind; kinds count if they fired in the month or the 2 before).
- Weight rules skip a pair where air + vessel carry under 80% of its value.
- Quantity-based rules left out: not pulled, may not exist at 6 digits, units differ.
- Check before running: the backtest's dollar rules reproduce kpis.py's 1,030 warnings exactly.
- No setting chosen yet; the person decides from docs/backtest.md.

## 2026-12-30: Warning setting chosen from the backtest (decided by the reviewer)

- Chosen: a warning needs at least 3 kinds of signal to agree (dollars, weight, price,
  share, surge; this month or the 2 before), with X = 60% for every rule that has one.
- Backtest: 4 of 7 events caught, 9.5 alerts a month, vs today's Rule A or B at 50%:
  3 of 7 (one weak) and 12.8 a month. The control (Taiwan earthquake 2024) raised a false
  alarm under every setting, this one included.
- Not the single best row on purpose (70% was quieter): with 43 settings tried on 7 events,
  the best-looking row flatters itself; a middle setting is less likely to be luck. To be
  judged on new events as they happen.
- Known gap: where air + vessel carry under 80% of a product's value (e.g. rare gases from
  Canada), weight and price can't count, so 3 kinds can rarely agree there.
- The live report still uses Rule A or B until the switch is built (next step).

## 2026-12-31: Chosen warning setting goes live (approved in discussion)

- The 7 rules moved from the backtest into src/kpis.py; the backtest now uses that same
  code, and a test checks the live warnings equal the backtest's chosen row.
- The setting lives in kpis/kpis.yaml (X = 60%, 3 kinds, 2-month lookback, 80% weight
  coverage, 5% minimum share). rule_a_months and rule_b_drop_pct removed; the old Rules A
  and B remain as the two "dollars" rules.
- Each warning lists the kinds that agreed and the numbers behind each, naming the rule
  that fired ("below a year earlier 3 months in a row" or "vs 12-month average").
- Risk tier logic unchanged; "active warning" now means the new warning.
- Before vs after on the real data (Jan 2021 to Oct 2026): 1,030 old warning rows (897
  product x country x months) became 665; 429 in both, 468 only in the old, 236 only in
  the new. Weight is one of the agreeing kinds in 649 of the 665, so the new rule leans on
  shipping weight, which is rough (air + ship only; a kilo is not a unit).
- Latest month (Oct 2026): the same three Medium chokepoints as before (Canada rare gases;
  Malaysia polysilicon and Qatar rare gases, both with an active warning). Dropped: amplifiers
  from the Philippines (only Rule A had fired). Added: chip-making machines from the
  Netherlands and Singapore (surges with weight and price or share).

## 2026-12-31: Monthly report design (decided in discussion, after two mockups)

- Format: one self-contained HTML dashboard per month (reports/<YYYY-MM>.html and
  reports/latest.html), charts with Chart.js; a trend chart wherever it helps, with the data
  one click away (view or download CSV).
- Page: headline, four tiles (open warnings vs a typical month; compared with last month;
  capacity use; Micron days of inventory), Needs attention, Market at a glance (imports by
  product, who supplies each, monthly trend by supplier, biggest shifts), Context, freshness.
- Warning cards: largest supplier first; a plain-English sentence and numbered suggested
  actions (people can change the wording later); a + holding the evidence, the chart and the
  data. Suppliers under 10% share fold into an expandable "also flagged" line.
- Wording comes from fixed templates (reports/templates.yaml), not from an AI, so the report
  is predictable and testable. Four stories, checked in order: stopped (dollars at or below
  10% of normal), surge, fewer kilos at higher prices, falling.
- Verification: a shared file, reports/verified.yaml, that anyone can read, plus a Verified
  tab. A verified warning stays hidden while steady and comes back if more kinds of signal
  agree than when it was checked, or if it clears and fires again.
- Lumpy suppliers: 6 or more of the previous 24 months with no imports get a "confirm before
  escalating" note (Malaysia polysilicon: 7; Portugal rare gases: 16).
- Detection latency: days from the end of the data month to our first pull, split into
  waiting for Census (release dates typed into reports/census_release_dates.yaml from the
  BEA/Census notices) and our own delay (from the snapshots' pull times; months already in our
  first pull show "not recorded"). October 2026: 52 days = 38 waiting for Census + 14 ours.

## 2027-01-01: Automation (approved in discussion)

- One command, src/run_all.py, runs the pipeline's own scripts in order (check, pull,
  compare, clean for every source; joins; KPIs; report; site) and stops at the first failure.
  Each script still runs on its own.
- Human review stays in the loop: if a pull registers a new change for a person to review,
  the run stops before publishing and opens a GitHub issue with the review commands.
- Schedule: GitHub Actions checks every day whether Census or the Fed published a newer
  month (a few seconds), and runs everything only if so; our part of detection latency goes
  from about 14 days to about 1. Editing reports/verified.yaml or templates.yaml rebuilds the
  report from the saved data.
- Keys live in the repository's encrypted secrets (CENSUS_API_KEY, FRED_API_KEY,
  SEC_USER_AGENT). The saved data was scanned for the keys and the email before going to
  GitHub: none found.
- The pipeline's data lives in a separate pipeline-data branch (option a), not re-downloaded
  each run (option b), because re-downloading loses the history: revisions could no longer
  be detected, past reports couldn't be reproduced, and every month would look "first
  pulled today", breaking detection latency.
- Published on GitHub Pages: a front page (latest report, archive, links to the decision
  log, verified checks, rules and backtest) and one page per month. The generated pages are
  no longer tracked in the main branch.
- An issue opens for each run with new warnings, so anyone watching the repository is told.
- Tests run on every push, shown as a badge on the README.

## 2027-01-01: Revisions in the report, verification through GitHub (approved in discussion)

- The report's freshness box now lists the numbers each source changed in earlier months
  since our previous pull (from src/compare_snapshots.py's saved comparisons), with details
  behind a +. Revisions usually mean fuller information arrived (late or corrected customs
  paperwork, fuller Fed survey data, restated filings). Example from our own history: the Fed
  changed 10 values between the Nov 29 and Dec 22 pulls (September capacity use +0.9 points);
  Census changed none.
- Correction of something said in discussion (not in the docs): revised numbers do NOT stop
  the pipeline. They are recorded and shown. The run stops only for changes the adapters flag
  for a person (e.g. a series' units or definition changing).
- Verification: the report's Verified button opens a pre-filled GitHub issue form; a
  workflow (.github/workflows/verify.yml) adds the entry to reports/verified.yaml with the
  person's GitHub login and the date, closes the issue, and rebuilds the report. Accepted only
  from the owner and collaborators. The issue text is parsed by Python from GitHub's event
  file, never run as a command, and the note is written so it can't break the YAML file.
  Adding the entry by hand still works.
- "Possible demand boom" label: proposed, waiting for approval of the rule before it is
  written down and tested (planned improvements in the README).

## 2027-01-02: "Possible demand boom" label, written down before testing (approved in discussion)

- Rule: a warning's story is "possible demand boom" when the surge rule fired this month,
  AND the country's share this month is at least its share over the previous 12 months,
  AND dollars are above the same month a year earlier. Checked after "stopped" and before
  "surge". It changes the sentence and suggested steps only, never whether a warning fires.
- Test, fixed before running: at the chosen setting, no warning in the catch window of the
  backtest's 7 real disruptions may get this label (relabeling a real disruption as demand
  would be the dangerous mistake). Also reported: how many warnings since 2021 get it.
- If any real disruption is relabeled, the label does not go live as written; the rule is
  brought back for discussion rather than adjusted to pass.
- Result (run after the rule and test were written down): FAILED. Ukraine neon, May 2022,
  would have been labeled "possible demand boom" during a real disruption, most likely
  because neon's price spiked in the shortage: dollars surged, Ukraine's share held up and
  dollars beat a year earlier. 103 of 665 warnings since 2021 would have got the label.
  As agreed beforehand, the label is NOT live (reports/templates.yaml, live: false); the
  check stays in the backtest (docs/backtest.md). Not adjusted to pass; any new version of
  the rule comes back for discussion first.

## 2027-01-02: SEC coverage check added (approved in discussion)

- New check every_series_starts_on_time: every configured company x metric must exist and
  start by coverage_start (2020Q1). complete_coverage counts each series from its own first
  quarter, so a company that lost its early quarters, or a metric that never arrived, passed.
- A warning, not a stop, so the monthly report still goes out. Today: 18 of 18 pass.

## 2027-01-02: MCP server (question server) design (approved in discussion)

- Six specific, read-only tools (latest_warnings, warning_detail, series, explain_rule,
  revisions, search_decisions) instead of free-form queries: every number comes from the
  same tested code as the dashboard, each tool can be tested, and what leaves is known.
  Trade-off: questions outside the six tools can't be answered until a tool is added.
- Rule change, for this server only: it sends real numbers to the AI, limited to what the
  public report already shows (this month's cards, 24 months per warning; first proposed
  as 24-36, set to 24 to match the charts exactly). The pipeline's AI steps (join proposer,
  source onboarding) stay metadata-only.
- It answers from reports/latest_data.json, written by the report, so answers match the
  page. Every answer carries the data month, Census release date and our pull date.
- It writes no files; each call is logged to stderr (Claude Desktop's MCP log).
- Built on the MCP Python SDK 2.x (MCPServer; version 1's FastMCP was renamed).

## 2027-01-02: SEC fallback: keep the last clean data (approved in discussion)

- If SEC can't be reached or refuses a pull (its check or pull step fails), the monthly run
  keeps SEC's last clean table, skips SEC's remaining steps and carries on. The report's
  freshness box says "Not refreshed this run: SEC filings: using the pull from <date>", and
  the question server's answers carry the same note.
- Why only SEC: filings change quarterly and only feed days of inventory, so a month's delay
  is harmless. Census and Fed data are the report itself, so their failures still stop it.
- A failed clean (the data's own checks) still stops the run: that is a data problem, not an
  unreachable website.
- Prompted by run #2 (Jan 1), which failed on SEC with a 403 (the wrong secret, since fixed).

