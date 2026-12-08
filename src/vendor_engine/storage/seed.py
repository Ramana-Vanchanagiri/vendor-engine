"""Seed the category tree from config/categories.yaml (idempotent)."""
from pathlib import Path

import yaml
from sqlalchemy import select
from sqlalchemy.orm import Session

from vendor_engine.storage.models import Category

DEFAULT_PATH = Path(__file__).resolve().parents[3] / "config" / "categories.yaml"


def load_category_config(path: Path = DEFAULT_PATH) -> list[dict]:
    return yaml.safe_load(path.read_text())["categories"]


def seed_categories(session: Session, path: Path = DEFAULT_PATH) -> int:
    entries = load_category_config(path)
    by_slug = {c.slug: c for c in session.scalars(select(Category))}
    created = 0
    # parents are listed before children in the YAML
    for e in entries:
        parent = by_slug.get(e["parent"]) if e["parent"] else None
        cat = by_slug.get(e["slug"])
        if cat is None:
            cat = Category(slug=e["slug"], name=e["name"], parent_id=parent.id if parent else None)
            session.add(cat)
            session.flush()
            by_slug[e["slug"]] = cat
            created += 1
        else:
            cat.name = e["name"]
            cat.parent_id = parent.id if parent else None
    return created
