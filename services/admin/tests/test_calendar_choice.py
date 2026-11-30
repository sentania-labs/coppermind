"""A Calendar choice names what differs and shows it on both sides, or is not asked at all."""

from __future__ import annotations

import re

from services.admin.tests.harness import VIEWS
from services.admin.tests.harness import admin as admin

FILES = VIEWS["calendar"]["files"]


def conflict(**changes):
    version = {"title": "Budget review", "start": "2026-11-12T13:00:00+00:00", "end": ""}
    return {
        "id": "e1",
        "version": "v1",
        "title": "Budget review",
        "stored": version | {"file": "nov-3.ics", "added": "2026-11-03T10:00:00+00:00"},
        "incoming": version | {"file": "nov-17.ics", "added": "2026-11-17T10:00:00+00:00"},
        "differs": "location, start time",
        "differences": [
            {"label": "location", "stored": "Room 2", "incoming": "Room 9", "kind": "text"},
            {
                "label": "start time",
                "stored": "2026-11-12T13:00:00+00:00",
                "incoming": "2026-11-12T14:30:00+00:00",
                "kind": "time",
            },
        ],
    } | changes


def page(admin, *conflicts):
    client, _, store = admin
    store.answers["calendar"] = VIEWS["calendar"] | {"conflicts": list(conflicts)}
    response = client.get("/admin/calendar")
    assert response.status_code == 200
    return response.text


def test_a_real_difference_is_named_and_both_values_are_shown(admin):
    text = page(admin, conflict())

    assert "1 meeting needs your choice" in text
    assert "What differs: location, start time." in text
    for value in ("Room 2", "Room 9"):
        assert f"<mark>{value}</mark>" in text
    # Each side marks its own start, in the owner's zone, and the two are not alike.
    marked = re.findall(r"<mark>([^<]*(?:am|pm)[^<]*)</mark>", text)
    assert len(marked) == 2
    assert marked[0] != marked[1]
    assert "the details differ" not in text
    assert text.count("Use this one") == 2


def test_an_attendee_difference_says_who_only_one_file_has(admin):
    text = page(
        admin,
        conflict(
            differs="attendees",
            differences=[
                {
                    "label": "attendees",
                    "stored": "",
                    "incoming": "Eli (eli@example.com)",
                    "kind": "text",
                }
            ],
        ),
    )

    assert "Invited only in this file" in text
    assert "<mark>Eli (eli@example.com)</mark>" in text
    assert "<mark><i>nothing</i></mark>" in text


def test_a_name_only_difference_is_not_called_an_invitation(admin):
    text = page(
        admin,
        conflict(
            differs="attendee names",
            differences=[
                {
                    "label": "attendee names",
                    "stored": "eli@example.com",
                    "incoming": "Eli Park (eli@example.com)",
                    "kind": "text",
                }
            ],
        ),
    )

    assert "Attendee names" in text
    assert "Invited only in this file" not in text
    assert "<mark>Eli Park (eli@example.com)</mark>" in text
