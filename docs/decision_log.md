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

