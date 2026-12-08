from conftest import fixture_text
from vendor_engine.extraction.merge import merge_fields
from vendor_engine.extraction.pipeline import extract_page


def by_name(fields, name):
    return [f for f in fields if f.name == name]


def test_jsonld_fields_have_high_confidence_and_provenance():
    page = extract_page(fixture_text("jsonld_business.html"), "https://synthetic-plywood.example/")
    name = by_name(page.fields, "business_name")
    assert max(f.confidence for f in name) == 0.9
    top = max(name, key=lambda f: f.confidence)
    assert top.value_raw == "Synthetic Plywood Traders Pvt Ltd" and top.method == "jsonld"
    assert top.source_url == "https://synthetic-plywood.example/"
    phone = by_name(page.fields, "phone")[0]
    assert phone.value_normalized == "+919845012367"
    assert by_name(page.fields, "postal_code")[0].value_normalized == "500001"
    assert by_name(page.fields, "latitude")[0].value_normalized == "17.385"
    assert by_name(page.fields, "hours")[0].value_raw == "Mo-Sa 09:00-19:00"
    assert not page.js_required and page.platform is None


def test_missing_data_is_absent_not_invented():
    page = extract_page(fixture_text("js_shell.html"), "https://shell.example/")
    assert by_name(page.fields, "phone") == [] and by_name(page.fields, "email") == []
    assert by_name(page.fields, "address") == []


def test_html_contacts_address_and_false_positives():
    page = extract_page(fixture_text("contact_html_only.html"), "https://synthetic-laminates.example/contact")
    assert {f.value_normalized for f in by_name(page.fields, "phone")} == {"+919845012311"}
    assert {f.value_normalized for f in by_name(page.fields, "email")} == {"sales@synthetic-laminates.example"}
    addrs = by_name(page.fields, "address")
    assert len(addrs) == 1 and "Synthetic Market Road" in addrs[0].value_raw  # order-number line ignored
    assert addrs[0].method == "html_address_tag"
    assert by_name(page.fields, "postal_code")[0].value_normalized == "500002"
    assert by_name(page.fields, "city")[0].value_raw == "Hyderabad"


def test_js_shell_detected():
    assert extract_page(fixture_text("js_shell.html"), "https://shell.example/").js_required is True


def test_marketplace_template_detected():
    assert extract_page(fixture_text("indiamart_template.html"), "https://x.example/").platform == "indiamart"


def test_title_fallback_skips_generic_segments():
    page = extract_page(fixture_text("contact_html_only.html"), "https://x.example/")
    titles = [f for f in by_name(page.fields, "business_name") if f.method == "html_title"]
    assert titles[0].value_raw == "Synthetic Laminates" and titles[0].confidence == 0.4


def test_merge_prefers_confidence_and_dedupes_contacts():
    a = extract_page(fixture_text("jsonld_business.html"), "https://synthetic-plywood.example/")
    b = extract_page(fixture_text("jsonld_business.html"), "https://synthetic-plywood.example/about")
    m = merge_fields([a, b])
    assert m.single["business_name"].value_raw == "Synthetic Plywood Traders Pvt Ltd"
    assert len(m.phones) == 1 and len(m.emails) == 1
