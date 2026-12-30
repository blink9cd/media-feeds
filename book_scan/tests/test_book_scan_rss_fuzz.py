"""Property test for `newest_books`, the walk from a shelf feed's `<item>` elements to records.

`feed_read.feed_items`' own properties cover the bytes; this one covers what the book adapter
does with whatever elements survive that parse. Every field is Goodreads' own text, so each is
generated freely, including values a hand-picked example would never think of: a rating of
`99`, `-3` or `1_0`, a date in another RFC-822 shape, a cover URL on another scheme. The
records must stay what the page reads: whole-star ratings 1 to 5, ISO read dates newest first,
https covers only, and writable as strict JSON.

The ``test_book_scan_`` prefix is load-bearing: one mypy pass covers every tool folder in the
project, so test basenames must be unique across it.
"""

from __future__ import annotations

import datetime as dt
import json
import sys
import unittest
import xml.etree.ElementTree as ET
from email.utils import format_datetime
from pathlib import Path

from hypothesis import example, given
from hypothesis import strategies as st

_TOOL_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_TOOL_ROOT))
sys.path.insert(0, str(_TOOL_ROOT.parent / "feed_read"))

import _book_scan_fuzz_profile  # noqa: E402, F401 - loads the deterministic profile before any @given
import book_scan  # noqa: E402 - import follows the sys.path bootstrap above
import feed_read  # noqa: E402 - import follows the sys.path bootstrap above

#: Any text UTF-8 can carry: no lone surrogates, which no XML body can deliver.
_TEXT = st.text(alphabet=st.characters(codec="utf-8"), max_size=16)

#: Ratings: the feed's real shape, numbers `int()` reads but no card can show, and text.
_RATINGS = st.one_of(
    st.sampled_from(["0", "1", "5", "6", "99", "-3", "1_0", " 4 ", "4.0", "٣"]),
    st.integers().map(str),
    _TEXT,
)

#: Read dates: RFC-822 dates as Goodreads writes them, ISO dates, and text.
_DATES = st.one_of(
    st.datetimes(timezones=st.just(dt.timezone.utc)).map(format_datetime),
    st.dates().map(dt.date.isoformat),
    _TEXT,
)

#: Cover URLs: a real-shaped one, the placeholder, other schemes, and text.
_COVERS = st.one_of(
    st.sampled_from(
        [
            "https://images.example/books/1._SX318_.jpg",
            "https://images.example/nophoto/book/111x148.png",
            "http://images.example/books/1.jpg",
            "javascript:alert(1)",
            "https:///no-host.jpg",
        ]
    ),
    _TEXT,
)


@st.composite
def _items(draw: st.DrawFn) -> ET.Element:
    """One shelf `<item>` carrying any subset of the fields the adapter reads."""
    item = ET.Element("item")
    fields = {
        "title": _TEXT,
        "author_name": _TEXT,
        "book_id": _TEXT,
        "book_published": _TEXT,
        "user_rating": _RATINGS,
        "user_read_at": _DATES,
        "user_date_added": _DATES,
        "book_large_image_url": _COVERS,
    }
    for tag, values in fields.items():
        if draw(st.booleans()):
            ET.SubElement(item, tag).text = draw(values)
    return item


def _rated_item(rating: str) -> ET.Element:
    """A dated item carrying `rating`, for the falsifiers kept as seeds."""
    item = ET.Element("item")
    ET.SubElement(item, "title").text = "T"
    ET.SubElement(item, "author_name").text = "A"
    ET.SubElement(item, "user_rating").text = rating
    ET.SubElement(item, "user_read_at").text = "Sat, 1 Aug 2026 00:00:00 +0000"
    return item


class TestNewestBooksProperties(unittest.TestCase):
    """`newest_books` never raises, and every record it returns is one the page can read."""

    # The examples are the falsifiers found while writing this property, kept as
    # permanent seeds: a rating `int()` reads but no card can show.
    @given(items=st.lists(_items(), max_size=12), count=st.integers(1, 15))
    @example(items=[_rated_item("99")], count=1)
    @example(items=[_rated_item("-3")], count=1)
    @example(items=[_rated_item("1_0")], count=1)
    def test_fuzz_newest_books(self, items: list[ET.Element], count: int) -> None:
        records = book_scan.newest_books(items, count)
        self.assertLessEqual(len(records), count)
        read = [record["read"] or "" for record in records]
        self.assertEqual(read, sorted(read, reverse=True))
        for record in records:
            self.assertTrue(record["title"])
            self.assertTrue(record["author"])
            self.assertIsNotNone(record["read"])
            dt.date.fromisoformat(record["read"] or "")
            self.assertIn(record["rating"], (None, 1, 2, 3, 4, 5))
            cover = record["cover"]
            self.assertTrue(
                cover is None or feed_read.https_url_or_none(cover) == cover
            )
        # The record file is strict JSON, which the page parses whole.
        json.dumps(records, allow_nan=False)


if __name__ == "__main__":  # pragma: no cover - bare-run entry point only
    unittest.main()
