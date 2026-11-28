"""
Step 1: check the Census API before building on it.

Confirms that:
  1. every field we plan to use exists in the imports and exports endpoints
  2. each of our 8 product codes returns data for a recent month
  3. which month is the latest one published

Usage:
    python src/check_sources.py
"""

from datetime import date

from census_client import NoDataYet, call_api, list_variables
from config import FLOWS, PRODUCTS


def recent_months(n: int = 6) -> list[str]:
    """The last n months before the current one, newest first (e.g. ['2026-10', ...])."""
    y, m = date.today().year, date.today().month
    out = []
    for _ in range(n):
        m -= 1
        if m == 0:
            y, m = y - 1, 12
        out.append(f"{y}-{m:02d}")
    return out


def main() -> None:
    problems = 0

    print("1) Checking fields exist")
    for flow, cfg in FLOWS.items():
        available = list_variables(cfg["endpoint"])
        missing = [f for f in cfg["fields"] if f not in available]
        if missing:
            problems += 1
            print(f"   {flow}: MISSING {missing}")
        else:
            print(f"   {flow}: all {len(cfg['fields'])} fields found")

    print("\n2) Finding the latest published month")
    latest = None
    for month in recent_months():
        try:
            call_api("imports/hs", {"get": "GEN_VAL_MO", "time": month,
                                    "I_COMMODITY": "854232", "COMM_LVL": "HS6"})
            latest = month
            break
        except NoDataYet:
            print(f"   {month}: not published yet")
        except RuntimeError as e:
            print(f"   STOPPED: {e}")
            return
    if latest is None:
        print("   No data found in the last 6 months. Something is wrong; paste this output.")
        return
    print(f"   Latest published month: {latest}")

    print(f"\n3) Checking each product returns data for {latest}")
    print(f"   {'HS':<8}{'product':<50}{'countries':>10}{'imports $M':>12}")
    for hs, info in PRODUCTS.items():
        cfg = FLOWS["imports"]
        try:
            df = call_api(cfg["endpoint"], {
                "get": ",".join(cfg["fields"]), "time": latest,
                cfg["commodity_var"]: hs, "COMM_LVL": "HS6",
            })
            # Rows for country groups (e.g. "ASIA") have non-numeric or summary codes;
            # here we only want a rough count, the pull script handles them properly.
            total = df.loc[df["CTY_CODE"] == "-", "GEN_VAL_MO"]
            total_val = float(total.iloc[0]) / 1e6 if len(total) else float("nan")
            print(f"   {hs:<8}{info['name'][:48]:<50}{len(df):>10}{total_val:>12,.1f}")
        except NoDataYet:
            problems += 1
            print(f"   {hs:<8}{info['name'][:48]:<50}   NO DATA")
        except RuntimeError as e:
            problems += 1
            print(f"   {hs:<8}ERROR: {e}")

    print("\nAll checks passed." if problems == 0 else f"\n{problems} problem(s). Paste this output to Claude.")


if __name__ == "__main__":
    main()
