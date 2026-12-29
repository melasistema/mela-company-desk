"""Signed e-invoices (.p7m): taking the invoice out of its signature.

The signature is not verified. SDI has done that before it delivers an invoice, and whether a
signature is valid says nothing about the figures.
"""

from __future__ import annotations

import base64
import binascii
import re

from asn1crypto import cms  # type: ignore[import-untyped]

from ..base import NotRead


def unwrap(data: bytes) -> bytes:
    """The XML inside. A file that is not signed after all is returned as it is."""
    for _ in range(4):  # a document can be signed more than once, one signature in the other
        if data.lstrip(b"\xef\xbb\xbf \t\r\n").startswith(b"<") or data[:2] in (
                b"\xff\xfe", b"\xfe\xff"):
            return data
        data = signed_content(data)
    raise NotRead("is signed too many times")


def signed_content(data: bytes) -> bytes:
    """What was signed, of any kind."""
    try:
        if not data.startswith(b"\x30"):
            data = base64.b64decode(re.sub(rb"-----[^-]+-----|\s", b"", data), validate=True)
        content = cms.ContentInfo.load(data)["content"]["encap_content_info"]["content"].native
    except (ValueError, TypeError, KeyError, AttributeError, binascii.Error):
        content = None
    if not isinstance(content, bytes) or not content:
        raise NotRead("is not a readable .p7m file, or holds only the signature")
    return content
