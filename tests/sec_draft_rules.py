"""
TEST-ONLY draft of the SEC data rules, used by the unit tests and for trying the quarters
step on real filings. This is NOT the approved config: the real rules for
sources/sec_filings.yaml will be proposed by the onboarding assistant and approved by a
person.
"""

import copy

DRAFT_RULES = {
    "metrics": {
        "inventory": {"kind": "instant", "labels": ["InventoryNet"]},
        "revenue": {"kind": "duration",
                    "labels": ["RevenueFromContractWithCustomerExcludingAssessedTax", "Revenues"]},
        "cogs": {"kind": "duration", "labels": ["CostOfGoodsAndServicesSold", "CostOfRevenue"]},
    },
    "ignore_labels": [
        "DeferredTaxAssetsInventory", "IncreaseDecreaseInInventories",
        "InventoryFinishedGoodsNetOfReserves", "InventoryWorkInProcessNetOfReserves",
        "InventoryRawMaterialsAndSuppliesNetOfReserves", "InventoryRawMaterialsNetOfReserves",
        "InventoryWriteDown", "ContractWithCustomerLiabilityRevenueRecognized",
        "RevenueRemainingPerformanceObligation",
    ],
    "key": ["ticker", "metric", "calendar_quarter"],
    "date_column": "calendar_quarter",
    "frequency": "quarterly",          # moved out of the access settings on Dec 24 (it is a rule)
    "value_columns": ["value"],
    "keep_rows": {},
    "missing_periods": "leave_empty",
    "completeness": {"series": ["ticker", "metric"], "span": "each_series", "expected": {}},
    "required_values": ["value"],
    "ranges": [{"column": "value", "min": 0}],
    "label_agreement_tolerance_pct": 0.5,
    "cross_label_min_overlap": 2,
    "revision_group": ["ticker", "metric", "calendar_quarter"],
    "checks": ["no_duplicate_records", "complete_coverage", "no_missing_values",
               "values_in_range", "labels_agree", "q4_across_labels", "no_new_labels",
               "quarters_add_up_to_year_to_date"],
}


def with_draft_rules(access_cfg: dict) -> dict:
    return {**copy.deepcopy(access_cfg), **copy.deepcopy(DRAFT_RULES)}
