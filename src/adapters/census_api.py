"""
Small client for the Census International Trade API (used by the Census adapter).

Handles the things that make a scheduled pipeline reliable:
- API key from the .env file / environment (never hardcoded)
- HTTP 204 = "nothing published for this request yet" (not an error)
- retries on timeouts and temporary server errors
- turning the API's list-of-lists JSON into a DataFrame
"""

import os
import time

import pandas as pd
import requests
from dotenv import load_dotenv

from config import PROJECT_ROOT

load_dotenv(PROJECT_ROOT / ".env")



class NoDataYet(Exception):
    """The API answered 204: a valid request, but nothing is published for it."""


def get_api_key(env_name: str) -> str:
    # Strip spaces and accidental quotes around the key
    key = os.environ.get(env_name, "").strip().strip('"').strip("'")
    if not key or key == "paste_your_key_here":
        raise SystemExit(
            f"{env_name} is not set.\n"
            "Copy .env.example to .env and paste your key into it, then re-run."
        )
    return key


def _get(url: str, params: dict | None, retries: int, timeout: int) -> requests.Response:
    for attempt in range(1, retries + 1):
        try:
            resp = requests.get(url, params=params, timeout=timeout)
        except requests.RequestException as e:
            if attempt == retries:
                raise
            wait = 5 * attempt
            print(f"    network problem ({e.__class__.__name__}), retrying in {wait}s...")
            time.sleep(wait)
            continue
        if resp.status_code in (429, 500, 502, 503, 504) and attempt < retries:
            wait = 10 * attempt
            print(f"    server returned {resp.status_code}, retrying in {wait}s...")
            time.sleep(wait)
            continue
        return resp
    raise RuntimeError("unreachable")


def call_api(api: dict, endpoint: str, params: dict, retries: int = 3,
             timeout: int = 120) -> pd.DataFrame:
    """Call one endpoint (e.g. 'imports/hs') and return a DataFrame (all values as text).

    api is the "api" section of the source config (base_url, key_env).
    """
    url = f"{api['base_url']}/{endpoint}"
    resp = _get(url, {**params, "key": get_api_key(api["key_env"])}, retries, timeout)

    if resp.status_code == 204:
        raise NoDataYet(f"No data published for {endpoint} with {params}")
    if resp.status_code != 200:
        # Census puts the useful explanation in the body (e.g. "unknown variable")
        raise RuntimeError(f"Census API error {resp.status_code}: {resp.text[:500]}")

    try:
        rows = resp.json()
    except ValueError:
        # Census answers an invalid or not-yet-activated key with a web page, not data
        snippet = " ".join(resp.text.split())[:300] or "(empty response)"
        raise RuntimeError(
            "Census returned a page instead of data. This usually means the API key is "
            "invalid or not activated yet (check the activation link in the email, and "
            "that .env has the key with no quotes or spaces).\n"
            f"Response started with: {snippet}"
        ) from None
    df = pd.DataFrame(rows[1:], columns=rows[0])
    # A variable used both in get= and as a filter can come back twice
    return df.loc[:, ~df.columns.duplicated()]


def list_variables(api: dict, endpoint: str) -> dict[str, str]:
    """All variables an endpoint offers, as {name: description} (from its variables.json)."""
    resp = _get(f"{api['base_url']}/{endpoint}/variables.json", None, retries=3, timeout=60)
    resp.raise_for_status()
    return {name: info.get("label", "") for name, info in resp.json()["variables"].items()}
