"""Tests for URL extraction from untrusted text/HTML/JSON/records."""

from __future__ import annotations

from app.engine.extractor import (
    classify_token,
    clean_token,
    extract_from_html,
    extract_from_json,
    extract_from_records,
    extract_from_text,
    extract_any,
    looks_like_url,
)


def test_extracts_plain_domains_and_urls() -> None:
    text = "Contoh: slotgacor-id.example dan https://bandar.example/x ."
    report = extract_from_text(text, source_name="t")
    urls = [u.original_url for u in report.urls]
    assert "slotgacor-id.example" in urls
    assert "https://bandar.example/x" in urls


def test_trailing_punctuation_is_trimmed() -> None:
    report = extract_from_text("lihat https://example.com/a.", source_name="t")
    assert report.urls[0].original_url == "https://example.com/a"


def test_google_redirect_wrapper_is_unwrapped() -> None:
    text = "https://www.google.com/url?q=https://target.example/landing&sa=D"
    report = extract_from_text(text, source_name="t")
    assert report.urls[0].original_url == "https://target.example/landing"


def test_wrapper_without_target_is_dropped() -> None:
    report = extract_from_text("https://www.google.com/url?sa=D", source_name="t")
    assert report.urls == []
    assert report.skipped


def test_platform_hosts_are_skipped() -> None:
    report = extract_from_text("https://www.youtube.com/watch?v=abc", source_name="t")
    assert report.urls == []
    assert any("platform-host" in reason for _token, reason in report.skipped)


def test_asset_links_are_skipped() -> None:
    report = extract_from_text("https://example.com/logo.png and https://example.com/app.js", source_name="t")
    assert report.urls == []


def test_pseudo_schemes_are_skipped() -> None:
    assert classify_token("mailto:someone@example.com")[0] == "skip"
    assert classify_token("javascript:alert(1)")[0] == "skip"
    assert classify_token("tel:+62123456")[0] == "skip"


def test_clean_token_keeps_trailing_slash() -> None:
    assert clean_token("https://example.com/path/") == "https://example.com/path/"
    assert clean_token("https://example.com/x).") == "https://example.com/x"


def test_duplicates_within_text_are_collapsed() -> None:
    report = extract_from_text("example.com/a and example.com/a again", source_name="t")
    assert len([u for u in report.urls if u.original_url == "example.com/a"]) == 1


def test_html_anchors_are_extracted() -> None:
    html = """
    <html><body>
      <a href="https://one.example/">one</a>
      <a href="mailto:x@y.z">mail</a>
      <a href="https://example.com/banner.png">img</a>
    </body></html>
    """
    report = extract_from_html(html, source_name="doc")
    urls = [u.original_url for u in report.urls]
    assert "https://one.example/" in urls
    assert all("mailto" not in u for u in urls)
    assert all(not u.endswith(".png") for u in urls)


def test_json_extraction_walks_nested_documents() -> None:
    payload = {"data": [{"link": "https://a.example/x"}, {"nested": {"u": "https://b.example/y"}}]}
    report = extract_from_json(payload, source_name="ds")
    urls = sorted(u.original_url for u in report.urls)
    assert urls == ["https://a.example/x", "https://b.example/y"]


def test_record_extraction_uses_named_fields() -> None:
    records = [{"url": "https://r1.example/", "note": "https://ignored.example/"}, {"url": "https://r2.example/"}]
    report = extract_from_records(records, fields=["url"], source_name="csv")
    assert [u.original_url for u in report.urls] == ["https://r1.example/", "https://r2.example/"]


def test_extract_any_detects_json_html_text() -> None:
    assert extract_any('{"url": "https://j.example/"}', source_name="s").urls
    assert extract_any('<a href="https://h.example/">x</a>', source_name="s").urls
    assert extract_any("https://t.example/", source_name="s").urls


def test_looks_like_url() -> None:
    assert looks_like_url("example.com/x") is True
    assert looks_like_url("bukan url") is False
