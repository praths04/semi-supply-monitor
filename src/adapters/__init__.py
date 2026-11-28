"""
Source adapters: the small, source-specific part of the pipeline.

Each adapter is a module (e.g. adapters/census.py) that provides:

    fetch(cfg)                    download the data; return (table, run details)
    prepare(raw, cfg)             standardize and label raw rows (default: no change)
    CHECKS                        source-only checks run before cleaning   {name: function}
    POST_CHECKS                   source-only checks run on the clean table {name: function}
    enrich(df, cfg)               derived columns and lookups (default: no change)
    align_for_compare(old, new, cfg)   make two pulls comparable (default: no change)

Everything else comes from the source's config file and the universal code.
"""

import importlib
from types import ModuleType


def load_adapter(name: str) -> ModuleType:
    return importlib.import_module(f"adapters.{name}")


def hook(adapter: ModuleType, name: str):
    """An adapter function if the adapter has it, otherwise a do-nothing default."""
    defaults = {
        "prepare": lambda raw, cfg: raw,
        "enrich": lambda df, cfg: df,
        "align_for_compare": lambda old, new, cfg: (old, new),
    }
    return getattr(adapter, name, defaults.get(name))
