"""A note's context is worked out from who is there, against the owner's own email domains, and
the owner's own value is never touched."""

from __future__ import annotations

from coppermind_store import filled_in

from coppermind import frontmatter as fm
from coppermind.store_protocol import PatchFrontmatter
from services.store.tests.test_transcription_call import Service
from tests.integration.test_filled_in import answering
from tests.integration.test_recordings import AUDIO
from tests.integration.test_voices_on_card import TOM, lifecycle, record, reply

# Synthetic domains only: none is a real organisation.
WORK, PERSONAL = "corp.example", "home.example"
INTERNAL_MEETING = {
    "event_id": "evt-in",
    "people": [
        {"name": "Me", "address": f"mailto:me@{WORK}"},
        {"name": "Dana", "address": f"mailto:dana@{WORK}"},
    ],
}
CUSTOMER_MEETING = {
    "event_id": "evt-out",
    "people": [
        {"name": "Me", "address": f"mailto:me@{WORK}"},
        {"name": "Olive", "address": "mailto:olive@client.example"},
    ],
}


def set_domains(store, work: list[str], personal: list[str]) -> None:
    current = store.control.store.read("settings")
    body = dict(current.body)
    body.pop("revision", None)
    body["general"] = {**body["general"], "work_domains": work, "personal_domains": personal}
    store.control.store.write("settings", body, if_revision=current.revision)


def keep_meeting(context, job, event):
    saved = context.read("recording-writeups/" + job.id, {})
    context.write("recording-writeups/" + job.id, {**saved, "calendar": {"event": event}})


async def name_meeting(store, note, event_id):
    """What a recording's note carries once its meeting is matched: the meeting property."""
    current = await store.get_note(note.id)
    await store.patch_frontmatter(
        note.id, PatchFrontmatter(set={"meeting": event_id}), current.content_hash
    )


async def properties_on_disk(store, note_id):
    note = await store.get_note(note_id)
    return fm.parse((store.notes_root / note.path).read_text())[0]


async def test_a_note_is_given_a_context_from_its_meeting_and_the_owner_wins(store):
    async with Service(reply=reply(TOM)) as service:
        context = await lifecycle(store, service)
        answering(context, [])
        set_domains(store, [WORK], [PERSONAL])
        job, note = await record(store, context, "plaud/rec-1", AUDIO)
        assert "context" not in note.frontmatter
        # Written up again with the meeting it matched: someone from outside is on it.
        note = await context.review_notes.refill(
            note, {"suggestions": [], "calendar": {"event": CUSTOMER_MEETING}}
        )
        assert note.frontmatter["context"] == "external"
        assert filled_in.recorded(context, note.id)["context"] == "external"
        # The owner changes it. Neither another write-up nor a different meeting overwrites it.
        await store.patch_frontmatter(
            note.id, PatchFrontmatter(set={"context": "internal"}), note.content_hash
        )
        mine = await store.get_note(note.id)
        again = await context.review_notes.refill(
            mine, {"suggestions": [], "calendar": {"event": CUSTOMER_MEETING}}
        )
        assert again.frontmatter["context"] == "internal"
        await context.review_notes.refill(
            again, {"suggestions": [], "calendar": {"event": INTERNAL_MEETING}}
        )
        assert (await store.get_note(note.id)).frontmatter["context"] == "internal"


async def test_notes_written_without_a_context_get_one_once_and_nothing_else_changes(store):
    async with Service(reply=reply(TOM)) as service:
        context = await lifecycle(store, service)
        answering(context, [])
        inside, customer, personal, kept, unknown = [
            await record(store, context, f"plaud/rec-{i}", AUDIO + bytes([i])) for i in range(5)
        ]
        keep_meeting(context, inside[0], INTERNAL_MEETING)
        keep_meeting(context, customer[0], CUSTOMER_MEETING)
        await name_meeting(store, inside[1], "evt-in")
        await name_meeting(store, customer[1], "evt-out")
        await store.patch_frontmatter(
            personal[1].id, PatchFrontmatter(set={"type": "personal"}), personal[1].content_hash
        )
        await store.patch_frontmatter(
            kept[1].id, PatchFrontmatter(set={"context": "internal"}), kept[1].content_hash
        )
        keep_meeting(context, kept[0], CUSTOMER_MEETING)
        await name_meeting(store, kept[1], "evt-out")
        before = {
            n.id: await properties_on_disk(store, n.id)
            for _, n in (inside, customer, personal, kept, unknown)
        }
        bodies = {
            n.id: (await store.get_note(n.id)).body
            for _, n in (inside, customer, personal, kept, unknown)
        }

        # Until the owner has said which domains are theirs, nothing is decided and the one
        # pass is not spent.
        assert await filled_in.add_missing_context(context) == 0
        assert context.read(filled_in.CONTEXT_FILLED, None) is None

        set_domains(store, [WORK], [PERSONAL])
        assert await filled_in.add_missing_context(context) == 3
        assert await filled_in.add_missing_context(context) == 0

        for (_, note), expected in zip(
            (inside, customer, personal, kept, unknown),
            ("internal", "external", "personal", "internal", None),
            strict=True,
        ):
            after = await properties_on_disk(store, note.id)
            assert after.get("context") == expected
            # Nothing else in the note moved: the properties and the text are as they were.
            assert {k: v for k, v in after.items() if k != "context"} == {
                k: v for k, v in before[note.id].items() if k != "context"
            }
            assert (await store.get_note(note.id)).body == bodies[note.id]


async def named_meeting_note(store, context, calendar):
    job, note = await record(store, context, "plaud/rec-1", AUDIO)
    await store.patch_frontmatter(
        note.id, PatchFrontmatter(set={"meeting": "evt-out"}), note.content_hash
    )
    context.calendar_candidates = calendar
    return note


async def test_a_calendar_that_cannot_answer_leaves_the_pass_open_until_it_can(store, monkeypatch):
    monkeypatch.setattr(filled_in, "CONTEXT_RETRY_AFTER", filled_in.timedelta(0))
    down = {"now": True}

    async def calendar(note):
        if down["now"]:
            raise TimeoutError("calendar mirror not ready")
        return [CUSTOMER_MEETING]

    async with Service(reply=reply(TOM)) as service:
        context = await lifecycle(store, service)
        answering(context, [])
        set_domains(store, [WORK], [PERSONAL])
        note = await named_meeting_note(store, context, calendar)

        assert await filled_in.add_missing_context(context) == 0
        assert context.read(filled_in.CONTEXT_FILLED, None) is None
        assert "context" not in await properties_on_disk(store, note.id)

        down["now"] = False
        assert await filled_in.add_missing_context(context) == 1
        assert (await properties_on_disk(store, note.id))["context"] == "external"
        assert context.read(filled_in.CONTEXT_FILLED, None) is not None
        assert await filled_in.add_missing_context(context) == 0


async def test_a_retry_waits_and_a_note_that_keeps_failing_ends_the_pass(store, monkeypatch):
    calls = []

    async def calendar(note):
        calls.append(note.id)
        raise TimeoutError("calendar mirror not ready")

    async with Service(reply=reply(TOM)) as service:
        context = await lifecycle(store, service)
        answering(context, [])
        set_domains(store, [WORK], [PERSONAL])
        note = await named_meeting_note(store, context, calendar)

        # A failed pass is not tried again at once.
        assert await filled_in.add_missing_context(context) == 0
        assert await filled_in.add_missing_context(context) == 0
        assert len(calls) == 1

        monkeypatch.setattr(filled_in, "CONTEXT_RETRY_AFTER", filled_in.timedelta(0))
        for _ in range(filled_in.CONTEXT_ATTEMPT_LIMIT + 3):
            await filled_in.add_missing_context(context)
        assert len(calls) == filled_in.CONTEXT_ATTEMPT_LIMIT
        assert context.read(filled_in.CONTEXT_FILLED, None) is not None
        assert "context" not in await properties_on_disk(store, note.id)


async def test_the_context_follows_the_meeting_the_note_names_not_the_one_first_matched(
    store, monkeypatch
):
    """The owner chose another meeting, or none, at review: that changes the note and not the
    saved write-up, which still holds the first match."""

    async def calendar(note):
        return [INTERNAL_MEETING, CUSTOMER_MEETING]

    async with Service(reply=reply(TOM)) as service:
        context = await lifecycle(store, service)
        answering(context, [])
        context.calendar_candidates = calendar
        switched = await record(store, context, "plaud/rec-1", AUDIO)
        removed = await record(store, context, "plaud/rec-2", AUDIO + b"2")
        # Both were first matched to the customer meeting.
        keep_meeting(context, switched[0], CUSTOMER_MEETING)
        keep_meeting(context, removed[0], CUSTOMER_MEETING)
        await name_meeting(store, switched[1], "evt-in")
        set_domains(store, [WORK], [PERSONAL])

        assert await filled_in.add_missing_context(context) == 1
        assert (await properties_on_disk(store, switched[1].id))["context"] == "internal"
        assert "context" not in await properties_on_disk(store, removed[1].id)
