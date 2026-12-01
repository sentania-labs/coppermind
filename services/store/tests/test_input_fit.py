"""What is sent to the model is cut to its limit, the least useful parts first."""

import asyncio
import copy
from typing import Any

from coppermind_store import input_fit

DECISION = "Casey Doe agreed on 2026-10-14 to approve the budget. Action item: Casey will send it."


def note_of(sections=400):
    filler = "General discussion of the roadmap, staffing and the quarter ahead. " * 3
    parts = [f"## Section {i}\n\n{filler}" for i in range(sections)]
    parts[sections // 2] = f"## Decisions\n\n{DECISION}"
    return "# Planning notes\n\nA long working session.\n\n" + "\n\n".join(parts)


def test_a_note_that_fits_is_sent_as_it_is():
    assert input_fit.condense_body("Short note.", 500) == ("Short note.", 0)


def test_a_long_note_keeps_its_start_its_headings_and_the_parts_that_carry_decisions():
    body = note_of()
    text, left = input_fit.condense_body(body, 6000, {"Casey Doe"})
    assert len(text) <= 6000
    assert text.startswith("# Planning notes\n\nA long working session.")
    assert DECISION in text
    assert "## Section 7" in text
    assert "characters of the note left out" in text
    assert 0 < left < len(body)


def test_the_names_a_note_is_about_decide_which_paragraphs_are_kept():
    plain = "\n\n".join(f"Paragraph {i} about nothing in particular, " * 5 for i in range(300))
    named = plain.replace("Paragraph 150 about", "Paragraph 150 with Morgan Lee about")
    text, _ = input_fit.condense_body(named, 3000, {"Morgan Lee"})
    assert "Paragraph 150 with Morgan Lee" in text


def test_cutting_is_the_same_every_time():
    body = note_of()
    assert input_fit.condense_body(body, 5000, {"Casey Doe"}) == input_fit.condense_body(
        body, 5000, {"Casey Doe"}
    )


def test_the_note_is_the_last_thing_cut():
    body = note_of(200)
    result: dict[str, Any] = {
        "note": {"body": body, "frontmatter": {}},
        "events": [
            {"event_id": str(n), "people": [{"contact_id": f"c{n}", "name": "X" * 40}]}
            for n in range(40)
        ],
        "dossiers": [
            {"id": "1", "name": "Casey Doe", "aliases": [], "emails": [], "facts": ["f"] * 30},
            {"id": "2", "name": "Nobody", "aliases": [], "emails": [], "facts": ["f"] * 30},
        ],
        "tags": {"alpha": "the first tag " * 20, "beta": "the second tag " * 20},
        "tag_aliases": {"a": "alpha"},
        "contact_corrections": {"c1": {}, "c39": {}},
    }
    # A limit the cheaper cuts cannot reach alone: the note has to give up text as well.
    spare = copy.deepcopy(result)
    input_fit.keep_meetings(spare, 5, lambda e: 0)
    input_fit.keep_named_people(spare, "Casey Doe was there", 10)
    input_fit.plain_tags(spare)
    limit = input_fit.size_of(spare) - 5000
    order = [
        input_fit.Step("meetings", lambda: input_fit.keep_meetings(result, 5, lambda e: 0)),
        input_fit.Step(
            "people", lambda: input_fit.keep_named_people(result, "Casey Doe was there", 10)
        ),
        input_fit.Step("tags", lambda: input_fit.plain_tags(result)),
        input_fit.Step("note", lambda: input_fit.cut_body(result, body, limit, set())),
    ]
    left = asyncio.run(input_fit.fit(result, limit, order))
    assert input_fit.size_of(result) <= limit
    assert left == ["meetings", "people", "tags", "note"]
    assert result["note"]["body_left_out"] > 0 and DECISION in result["note"]["body"]
    assert [e["event_id"] for e in result["events"]] == ["0", "1", "2", "3", "4"]
    assert result["contact_corrections"] == {"c1": {}}
    assert [d["id"] for d in result["dossiers"]] == ["1"] and len(
        result["dossiers"][0]["facts"]
    ) == 10
    assert result["tags"] == {"alpha": "", "beta": ""} and result["tag_aliases"] == {}
    assert result["left_out"] == left


def test_nothing_is_cut_from_a_request_that_fits():
    result = {"note": {"body": "x", "frontmatter": {}}, "events": [], "dossiers": []}
    assert asyncio.run(input_fit.fit(result, 1000, [input_fit.Step("note", lambda: True)])) == []
    assert "left_out" not in result


def test_the_nearest_meetings_and_the_ones_tied_to_the_note_are_kept():
    events = [{"event_id": str(n), "people": [], "d": abs(n - 7)} for n in range(10)]
    result = {"events": list(events), "contact_corrections": {}}
    linked = {"2"}
    input_fit.keep_meetings(result, 3, lambda e: (0 if e["event_id"] in linked else 1, e["d"]))
    assert [e["event_id"] for e in result["events"]] == ["2", "6", "7"]


def test_the_owner_is_told_in_plain_words_what_was_left_out_and_what_to_do():
    said = input_fit.notice(["meetings", "note"], 142300, 60000)
    assert "142,300 characters" in said and "60,000" in said
    assert "start of the note" in said and "meetings further from the note's time" in said
    assert "max_input_chars" in said and "shorten it" in said
    kept = input_fit.notice(["people", "tags"], 90000, 60000)
    assert "read in full" in kept and "pages about people the note does not name" in kept
    assert input_fit.notice([], 10, 60000) == ""


def test_parts_are_counted_without_their_text():
    parts = input_fit.parts_of(
        {"note": {"body": "secret words", "frontmatter": {"a": 1}}, "events": [], "tags": {}}
    )
    assert parts["note"] == len('"secret words"') and "secret" not in input_fit.describe(parts)


def test_a_note_is_cut_down_to_the_least_worth_reading_before_it_is_given_up_on():
    body = note_of(300)
    result: dict[str, Any] = {"note": {"body": body, "frontmatter": {}}, "events": []}
    # Room for the properties and less than the shortest piece of the note that is worth reading.
    limit = input_fit.size_of({**result, "note": {"body": "", "frontmatter": {}}}) + 100
    left = asyncio.run(
        input_fit.fit(
            result,
            limit,
            [input_fit.Step("note", lambda: input_fit.cut_body(result, body, limit, set()))],
        )
    )
    assert left == ["note"]
    assert len(result["note"]["body"]) <= input_fit.MIN_BODY
    # Cutting stops there rather than going on for ever: it is still over, and says so.
    assert input_fit.size_of(result) > limit


def test_a_short_note_is_never_cut():
    result: dict[str, Any] = {"note": {"body": "Casey attended.", "frontmatter": {}}, "events": []}
    assert not input_fit.cut_body(result, "Casey attended.", 10, set())


def test_a_meeting_that_comes_more_than_once_counts_once_and_the_floor_is_kept():
    events: list[dict[str, Any]] = [
        {"event_id": e, "people": []} for e in ("a", "a", "b", "c", "d")
    ]
    result: dict[str, Any] = {"events": list(events), "contact_corrections": {}}
    assert input_fit.keep_meetings(result, 2, lambda e: "abcd".index(e["event_id"]))
    assert [e["event_id"] for e in result["events"]] == ["a", "a", "b"]
    assert not input_fit.keep_meetings(result, 2, lambda e: 0)
