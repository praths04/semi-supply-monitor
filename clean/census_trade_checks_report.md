# Data quality report: census_trade, snapshot 20261222T013326Z

**Result: all checks passed. The clean table was written.**

| Check | Result | Detail |
|---|---|---|
| labels_match_census | PASS | 0 rows where our label disagrees with Census |
| no_duplicate_records | PASS | 0 duplicate records on key ['flow', 'hs6', 'country_code', 'month', 'origin'] |
| countries_add_up_to_total | PASS | 2622 of 2622 groups reconcile; 0 groups have no official total row |
| origins_add_up | PASS | 656 of 656 export product-months: U.S.-made + re-exported = all origins |
| complete_coverage | PASS | all 16 flow x hs6 series cover 82 periods |
| transport_split_consistent | PASS | 0 rows where air + vessel exceed the total |
| missing_months_filled | PASS | 138,886 rows had no record and were filled with zero |
| no_missing_values | PASS | 0 empty values in ['total_value_usd', 'air_value_usd', 'vessel_value_usd'] |
| values_in_range | PASS | all 1,175,666 values inside their allowed ranges |

What each check means: see docs/quality_checks.md
