"""
Shared web request helpers for every source adapter.

- API keys come from the .env file / environment, never from code or config files
- retries on network problems and temporary server errors (429, 5xx)
"""

import os
import time

import requests
from dotenv import load_dotenv

from config import PROJECT_ROOT

load_dotenv(PROJECT_ROOT / ".env")


def get_api_key(env_name: str) -> str:
    # Strip spaces and accidental quotes around the key
    key = os.environ.get(env_name, "").strip().strip('"').strip("'")
    if not key or key == "paste_your_key_here":
        raise SystemExit(
            f"{env_name} is not set.\n"
            "Copy .env.example to .env and paste your key into it, then re-run."
        )
    return key


def get_setting(env_name: str) -> str:
    """A required non-secret setting from .env (e.g. the SEC's name + email identification)."""
    return get_api_key(env_name)


def get(url: str, params: dict | None, retries: int, timeout: int,
        headers: dict | None = None) -> requests.Response:
    for attempt in range(1, retries + 1):
        try:
            resp = requests.get(url, params=params, timeout=timeout, headers=headers)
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
