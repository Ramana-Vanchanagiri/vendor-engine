from vendor_engine.normalize.email import normalize_email
from vendor_engine.normalize.name import normalize_name
from vendor_engine.normalize.phone import normalize_phone
from vendor_engine.normalize.url import dedupe_key, get_domain, normalize_url


def test_phone_formats_normalize_to_e164():
    assert normalize_phone("098450 12367") == "+919845012367"
    assert normalize_phone("+91 98450-12367") == "+919845012367"
    assert normalize_phone("9845012367") == "+919845012367"


def test_invalid_phone_is_none_not_invented():
    assert normalize_phone("12345") is None
    assert normalize_phone("call us") is None


def test_email_normalization_and_asset_rejection():
    assert normalize_email(" Sales@Example.COM ") == "sales@example.com"
    assert normalize_email("mailto:a@b.co?subject=x") == "a@b.co"
    assert normalize_email("logo@2x.png") is None
    assert normalize_email("not-an-email") is None


def test_url_normalization():
    # trailing slash is preserved: some real sites 404 without it
    assert normalize_url("HTTPS://WWW.Example.com/About/?utm_source=x&b=2&a=1#top") == \
        "https://www.example.com/About/?a=1&b=2"
    assert normalize_url("https://a.example/about") == "https://a.example/about"
    assert normalize_url("https://a.example") == "https://a.example/"
    assert dedupe_key("https://a.example/about/") == dedupe_key("https://a.example/about")
    assert normalize_url("/x", base="https://a.example/y/") == "https://a.example/x"
    assert normalize_url("mailto:a@b.co") is None
    assert normalize_url("javascript:void(0)") is None
    assert get_domain("https://www.Example.com/x") == "example.com"


def test_name_normalization_strips_legal_suffix_only_at_end():
    assert normalize_name("Synthetic Plywood Traders Pvt. Ltd.") == "synthetic plywood traders"
    assert normalize_name("Co-op Ply & Boards Private Limited") == "co op ply and boards"
    assert normalize_name("Pvt Ltd") is None
