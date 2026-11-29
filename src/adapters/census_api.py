"""
Small client for the Census International Trade API (used by the Census adapter).

Key handling and retries are shared (src/http_utils.py). Census-specific handling:
- HTTP 204 = "nothing published for this request yet" (not an error)
- turning the API's list-of-lists JSON into a DataFrame
"""

import pandas as pd

from http_utils import get, get_api_key


class NoDataYet(Exception):
    """The API answered 204: a valid request, but nothing is published for it."""


def call_api(api: dict, endpoint: str, params: dict, retries: int = 3,
             timeout: int = 120) -> pd.DataFrame:
    """Call one endpoint (e.g. 'imports/hs') and return a DataFrame (all values as text).

    api is the "api" section of the source config (base_url, key_env).
    """
    url = f"{api['base_url']}/{endpoint}"
    resp = get(url, {**params, "key": get_api_key(api["key_env"])}, retries, timeout)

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
    resp = get(f"{api['base_url']}/{endpoint}/variables.json", None, retries=3, timeout=60)
    resp.raise_for_status()
    return {name: info.get("label", "") for name, info in resp.json()["variables"].items()}
