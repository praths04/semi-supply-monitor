# Join checks: company_market

One row per company per calendar quarter: inventory, revenue and cost of goods sold from its filings, next to the U.S. trade flows of the product it makes or supplies, added up from months into quarters, and the Fed's chip-industry utilization where it applies. The trade columns describe the company's MARKET (every company's shipments of that product across the U.S. border), not the company's own shipments.

| Status | Check | Detail |
|---|---|---|
| PASS | one_value_per_match (base) | 498 rows became 166 rows, one per ticker + role + calendar_quarter |
| PASS | one_value_per_match (product) | 6 ticker values, one answer each |
| PASS | every_row_matched (product) | all 166 rows found their product |
| PASS | one_value_per_match (market) | 216 hs6 + calendar_quarter values, one answer each |
| PASS | quarters_add_up_to_months (market_imports_usd) | 314,884,975,628 in the months = 314,884,975,628 in the quarters (27 complete quarters) |
| PASS | quarters_add_up_to_months (market_exports_usd) | 423,389,704,795 in the months = 423,389,704,795 in the quarters (27 complete quarters) |
| PASS | incomplete_quarters_left_empty (market) | 2 quarter(s) without all 3 months are flagged and left empty: 2019Q4, 2026Q4 |
| PASS | rows_unchanged | 166 rows before and after the lookups |
| PASS | totals_unchanged (inventory) | 766,245,696,000 before and after |
| PASS | totals_unchanged (revenue) | 1,106,031,867,000 before and after |
| PASS | totals_unchanged (cogs) | 526,213,932,000 before and after |

What each check means: see the docstring of src/join.py and docs/quality_checks.md
