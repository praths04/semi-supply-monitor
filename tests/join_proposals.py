"""Build join proposals for testing the join grader: a hand-written join (or a changed copy
of one) written the way Claude answers, as a YAML recipe with a reason for each part."""

import copy

import yaml

ADDED_BY_THE_GRADER = ("name", "description", "output")


def recipe(cfg: dict) -> dict:
    """A copy of a join config, without what the grader adds itself."""
    out = {k: v for k, v in copy.deepcopy(cfg).items() if k not in ADDED_BY_THE_GRADER}
    for lk in out["lookups"]:
        lk.pop("folder", None)
    return out


def as_proposal(cfg: dict) -> dict:
    parts = [{"part": "base", "reason": "r", "confidence": "high"}]
    parts += [{"part": lk["name"], "reason": "r", "confidence": "high"} for lk in cfg["lookups"]]
    return {"recipe_yaml": yaml.safe_dump(cfg, sort_keys=False), "parts": parts}


def key_to_proposal(key: dict) -> dict:
    return as_proposal(recipe(key))
