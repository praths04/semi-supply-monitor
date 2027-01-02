# Semiconductor Supply Risk Monitor (in progress)

[![tests](https://github.com/praths04/semi-supply-monitor/actions/workflows/tests.yml/badge.svg)](https://github.com/praths04/semi-supply-monitor/actions/workflows/tests.yml) · **Live report: https://praths04.github.io/semi-supply-monitor/**

An automated monthly report that helps a chipmaker's **supply & demand planning team** spot
emerging chokepoints in the semiconductor supply chain early, using only real public data.
You can also ask Claude questions about each month's report: see
[Ask Claude about the report](#ask-claude-about-the-report-mcp-server).

## Who it's for and what they decide

**Stakeholder:** the supply & demand planning team at a U.S. chipmaker.
Each month they review external risks to make three decisions:

1. **Where to source inputs:** do we need a second supplier or country for a material or tool?
2. **When to build buffer inventory:** is supply tightening or loosening?
3. **Which risks to escalate** to leadership.

Every KPI in the report must support at least one of these decisions.

## Products tracked (value chain, by HS code)

| Stage | Product | HS code |
|---|---|---|
| Materials | Polysilicon (silicon, ≥99.99% pure) | 280461 |
| Materials | Doped silicon wafers / chemical elements for electronics | 381800 |
| Materials | Rare gases except argon (mostly helium; includes neon) | 280429 |
| Equipment | Machines for making semiconductor devices / ICs | 848620 |
| Finished chips | Processors and controllers | 854231 |
| Finished chips | Memory | 854232 |
| Finished chips | Amplifiers | 854233 |
| Finished chips | Other integrated circuits (incl. analog) | 854239 |

## KPIs (MVP)

| KPI | Decision it supports | Source |
|---|---|---|
| Import concentration by country (top-country share) | 1. Where to source | Census trade API |
| Early-warning flags by product × country (rules below) | 3. Escalate | Census trade API |
| Import vs. export dependence per product | 1. Where to source | Census trade API |
| U.S. semiconductor capacity utilization | 2. Buffer inventory | Federal Reserve (G.17) |
| Peer days of inventory (Micron, Intel, ADI, MACOM, Applied Materials, KLA) | 2. Buffer inventory | SEC filings |
| Chokepoint risk tier (High / Medium / Low) per product × country | 1, 3 | Derived |
| Detection latency and data age per source | Trust in the report | Pipeline logs |

## Early-warning rules

Five kinds of signal are watched for each product × country, every month, each against
its own last 12 months (trade is seasonal, so declines compare with the same month a year
earlier):

| Kind | Fires when |
|---|---|
| Dollars | imports below the same month a year earlier 3 months in a row, or more than 60% below their 12-month average |
| Weight | the same, on kilos arriving by air and ship |
| Price | dollars per kilo more than 60% above the previous 12 months' |
| Share | the country's share of the product more than 60% below its 12-month share |
| Surge | dollars more than 60% above their 12-month average (stockpiling, or a demand boom) |

**A warning needs at least 3 kinds to agree** (this month or the 2 before), and each warning
says which kinds agreed and the numbers behind them. Only countries with at least 5% of a
product's U.S. imports over the previous 12 months are watched; weight and price only where
air + ship carry at least 80% of the value.

Why this rule: the backtest (docs/backtest.md) showed that disruptions often show up as
*fewer kilos at higher prices* while dollar imports rise, so the old dollar-only rules
(Rule A: 3 months below a year earlier; Rule B: more than 50% below average) missed most of
them. On 7 real disruptions chosen in advance, the new rule caught 4 at 9.5 alerts a month;
the old rules caught 3 at 12.8. It still raised a false alarm on the control event.

Full definitions: `kpis/kpis.yaml`.

The first run pulls data from January 2020 onward. This gives the comparisons enough
history, and lets the rules be **backtested** against known real events (the 2022 Ukraine
neon halt, the 2021 Malaysia and 2022 Shanghai lockdowns, the 2021 Renesas fire) to see
whether, and how quickly, they would have flagged them (docs/backtest.md).

## Data quality and trust

- Every run saves a dated snapshot of what it pulled, so **revisions** to past months
  can be detected by comparing snapshots.
- **Detection latency** = time from when the source publishes new data to when the report
  flags a change.
- **Data age** is shown per source, so readers know how current each number is.

## Extending this to in-house data

This project uses only public data. Inside a chipmaker, the same pipeline would connect to
internal systems to add: supplier on-time delivery and lead-time variance, wafers in
production (WIP) and ready to ship, safety stock utilization, and stockout risk. These would
join to the external signals by supplier country and product, so an external warning could
be traced to the specific suppliers and parts it affects.

## Ask Claude about the report (MCP server)

`src/mcp_server.py` is a small **MCP (Model Context Protocol) server**. Connected to Claude
Desktop, it lets Claude answer questions like "why is Malaysia flagged for polysilicon?"
from the report itself, instead of guessing or needing raw tables pasted in.

| Tool | What it returns |
|---|---|
| `latest_warnings` | This month's warning cards, one line each |
| `warning_detail(product, country)` | One card in full: evidence, streak, notes, suggested steps |
| `series(product, country)` | 24 months of dollars, kilos, price per kilo and share (the card's chart) |
| `explain_rule(name)` | A KPI or warning rule in the project's own wording (kpis/kpis.yaml) |
| `revisions` | What the latest pull changed in months already published |
| `search_decisions(word)` | Decision-log entries mentioning a word, newest first |

The rules it follows (decision log, Jan 2, 2027):
- **Read-only.** It reads `reports/latest_data.json` (written by `src/report.py`),
  `kpis/kpis.yaml` and `docs/decision_log.md`. It can't pull data, write files or approve
  anything; a test checks this.
- **Specific tools, not free-form queries,** so every number comes from the same tested code
  as the dashboard and Claude's answer matches it.
- **Only what the public report already shows:** this month's cards and 24 months per
  warning. Nothing else leaves. (The pipeline's own AI steps still see metadata only.)
- **Every answer says where its numbers come from** (data month, Census release, our pull),
  and every call is logged in Claude Desktop's MCP log.

To connect it: `pip install -r requirements.txt`, run `python src/report.py` once, then add
this to Claude Desktop's config (Settings → Developer → Edit Config), with your own paths:

```json
{
  "mcpServers": {
    "semi-supply-monitor": {
      "command": "/full/path/to/semi-supply-monitor/.venv/bin/python",
      "args": ["/full/path/to/semi-supply-monitor/src/mcp_server.py"]
    }
  }
}
```

Restart Claude Desktop, then ask, for example, "What are this month's supply warnings?"

The server answers from the report file on your computer, not the live site. After a new
month is published, refresh it: `cd data && git pull && cd .. && python src/report.py`
(the data lives on the `pipeline-data` branch, cloned into `data/`).

**A real answer** (Claude Desktop, Jan 1, 2027; October 2026 data), shortened:

> **Q:** What are this month's supply warnings, and why is Malaysia flagged for polysilicon?
>
> **A:** There are 7 supply warnings this month, 1 of them new. Malaysian polysilicon is the
> new one: US imports fell to $0 in October, from an average of $6.3M a month. [A table of
> all 7 warnings followed.] A warning needs at least 3 of 5 signal types to agree; Malaysia
> had four: dollars, weight and share all fell 100%, and a surge fired in the months before
> (August imports hit $42.9M). Why it may be less alarming than it looks: that one August
> month was about 57% of the previous 12 months' dollars, so it inflates the average. It
> looks more like a gap after a very large shipment than a proven cutoff.

Every figure in it was checked against the report's data: $0 vs $6.3M, the 49.2% share,
the four kinds, August's $42.9M and its 57% (which Claude worked out itself from `series`).

## How the pipeline is built

Each data source is described by **one config file**. The pipeline code is general and
reads the config; only what a config can't describe lives in a small **adapter**.

```
sources/                      one config file per source
  census_trade.yaml           Census trade: fields, key, rules, checks
  fed_capacity.yaml           Federal Reserve capacity (the same pattern)
  sec_filings.yaml            SEC filings: access settings + rules proposed by
                              the onboarding assistant, approved by a person
  concordance.yaml            product code -> industry table
kpis/
  kpis.yaml                   what each KPI measures, in plain words, and its settings
joins/
  trade_capacity.yaml         Census trade + industry + Fed capacity
  company_market.yaml         company filings + their product's market flows
  goals.yaml                  what each join should answer (for the join proposer)
src/
  pull.py                     pull any source, save a dated snapshot
  clean.py                    clean any source, running its checks
  join.py                     join clean tables, with checks against join mistakes
  compare_snapshots.py        revision tracking for any source
  check_source.py             quick health check of a source's API
  review_changes.py           a person reviews changes the pipeline can't judge
  profiler.py                 onboarding assistant 1: metadata-only profile
  assistant.py                onboarding assistant 2: Claude proposes data rules
  approve.py                  onboarding assistant 3: a person reviews them
  grade.py                    onboarding assistant 4: grading vs our rules
  join_assistant.py           join proposer: Claude proposes joins, graded by effect
  kpis.py                     the KPIs, warnings and risk tiers (data/kpis/)
  reviews.py                  open reviews, evidence, decisions
  checks.py                   universal checks (duplicates, reconciliation,
                              completeness, gaps, missing values, ranges)
  http_utils.py               API keys from .env, retries
  config.py                   project settings (target company, products)
  adapters/                   only what a config can't describe
    census.py                 Census: API calls, row labels, origin, transport
    census_api.py             Census API client
    fed.py                    Fed (FRED): API calls, utilization check
    sec.py                    SEC: ticker lookup, filings -> quarters
    concordance.py            concordance: fixed-width file from its layout
tests/                        unit tests (pytest)
docs/                         data notes, quality checks, decision log,
                              assistant results, frozen answer key
```

**Adding a source** = write `sources/<name>.yaml` + a small `src/adapters/<name>.py`
(how to download it, plus any checks unique to it). Pull, clean, the universal checks and
revision tracking then work without changes.

**Tested with a second source (Federal Reserve).** It needed a config file and an adapter
of about 130 lines. It also exposed four places where "general" code still assumed Census;
each was fixed in the general code, and Census results stayed identical:
1. API key and retry handling lived in the Census client → moved to shared `http_utils.py`
2. Revision tracking assumed dollar values grouped by flow → grouping now comes from the config
3. The Fed needed checks Census never did (missing values, impossible values) → added as
   universal checks any source can switch on
4. Real data surprise: the Fed had just re-scaled its indexes (2017=100 → 2022=100), so
   the hand-written config was out of date. Every Fed pull now compares units with the
   config and warns on a change, so a re-scale is never mistaken for a real change.
5. Completeness and gap filling assumed **monthly** data → they now follow each config's
   `frequency` (monthly or quarterly), for SEC filings.

**Joining sources.** `joins/<name>.yaml` names a base table and lookups; `src/join.py`
keeps every base row and only adds columns. Each run checks for the classic join mistakes
(rows multiplied or lost, totals changed, rows that found no match) and writes nothing if
one fails. Careful when adding up Census exports: each export comes as *all origins*,
*U.S.-made* and *re-exported*, and all = U.S.-made + re-exported, so totals must use
`origin == "all"` only. The company join puts each company next to its product's
**market** flows: every company's shipments of that product across the U.S. border, not the
company's own (hence `market_imports_usd`, never `micron_imports`).

## Human review of changes the pipeline can't judge

Some changes need a person, e.g. the Fed's units label no longer matching the config
(this happened in Nov 2026 when the Fed re-scaled its indexes). The pipeline never decides
these itself:

1. **Flag:** the pull records an *open review*; every pull and clean shows it until resolved.
2. **Evidence:** `review_changes.py` shows what differs and how the numbers moved in the
   months both pulls share, described as a pattern (no change / same factor every month /
   different amounts), as a hint, not a verdict.
3. **Decide:** the person picks a reason. Accepting updates exactly one line of the config;
   *Investigate* exports every shared month (CSV) plus links to the series and its past
   versions, and keeps the review open.
4. **Log:** every decision is appended to `docs/decision_log.md`.

The onboarding assistant (planned) will use the same flow: the AI proposes, a person
approves, and the decision is logged.

## The monthly report

`python src/report.py` writes one self-contained dashboard per month (`reports/<YYYY-MM>.html`,
and `reports/latest.html`); open it in any browser.

- **This month:** a headline, four number tiles, then **Needs attention**: one card per warning,
  largest suppliers first, with a plain-English sentence, numbered actions, and a **+** that opens
  the evidence (each agreeing signal vs its normal level), a 24-month chart, and the data behind it
  (view or download as CSV). Suppliers under 10% share fold into "also flagged". Then **Market at
  a glance** (imports by product, who supplies each, month-by-month trends, the biggest shifts),
  **Context** (capacity use, days of inventory) and **How fresh is this?** (detection latency).
- **Verified:** warnings someone has checked, from `reports/verified.yaml` (anyone can read it;
  see "How to verify a warning" below). A verified warning comes back if more
  kinds of signal agree than when it was checked, or if it clears and fires again.
- **Data and tables:** every table behind the report, each downloadable.
- **Detection latency** = days from the end of the data month to the day our pipeline first
  pulled it, split into waiting for Census (release dates in `reports/census_release_dates.yaml`)
  and our own delay (from the snapshots' pull times).
- **Wording** lives in `reports/templates.yaml`, so sentences and actions can be changed without
  code. No AI writes any part of the report.
- **Revisions:** the freshness box lists numbers a source changed in earlier months since our
  previous pull (e.g. the Fed updating a month as fuller data arrives), with the details behind
  a **+**. Revisions are recorded and shown; they don't stop the pipeline.
- **Lumpy suppliers** (6+ of the last 24 months with no imports) get a "confirm before escalating"
  note, because a $0 month from them may just be a gap between shipments.

## How to verify a warning

A warning is checked by a person, not the pipeline. On the warning's card in the report:

1. Press **Verified**, then **Record this check on GitHub**. A form opens with the warning's
   details filled in (product, country, month, kinds of signal).
2. Write what you checked or found ("supplier confirmed deliveries are on schedule") and submit.
3. Within a few minutes the check is added to `reports/verified.yaml` with your GitHub name
   and the date, and the report moves the warning to its **Verified** tab.

A verified warning comes back to "Needs attention" if it gets worse (more kinds of signal
agree than when it was checked) or if it clears and later fires again. Only the owner and
collaborators can verify, so nobody else can hide a warning. Without a GitHub account, the
same entry can be added to `reports/verified.yaml` by hand (the Verified button shows it).

## Automation

GitHub Actions runs the pipeline on GitHub's computers (`.github/workflows/pipeline.yml`):

- **Every day** it asks Census and the Fed whether there is a newer month than ours (a few
  seconds). Only if there is, it runs everything with `python src/run_all.py`: check, pull,
  compare and clean every source, both joins, KPIs, the report. So our part of detection
  latency is about a day, not weeks.
- **It stops before publishing** if a pull finds a change a person must review, and opens an
  issue with the exact commands. Otherwise it publishes the site
  (https://praths04.github.io/semi-supply-monitor/) and opens an issue for any new warnings.
- **If SEC can't be reached**, the run keeps SEC's last clean data and carries on; the report
  says "Not refreshed this run: SEC filings". Filings change quarterly, so that's harmless.
  A Census or Fed failure, or any failed data check, still stops the run.
- **Editing `reports/verified.yaml`** on GitHub rebuilds and republishes the report within
  minutes, so a verified warning moves to the Verified tab at once.
- **The pipeline's data** (every pull, open reviews, tables, past reports) lives in the
  `pipeline-data` branch, so revision checks and detection latency keep their history.
- **Keys** come from the repository's encrypted secrets, never from code.
- **Tests** run on every push (`.github/workflows/tests.yml`, the badge above).

One-time setup: docs/automation_setup.md.

## Planned improvements

- **"Possible demand boom" label, tested and kept off:** the rule was written down before
  testing, with the test that no real disruption may get the label. It failed: Ukraine neon
  (May 2022) would have been called demand. So the label stays off (docs/backtest.md,
  decision log Jan 2, 2027) until a better rule is agreed.
- **SEC coverage check: done.** Every company series must start by 2020 Q1 (18 of 18 do).
- **MCP server: done** (see "Ask Claude about the report").

## Setup and running

```
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env        # then add your Census and FRED keys, and your name + email for the SEC

python src/check_source.py census_trade       # is the API working, what's the latest month
python src/pull.py census_trade               # download and save a dated snapshot
python src/clean.py census_trade              # checks + clean table
python src/compare_snapshots.py census_trade  # what changed since the previous pull
python src/join.py trade_capacity              # trade + industry + Fed, with join checks
python src/join.py company_market              # company quarters + market trade (after the one above)
python src/kpis.py                             # KPIs, early warnings, risk tiers -> data/kpis/
python src/report.py                           # the monthly report -> reports/latest.html
python src/run_all.py                          # all of the above in order (--if-new, --report-only)
python src/pull.py fed_capacity               # same commands work for every source
python src/review_changes.py fed_capacity     # only when a pull says a change needs review
python -m pytest tests/                       # unit tests
```

## Status

- [x] Spec (this README)
- [x] Source check: confirm product codes and fields in the Census API
- [x] Census pull: imports and exports, Jan 2020 onward, with dated snapshots
- [x] Census cleaning step with data quality checks (reconciliation, duplicates, coverage) and unit tests
- [x] Revision tracking: compare snapshots, classify every record, record when each month first appeared
- [x] Reusable structure: one config file per source, universal checks, small source adapters (results verified identical before and after)
- [x] Federal Reserve capacity utilization: second source, added with a config file + adapter; all checks pass on real data
- [x] Human review of changes the pipeline can't judge (open reviews, evidence, decision log)
- [x] SEC company filings: 3 metrics x 6 companies, quarterly, with rules proposed by the onboarding assistant and approved by a person in two rounds (labels, then the rest); figures checked against Micron's own announcement
- [x] Concordance (product code → industry), the official answer key for joins: tested on the real 2026 file (checks pass; one expected warning for broad codes outside our products)
- [x] Join 1, trade + capacity: every Census row gets its industry and, for chip-industry products, the Fed's utilization for that month; checks for lost or duplicated rows and unchanged totals
- [x] Join 2, company + market: each company's quarterly inventory, revenue and cost of goods next to the U.S. trade flows of its product (months added up into quarters; incomplete quarters left empty)
- [x] Join proposer: Claude proposes joins from metadata-only profiles and a goal; each proposal is run on the real data and compared with our hand-written joins (6 of 6 close: every number matched; only column names differed; docs/assistant_eval.md)
- [x] Onboarding assistant: profile a source (metadata only) → AI proposes config → person approves → decision log
  - [x] Step 1, profiler: metadata-only profile, with a privacy test that fails if any data value appears
  - [x] Step 2, proposer: Claude proposes each data rule with a reason and confidence; Python flags impossible proposals; every run saved with its cost (tested with a fake Claude)
  - [x] Step 3, review: each rule shown with evidence from the real data (to the person only); approve / edit / reject with reasons; trial run of every check; decision log entry
  - [x] Step 4, grading: 3 proposals each for Census, Fed and the concordance, scored against our hand-written rules; results in docs/assistant_eval.md
  - [x] Step 5, the real job: SEC's rules proposed in two rounds and approved (decision log, Dec 24)
- [x] KPIs, early-warning rules, risk tiers: concentration, dependence, utilization, days of inventory, early warnings, chokepoint tiers (data/kpis/kpi_summary.md)
- [x] Backtest: 7 candidate rules, 5 thresholds and 3 agreement levels on 7 real disruptions + 1 control, all chosen in advance (kpis/backtest_events.yaml; result in docs/backtest.md). Chosen: 3 kinds of signal must agree at X = 60%: 4 of 7 events caught at 9.5 alerts a month, vs 3 of 7 at 12.8 for the old Rules A/B (the control still raised a false alarm; decision log, Dec 30)
- [x] Live warnings and risk tiers switched to the chosen setting; the report and the backtest share one copy of the rules (a test checks they match)
- [x] Monthly report (reports/latest.html): warnings with actions, evidence and charts; market overview; verification file with a Verified tab; detection latency (October 2026: 52 days, 38 waiting for Census, 14 ours)
- [x] Automation: one command (src/run_all.py); GitHub Actions checks daily and runs when there is new data, stops for review, publishes the report on GitHub Pages, opens issues for new warnings; tests on every push
- [x] MCP server: six read-only tools over the report's own data (src/mcp_server.py), so Claude's answers match the dashboard
