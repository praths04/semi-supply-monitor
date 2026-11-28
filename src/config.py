"""Project settings: what to pull, from when, and where to save it."""

from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SNAPSHOT_DIR = PROJECT_ROOT / "data" / "snapshots"

# First month to pull. Starting in 2020 gives year-over-year comparisons, a 12-month
# baseline, and history to backtest the early-warning rules against known real events
# (the 2021 chip shortage, the 2022 neon disruption).
START_MONTH = "2020-01"

# Products along the semiconductor value chain (HS6 codes)
PRODUCTS = {
    "280461": {"stage": "Materials", "name": "Polysilicon (>=99.99% silicon)"},
    "381800": {"stage": "Materials", "name": "Doped silicon wafers / elements for electronics"},
    "280429": {"stage": "Materials", "name": "Rare gases (neon, krypton, xenon)"},
    "848620": {"stage": "Equipment", "name": "Machines for making semiconductor devices / ICs"},
    "854231": {"stage": "Finished chips", "name": "Processors and controllers"},
    "854232": {"stage": "Finished chips", "name": "Memory"},
    "854233": {"stage": "Finished chips", "name": "Amplifiers"},
    "854239": {"stage": "Finished chips", "name": "Other integrated circuits"},
}

# How each trade flow is named in the Census API.
# "required" fields must exist or the pull stops. "optional" fields are pulled only if
# the API offers them (checked against the endpoint's field list on every run), so a
# field Census drops or renames shows up in the run log instead of breaking the pipeline.
# Each field is renamed to a standard, readable column name.
FLOWS = {
    "imports": {
        "endpoint": "imports/hs",
        "commodity_var": "I_COMMODITY",
        "required": {
            "CTY_CODE": "country_code",
            "CTY_NAME": "country_name",
            "I_COMMODITY": "hs6",
            "I_COMMODITY_SDESC": "hs6_desc",
            "GEN_VAL_MO": "total_value_usd",
            "AIR_VAL_MO": "air_value_usd",
            "VES_VAL_MO": "vessel_value_usd",
        },
        "optional": {
            "AIR_WGT_MO": "air_weight_kg",
            "VES_WGT_MO": "vessel_weight_kg",
            "GEN_CHA_MO": "freight_insurance_usd",
            "CAL_DUT_MO": "duty_paid_usd",
            "SUMMARY_LVL": "summary_level",     # DET = country, CGP = country group
        },
    },
    "exports": {
        "endpoint": "exports/hs",
        "commodity_var": "E_COMMODITY",
        "required": {
            "CTY_CODE": "country_code",
            "CTY_NAME": "country_name",
            "E_COMMODITY": "hs6",
            "E_COMMODITY_SDESC": "hs6_desc",
            "ALL_VAL_MO": "total_value_usd",
            "AIR_VAL_MO": "air_value_usd",
            "VES_VAL_MO": "vessel_value_usd",
        },
        "optional": {
            "AIR_WGT_MO": "air_weight_kg",
            "VES_WGT_MO": "vessel_weight_kg",
            "SUMMARY_LVL": "summary_level",
            "DF": "origin",                     # "-" = all, 1 = U.S.-made, 2 = re-export of foreign goods
        },
    },
}

# Columns that are text; every other pulled column is converted to a number
TEXT_COLUMNS = {"country_code", "country_name", "hs6", "hs6_desc", "month",
                "summary_level", "last_update", "origin"}

# Cleaning rules for this source. The cleaning code reads these settings instead of
# hardcoding them, which is the first step toward "a new source = a new config".
CLEANING = {
    # Columns that together identify one record. "origin" only exists when DF is pulled.
    "unique_key": ["flow", "hs6", "country_code", "month", "origin"],
    "entity_column": "country_code",
    # Code patterns for rows that are not individual countries (used when Census's own
    # SUMMARY_LVL label is not available)
    "total_code": "-",
    "region_pattern": r"^\dXXX$",
    "bloc_pattern": r"^00\d\d$",
    # A missing month means nothing was traded, so it is filled with zero
    "fill_missing_periods": "zero",
    "value_columns": ["total_value_usd", "air_value_usd", "vessel_value_usd",
                      "air_weight_kg", "vessel_weight_kg", "freight_insurance_usd",
                      "duty_paid_usd"],
    # Countries must add up to the official total exactly (in whole dollars)
    "reconcile_column": "total_value_usd",
    "reconcile_tolerance_usd": 0,
    # Exports come split by origin (Census DF code). Imports have no split, so they are "all".
    # Checked every run: domestic + foreign must equal all.
    "origin_labels": {"-": "all", "1": "domestic", "2": "foreign"},
    "origin_when_missing": "all",
}

# Which target-company products each HS code relates to (approximate: SEC inventory is one
# number per company, so this link is a judgment call recorded here, not a fact from data)
RELATED_COMPANIES = {
    "854232": ["Micron"],
    "854231": ["Intel"],
    "854239": ["Analog Devices"],
    "854233": ["MACOM"],
    "848620": ["Applied Materials", "KLA"],
}
