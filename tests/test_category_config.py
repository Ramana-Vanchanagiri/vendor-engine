from vendor_engine.storage.seed import load_category_config


def test_categories_have_unique_slugs_and_valid_parents():
    entries = load_category_config()
    slugs = [e["slug"] for e in entries]
    assert len(slugs) == len(set(slugs))
    seen = set()
    for e in entries:  # parents must be defined before children (seed relies on it)
        assert e["parent"] is None or e["parent"] in seen, e["slug"]
        seen.add(e["slug"])


def test_all_required_brief_categories_present():
    slugs = {e["slug"] for e in load_category_config()}
    for required in ["plywood", "mdf-hdhmr", "laminate", "veneer", "acrylic-sheet", "glass",
                     "interior-hardware", "kitchen-hardware", "pop", "gypsum-false-ceiling",
                     "carpenters", "electricians", "painters", "stone", "wallpaper", "furnishing"]:
        assert required in slugs
