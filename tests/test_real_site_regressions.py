"""Regressions found by running the engine on a real vendor site. Fixtures are SYNTHETIC copies of the patterns."""
from bs4 import BeautifulSoup

from conftest import fixture_text
from vendor_engine.extraction.address import extract_addresses
from vendor_engine.extraction.pipeline import extract_page
from vendor_engine.extraction.products import ProductExtractor
from vendor_engine.extraction.structured import _loads_lenient

URL = "https://synthetic-boards.example/"


def names(fields, n):
    return [f for f in fields if f.name == n]


def test_lenient_json_repair_never_invents_values():
    assert _loads_lenient('{"a": 1}') == {"a": 1}
    assert _loads_lenient('{"lat": , "lng":   }') == {"lat": None, "lng": None}   # empty -> null, not a number
    assert _loads_lenient('{"h": ["a",],}') == {"h": ["a"]}
    assert _loads_lenient("{ not json") is None


def test_one_broken_jsonld_block_does_not_discard_the_others():
    page = extract_page(fixture_text("jsonld_malformed.html"), "https://synthetic-broken.example/")
    assert [f.value_normalized for f in names(page.fields, "phone")] == ["+919845012367"]   # from repaired block
    assert [f.value_normalized for f in names(page.fields, "email")] == ["hello@synthetic-broken.example"]  # 2nd block
    assert max(f.confidence for f in names(page.fields, "business_name")) == 0.9
    assert names(page.fields, "latitude") == [] and names(page.fields, "longitude") == []  # empty geo stays missing
    assert names(page.fields, "hours")[0].value_raw == "Mo-Sa 09:00-19:00"


def test_address_label_heading_is_not_part_of_the_address():
    page = extract_page(fixture_text("address_and_seo.html"), URL)
    (addr,) = names(page.fields, "address")
    assert addr.value_raw == "Shop 3, Test Road, Alpha Nagar, Nampally, Hyderabad, 500012"
    assert "our address" not in addr.value_raw.lower()


def test_inline_address_prefix_is_stripped():
    soup = BeautifulSoup("<address>Address: Plot 9, Test Road, Hyderabad 500001</address>", "lxml")
    (addr, *_rest) = extract_addresses(soup, URL)
    assert addr.value_raw == "Plot 9, Test Road, Hyderabad 500001"


def test_seo_landing_page_links_are_not_products():
    page = extract_page(fixture_text("address_and_seo.html"), URL)
    got = {c.name_raw for c in ProductExtractor().extract([page])}
    assert {"Synthetic Marine Plywood", "Synthetic Decorative Laminates"} <= got
    assert not any(("dealers in" in n.lower() or "near me" in n.lower() or n.lower().startswith("best")) for n in got)


def test_locality_only_from_known_names_present_in_the_address():
    from vendor_engine.extraction.locality import find_localities
    assert find_localities("5-3-290/7, Main Rd, Hindi Nagar, Goshamahal, Nampally, Hyderabad") == ["Goshamahal", "Nampally"]
    assert find_localities("shop 2, KUKATPALLY housing board") == ["Kukatpally"]
    assert find_localities("Plot 9, Uppalapadu village") == []          # word boundary: not 'Uppal'
    assert find_localities("Hyderabad, Telangana 500001") == []         # the city alone never implies a locality
    page = extract_page(fixture_text("address_and_seo.html"), URL)
    assert [f.value_raw for f in names(page.fields, "locality")] == ["Nampally"]


def test_product_noise_filters():
    from vendor_engine.extraction.pipeline import extract_page as ep
    html = ("<html><head><title>Synthetic Boards</title></head><body><ul>"
            "<li>1 - Plywood</li><li>Plywood</li><li>PLYWOOD DEALER</li><li>Plywood Suppliers</li>"
            "<li>Laminates</li><li>Block Board</li><li>Synthetic Marine Plywood</li><li>2 - Synthetic Teak Veneer</li>"
            "</ul><p>" + "Filler text for length. " * 15 + "</p></body></html>")
    got = {c.name_raw for c in ProductExtractor().extract([ep(html, "https://synthetic-boards.example/products/")])}
    assert got == {"Synthetic Marine Plywood", "Synthetic Teak Veneer"}


def test_vendors_own_name_is_not_stored_as_a_product(session):
    from sqlalchemy import select
    from vendor_engine.crawler.site import PageFetch, SiteResult
    from vendor_engine.storage.enrich import apply_enrichment
    from vendor_engine.storage.models import Product, Vendor, VendorProduct
    from vendor_engine.storage.repo import ingest_urls
    from vendor_engine.storage.seed import seed_categories
    seed_categories(session)
    ingest_urls(session, ["synthetic-boards.example"], {})
    v = session.scalar(select(Vendor))
    v.canonical_name, v.name_normalized = "Synthetic Plywood Traders", "synthetic plywood traders"
    html = ("<html><head><title>x</title></head><body><ul><li>Synthetic Plywood Traders</li>"
            "<li>Synthetic Marine Plywood</li></ul><p>" + "Filler text for length. " * 15 + "</p></body></html>")
    page = extract_page(html, "https://synthetic-boards.example/products/")
    site = SiteResult(start_url=page.url, status="ok", pages=[PageFetch(page.url, "ok")], page_results=[page])
    apply_enrichment(session, v, site)
    assert [p.name_raw for p in session.scalars(select(Product))] == ["Synthetic Marine Plywood"]


# ---- second real-site pass (names, addresses, phones). All inputs SYNTHETIC, shaped like what real sites produced ----
from bs4 import BeautifulSoup  # noqa: E402

from vendor_engine.extraction.address import clean_address_text  # noqa: E402
from vendor_engine.extraction.contact import extract_contacts  # noqa: E402
from vendor_engine.extraction.merge import merge_fields  # noqa: E402
from vendor_engine.normalize.name import name_candidates  # noqa: E402
from vendor_engine.normalize.phone import normalize_phone  # noqa: E402
from vendor_engine.schemas import ExtractedField, PageResult  # noqa: E402


def _addr(raw, url="https://synthetic-shop.example/contact", conf=0.4):
    from vendor_engine.extraction.address import _emit
    return _emit(raw, conf, "html_text", url)


def test_seo_titles_are_not_business_names():
    assert name_candidates("Plywood Dealers") == []
    assert name_candidates("High Quality Plywood Supplier in Hyderabad") == []
    assert name_candidates("Marine Plywood In Hyderabad") == []
    assert name_candidates("Browse 190+ Plywood, Laminate & Interior Products") == []
    assert name_candidates("Contact Information") == []


def test_names_are_extracted_from_inside_headlines():
    assert name_candidates("Synthetic Veneers | Crafted with Precision") == ["Synthetic Veneers"]
    assert name_candidates("About Synthetic Centre") == ["Synthetic Centre"]
    assert name_candidates("Get in Touch with Synthetic Centre") == ["Synthetic Centre"]
    assert name_candidates("Synthetic Centre Location: Top Plywood Store in Hyderabad") == ["Synthetic Centre"]
    assert name_candidates("Gupta Plywood And Hardware") == ["Gupta Plywood And Hardware"]  # real names untouched


def test_domain_match_lifts_name_confidence_and_headline_loses():
    def f(raw, conf=0.4, method="html_title"):
        return ExtractedField(name="business_name", value_raw=raw, confidence=conf, method=method,
                              source_url="https://www.syntheticcentre.example/")
    page = PageResult(url="https://www.syntheticcentre.example/", fields=[
        f("High Quality Plywood Supplier in Hyderabad"), f("About Synthetic Centre")])
    m = merge_fields([page])
    assert m.single["business_name"].value_raw == "Synthetic Centre" and m.single["business_name"].confidence >= 0.6
    only_seo = merge_fields([PageResult(url="u", fields=[f("Plywood Dealers")])])
    assert "business_name" not in only_seo.single  # nothing plausible -> null, not a guess


def test_local_address_beats_head_office_elsewhere_and_parts_agree():
    fields = (_addr("Registered Office:, 16, India Exchange Place, 2nd Floor, Kolkata - 700 001.")
              + _addr("Corporate Office:, 5-5-33/1, Goshamahal, Hyderabad, Telangana 500012."))
    m = merge_fields([PageResult(url="u", fields=fields)])
    s = m.single
    assert "Hyderabad" in s["address"].value_raw and "Kolkata" not in s["address"].value_raw
    assert (s["postal_code"].value_normalized, s["locality"].value_raw, s["city"].value_raw) == ("500012", "Goshamahal", "Hyderabad")


def test_only_non_local_address_gets_its_own_city_and_no_hyderabad_locality():
    m = merge_fields([PageResult(url="u", fields=_addr("Plot 4, Koti Road, Kolkata - 700 001"))])
    assert m.single["city"].value_raw == "Kolkata" and "locality" not in m.single


def test_emails_phones_and_labels_are_stripped_from_addresses():
    assert clean_address_text("shop@synthetic.example, Visit Us, 11-1-325, Aghapura Rd, Nampally, Hyderabad 500012"
                              ) == "11-1-325, Aghapura Rd, Nampally, Hyderabad 500012"
    assert clean_address_text("+919845012367, Goshamahal Location:, Pink house, 5-5-685, Hyderabad 500012"
                              ) == "Pink house, 5-5-685, Hyderabad 500012"


def test_placeholder_and_foreign_phone_numbers_are_rejected():
    assert normalize_phone("+1 234 501 8607") is None       # US-format placeholder seen in a site theme
    assert normalize_phone("1234567890") is None
    assert normalize_phone("9999999999") is None
    assert normalize_phone("+91 98450 12367") == "+919845012367"


def test_other_city_landline_is_low_confidence_but_hyderabad_numbers_are_not():
    html = '<a href="tel:+914443803333">Chennai</a><a href="tel:+914024615877">Hyd</a><a href="tel:+919845012367">Mob</a>'
    got = {f.value_normalized: f.confidence for f in extract_contacts(BeautifulSoup(html, "lxml"), "https://s.example/")}
    assert got["+914443803333"] <= 0.3 and got["+914024615877"] == 0.8 and got["+919845012367"] == 0.8


def test_page_headings_and_copy_do_not_leak_into_addresses():
    assert clean_address_text("Our Brands, 14-1-395, Aghapura Rd, Hyderabad, Telangana - 500001"
                              ) == "14-1-395, Aghapura Rd, Hyderabad, Telangana - 500001"
    assert clean_address_text("HDF Laminate Flooring (Wooden Floor), DN 12-7-134/7/A, Moosapet, Hyderabad 500072"
                              ).startswith("DN 12-7-134/7/A")
    assert clean_address_text(", Our Company Headquaters, Bhandari House, 5-3-496, Top khana Rd, Hyderabad 500012"
                              ).startswith("Bhandari House")
    assert clean_address_text("Ashtok, 15-1-613, Feelkhana, Hyderabad 500012") == "15-1-613, Feelkhana, Hyderabad 500012"
    html = ("<p>The whole sales team received so kindly and treated so friendly who ever wants any plys please get in touch</p>"
            "<p>Road beside Green Hills Rd, Moosapet, Hyderabad, Telangana 500018</p>")
    from vendor_engine.extraction.address import extract_addresses
    got = [f.value_raw for f in extract_addresses(BeautifulSoup(html, "lxml"), "https://s.example/") if f.name == "address"]
    assert got and "kindly" not in got[0] and "Moosapet" in got[0]


def test_template_tokens_are_removed_from_names():
    assert name_candidates("GOODLUCK CROCKERY about_us") == ["GOODLUCK CROCKERY"]


def test_old_city_trade_areas_are_known_localities():
    from vendor_engine.extraction.locality import find_localities
    assert find_localities("Herza Estate, Malakunta, Feelkhana, Hyderabad 500012")[:2] == ["Malakunta", "Feelkhana"]
