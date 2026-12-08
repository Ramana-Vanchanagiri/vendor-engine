import csv
from pathlib import Path
from typing import Iterable


class CsvSource:
    """CSV with a 'url' column (header required: url or website)."""

    def __init__(self, path: str | Path):
        self.path = Path(path)

    def urls(self) -> Iterable[str]:
        with self.path.open(newline="", encoding="utf-8-sig") as f:
            reader = csv.DictReader(f)
            col = next((c for c in (reader.fieldnames or []) if c and c.strip().lower() in ("url", "website")), None)
            if col is None:
                raise ValueError(f"{self.path}: CSV needs a 'url' or 'website' column header")
            return [row[col].strip() for row in reader if row.get(col, "").strip()]
