# Data quality report: sec_filings, snapshot 20261225T003228Z

**Result: all checks passed. The clean table was written.**

| Check | Result | Detail |
|---|---|---|
| no_duplicate_records | PASS | 0 duplicate records on key ['ticker', 'metric', 'calendar_quarter'] |
| no_missing_values | PASS | 0 empty values in ['value'] |
| complete_coverage | PASS | no gaps inside any of the 18 ticker x metric series; latest period varies by series (not filed yet is not missing) |
| values_in_range | PASS | all 996 values inside their allowed ranges |
| labels_agree | PASS | 7 of 7 periods reported under several labels agree within 0.5% |
| quarters_add_up_to_year_to_date | PASS | 82 of 82 nine-month figures equal the sum of their three quarters |
| q4_across_labels | PASS | 1 calculated across two agreeing labels; 0 left empty because the labels disagree; 0 left empty because the labels were never compared (needs a person) |
| no_new_labels | PASS | every downloaded label is mapped or ignored |

What each check means: see docs/quality_checks.md
