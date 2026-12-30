"""Property tests for `feed_items`: a third party's bytes reach expat through it.

The contract under test is the one the adapters rely on: whatever the body, `feed_items`
either returns `<item>` elements or raises `ValueError`, which every caller already catches
around its fetch. Any other exception escapes the caller's handler as a traceback instead of
the adapter's clean "unreadable feed" exit, so the properties allow `ValueError` and nothing
else; `ET.ParseError` included, since `feed_items` documents that it converts that one.

Three shapes of input: arbitrary bytes, structured near-RSS documents (deep nesting, thousands
of attributes, entity-like and markup-like text, any declared encoding, several transport
encodings), and a DOCTYPE placed anywhere, which must always be refused.
"""

from __future__ import annotations

import string
import sys
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

from hypothesis import example, given
from hypothesis import strategies as st

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import _feed_read_fuzz_profile  # noqa: E402, F401 - loads the deterministic profile before any @given
import feed_read  # noqa: E402 - import follows the sys.path bootstrap above

#: The guard's own message: a prolog DOCTYPE must be refused by `_DoctypeRefusingBuilder`
#: itself, not merely fail to parse for some other reason.
_REFUSAL = "refusing to parse XML with a DOCTYPE declaration"

#: The deepest nesting and the most attributes one generated document carries. Far past any
#: real feed (a real Letterboxd item nests three deep and carries none), and small enough that
#: a hundred examples stay well inside a second each.
_MAX_DEPTH = 3000
_MAX_ATTRIBUTES = 2000

#: Names a document may declare as its encoding: text codecs expat handles, ones it refuses,
#: names Python has no codec for, and Python codecs that are not text encodings at all. The
#: last two once escaped `feed_items` as `LookupError`.
_KNOWN_ENCODING_NAMES = (
    "utf-8",
    "UTF-16",
    "iso-8859-1",
    "us-ascii",
    "utf-32",
    "cp1252",
    "shift_jis",
    "idna",
    "rot13",
    "base64",
    "zlib",
    "hex",
    "no-such-codec",
    "",
)

#: How the generated text is turned into bytes. UTF-16 with and without a byte-order mark,
#: because expat auto-detects both, and one single-byte encoding.
_TRANSPORTS = ("utf-8", "utf-16", "utf-16-le", "utf-16-be", "latin-1")

#: Fragments that look like entities or markup to a parser: predefined and numeric
#: references, out-of-range and surrogate code points, an undefined entity, bare ampersands,
#: CDATA and comment delimiters, and characters XML treats specially.
_ENTITY_LIKE = st.sampled_from(
    [
        "&amp;",
        "&lt;",
        "&#65;",
        "&#x41;",
        "&#0;",
        "&#xD800;",
        "&#x110000;",
        "&#99999999999;",
        "&undefined;",
        "&",
        "&#;",
        "]]>",
        "<![CDATA[x]]>",
        "<!-- c -->",
        "<?pi x?>",
        "\x85",
        "\u2028",
        "￾",
    ]
)

#: Any text UTF-8 can carry: no lone surrogates, which no transport encoding can carry.
_PLAIN_TEXT = st.text(alphabet=st.characters(codec="utf-8"), max_size=20)

_TEXT = st.lists(st.one_of(_ENTITY_LIKE, _PLAIN_TEXT), max_size=8).map("".join)

_ENCODING_NAMES = st.one_of(
    st.sampled_from(_KNOWN_ENCODING_NAMES),
    st.text(alphabet=string.ascii_letters + string.digits + "-_.", max_size=12),
)

#: Well-formed DOCTYPE declarations: bare, with an internal subset declaring an entity (the
#: "billion laughs" shape), and with each kind of external identifier.
_DOCTYPES = st.sampled_from(
    [
        "<!DOCTYPE rss>",
        '<!DOCTYPE rss [<!ENTITY x "y">]>',
        '<!DOCTYPE rss SYSTEM "x.dtd">',
        '<!DOCTYPE rss PUBLIC "-//X//EN" "x.dtd">',
        '<!DOCTYPE rss [<!ENTITY a "aa"><!ENTITY b "&a;&a;">]>',
    ]
)

#: What the prolog may legally hold around a DOCTYPE.
_PROLOG_MISC = st.lists(
    st.sampled_from(["\n", "  ", "<!-- c -->", "<?pi data?>"]), max_size=4
).map("".join)

_FEED_BODY = (
    '<rss version="2.0"><channel><item><title>&x;</title></item></channel></rss>'
)

#: The falsifiers this property's structured sibling found, kept as permanent seeds: an XML
#: declaration naming a codec Python lacks, or one that is not a text encoding, escaped as
#: LookupError.
LOOKUP_FALSIFIERS = (
    b'<?xml version="1.0" encoding="no-such-codec"?><rss/>',
    b'<?xml version="1.0" encoding="rot13"?><rss/>',
    b'<?xml version="1.0" encoding="zlib"?><rss/>',
)


def _encode(text: str, transport: str) -> bytes:
    """`text` in `transport`, with any character it cannot carry as a character reference."""
    return text.encode(transport, errors="xmlcharrefreplace")


def _items_or_none(body: bytes) -> list[ET.Element] | None:
    """`feed_items(body)`, or None when it raises the contract's `ValueError`.

    Any other exception propagates and fails the property. A returned list must hold only
    `<item>` elements, because the adapters read item fields from every one of them.
    """
    try:
        items = feed_read.feed_items(body)
    except ValueError:
        return None
    assert all(item.tag == "item" for item in items)
    return items


@st.composite
def _near_rss_documents(draw: st.DrawFn) -> bytes:
    """An RSS-shaped document stretched along every axis a hostile body could stretch."""
    depth = draw(st.integers(0, _MAX_DEPTH))
    attribute_count = draw(st.integers(0, _MAX_ATTRIBUTES))
    # A repeated attribute name is a well-formedness error expat must report, not crash on.
    duplicate = ' a0="dup"' if attribute_count and draw(st.booleans()) else ""
    attributes = "".join(f' a{i}="{i}"' for i in range(attribute_count)) + duplicate
    text = draw(_TEXT)
    item = f"<item><title>{text}</title>{'<n>' * depth}{text}{'</n>' * depth}</item>"
    items = item * draw(st.integers(0, 3))
    declaration = ""
    if draw(st.booleans()):
        declaration = f'<?xml version="1.0" encoding="{draw(_ENCODING_NAMES)}"?>'
    document = (
        f'{declaration}<rss version="2.0"><channel{attributes}>{items}</channel></rss>'
    )
    return _encode(document, draw(st.sampled_from(_TRANSPORTS)))


@st.composite
def _prolog_doctype_documents(draw: st.DrawFn) -> bytes:
    """A feed whose prolog holds a well-formed DOCTYPE, in any transport encoding."""
    transport = draw(st.sampled_from(_TRANSPORTS))
    # Latin-1 needs its declaration, or expat reads it as UTF-8; the UTF-16 forms are
    # detected from the bytes, so for them the declaration is optional.
    declaration = '<?xml version="1.0"?>' if draw(st.booleans()) else ""
    if transport == "latin-1":
        declaration = '<?xml version="1.0" encoding="iso-8859-1"?>'
    before, doctype, after = draw(_PROLOG_MISC), draw(_DOCTYPES), draw(_PROLOG_MISC)
    return _encode(f"{declaration}{before}{doctype}{after}{_FEED_BODY}", transport)


#: The three input shapes the properties below draw from, named at module level.
ARBITRARY_BODIES = st.binary(max_size=4096)
NEAR_RSS_DOCUMENTS = _near_rss_documents()
PROLOG_DOCTYPE_DOCUMENTS = _prolog_doctype_documents()


class TestFeedItemsProperties(unittest.TestCase):
    """`feed_items` returns items or raises `ValueError`, for any body at all."""

    # The examples are `LOOKUP_FALSIFIERS`, one each.
    @given(body=ARBITRARY_BODIES)
    @example(body=LOOKUP_FALSIFIERS[0])
    @example(body=LOOKUP_FALSIFIERS[1])
    @example(body=LOOKUP_FALSIFIERS[2])
    def test_fuzz_feed_items(self, body: bytes) -> None:
        _items_or_none(body)

    @given(body=NEAR_RSS_DOCUMENTS)
    def test_near_rss_documents_yield_items_or_value_error(self, body: bytes) -> None:
        _items_or_none(body)

    @given(body=PROLOG_DOCTYPE_DOCUMENTS)
    def test_a_prolog_doctype_is_refused_by_the_guard(self, body: bytes) -> None:
        with self.assertRaises(ValueError) as caught:
            feed_read.feed_items(body)
        self.assertEqual(str(caught.exception), _REFUSAL)

    @given(
        doctype=_DOCTYPES,
        position=st.sampled_from(["channel", "item", "title", "after-root"]),
        transport=st.sampled_from(_TRANSPORTS),
    )
    def test_a_doctype_anywhere_else_is_refused(
        self, doctype: str, position: str, transport: str
    ) -> None:
        # Outside the prolog a DOCTYPE is not a declaration but a syntax error, so expat
        # rejects it before the guard is consulted. Either way it never yields an item.
        pieces = {
            "channel": f"<rss><channel>{doctype}<item/></channel></rss>",
            "item": f"<rss><channel><item>{doctype}</item></channel></rss>",
            "title": f"<rss><channel><item><title>{doctype}</title></item></channel></rss>",
            "after-root": f"<rss><channel><item/></channel></rss>{doctype}",
        }
        with self.assertRaises(ValueError):
            feed_read.feed_items(_encode(pieces[position], transport))


if __name__ == "__main__":  # pragma: no cover - bare-run entry point only
    unittest.main()
