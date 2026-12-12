"""Parse XML from outside the workspace without entity expansion.

Feeds and ingested documents come from other people. The standard
library parser expands internal entities, so a small document can be
made to expand into gigabytes (the "billion laughs" case), and an
external entity declaration is an attempt to read a file or a URL.
Neither is needed to read a feed or a document, so any document type
declaration is refused. The error is a ParseError, which callers already
handle for malformed input.
"""

from __future__ import annotations

import xml.etree.ElementTree as ET
from xml.parsers import expat


class ForbiddenXml(ET.ParseError):
    """The document carries a DOCTYPE or an entity declaration."""


def _refuse(*_args: object) -> None:
    raise ForbiddenXml("XML with a DOCTYPE or entity declaration is not accepted")


def fromstring(data: str | bytes) -> ET.Element:
    """ET.fromstring, after refusing a DOCTYPE or an entity declaration."""
    parser = expat.ParserCreate()
    parser.StartDoctypeDeclHandler = _refuse
    parser.EntityDeclHandler = _refuse
    parser.ExternalEntityRefHandler = _refuse
    try:
        parser.Parse(data, True)
    except expat.ExpatError:
        # Malformed input: let ElementTree raise its own ParseError.
        pass
    return ET.fromstring(data)
