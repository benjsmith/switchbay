"""Documents and feeds from outside the workspace are parsed without
entity expansion, and feed addresses cannot name local files."""

from __future__ import annotations

import xml.etree.ElementTree as ET

import pytest

from switchbay import ingest_prep, safexml, streams

BILLION_LAUGHS = (
    '<?xml version="1.0"?><!DOCTYPE lolz ['
    '<!ENTITY a "aaaaaaaaaa">'
    '<!ENTITY b "&a;&a;&a;&a;&a;&a;&a;&a;&a;&a;">'
    '<!ENTITY c "&b;&b;&b;&b;&b;&b;&b;&b;&b;&b;">'
    "]><lolz>&c;</lolz>"
)
EXTERNAL_ENTITY = (
    '<?xml version="1.0"?><!DOCTYPE d [<!ENTITY x SYSTEM "file:///etc/hostname">]>'
    "<d>&x;</d>"
)
FEED = (
    '<?xml version="1.0" encoding="utf-8"?><rss version="2.0"><channel>'
    "<title>t</title><item><title>one</title><link>https://example.com/1</link>"
    "<guid>g1</guid><description>d</description></item></channel></rss>"
)


@pytest.mark.parametrize("doc", [BILLION_LAUGHS, EXTERNAL_ENTITY])
@pytest.mark.parametrize("as_bytes", [False, True])
def test_a_doctype_is_refused(doc, as_bytes):
    data = doc.encode() if as_bytes else doc
    with pytest.raises(ET.ParseError):
        safexml.fromstring(data)


def test_plain_documents_still_parse():
    assert safexml.fromstring(FEED).tag == "rss"
    assert safexml.fromstring(FEED.encode()).tag == "rss"
    assert safexml.fromstring("<a><b>x</b></a>").find("b").text == "x"


def test_malformed_input_is_a_parse_error():
    with pytest.raises(ET.ParseError):
        safexml.fromstring("<a><b></a>")


def test_a_feed_with_entities_is_rejected_as_unparseable():
    with pytest.raises(ValueError, match="feed parse failed"):
        streams._parse_feed({"id": "a", "provider": "rss"}, BILLION_LAUGHS, {})


def test_ingested_xml_with_a_doctype_is_not_expanded():
    text = ingest_prep.readable_xml(BILLION_LAUGHS.encode())
    assert "aaaaaaaaaa" * 5 not in text


@pytest.mark.parametrize("url", [
    "file:///etc/passwd", "ftp://example.com/feed", "gopher://x/", "//example.com/feed", "",
])
def test_a_feed_address_must_be_http(url):
    with pytest.raises(ValueError, match="http"):
        streams.add_account(
            provider="rss", label="x", workspace="/tmp/w", fields={"url": url},
        )


def test_a_web_feed_address_is_accepted(tmp_path):
    acct = streams.add_account(
        provider="rss", label="x", workspace=str(tmp_path),
        fields={"url": "https://example.com/feed.xml"},
    )
    assert acct["url"] == "https://example.com/feed.xml"
