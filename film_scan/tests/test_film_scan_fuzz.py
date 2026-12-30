"""Property test for `newest_films`, the walk from a feed's `<item>` elements to records.

`feed_read.feed_items`' own properties cover the bytes; this one covers what the film adapter
does with whatever elements survive that parse. Every field is the feed's own text, so each
is generated freely, including the values a hand-picked example would never think of: a
rating of `nan` or `1e400`, a date in another ISO form, a title of whitespace alone. The
records must stay what the page reads: finite ratings, ISO dates, newest first, and writable
as strict JSON.
"""

from __future__ import annotations

import datetime as dt
import json
import math
import sys
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

from hypothesis import given
from hypothesis import strategies as st

_TOOL_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_TOOL_ROOT))

import _film_scan_fuzz_profile  # noqa: E402, F401 - loads the deterministic profile before any @given
import film_scan  # noqa: E402 - import follows the sys.path bootstrap above

_LB = film_scan.LETTERBOXD_NS
# Not re-exported by film_scan (no test needed it before), so spelled as the feed spells it.
_TMDB = "{https://themoviedb.org}"

#: Any text an element can hold. Surrogates are left out because no XML body can carry one,
#: so `feed_items` could never hand such an element over.
_TEXT = st.text(alphabet=st.characters(codec="utf-8"), max_size=16)

#: Ratings: the feed's real shape, numbers Python's `float()` reads as non-finite or zero, and
#: free text.
_RATINGS = st.one_of(
    st.sampled_from(
        ["4.5", "0.0", "0", "-0", "nan", "-inf", "1e400", "Infinity", " 3 "]
    ),
    st.floats().map(repr),
    _TEXT,
)

#: Watched dates: real dates in ISO form, other forms `date.fromisoformat` accepts, and text.
_DATES = st.one_of(
    st.dates().map(dt.date.isoformat),
    st.dates().map(lambda day: day.strftime("%Y%m%d")),
    _TEXT,
)


@st.composite
def _items(draw: st.DrawFn) -> ET.Element:
    """One `<item>`: a diary entry with any subset of its fields, or a list item."""
    item = ET.Element("item")
    fields = {
        _LB + "filmTitle": _TEXT,
        _LB + "watchedDate": _DATES,
        _LB + "filmYear": _TEXT,
        _LB + "memberRating": _RATINGS,
        _LB + "rewatch": st.sampled_from(["Yes", "No", "", " Yes "]),
        _TMDB + "movieId": _TEXT,
    }
    for tag, values in fields.items():
        if draw(st.booleans()):
            ET.SubElement(item, tag).text = draw(values)
    return item


def _lookup(tmdb_id: str) -> str | None:
    """A director and poster stand-in that answers for every id, so both fields fill."""
    return f"found-{tmdb_id}"


class TestNewestFilmsProperties(unittest.TestCase):
    """`newest_films` never raises, and every record it returns is one the page can read."""

    @given(items=st.lists(_items(), max_size=12), count=st.integers(1, 15))
    def test_fuzz_newest_films(self, items: list[ET.Element], count: int) -> None:
        records = film_scan.newest_films(
            items, count, lookup=_lookup, poster_lookup=_lookup
        )
        self.assertLessEqual(len(records), count)
        watched = [record["watched"] for record in records]
        self.assertEqual(watched, sorted(watched, reverse=True))
        for record in records:
            self.assertEqual(record["title"], record["title"].strip())
            self.assertTrue(record["title"])
            dt.date.fromisoformat(record["watched"])
            rating = record["rating"]
            self.assertTrue(
                rating is None or (math.isfinite(rating) and 0.0 < rating <= 5.0)
            )
        # The record file is strict JSON: a NaN or infinity would break the page's parse.
        json.dumps(records, allow_nan=False)


if __name__ == "__main__":  # pragma: no cover - bare-run entry point only
    unittest.main()
