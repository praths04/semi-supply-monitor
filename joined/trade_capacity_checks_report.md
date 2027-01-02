# Join checks: trade_capacity

Every clean Census trade row, with its product's industry from the concordance and, for products in the Fed's chip industry (3344), the Fed's utilization, production and capacity for that month.

| Status | Check | Detail |
|---|---|---|
| PASS | one_value_per_match (industry) | 16 flow + hs6 values, one answer each |
| PASS | every_row_matched (industry) | all 308,402 rows found their industry |
| PASS | one_value_per_match (fed) | 82 month values, one answer each |
| PASS | covers_periods (fed) | 206,886 rows where fed applies all have values (82 month values) |
| PASS | rows_unchanged | 308,402 rows before and after the lookups |
| PASS | totals_unchanged (total_value_usd) | 1,240,704,499,864 before and after |

What each check means: see the docstring of src/join.py and docs/quality_checks.md
