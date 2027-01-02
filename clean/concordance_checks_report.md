# Data quality report: concordance, snapshot 20261222T022706Z

**Result: all checks passed. The clean table was written.**

| Check | Result | Detail |
|---|---|---|
| no_duplicate_records | PASS | 0 duplicate records on key ['flow', 'hs10'] |
| industry_codes_valid | WARN | 29,898 of 30,172 codes have a 6-digit industry code; 0 invalid among our products |
| our_products_present | PASS | all 8 products present for imports and exports |
| one_industry_per_product | PASS | each of our products maps to one industry per direction (16 checked) |

What each check means: see docs/quality_checks.md
