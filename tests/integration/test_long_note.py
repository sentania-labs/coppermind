"""A long note is never left stuck: what is sent is cut to fit, and the owner is told why."""

import json
import logging

import httpx
import pytest
from coppermind_store import context_service, input_fit
from coppermind_store.context_service import same_evidence
from coppermind_store.enrichment_models import Suggestion
from coppermind_store.model_provider import ModelProvider

from coppermind.store_protocol import CreateNote
from tests.integration.test_context_enrichment import configure

LIMIT = 60000
DECISION = "Casey Doe agreed on 2026-10-14 to approve the budget. Action item: Casey will send it."


def long_body(paragraphs: int = 1200) -> str:
    filler = "General discussion of the roadmap, staffing and the quarter ahead. " * 4
    parts = [f"## Section {i}\n\n{filler}" for i in range(paragraphs)]
    parts[paragraphs // 2] = f"## Decisions\n\n{DECISION}"
    return "# Planning notes\n\nA long working session.\n\n" + "\n\n".join(parts)


def asked(context):
    """Every request that reaches the model, as the evidence it carried."""
    seen: list[dict] = []

    def serve(request):
        if request.method == "GET":
            return httpx.Response(200, json={"data": [{"id": "test-model"}]})
        evidence = json.loads(json.loads(request.content)["messages"][-1]["content"])
        seen.append(evidence)
        answer = {
            "suggestions": [
                {
                    "kind": "filename",
                    "value": "Planning with Casey",
                    "reason": "The calendar event",
                    "event_ids": [evidence["events"][0]["event_id"]],
                }
            ],
            "unresolved": [],
        }
        return httpx.Response(
            200,
            json={
                "choices": [{"finish_reason": "stop", "message": {"content": json.dumps(answer)}}]
            },
        )

    context.provider = ModelProvider(httpx.MockTransport(serve))
    return seen


async def a_job(store, body, frontmatter=None, prepare=None):
    context = await configure(store)
    seen = asked(context)
    if prepare:
        prepare(context)
    note = await store.create_note(
        CreateNote(
            title="Planning", body=body, frontmatter={"date": "2026-10-14", **(frontmatter or {})}
        )
    )
    job = context.load_job(await context.queue_note(note.id, force=True))
    return context, seen, job


def people(count, per_event=1):
    return [
        {
            "name": f"Person {n} Example",
            "address": f"mailto:person{n}@example.test",
            "contact_id": f"c{n}",
        }
        for n in range(count)
    ][:per_event]


async def test_a_note_longer_than_the_limit_is_read_in_part_and_filled_in(store, caplog):
    body = long_body()
    assert len(body) > 2 * LIMIT
    context, seen, job = await a_job(store, body)
    caplog.set_level(logging.INFO)
    await context.run_job(job)
    assert job.state == "suggested", (job.error, job.error_rule)
    sent = seen[0]
    assert len(json.dumps(sent, ensure_ascii=False)) <= LIMIT
    # The start, the headings and the paragraph that carries the decision reach the model.
    assert sent["note"]["body"].startswith("# Planning\n\n# Planning notes\n\nA long working")
    assert DECISION in sent["note"]["body"] and "## Section 10" in sent["note"]["body"]
    assert "note" in sent["left_out"] and sent["note"]["body_left_out"] > 0
    # What the owner reads, and what the job and the log record.
    assert job.input_size > LIMIT and job.input_limit == LIMIT
    assert job.input_parts["note"] > LIMIT
    assert f"{job.input_size:,} characters and the model reads {LIMIT:,} at once" in job.trimmed
    assert "max_input_chars" in job.trimmed and "shorten it" in job.trimmed
    cut = [r.getMessage() for r in caplog.records if "was cut to fit" in r.getMessage()]
    assert len(cut) == 1 and "left_out=" in cut[0] and "parts=note:" in cut[0]
    assert "Casey" not in cut[0] and "roadmap" not in cut[0]
    # The same note asked again is cut the same way, so approving a suggestion later still works.
    assert same_evidence(await context.evidence(job), job.evidence)
    assert body in (await store.get_note(job.note_id)).body


async def test_an_ordinary_note_is_sent_whole_and_says_nothing(store):
    context, seen, job = await a_job(store, "Casey attended.")
    await context.run_job(job)
    assert job.state == "suggested"
    assert "left_out" not in seen[0] and "body_left_out" not in seen[0]["note"]
    assert job.trimmed == "" and job.fit_version == input_fit.FIT_VERSION


def meetings(count, attendees=25, description=""):
    """Synthetic calendar candidates around the note's day, as the calendar returns them."""
    return [
        {
            "event_id": f"{n:064x}",
            "calendar_id": "calendar",
            "uid": f"meeting-{n}",
            "occurrence": f"2026-10-{13 + n % 3:02d}T{8 + n % 9:02d}:00:00-05:00",
            "title": f"Meeting {n} about the quarter",
            "description": description,
            "start": f"2026-10-{13 + n % 3:02d}T{8 + n % 9:02d}:00:00-05:00",
            "end": f"2026-10-{13 + n % 3:02d}T{9 + n % 9:02d}:00:00-05:00",
            "people": [
                {
                    "address": f"mailto:p{n}-{m}@example.test",
                    "name": f"Person {n} {m} Example",
                    "role": "invitee",
                    "participation": "ACCEPTED",
                    "contact_id": f"{n * 1000 + m:064x}",
                }
                for m in range(attendees)
            ],
        }
        for n in range(count)
    ]


def dossiers(count, facts=40, named=()):
    """Synthetic people pages: the ones in `named` are mentioned by the note, the rest are not."""
    return [
        {
            "id": f"{n:032x}",
            "kind": "person",
            "name": named[n] if n < len(named) else f"Nobody {n} Example",
            "aliases": [],
            "emails": [f"nobody{n}@example.test"],
            "path": f"People/Person {n}.md",
            "version": 1,
            "facts": [
                {"predicate": "interest", "value": f"Fact {n}-{k}: " + "detail " * 40}
                for k in range(facts)
            ],
        }
        for n in range(count)
    ]


async def test_many_meetings_around_the_note_are_cut_to_the_nearest_and_the_note_stays_whole(
    store,
):
    many = meetings(150)

    async def around(note, descriptions=False):
        return many

    context, seen, job = await a_job(
        store,
        "Casey attended.",
        prepare=lambda context: setattr(context, "recording_calendar_candidates", around),
    )
    await context.run_job(job)
    assert job.state == "suggested", (job.error, job.error_rule)
    sent = seen[0]
    assert len(json.dumps(sent, ensure_ascii=False)) <= LIMIT
    assert 1 <= len(sent["events"]) <= 5 and sent["left_out"] == ["meetings"]
    assert sent["note"]["body"].endswith("Casey attended.\n")
    assert "meetings further from the note's time" in job.trimmed
    assert "read in full" in job.trimmed


async def test_the_meeting_tied_to_the_note_is_kept_when_meetings_are_cut(store):
    many = meetings(150)
    chosen = many[97]["event_id"]

    async def around(note, descriptions=False):
        return many

    context, seen, job = await a_job(
        store,
        "Casey attended.",
        prepare=lambda context: setattr(context, "recording_calendar_candidates", around),
    )
    context.write(
        "associations", {job.note_id: {"events": [chosen], "contacts": [], "attendees": []}}
    )
    await context.run_job(job)
    assert job.state == "suggested", (job.error, job.error_rule)
    assert chosen in [event["event_id"] for event in seen[0]["events"]]


async def test_pages_about_people_the_note_does_not_name_are_cut_first(store, monkeypatch):
    many = dossiers(20, named=("Casey Doe",))

    async def relevant(context, note, ledger=None):
        return many

    monkeypatch.setattr(context_service, "relevant", relevant)
    context, seen, job = await a_job(store, "Casey Doe attended.")
    await context.run_job(job)
    assert job.state == "suggested", (job.error, job.error_rule)
    sent = seen[0]
    assert len(json.dumps(sent, ensure_ascii=False)) <= LIMIT
    assert [d["name"] for d in sent["dossiers"]] == ["Casey Doe"]
    assert sent["left_out"] == ["people"] and "body_left_out" not in sent["note"]
    assert "pages about people the note does not name" in job.trimmed


async def test_a_note_that_cannot_fit_even_cut_is_told_plainly_in_review(store, caplog):
    context, seen, job = await a_job(store, "Casey attended.")
    config = context.config()
    config.assignments["enrichment"].max_input_chars = 2000
    context.save_config(config)
    # What goes with every note (its properties and the fields to fill) is larger than the limit.
    job = context.load_job(await context.queue_note(job.note_id, force=True))
    caplog.set_level(logging.INFO)
    await context.run_job(job)
    await context.tick()
    done = context.load_job(job.id)
    assert done.state == "failed" and done.error_rule == "input-limit"
    assert done.attempts == done.attempt_limit == 2 and seen == []
    assert "max_input_chars" in done.plain and "shorten the note" in done.plain
    assert f"{done.input_size:,} characters" in done.plain and "2,000" in done.plain
    failed = [
        r.getMessage() for r in caplog.records if "failed: rule=input-limit" in r.getMessage()
    ]
    assert len(failed) == 2 and f"size={done.input_size} limit=2000 parts=note:" in failed[0]
    assert any(
        "outcome=failed rule=input-limit attempts=2" in r.getMessage() for r in caplog.records
    )
    # Review says so on the note's card, in the owner's words.
    row = await context.review_notes.row(
        await _row(store, done.note_id), None, done, True, True, {}, [], {}
    )
    assert row["fill_in"] == {"text": done.plain, "problem": True}
    # The owner raises the limit, and the note is tried again by itself.
    config = context.config()
    config.assignments["enrichment"].max_input_chars = LIMIT
    context.save_config(config)
    await context.tick()
    assert [j.state for j in sorted(context.jobs(), key=lambda j: j.created_at)][-2:] == [
        "failed",
        "suggested",
    ]


async def test_a_note_stuck_before_the_upgrade_is_filled_in_by_itself(store, caplog):
    body = long_body()
    context, seen, job = await a_job(store, body)
    # What the earlier release left behind: failed for size, on every try, never fitted.
    job.state, job.attempts, job.attempt_limit = "failed", 2, 2
    job.set_error("too long", "input-limit", 350195, LIMIT)
    job.fit_version = 0
    context.save_job(job)
    assert context.load_job(job.id).outcome == "failed"
    await context.tick()
    jobs = sorted(context.jobs(), key=lambda j: j.created_at)
    assert [j.state for j in jobs] == ["failed", "suggested"], [(j.state, j.error) for j in jobs]
    assert jobs[1].trimmed and jobs[1].fit_version == input_fit.FIT_VERSION
    assert len(json.dumps(seen[0], ensure_ascii=False)) <= LIMIT


async def test_review_says_when_a_note_was_read_in_part(store):
    context, seen, job = await a_job(store, long_body())
    await context.run_job(job)
    row = await context.review_notes.row(
        await _row(store, job.note_id), None, job, True, True, {}, [], {}
    )
    assert row["fill_in"]["problem"] is False and "max_input_chars" in row["fill_in"]["text"]


async def _row(store, note_id):
    from coppermind.db.models import Note

    async with store.session_factory() as session:
        return await session.get(Note, note_id)


async def test_a_second_suggestion_on_a_note_read_in_part_is_not_called_stale(store):
    context, seen, job = await a_job(store, long_body())
    await context.run_job(job)
    assert job.state == "suggested" and job.evidence["left_out"]
    job.result.suggestions = [
        Suggestion(kind="field", field="account", value="Acme", reason="first", quote="roadmap"),
        Suggestion(kind="field", field="type", value="work", reason="second", quote="roadmap"),
    ]
    context.save_job(job)
    confirm = {"id": job.id, "confirmation": "Apply selected suggestion", "accept_link_risk": True}
    await context.approve({**confirm, "index": 0})
    after = context.load_job(job.id)
    assert after.state == "suggested", (after.state, after.error)
    assert after.evidence["note"]["body"] != (await store.get_note(job.note_id)).body
    assert (await store.get_note(job.note_id)).frontmatter["account"] == ["Acme"]
    await context.approve({**confirm, "index": 1})
    last = context.load_job(job.id)
    assert last.state == "applied", (last.state, last.error)


async def test_a_reviewed_note_too_long_for_the_people_job_says_only_what_was_cut(store):
    context = await configure(store)
    sent = []

    def serve(request):
        if request.method == "GET":
            return httpx.Response(200, json={"data": [{"id": "test-model"}]})
        sent.append(request)
        return httpx.Response(500)

    context.provider = ModelProvider(httpx.MockTransport(serve))
    note = await store.create_note(
        CreateNote(
            title="Reviewed", body=long_body(), frontmatter={"reviewed": True, "account": "Acme"}
        )
    )
    config = context.config()
    config.assignments["enrichment"].max_input_chars = 2000
    context.save_config(config)
    await context.tick()
    jobs = [j for j in context.jobs() if j.note_id == note.id and j.purpose == "dossier"]
    assert len(jobs) == 1 and jobs[0].error_rule == "input-limit" and sent == []
    plain = jobs[0].plain
    assert "people and companies" in plain and "2,000" in plain
    assert "everything else left out" not in plain and "meetings" not in jobs[0].error
    assert "transcript excerpts were cut" in jobs[0].error


@pytest.mark.parametrize("when", ["2026-10-14", "2026-10-14T09:00:00"])
async def test_an_all_day_event_is_cut_before_a_meeting_with_a_time(store, when):
    # Whether or not the note says what time its meeting was, an event with no time of day
    # never ranks as the nearest one.
    many = meetings(150)
    many[0] = {**many[0], "start": "2026-10-14", "end": "2026-10-15", "title": "Out of office"}
    allday = many[0]["event_id"]

    async def around(note, descriptions=False):
        return many

    context, seen, job = await a_job(
        store,
        "Casey attended.",
        frontmatter={"date": when},
        prepare=lambda context: setattr(context, "recording_calendar_candidates", around),
    )
    await context.run_job(job)
    assert job.state == "suggested", (job.error, job.error_rule)
    assert allday not in [event["event_id"] for event in seen[0]["events"]]


async def test_a_size_failure_from_before_there_was_a_plain_sentence_shows_nothing_empty(store):
    context, seen, job = await a_job(store, "Casey attended.")
    job.state, job.attempts, job.attempt_limit = "failed", 2, 2
    job.set_error("too long", "summary-input-limit")
    assert job.plain == ""
    assert context.review_notes.fill_in(job) is None


async def test_meetings_are_never_cut_below_two_so_the_owner_is_still_asked_which(store):
    # Several meetings at once is what makes a recording ask which one it was; the cut keeps
    # the choice, and the automatic approval guard still sees more than one meeting.
    many = meetings(150)

    async def around(note, descriptions=False):
        return many

    context, seen, job = await a_job(
        store,
        "Casey attended.",
        prepare=lambda context: setattr(context, "recording_calendar_candidates", around),
    )
    config = context.config()
    config.assignments["enrichment"].max_input_chars = 20000
    context.save_config(config)
    job = context.load_job(await context.queue_note(job.note_id, force=True))
    await context.run_job(job)
    assert job.state == "suggested", (job.error, job.error_rule)
    assert len({event["event_id"] for event in seen[0]["events"]}) == 2
    assert len({event["event_id"] for event in job.evidence["events"]}) > 1
