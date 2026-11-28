# Data quality checks

Every pipeline run checks the data before anything is written. If any check **fails**, the
clean table is not written, so a bad pull can never reach the report. Each run's results
are saved to `data/clean/checks_report.md` (readable) and `data/clean/checks.json` (for
programs).

Most checks are **universal**: the code is the same for any source, and the source's config
file says which columns to use. A few are **specific** to how Census publishes data. When
a new source is added, its config decides which checks apply.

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

## Unit tests (`tests/test_clean_trade.py`)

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
| Clean keeps only countries and adds the lookup | Totals, regions and blocs are removed; product names and companies are added |
| Imports with an empty origin still reconcile | The empty-origin bug (found Nov 2026) can't come back |
| Origin check catches a broken split | A U.S.-made number that doesn't add up is caught |

## Issues these checks have caught

| Date | Check | What happened | Fix |
|---|---|---|---|
| Nov 2026 | `countries_add_up_to_total` | 648 import groups failed: imports have no origin split, and pandas drops rows with an empty grouping value, so their countries vanished from the sum | Imports labeled origin "all"; regression test added |
| Nov 2026 | `labels_match_census` | 2,590 rows disagreed: Census labels the overall total DET, and our rule assumed it was a group | Rule corrected; no data was affected |
