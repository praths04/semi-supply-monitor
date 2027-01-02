# Data quality report: fed_capacity, snapshot 20270102T013338Z

**Result: all checks passed. The clean table was written.**

| Check | Result | Detail |
|---|---|---|
| no_duplicate_records | PASS | 0 duplicate records on key ['series_id', 'month'] |
| complete_coverage | PASS | all 3 series_id series cover 83 periods |
| no_missing_values | PASS | 0 empty values in ['value'] |
| values_in_range | PASS | all 249 values inside their allowed ranges |
| utilization_matches_ratio | PASS | 83 of 83 months: utilization = production / capacity x 100 (largest gap 0.000 points) |

What each check means: see docs/quality_checks.md
