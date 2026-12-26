"""The rule for a cover URL a page may be handed as an image source.

The store's artwork URL is remote input that ends up in an `<img src>`, so cover_art
records one only when `is_recordable_url` admits it. This is a copy of the shared
`bounded_fetch` library's `https_url_or_none`, kept because cover_art depends on nothing
outside its own folder (`cover_art.md`, "Why this is its own folder").
`tests/test_fetch_parity.py` runs both on the same cases and fails when they disagree.
"""

from __future__ import annotations

import unicodedata
import urllib.parse

# The only scheme a recorded cover URL may carry. The value is destined for an
# `<img src>` on a page, so anything else (`javascript:`, `data:`, `file:`, or plain
# `http:`) is a string the page must never be handed, whatever the store said.
_RECORDABLE_SCHEME = "https"

# Unicode general categories starting with this letter are the control, format,
# surrogate, private-use, and unassigned characters: none belongs in a URL, and a
# genuine artwork URL never contains one.
_UNSAFE_CATEGORY_PREFIX = "C"


def is_recordable_url(url: str) -> bool:
    """Whether a cover URL may be recorded for a page to use as an image source.

    Admitted: an `https` URL with a non-empty ASCII host that encodes as IDNA, an
    optional valid port, an ASCII path and query, no userinfo, and no backslash or `%`
    in its netloc. Refused: every other scheme, a scheme-relative `//host`, an empty
    host, a `user:password@` prefix, a port that is no number or is out of range, and
    any string carrying whitespace or a Unicode `C*` character (control, format,
    surrogate, private use, unassigned). The backslash is refused because `urlsplit`
    reads it as a host character while a browser reads it as `/`, so the page would
    load from a host this rule never saw; the `%` because a browser decodes it, so the
    host it loads is again not the one read here. There is deliberately no allowlist of
    vendor hosts: the rule is about what a page can safely be handed, not about which
    CDN is currently in use.

    The character scan runs on the raw string and comes before the parse, because the
    parser is not a filter: `urlsplit` silently strips tab, carriage return, and line
    feed before it parses, so a URL smuggling a header break parses clean, and it
    never looks at a NUL, an escape, or a zero-width mark at all. What
    the parser does refuse, with a `ValueError` (a malformed bracketed host, say), is
    refused here too.
    """
    if any(
        char.isspace() or unicodedata.category(char).startswith(_UNSAFE_CATEGORY_PREFIX)
        for char in url
    ):
        return False
    try:
        parts = urllib.parse.urlsplit(url)
    except ValueError:
        return False
    return (
        parts.scheme == _RECORDABLE_SCHEME
        and parts.username is None
        and parts.password is None
        # Where a browser and urlsplit disagree on the host (see the docstring).
        and "\\" not in parts.netloc
        and "%" not in parts.netloc
        and all(part.isascii() for part in (parts.netloc, parts.path, parts.query))
        and _has_usable_host_and_port(parts)
    )


def _has_usable_host_and_port(parts: urllib.parse.SplitResult) -> bool:
    """Whether `parts` names a host that encodes as IDNA, and a valid port or none."""
    if not parts.hostname:
        return False
    try:
        _ = parts.port  # Reading it is what validates it.
        parts.hostname.encode("idna")
    # UnicodeError, the encoder's, is a ValueError, as the port's own refusal is.
    except ValueError:
        return False
    return True
