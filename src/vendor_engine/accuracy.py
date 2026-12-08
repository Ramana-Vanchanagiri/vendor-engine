"""Compute manual-review accuracy from a reviewed export (see `export --review-sheet`).
Reviewer fills review_* columns with y/n (blank = not reviewed)."""
import pandas as pd

from vendor_engine.export.exporter import REVIEW_COLUMNS

TARGETS = {"review_name_ok": 0.90, "review_phone_ok": 0.90, "review_address_ok": 0.80}


def compute_accuracy(path: str) -> dict:
    df = pd.read_csv(path, dtype=str).fillna("")
    out = {}
    for col in REVIEW_COLUMNS:
        if col not in df.columns:
            continue
        vals = df[col].str.strip().str.lower()
        reviewed = vals[vals.isin(["y", "n"])]
        rate = float((reviewed == "y").mean()) if len(reviewed) else None
        out[col] = {"reviewed": int(len(reviewed)), "correct": int((reviewed == "y").sum()), "accuracy": rate,
                    "target": TARGETS.get(col), "meets_target": None if rate is None or col not in TARGETS
                    else rate >= TARGETS[col]}
    return out
