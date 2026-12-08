"""Locality from a known-name list, matched only against text that is already in an extracted address."""
from functools import lru_cache
from pathlib import Path

import yaml

from vendor_engine.categorize.textmatch import compile_terms

DEFAULT_PATH = Path(__file__).resolve().parents[3] / "config" / "localities.yaml"


@lru_cache(maxsize=1)
def _load():
    names = yaml.safe_load(DEFAULT_PATH.read_text())["localities"]
    return {n.lower(): n for n in names}, compile_terms(list(names))


def find_localities(text: str) -> list[str]:
    """Canonical names in the order they appear in the text (finer-grained localities usually come first)."""
    canon, rx = _load()
    out: list[str] = []
    for m in rx.finditer(text):
        name = canon[m.group(0).lower()]
        if name not in out:
            out.append(name)
    return out
