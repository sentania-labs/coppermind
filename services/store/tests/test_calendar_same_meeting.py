"""Two exports of one unchanged meeting are one meeting, never a choice.

The Calendar page once asked "65 meetings need your choice" with two copies that looked the
same and "What differs: the details differ". The conflict test hashed everything in the
meeting, including what a person never sees (alarms, attendee response bookkeeping,
timezone definitions), while the list of differences looked only at a few named properties,
so the app said two files disagreed and could not name a thing. These tests use only
synthetic entries.
"""

import itertools
import json

import pytest
from coppermind_store import calendar_import
from coppermind_store.calendar_archive import CalendarArchive
from coppermind_store.calendar_import import (
    CalendarEvent,
    CalendarProblem,
    Difference,
    EventProvenance,
    _conflict_problem,
    differences,
    merge_with_problems,
    parse_export,
)
from coppermind_store.context_service import ContextService

from services.store.tests.test_calendar_requests import admin_for

ZONE = (
    "BEGIN:VTIMEZONE\r\nTZID:America/Chicago\r\nBEGIN:STANDARD\r\nDTSTART:19701101T020000\r\n"
    "TZOFFSETFROM:-0500\r\nTZOFFSETTO:-0600\r\nTZNAME:CST\r\nRRULE:FREQ=YEARLY;BYMONTH=11;"
    "BYDAY=1SU\r\nEND:STANDARD\r\nEND:VTIMEZONE\r\n"
)
# The same zone written the way another exporter writes it: no yearly rule.
ZONE_OTHER_EXPORTER = (
    "BEGIN:VTIMEZONE\r\nTZID:America/Chicago\r\nBEGIN:STANDARD\r\nDTSTART:19701101T020000\r\n"
    "TZOFFSETFROM:-0500\r\nTZOFFSETTO:-0600\r\nTZNAME:CST\r\nEND:STANDARD\r\nEND:VTIMEZONE\r\n"
)
CASEY = "ATTENDEE;CN=Casey;PARTSTAT=ACCEPTED:mailto:casey@example.com"
DANA = "ATTENDEE;CN=Dana;PARTSTAT=ACCEPTED:mailto:dana@example.com"
ALARM = "BEGIN:VALARM\r\nACTION:DISPLAY\r\nTRIGGER:-PT15M\r\nDESCRIPTION:Reminder\r\nEND:VALARM"


def body(**changes: str) -> str:
    """One synthetic meeting, with any line replaced or added by name."""
    lines = {
        "UID": "UID:m1",
        "SEQUENCE": "SEQUENCE:0",
        "SUMMARY": "SUMMARY:Planning",
        "DTSTART": "DTSTART;TZID=America/Chicago:20261014T090000",
        "DTEND": "DTEND;TZID=America/Chicago:20261014T100000",
        "LOCATION": "LOCATION:Room 2",
        "DESCRIPTION": "DESCRIPTION:Agenda",
        "ORGANIZER": "ORGANIZER;CN=Olive:mailto:olive@example.com",
        "ATTENDEE": f"{CASEY}\r\n{DANA}",
        "DTSTAMP": "DTSTAMP:20261103T100000Z",
    }
    lines.update(changes)
    return "\r\n".join(line for line in lines.values() if line)


def export(text: str, zone: str = ZONE) -> bytes:
    return (
        "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//Test//EN\r\n"
        f"{zone}BEGIN:VEVENT\r\n{text}\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n"
    ).encode()


def meeting(text: str | None = None, zone: str = ZONE, source: str = "") -> CalendarEvent:
    found = parse_export("calendar", "one.ics", export(text or body(), zone))[0]
    if source:
        found = found.model_copy(
            update={
                "provenance": [
                    EventProvenance(
                        source_id=source, filename=source, entry=source, imported_at=source
                    )
                ]
            }
        )
    return found


# Things that differ between two exports of the same unchanged meeting and that nobody sees.
INVISIBLE = {
    "an alarm": body(DTSTAMP=f"DTSTAMP:20261117T100000Z\r\n{ALARM}"),
    "attendee response bookkeeping": body(
        ATTENDEE=f"{CASEY.replace('CN=Casey;', 'CN=Casey;RSVP=TRUE;CUTYPE=INDIVIDUAL;')}\r\n{DANA}"
    ),
    "a scheduling status on an attendee": body(
        ATTENDEE=f"{CASEY.replace('CN=Casey;', 'CN=Casey;SCHEDULE-STATUS=2.0;')}\r\n{DANA}"
    ),
    "an assistant sending for the organizer": body(
        ORGANIZER='ORGANIZER;SENT-BY="mailto:asst@example.com";CN=Olive:mailto:olive@example.com'
    ),
    "the attendees in another order": body(ATTENDEE=f"{DANA}\r\n{CASEY}"),
    "properties in another order": "\r\n".join(reversed(body().split("\r\n"))).replace(
        f"{DANA}\r\n{CASEY}", f"{CASEY}\r\n{DANA}"
    ),
    "a created stamp": body(DTSTAMP="CREATED:20261001T000000Z"),
    "a provider's own property": body(DTSTAMP="X-MICROSOFT-CDO-BUSYSTATUS:BUSY"),
    "a busy or free flag": body(DTSTAMP="TRANSP:OPAQUE"),
    "a classification": body(DTSTAMP="CLASS:PUBLIC"),
    "a priority": body(DTSTAMP="PRIORITY:5"),
    "an html copy of the description": body(DTSTAMP="X-ALT-DESC;FMTTYPE=text/html:<p>Agenda</p>"),
    "a plain confirmed status": body(DTSTAMP="STATUS:CONFIRMED"),
    "a different response": body(
        ATTENDEE=f"{CASEY}\r\n{DANA.replace('PARTSTAT=ACCEPTED', 'PARTSTAT=DECLINED')}"
    ),
    "the domain in capitals": body(
        ATTENDEE=f"{CASEY.replace('example.com', 'EXAMPLE.com')}\r\n{DANA}"
    ),
    "trailing blanks in the description": body(DESCRIPTION="DESCRIPTION:Agenda  "),
    "the same moment written in UTC": body(
        DTSTART="DTSTART:20261014T140000Z", DTEND="DTEND:20261014T150000Z"
    ),
}
# What a person can see, changed.
VISIBLE = {
    "title": (body(SUMMARY="SUMMARY:Planning, again"), "Planning", "Planning, again"),
    "start time": (body(DTSTART="DTSTART;TZID=America/Chicago:20261014T091500"), None, None),
    "end time": (body(DTEND="DTEND;TZID=America/Chicago:20261014T103000"), None, None),
    "location": (body(LOCATION="LOCATION:Room 9"), "Room 2", "Room 9"),
    "description": (body(DESCRIPTION="DESCRIPTION:A new agenda"), "Agenda", "A new agenda"),
    "status": (body(DTSTAMP="STATUS:TENTATIVE"), "confirmed", "tentative"),
    "organizer": (
        body(ORGANIZER="ORGANIZER;CN=Pat:mailto:pat@example.com"),
        "Olive (olive@example.com)",
        "Pat (pat@example.com)",
    ),
    "attendees": (
        body(ATTENDEE=f"{CASEY}\r\nATTENDEE;CN=Eli:mailto:eli@example.com"),
        "Dana (dana@example.com)",
        "Eli (eli@example.com)",
    ),
    "repeating pattern": (
        body(DTSTAMP="RRULE:FREQ=WEEKLY;BYDAY=WE"),
        "",
        "FREQ=WEEKLY;BYDAY=WE (America/Chicago)",
    ),
}


def test_what_makes_two_exports_of_one_unchanged_meeting_hash_differently():
    """The cause: the hash covers every property and parameter, the difference list a few."""
    base = meeting()
    hashed = {
        name: meeting(text).semantic_hash != base.semantic_hash for name, text in INVISIBLE.items()
    }
    other_zone = meeting(zone=ZONE_OTHER_EXPORTER).semantic_hash != base.semantic_hash
    # Everything here was already told apart by the hash, so each was a conflict before.
    for name in (
        "an alarm",
        "attendee response bookkeeping",
        "a scheduling status on an attendee",
        "an assistant sending for the organizer",
        "the attendees in another order",
        "a created stamp",
        "a provider's own property",
        "a busy or free flag",
        "a classification",
        "a priority",
        "an html copy of the description",
        "a plain confirmed status",
        "the domain in capitals",
        "trailing blanks in the description",
        "the same moment written in UTC",
    ):
        assert hashed[name], name
    assert other_zone
    # And the old difference list could not name any of the first four, or a timezone block.
    assert differences(base, meeting(zone=ZONE_OTHER_EXPORTER)) == []


@pytest.mark.parametrize("name", INVISIBLE)
def test_a_change_nobody_sees_is_the_same_meeting_and_never_a_conflict(name):
    stored = meeting(source="2026-11-03")
    incoming = meeting(INVISIBLE[name], source="2026-11-17")

    assert differences(incoming, stored) == []
    merged, problems = merge_with_problems({stored.identity: stored}, [incoming])

    assert problems == []
    kept = merged[stored.identity]
    # The stored copy stays in use unless the response changed, and both files witness it.
    newest = name in {"a different response", "a busy or free flag"}
    assert kept.component == (incoming if newest else stored).component
    assert [p.source_id for p in kept.provenance] == ["2026-11-03", "2026-11-17"]


def test_a_different_timezone_definition_alone_is_not_a_conflict():
    stored = meeting(source="2026-11-03")
    incoming = meeting(zone=ZONE_OTHER_EXPORTER, source="2026-11-17")

    merged, problems = merge_with_problems({stored.identity: stored}, [incoming])

    assert problems == []
    assert len(merged[stored.identity].provenance) == 2


@pytest.mark.parametrize("label", VISIBLE)
def test_a_real_difference_is_named_and_shows_both_values(label):
    text, was, now = VISIBLE[label]
    stored, incoming = meeting(), meeting(text)

    found = differences(incoming, stored)

    assert [item.label for item in found] == [label]
    if was is not None:
        assert (found[0].stored, found[0].incoming) == (was, now)
    else:
        assert found[0].stored != found[0].incoming
        assert found[0].kind == "time"
    merged, problems = merge_with_problems({stored.identity: stored}, [incoming])
    assert [p.version for p in problems] == [incoming.semantic_hash]
    assert label in problems[0].reason
    assert "the details differ" not in problems[0].reason
    assert merged[stored.identity] == stored


def test_a_different_response_keeps_the_later_files_copy_in_use():
    declined = body(ATTENDEE=f"{CASEY}\r\n{DANA.replace('PARTSTAT=ACCEPTED', 'PARTSTAT=DECLINED')}")
    stored, incoming = meeting(source="2026-11-03"), meeting(declined, source="2026-11-17")

    merged, problems = merge_with_problems({stored.identity: stored}, [incoming])

    assert problems == []
    kept = merged[stored.identity]
    dana = next(p for p in kept.people if "dana" in p.address)
    assert dana.participation == "DECLINED"
    assert [p.source_id for p in kept.provenance] == ["2026-11-03", "2026-11-17"]


NEWEST_WINS = {
    "a meeting link": "X-GOOGLE-CONFERENCE:https://meet.example.com/abc",
    "a url": "URL:https://example.com/meeting",
    "a category": "CATEGORIES:Work",
    "a free or busy flag": "TRANSP:TRANSPARENT",
}


@pytest.mark.parametrize("name", NEWEST_WINS)
def test_a_changed_link_url_category_or_busy_flag_never_asks_and_the_later_file_wins(name):
    stored = meeting(source="2026-11-03")
    incoming = meeting(body(DTSTAMP=NEWEST_WINS[name]), source="2026-11-17")

    assert differences(incoming, stored) == []
    merged, problems = merge_with_problems({stored.identity: stored}, [incoming])

    assert problems == []
    kept = merged[stored.identity]
    assert kept.component == incoming.component
    assert [p.source_id for p in kept.provenance] == ["2026-11-03", "2026-11-17"]


def test_a_name_that_is_only_the_address_is_no_name():
    named = body(ATTENDEE="ATTENDEE;CN=eli@example.com:mailto:eli@example.com")
    bare = body(ATTENDEE="ATTENDEE:mailto:eli@example.com")

    assert differences(meeting(named), meeting(bare)) == []


def test_the_later_received_file_wins_whatever_order_the_files_are_processed_in():
    declined = body(ATTENDEE=f"{CASEY}\r\n{DANA.replace('PARTSTAT=ACCEPTED', 'PARTSTAT=DECLINED')}")
    earlier, later = meeting(source="2026-11-03"), meeting(declined, source="2026-11-17")

    def dana(found):
        return next(p for p in found.people if "dana" in p.address).participation

    # The later file is processed first and the earlier one second: the later one still wins.
    merged, problems = merge_with_problems({later.identity: later}, [earlier])
    assert problems == []
    assert dana(merged[later.identity]) == "DECLINED"
    assert [p.source_id for p in merged[later.identity].provenance] == ["2026-11-03", "2026-11-17"]
    # And in the other order the same copy is in use.
    merged, _ = merge_with_problems({earlier.identity: earlier}, [later])
    assert dana(merged[earlier.identity]) == "DECLINED"


def excluding(zone: str, day: str = "20261021T090000") -> str:
    return body(DTSTAMP=(f"RRULE:FREQ=WEEKLY\r\nEXDATE;TZID={zone}:{day}"))


def test_a_recurrence_date_in_another_zone_is_a_different_date():
    chicago = meeting(excluding("America/Chicago"))
    new_york = meeting(excluding("America/New_York"))

    found = differences(new_york, chicago)

    assert [item.label for item in found] == ["repeating pattern"]
    assert found[0].stored != found[0].incoming
    _, problems = merge_with_problems({chicago.identity: chicago}, [new_york])
    assert len(problems) == 1


def test_a_recurrence_date_written_in_another_zone_for_the_same_moment_is_the_same():
    chicago = meeting(excluding("America/Chicago", "20261021T090000"))
    new_york = meeting(excluding("America/New_York", "20261021T100000"))

    assert differences(new_york, chicago) == []


def test_a_name_only_difference_between_the_same_people_is_labelled_for_what_it_is():
    named = body(ATTENDEE="ATTENDEE;CN=Eli Park:mailto:eli@example.com")
    bare = body(ATTENDEE="ATTENDEE:mailto:eli@example.com")

    found = differences(meeting(named), meeting(bare))

    assert [item.label for item in found] == ["attendee names"]
    assert (found[0].stored, found[0].incoming) == ("eli@example.com", "Eli Park (eli@example.com)")
    assert [item.label for item in differences(meeting(bare), meeting(body()))] == ["attendees"]


def test_a_difference_nobody_sees_other_than_a_response_leaves_the_stored_copy_alone():
    stored = meeting(source="2026-11-03")
    incoming = meeting(INVISIBLE["an alarm"], source="2026-11-17")

    merged, _ = merge_with_problems({stored.identity: stored}, [incoming])

    assert merged[stored.identity].component == stored.component


def test_an_identical_reimport_raises_nothing():
    stored = meeting(source="2026-11-03")
    incoming = meeting(source="2026-11-17")

    merged, problems = merge_with_problems({stored.identity: stored}, [incoming])

    assert problems == []
    assert [p.source_id for p in merged[stored.identity].provenance] == ["2026-11-03", "2026-11-17"]


@pytest.mark.parametrize(
    ("was", "now", "shown"),
    [
        ("DURATION:PT1H", "DURATION:PT2H", ("after 1:00:00", "after 2:00:00")),
        ("DTEND:20261014T150000Z", "DURATION:PT2H", ("2026-10-14T15:00:00+00:00", "after 2:00:00")),
    ],
)
def test_an_end_given_as_a_length_is_shown_in_plain_words(was, now, shown):
    base = body(DTEND="", DTSTART="DTSTART:20261014T140000Z")
    stored = meeting(base.replace("SEQUENCE:0", f"SEQUENCE:0\r\n{was}"))
    incoming = meeting(base.replace("SEQUENCE:0", f"SEQUENCE:0\r\n{now}"))

    found = differences(incoming, stored)

    assert [item.label for item in found] == ["end time"]
    assert (found[0].stored, found[0].incoming) == shown
    assert found[0].kind == "text"


def test_a_repeating_meeting_moved_to_another_named_zone_shows_both_zones():
    weekly = body(DTSTAMP="RRULE:FREQ=WEEKLY")
    elsewhere = weekly.replace("TZID=America/Chicago", "TZID=US/Central")
    zone = ZONE.replace("America/Chicago", "US/Central")
    stored = meeting(weekly)
    incoming = parse_export("calendar", "two.ics", export(elsewhere, ZONE + zone))[0]

    found = differences(incoming, stored)

    assert [item.label for item in found] == ["repeating pattern"]
    assert found[0].stored == "FREQ=WEEKLY (America/Chicago)"
    assert found[0].incoming == "FREQ=WEEKLY (US/Central)"


def test_several_real_differences_are_all_named():
    stored = meeting()
    incoming = meeting(body(SUMMARY="SUMMARY:Planning II", LOCATION="LOCATION:Room 9"))

    assert [item.label for item in differences(incoming, stored)] == ["title", "location"]


def test_a_conflict_is_raised_exactly_when_something_shows_and_never_without_a_difference():
    """The page can never say two copies disagree while naming nothing."""
    texts = [body(), *INVISIBLE.values(), *(text for text, _, _ in VISIBLE.values())]
    for left, right in itertools.permutations(texts, 2):
        stored, incoming = meeting(left), meeting(right)
        found = differences(incoming, stored)
        _, problems = merge_with_problems({stored.identity: stored}, [incoming])
        assert bool(problems) == bool(found)
        assert all(item.stored != item.incoming for item in found)
        for problem in problems:
            assert found
            assert "the details differ" not in problem.reason
    with pytest.raises(ValueError):
        _conflict_problem(meeting(), meeting(), [])


def test_a_newer_revision_still_wins_over_a_copy_that_looks_the_same():
    stored = meeting()
    newer = meeting(body(SEQUENCE="SEQUENCE:1"))

    merged, problems = merge_with_problems({stored.identity: stored}, [newer])

    assert problems == []
    assert merged[stored.identity].sequence == 1


# -- the Calendar import, end to end ------------------------------------------------------


def drop(archive: CalendarArchive, name: str, *texts: str, zone: str = ZONE):
    data = (
        "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//Test//EN\r\n"
        + zone
        + "".join(f"BEGIN:VEVENT\r\n{text}\r\nEND:VEVENT\r\n" for text in texts)
        + "END:VCALENDAR\r\n"
    )
    receipt = archive.submit("calendar", name, data.encode())
    assert archive.process(receipt.id).state == "succeeded"
    return receipt


def uid(text: str, number: int) -> str:
    return text.replace("UID:m1", f"UID:m{number}")


@pytest.fixture
def archive(tmp_path):
    return CalendarArchive(tmp_path / "state")


def test_a_second_export_of_the_same_meetings_raises_nothing(archive):
    first = [uid(body(), n) for n in range(5)]
    second = [uid(INVISIBLE["an alarm"], n) for n in range(5)]
    one = drop(archive, "nov-3.ics", *first)
    two = drop(archive, "nov-17.ics", *second)

    assert archive.catalog().conflicts == []
    assert archive.receipts()[0].kept_count == 0
    for stored in archive.catalog().events.page(None):
        # Both files are witnesses of every meeting, as before for identical copies.
        assert {p.source_id for p in stored.provenance} == {one.id, two.id}


def test_a_response_only_change_between_two_files_raises_nothing_and_uses_the_later(archive):
    declined = body(ATTENDEE=f"{CASEY}\r\n{DANA.replace('PARTSTAT=ACCEPTED', 'PARTSTAT=DECLINED')}")
    one = drop(archive, "nov-3.ics", body())
    two = drop(archive, "nov-17.ics", declined)

    assert archive.catalog().conflicts == []
    (stored,) = archive.catalog().events.page(None)
    assert {p.source_id for p in stored.provenance} == {one.id, two.id}
    dana = next(p for p in stored.people if "dana" in p.address)
    assert dana.participation == "DECLINED"


def pre_upgrade(monkeypatch, archive):
    """Two exports of three meetings: two identical to a person, one really different.

    The earlier release treated every difference it could hash as a conflict, which is
    reproduced here by making the comparison say the copies differ.
    """
    real = calendar_import.differences

    def raw(event, previous):
        return real(event, previous) or [Difference(label="x", stored="", incoming="")]

    first = [uid(body(), n) for n in range(3)]
    second = [
        uid(INVISIBLE["an alarm"], 0),
        uid(INVISIBLE["a created stamp"], 1),
        uid(body(LOCATION="LOCATION:Room 9"), 2),
    ]
    drop(archive, "nov-3.ics", *first)
    with monkeypatch.context() as patch:
        patch.setattr(calendar_import, "differences", raw)
        drop(archive, "nov-17.ics", *second)
    assert len(archive.catalog().conflicts) == 3


def test_open_choices_that_show_nothing_close_by_themselves_and_the_real_one_stays(
    archive, monkeypatch
):
    pre_upgrade(monkeypatch, archive)
    before = {e.identity: e for e in archive.catalog().events.page(None)}

    assert archive.settle_same_meeting_conflicts() == 2

    open_ones = archive.catalog().conflicts
    assert [event.uid for event in open_ones] == ["m2"]
    after = {e.identity: e for e in archive.catalog().events.page(None)}
    # No stored copy changes except that the second file now witnesses the meeting.
    for identity, event in before.items():
        assert after[identity].component == event.component
        assert after[identity].title == event.title
    assert {len(after[i].provenance) for i in after if after[i].uid != "m2"} == {2}
    assert len(after[[i for i in after if after[i].uid == "m2"][0]].provenance) == 1
    assert archive.settle_same_meeting_conflicts() == 0


def test_a_choice_the_owner_already_made_is_not_undone(archive, monkeypatch):
    pre_upgrade(monkeypatch, archive)
    held = archive.catalog().conflicts
    answered = next(e for e in held if e.uid == "m1")
    archive.dismiss_conflict(answered.identity, answered.conflict_version)
    taken = next(e for e in held if e.uid == "m2")
    # Choosing the other copy for the real one replaces the stored copy, as before.
    other = admin_for(archive)._saved_incoming(
        taken.identity,
        taken.conflict_version,
        {r.id: r for r in archive.receipts()},
    )
    archive.choose_incoming(taken.identity, taken.conflict_version, other[0])

    assert archive.settle_same_meeting_conflicts() == 1  # only m0 was still open

    assert archive.catalog().conflicts == []
    stored = archive.catalog().events[taken.identity]
    assert stored.component == other[0].component
    assert "Room 9" in stored.component


def test_the_other_copy_is_read_back_from_its_file_when_none_was_kept(archive, monkeypatch):
    pre_upgrade(monkeypatch, archive)
    import shutil

    shutil.rmtree(archive.root / "conflict-incoming")

    assert archive.settle_same_meeting_conflicts() == 2
    assert [event.uid for event in archive.catalog().conflicts] == ["m2"]


async def test_the_page_never_lists_a_choice_that_shows_nothing(archive, monkeypatch):
    pre_upgrade(monkeypatch, archive)

    shown = (await admin_for(archive).attention())["conflicts"]

    assert [c["title"] for c in shown] == ["Planning"]
    only = shown[0]
    assert only["differs"] == "location"
    assert only["differences"] == [
        {"label": "location", "stored": "Room 2", "incoming": "Room 9", "kind": "text"}
    ]
    assert all(c["differences"] for c in shown)


def test_the_upgrade_settles_once_and_a_failure_never_stops_the_store(archive, monkeypatch):
    pre_upgrade(monkeypatch, archive)
    state: dict = {}
    service = type(
        "Service",
        (),
        {
            "archive": archive,
            "read": lambda self, name, default: state.get(name, default),
            "write": lambda self, name, value: state.__setitem__(name, value),
        },
    )()

    def broken():
        raise OSError("disk went away")

    monkeypatch.setattr(archive, "settle_same_meeting_conflicts", broken)
    ContextService.settle_calendar_conflicts(service)
    assert state == {}
    assert len(archive.catalog().conflicts) == 3

    monkeypatch.undo()
    ContextService.settle_calendar_conflicts(service)
    assert state["calendar-same-meeting"]["closed"] == 2
    assert len(archive.catalog().conflicts) == 1
    calls = []
    monkeypatch.setattr(archive, "settle_same_meeting_conflicts", lambda: calls.append(1))
    ContextService.settle_calendar_conflicts(service)
    assert calls == []


def test_the_problem_a_conflict_reports_is_plain_words(archive):
    problem = merge_with_problems(
        {meeting().identity: meeting()}, [meeting(body(LOCATION="LOCATION:Room 9"))]
    )[1][0]

    assert isinstance(problem, CalendarProblem)
    assert "conflicts with the stored event: location." in problem.reason
    assert json.loads(problem.model_dump_json())["version"]
