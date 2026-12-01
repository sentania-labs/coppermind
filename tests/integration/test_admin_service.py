"""The service Admin reads and acts through, against a real store."""

import asyncio
from datetime import UTC, datetime, timedelta

import pytest
from coppermind_store import admin_service
from coppermind_store.admin_notes import MISSING_GRACE, why_not_filed
from coppermind_store.admin_service import AdminService
from coppermind_store.ai_services import candidates
from coppermind_store.enrichment_models import Suggestions
from coppermind_store.note_lifecycle import SETTLING

from coppermind.api_keys import COMPANION_PERMISSIONS, describe, load_keys, scopes_for
from coppermind.entities import EntityInput
from coppermind.store_protocol import CreateNote, MoveNote, ValidationFailed
from tests.integration.test_context_enrichment import configure


async def test_the_overview_carries_what_every_page_counts_from(store):
    await configure(store)
    await store.create_note(
        CreateNote(title="Waiting", body="Words.\n", frontmatter={"date": "2026-10-14"})
    )
    view = await store.admin.act("overview", {})
    for part in ("sync", "services", "sugg", "trans", "search", "notes", "incoming", "calendar"):
        assert part in view, part
    for part in ("storage", "companion", "setup", "notices", "recent", "timezone"):
        assert part in view, part
    assert view["notes"]["waiting"] == 1
    assert view["notes"]["stuck"] == []
    assert view["sugg"]["state"] == "on"
    assert view["trans"]["state"] == "none"
    # The same number, asked a second way.
    assert len((await store.admin.act("notes-waiting", {}))["items"]) == view["notes"]["waiting"]


async def test_suggestions_left_on_a_waiting_note_are_never_counted_for_admin(store):
    context = await configure(store)
    note = await store.create_note(
        CreateNote(title="Waiting", body="Casey attended.\n", frontmatter={"date": "2026-10-14"})
    )
    job = context.load_job(await context.queue_note(note.id))
    job.evidence = await context.evidence(job)
    job.result = Suggestions.model_validate(
        {
            "suggestions": [
                {"kind": "field", "field": "account", "value": "Example", "reason": "Said so"},
                {"kind": "field", "field": "tags", "value": ["rollout"], "reason": "Said so"},
            ]
        }
    )
    job.state = "suggested"
    context.save_job(job)
    view = await store.admin.act("overview", {})
    assert set(view["notes"]) == {"stuck", "waiting"}
    assert view["notes"]["waiting"] == 1
    (waiting,) = (await store.admin.act("notes-waiting", {}))["items"]
    assert "unsure" not in waiting
    assert "unsure" not in await store.admin.act("note", {"id": note.id})


async def test_turning_suggestions_on_fills_people_and_the_meeting_without_asking(
    store, monkeypatch
):
    await configure(store)
    _answers(store, monkeypatch, {"Home": {"text": TEXT, "speech": NO_SPEECH}})
    home = await _add(store, "Home")
    config = store.context.config()
    before = config.assignments["enrichment"]
    before.attendees_field = before.invitees_field = before.event_field = ""
    store.context.save_config(config)
    whitelist = list(before.fields)
    await store.admin.act("suggestions-save", {"connection": home, "model": "m"})
    after = store.context.config().assignments["enrichment"]
    assert (after.attendees_field, after.invitees_field, after.event_field) == (
        "attendees",
        "",  # invitees are in the calendar meeting; nothing writes them onto a note
        "meeting",
    )
    # Admin no longer chooses which fields may be filled: the old list is left as it was.
    assert after.fields == whitelist
    names = {key.name for key in store.control.schema().keys}
    assert {"attendees", "meeting"} <= names
    assert not {"invitees", "calendar_event"} & names
    shown = await store.admin.act("suggestions", {})
    assert "fill" not in shown and "fill_options" not in shown
    for gone in ("suggestions-fill", "suggestions-tick"):
        with pytest.raises(KeyError):
            await store.admin.act(gone, {"fill": []})


async def test_reading_calendar_descriptions_is_its_own_choice(store):
    await configure(store)
    assert (await store.admin.act("suggestions-descr", {"descr": True}))["descr"] is True
    assignment = store.context.config().assignments["enrichment"]
    assert assignment.send_calendar_descriptions is True
    assert assignment.attendees_field == "attendees"
    assert assignment.event_field == "meeting"
    await store.admin.act("suggestions-descr", {"descr": False})
    assignment = store.context.config().assignments["enrichment"]
    assert assignment.send_calendar_descriptions is False
    assert assignment.invitees_field == ""
    assert (await store.admin.act("suggestions", {}))["descr"] is False


async def test_an_unknown_action_is_refused_by_name(store):
    with pytest.raises(KeyError):
        await store.admin.act("no-such-thing", {})


async def test_a_pairing_code_works_once_and_makes_the_companion_its_own_key(store, monkeypatch):
    monkeypatch.setattr(admin_service.asyncio, "sleep", _no_wait)
    shown = await store.admin.act("pairing-start", {})
    assert len(shown["code"]) == 6 and shown["code"].isdigit()
    # Asking again while it is still good shows the same code, not a new one.
    assert (await store.admin.act("pairing-start", {}))["code"] == shown["code"]
    wrong = "000000" if shown["code"] != "000000" else "111111"
    refused = await store.admin.act("pair-exchange", {"code": wrong, "device": "Phone"})
    assert "was not accepted" in refused["refused"]["message"]
    paired = await store.admin.act(
        "pair-exchange",
        {"code": f"{shown['code'][:3]} {shown['code'][3:]}", "device": "  My  phone "},
    )
    assert paired["name"] == "Obsidian companion on My phone"
    (record,) = [key for key in load_keys(store.control.store).keys if key.companion]
    assert record.device == "My phone"
    assert set(record.scopes) == set(scopes_for(COMPANION_PERMISSIONS))
    assert paired["credential"].startswith(f"cm_{record.key_id}_")
    # Spent: the same code does not make a second key.
    again = await store.admin.act("pair-exchange", {"code": shown["code"], "device": "Other"})
    assert "refused" in again
    state = await store.admin.act("pairing-state", {})
    assert state["code"] == ""
    assert state["done"]["device"] == "My phone"
    assert "The Obsidian companion on My phone connected." in [
        item["text"] for item in (await store.admin.act("overview", {}))["recent"]
    ]


async def test_wrong_guesses_shut_out_the_client_that_made_them_not_everyone(store, monkeypatch):
    monkeypatch.setattr(admin_service.asyncio, "sleep", _no_wait)
    monkeypatch.setattr(admin_service, "PAIRING_QUEUE_SECONDS", 10_000)
    shown = await store.admin.act("pairing-start", {})
    wrong = "000000" if shown["code"] != "000000" else "111111"

    async def guess(code, client):
        return await store.admin.act(
            "pair-exchange", {"code": code, "device": "X", "client": client}
        )

    for _ in range(admin_service.PAIRING_ATTEMPTS):
        assert "refused" in await guess(wrong, "10.0.0.66")
    # The client that guessed is refused even with the right code.
    assert "refused" in await guess(shown["code"], "10.0.0.66")
    assert [key for key in load_keys(store.control.store).keys if key.companion] == []
    # The owner's own device is not shut out by it.
    paired = await guess(shown["code"], "10.0.0.7")
    assert paired["name"] == "Obsidian companion on X"


async def test_a_pairing_code_is_spent_once_enough_wrong_guesses_arrive_from_anywhere(
    store, monkeypatch
):
    monkeypatch.setattr(admin_service.asyncio, "sleep", _no_wait)
    monkeypatch.setattr(admin_service, "PAIRING_QUEUE_SECONDS", 10_000)
    shown = await store.admin.act("pairing-start", {})
    wrong = "000000" if shown["code"] != "000000" else "111111"
    for attempt in range(admin_service.PAIRING_ATTEMPTS_IN_ALL):
        await store.admin.act(
            "pair-exchange", {"code": wrong, "device": "G", "client": f"10.1.{attempt}.1"}
        )
    late = await store.admin.act(
        "pair-exchange", {"code": shown["code"], "device": "G", "client": "10.9.9.9"}
    )
    assert "refused" in late
    assert (await store.admin.act("pairing-start", {}))["code"] != shown["code"]


async def test_a_client_that_floods_the_door_is_turned_away_not_queued(store):
    await store.admin.act("pairing-start", {})
    store.admin._pair_next["10.0.0.66"] = admin_service.time.monotonic() + 60  # noqa: SLF001
    turned_away = await store.admin.act(
        "pair-exchange", {"code": "000000", "device": "X", "client": "10.0.0.66"}
    )
    assert "Too many tries at once" in turned_away["refused"]["message"]


async def _no_wait(seconds):
    return None


async def test_a_note_that_left_the_notes_filesystem_is_never_a_card(store):
    note = await store.create_note(
        CreateNote(title="Gone", body="Words.\n", frontmatter={"date": "2026-10-14"})
    )
    await store.admin.notes._mark_missing(note.id)  # noqa: SLF001
    from coppermind.store_protocol import ProblemInfo

    problem = ProblemInfo(
        kind="missing", reference=note.path, reason="not observed", note_id=note.id
    )
    assert await store.admin.notes.stuck([problem]) == []
    detail = await store.admin.act("note", {"id": note.id})
    assert (detail["stuck"], detail["recent"], detail["gone"]) == ("missing", True, False)
    assert detail["asks"] is False

    import sqlalchemy as sa

    from coppermind.db.models import Note

    old = datetime.now(UTC) - MISSING_GRACE - timedelta(minutes=1)
    async with store.session_factory() as session, session.begin():
        await session.execute(sa.update(Note).where(Note.id == note.id).values(updated_at=old))
    # However long it has been gone, its owner is not asked: the next scan removes it.
    assert await store.admin.notes.stuck([problem]) == []
    detail = await store.admin.act("note", {"id": note.id})
    assert (detail["recent"], detail["asks"]) == (False, False)
    # Only a note that vanished while it was being filed is listed.
    from coppermind_store.filing import VANISHED

    held = problem.model_copy(update={"reason": f"{VANISHED}; last known hash x"})
    (listed,) = await store.admin.notes.stuck([held])
    assert (listed["id"], listed["kind"]) == (note.id, "missing")
    # Its owner says it is gone on purpose: it leaves the list, and the next scan removes it.
    assert (await store.admin.act("note-gone", {"id": note.id}))["title"] == "Gone"
    assert await store.admin.notes.stuck([held]) == []
    assert (await store.admin.act("note", {"id": note.id}))["gone"] is True


def test_why_a_note_was_not_filed_is_said_in_plain_words():
    assert why_not_filed("ValueError: a note date is required in date")[0] == "date"
    assert why_not_filed("SourceRevisionNeedsReview")[0] == "source"
    assert why_not_filed("PermissionError")[0] == "disk"
    code, words = why_not_filed("SomethingElse")
    assert (code, words) == ("other", "Coppermind keeps trying by itself.")
    for error in ("ValueError: a note date is required in date", "PermissionError", "Odd"):
        assert "store logs" not in why_not_filed(error)[1]
    assert SETTLING == "waiting for the reviewed file to remain stable"


def test_what_is_recalled_on_home_for_each_change():
    said = AdminService._happened  # noqa: SLF001
    assert said("suggestions-save", {"was": "none", "model": "m1"}) == (
        "Suggestions turned on, using m1."
    )
    assert said("suggestions-save", {"was": "on", "model": "m1"}) == ""
    assert said("transcription-save", {"was": "none", "service": "Home"}) == (
        "Transcription turned on, using Home."
    )
    assert said("calendar-add", {"state": "added", "name": "a.ics"}) == (
        'Calendar file "a.ics" was added.'
    )
    assert said("calendar-add", {"state": "failed", "name": "a.ics"}) == ""
    filed = {"filed": True, "path": "work/2026/2026-11/Budget.md", "name": "Budget"}
    assert said("note-check", filed) == '"Budget" was filed in work/2026/2026-11.'
    # Filing is said the same way whether or not the owner ticked Reviewed to get there.
    assert said("note-check", filed | {"reviewed": True}) == (
        '"Budget" was filed in work/2026/2026-11.'
    )
    assert said("note-check", {"filed": False, "settling": True}) == ""
    assert said("suggestions-save", {"refused": {"message": "no"}}) == ""


def test_an_address_is_tried_the_ways_a_person_might_have_meant_it():
    tried = candidates("192.168.1.20:8000")
    assert tried[0].startswith("http")
    assert any(item.endswith("/v1") for item in tried)
    assert all("192.168.1.20:8000" in item for item in tried)
    assert candidates("https://ai.home.example/v1") == ["https://ai.home.example/v1"]


def test_what_a_key_may_do_is_said_in_words():
    assert describe(scopes_for(COMPANION_PERMISSIONS)) == (
        "Read and change notes, hand in recordings, search"
    )
    assert describe([]) == "Nothing yet"
    assert describe(scopes_for(["read", "search"])) == "Read notes, search"


TEXT = {
    "ok": True,
    "models": [{"name": "m", "ok": True}],
    "best": "m",
}
SPEECH = {"ok": True, "models": [], "model": "w", "format": "diarized_json"}
NO_SPEECH = {"ok": False, "models": [], "reason": ""}
NO_EMBED = {"ok": False, "model": ""}


def _answers(store, monkeypatch, by_name, delay=0.0):
    async def run(connection, key):
        if delay:
            await asyncio.sleep(delay)
        return {"models": ["m"], "embed": NO_EMBED, **by_name[connection.name]}

    monkeypatch.setattr(store.context.services, "_run", run)


async def _add(store, name):
    result = await store.admin.act(
        "service-add", {"kind": "own", "address": f"http://{name}.example/v1", "name": name}
    )
    return result["service"]["id"]


async def _suggestions_connection(store):
    return store.context.config().assignments["enrichment"].connection


async def test_removing_a_service_checks_every_takeover_before_moving_any(store, monkeypatch):
    await configure(store)
    _answers(
        store,
        monkeypatch,
        {
            "Both": {"text": TEXT, "speech": SPEECH},
            "TextOnly": {"text": TEXT, "speech": NO_SPEECH},
        },
    )
    both = await _add(store, "Both")
    text_only = await _add(store, "TextOnly")
    await store.admin.act("suggestions-save", {"connection": both, "model": "m"})
    await store.admin.act("transcription-save", {"connection": both, "wait_s": 3600})

    # The second feature's new service cannot write up recordings: nothing moves.
    refused = await store.admin.act(
        "service-remove", {"id": both, "takeover": {"sugg": text_only, "trans": text_only}}
    )
    assert refused["refused"]["field"] == "rm_trans"
    assert await _suggestions_connection(store) == both
    assert both in [item["id"] for item in store.context.services.listing()]

    # A service cannot take over from itself.
    again = await store.admin.act(
        "service-remove", {"id": both, "takeover": {"sugg": both, "trans": "off"}}
    )
    assert again["refused"]["field"] == "rm_sugg"
    assert await _suggestions_connection(store) == both

    # With every target sound, both move and the service goes.
    done = await store.admin.act(
        "service-remove", {"id": both, "takeover": {"sugg": text_only, "trans": "off"}}
    )
    assert "refused" not in done
    assert await _suggestions_connection(store) == text_only
    assert both not in [item["id"] for item in store.context.services.listing()]


async def test_the_same_server_entered_twice_at_once_is_kept_once(store, monkeypatch):
    await configure(store)
    _answers(store, monkeypatch, {"Twice": {"text": TEXT, "speech": NO_SPEECH}}, delay=0.05)
    payload = {"kind": "own", "address": "http://twice.example/v1", "name": "Twice"}
    first, second = await asyncio.gather(
        store.admin.act("service-add", payload), store.admin.act("service-add", payload)
    )
    assert sorted("refused" in result for result in (first, second)) == [False, True]
    assert [s["name"] for s in store.context.services.listing()].count("Twice") == 1


async def test_a_note_id_that_is_not_an_id_never_reaches_a_file_path(store):
    context = store.context
    context.write("credentials", {"conn": "secret"})
    (context.root / "meeting-summaries-earlier").mkdir(parents=True, exist_ok=True)
    with pytest.raises(ValidationFailed):
        await store.admin.act("note-check", {"id": "../credentials", "reviewed": True})
    assert context.read("credentials", {}) == {"conn": "secret"}
    assert not (store.control.store.state_dir / "credentials.json").exists()


async def test_correcting_a_fact_keeps_the_kind_of_fact_it_was(store):
    person = await store.entities.create(EntityInput(kind="person", name="Casey Jones"))
    await store.admin.act(
        "fact-add", {"id": person["id"], "label": "Job title", "value": "Analyst"}
    )
    shown = await store.admin.act("person", {"id": person["id"]})
    (fact,) = [f for f in shown["facts"] if f["label"] == "Job title"]
    await store.admin.act(
        "fact-correct", {"id": person["id"], "fact_id": fact["id"], "value": "Engineer"}
    )
    shown = await store.admin.act("person", {"id": person["id"]})
    labels = [(f["label"], f["value"]) for f in shown["facts"]]
    assert labels == [("Job title", "Engineer")]
    assert [f["predicate"] for f in shown["facts"]] == ["job_title"]


async def test_checking_a_note_that_is_not_reviewed_does_not_say_it_was_filed(store):
    await configure(store)
    note = await store.create_note(
        CreateNote(title="Draft", body="Words.\n", frontmatter={"date": "2026-10-14"})
    )
    result = await store.admin.act("note-check", {"id": note.id})
    assert result["filed"] is False
    recent = [item["text"] for item in (await store.admin.act("overview", {}))["recent"]]
    assert not [text for text in recent if "was filed" in text]


def test_a_name_on_the_internet_is_only_ever_tried_over_https():
    assert {item.split(":", 1)[0] for item in candidates("api.groq.com")} == {"https"}
    assert {item.split(":", 1)[0] for item in candidates("api.groq.com:443")} == {"https"}
    assert candidates("http://api.groq.com")[0].startswith("http://")
    assert candidates("gpu-box:8000")[0].startswith("http://")
    assert candidates("ollama.local")[0].startswith("http://")
    assert candidates("192.168.1.20:8000")[0].startswith("http://")


def _admin_client(store):
    import httpx
    from coppermind_store.admin_api import router
    from coppermind_store.auth import InternalAuth
    from fastapi import FastAPI

    from coppermind.store_client import HttpStoreClient

    app = FastAPI()
    app.state.store = store
    app.state.auth = InternalAuth("synthetic-internal-token")
    app.include_router(router)
    return HttpStoreClient(
        "http://store", "synthetic-internal-token", transport=httpx.ASGITransport(app=app)
    )


async def _stream(data: bytes, size: int = 7):
    for start in range(0, len(data), size):
        yield data[start : start + size]


async def test_a_calendar_file_sent_as_a_raw_body_is_read_and_reported(store):
    from services.store.tests.test_calendar_import import event, ics

    client = _admin_client(store)
    try:
        result = await client.add_calendar_file("team.ics", _stream(ics(event("a"), event("b"))))
    finally:
        await client.aclose()
    assert (result["state"], result["name"], result["has"]) == ("added", "team.ics", 2)
    assert len(store.context.archive.catalog().events) == 2
    assert 'Calendar file "team.ics" was added.' in [
        item["text"] for item in (await store.admin.act("overview", {}))["recent"]
    ]


async def test_a_calendar_file_over_the_most_allowed_is_refused_and_nothing_is_added(
    store, monkeypatch
):
    from coppermind_store import admin_api

    from coppermind.store_protocol import ValidationFailed
    from services.store.tests.test_calendar_import import event, ics

    monkeypatch.setattr(admin_api, "CALENDAR_UPLOAD_LIMIT", 50)
    client = _admin_client(store)
    try:
        with pytest.raises(ValidationFailed):
            await client.add_calendar_file("big.ics", _stream(ics(event("a"))))
    finally:
        await client.aclose()
    assert store.context.archive.receipts() == []


async def test_home_and_storage_carry_no_clean_up_or_keep_time(store):
    await configure(store)
    view = await store.admin.act("overview", {})
    assert set(view["storage"]) == {"damaged"}
    storage = await store.admin.act("storage", {})
    assert set(storage) == {"usage", "files"}
    assert [part["name"] for part in storage["usage"]["parts"]] == [
        "Recordings",
        "Files beside notes",
        "Notes",
    ]
    for gone in (
        "cleanup",
        "cleanup-confirm",
        "cleanup-cancel",
        "cleanup-bring-back",
        "storage-keep",
        "storage-count-interval",
        "notes-deleted",
        "note-delete-for-good",
    ):
        with pytest.raises(KeyError):
            await store.admin.act(gone, {})


async def test_taking_over_for_a_removed_service_keeps_pauses_and_fixes_an_old_wait(
    store, monkeypatch
):
    await configure(store)
    _answers(
        store,
        monkeypatch,
        {
            "Old": {"text": TEXT, "speech": SPEECH},
            "New": {"text": TEXT, "speech": SPEECH},
        },
    )
    old, new = await _add(store, "Old"), await _add(store, "New")
    await store.admin.act("suggestions-save", {"connection": old, "model": "m"})
    await store.admin.act("transcription-save", {"connection": old, "wait_s": 3600})
    features = store.admin.features
    await features._update_enrichment(paused=True)
    await features._update_transcription(paused=True, wait_s=900)

    done = await store.admin.act(
        "service-remove", {"id": old, "takeover": {"sugg": new, "trans": new}}
    )

    assert "refused" not in done
    config = store.context.config()
    assert config.assignments["enrichment"].connection == new
    assert config.assignments["enrichment"].paused is True
    assert config.assignments["transcription"].connection == new
    assert config.assignments["transcription"].paused is True
    assert config.assignments["transcription"].wait_s == 1800


@pytest.mark.parametrize("directions", [["Summary"], "text", {"summary": 5}])
async def test_directions_that_are_not_text_per_section_are_refused_not_crashed(store, directions):
    await configure(store)
    with pytest.raises(ValueError, match="not understood"):
        await store.admin.act("summary-directions-save", {"directions": directions})


async def test_a_disagreement_is_only_settled_with_one_of_the_two_versions(store):
    with pytest.raises(ValueError, match="Choose which version"):
        await store.admin.act("calendar-choose", {"id": "x", "version": "y", "pick": "stored "})


async def test_a_file_still_being_taken_in_cannot_be_removed_as_if_it_had_failed(store):
    item = store.context.dropbox.submit("report.pdf", b"bytes", {"kind": "artifact"})
    with pytest.raises(ValueError, match="That file is no longer listed"):
        await store.admin.act("incoming-remove", {"id": "d:" + item["id"]})
    assert store.context.dropbox.records()["items"][item["id"]]["state"] == "pending"


async def test_deleting_a_note_in_admin_keeps_no_copy_of_its_file(store):
    note = await store.create_note(CreateNote(title="Trip", body="Words.\n"))
    result = await store.admin.notes.remove_file({"id": note.id})
    assert result["title"] == "Trip"
    assert not (store.notes_root / note.path).exists()
    assert not (store.control.store.state_dir / "admin-removed").exists()
    assert not hasattr(store.admin.notes, "removed")


async def test_changing_the_service_of_a_paused_feature_leaves_it_paused(store, monkeypatch):
    await configure(store)
    _answers(
        store,
        monkeypatch,
        {"One": {"text": TEXT, "speech": SPEECH}, "Two": {"text": TEXT, "speech": SPEECH}},
    )
    one, two = await _add(store, "One"), await _add(store, "Two")
    await store.admin.act("suggestions-save", {"connection": one, "model": "m"})
    await store.admin.act("transcription-save", {"connection": one, "wait_s": 3600})
    features = store.admin.features
    await features._update_enrichment(paused=True)
    await features._update_transcription(paused=True)

    await store.admin.act("suggestions-save", {"connection": two, "model": "m"})
    await store.admin.act("transcription-save", {"connection": two, "wait_s": 3600})

    config = store.context.config()
    assert config.assignments["enrichment"].connection == two
    assert config.assignments["enrichment"].paused is True
    assert config.assignments["transcription"].connection == two
    assert config.assignments["transcription"].paused is True


async def test_turning_a_feature_on_for_the_first_time_is_not_paused(store, monkeypatch):
    await configure(store)
    _answers(store, monkeypatch, {"One": {"text": TEXT, "speech": SPEECH}})
    one = await _add(store, "One")
    await store.admin.act("transcription-save", {"connection": one, "wait_s": 3600})
    assert store.context.config().assignments["transcription"].paused is False


async def test_turning_transcription_on_with_one_service_sets_the_write_up_to_use_it(
    store, monkeypatch
):
    """Bug 9: the write-up was left on "Choose a service" with an empty model."""
    _answers(
        store,
        monkeypatch,
        {"One": {"text": TEXT, "speech": SPEECH}, "Two": {"text": TEXT, "speech": SPEECH}},
    )
    one = await _add(store, "One")
    await store.admin.act("transcription-save", {"connection": one, "wait_s": 3600})
    writeup = (await store.admin.features.writeup_settings())["assignment"]
    assert (writeup["connection"], writeup["model"], writeup["enabled"]) == (one, "m", True)

    # With the only service, a write-up the owner already pointed somewhere is left alone.
    await store.admin.features.writeup_save({"connection": one, "model": "custom"})
    await store.admin.act("transcription-save", {"connection": one, "wait_s": 3600})
    assert store.context.config().assignments["writeup"].model == "custom"

    # With several services there is a choice to make, so none is picked for the owner.
    await store.admin.features.writeup_save({"connection": "", "model": ""})
    await _add(store, "Two")
    await store.admin.act("transcription-save", {"connection": one, "wait_s": 3600})
    assert store.context.config().assignments["writeup"].connection == ""


async def test_turning_suggestions_on_again_does_not_send_what_arrived_while_it_was_off(
    store, monkeypatch
):
    await configure(store)
    _answers(
        store,
        monkeypatch,
        {"One": {"text": TEXT, "speech": NO_SPEECH}, "Two": {"text": TEXT, "speech": NO_SPEECH}},
    )
    one, two = await _add(store, "One"), await _add(store, "Two")
    await store.create_note(
        CreateNote(title="First", body="a\n", frontmatter={"date": "2026-10-14"})
    )
    await store.admin.act("suggestions-save", {"connection": one, "model": "m"})
    await store.admin.act("service-remove", {"id": one, "takeover": {"sugg": "off"}})
    later = await store.create_note(
        CreateNote(title="Second", body="b\n", frontmatter={"date": "2026-10-14"})
    )

    await store.admin.act("suggestions-save", {"connection": two, "model": "m"})

    assert later.id in store.context.read("automatic_baseline", {})["ids"]


async def test_an_address_moved_to_the_internet_is_marked_outside_even_if_its_test_fails(
    store, monkeypatch
):
    from coppermind_store import ai_services
    from coppermind_store.model_provider import ProviderError

    await configure(store)
    _answers(store, monkeypatch, {"Home": {"text": TEXT, "speech": NO_SPEECH}})
    home = await _add(store, "Home")
    monkeypatch.setattr(
        ai_services, "is_outside", lambda base_url: "public.example.org" in base_url
    )
    assert store.context.services.get(home)["outside"] is False

    async def down(connection, key):
        raise ProviderError("no answer", "provider-connect")

    monkeypatch.setattr(store.context.services, "_run", down)
    result = await store.admin.act(
        "service-save", {"id": home, "name": "Home", "address": "public.example.org"}
    )
    assert result["answering"] is False
    assert store.context.services.get(home)["outside"] is True


async def test_folders_that_sit_inside_each_other_are_refused_in_plain_words(store):
    current = (await store.admin.act("folders", {}))["current"]
    for key, value in (("review", "Notes/Review"), ("files", "To Coppermind/Files")):
        wanted = {**current, "filed": "Notes", "drop": "To Coppermind", key: value}
        refused = await store.admin.act("folders-save", wanted)
        assert refused["refused"]["field"] == key, key
        assert "sits inside" in refused["refused"]["message"]
        assert "pydantic" not in refused["refused"]["message"].lower()
    assert (await store.admin.act("folders", {}))["current"] == current


async def test_moving_the_review_folder_inside_itself_does_not_nest_waiting_notes(store):
    current = (await store.admin.act("folders", {}))["current"]
    note = await store.create_note(
        CreateNote(title="Waiting", body="x\n", frontmatter={"date": "2026-10-14"})
    )
    inner = current["review"] + "/Inbox"
    await store.move_note(note.id, MoveNote(target_folder=inner), None)
    waiting = (await store.admin.act("notes-waiting", {}))["items"]
    assert waiting and waiting[0]["path"].startswith(inner + "/")
    await store.admin.act("folders-save", {**current, "review": inner})
    moved = await store.get_note(note.id)
    assert moved.path.startswith(inner + "/")
    assert not moved.path.startswith(inner + "/Inbox/")


async def test_changing_only_http_to_https_moves_the_service_and_tests_it_there(store, monkeypatch):
    await configure(store)
    _answers(store, monkeypatch, {"Home": {"text": TEXT, "speech": NO_SPEECH}})
    home = await _add(store, "Home")

    def address():
        return next(c.base_url for c in store.context.config().connections if c.id == home)

    assert address() == "http://Home.example/v1"
    tried = []

    async def run(connection, key):
        tried.append(connection.base_url)
        return {"models": ["m"], "embed": NO_EMBED, "text": TEXT, "speech": NO_SPEECH}

    monkeypatch.setattr(store.context.services, "_run", run)
    result = await store.admin.act(
        "service-save", {"id": home, "name": "Home", "address": "https://Home.example/v1"}
    )
    assert result["tested"] is True and result["moved"] is True and result["answering"] is True
    assert tried == ["https://Home.example/v1"]
    assert address() == "https://Home.example/v1"

    # Saved again with the address as the page shows it, nothing moves and https stays.
    shown = store.context.services.get(home)["address"]
    again = await store.admin.act("service-save", {"id": home, "name": "Home", "address": shown})
    assert again["tested"] is False
    assert tried == ["https://Home.example/v1"]
    assert address() == "https://Home.example/v1"


async def test_an_address_typed_without_http_or_https_keeps_the_one_already_saved(
    store, monkeypatch
):
    await configure(store)
    _answers(store, monkeypatch, {"Home": {"text": TEXT, "speech": NO_SPEECH}})
    home = await _add(store, "Home")
    result = await store.admin.act(
        "service-save", {"id": home, "name": "Home", "address": "Home.example"}
    )
    assert result["tested"] is False
    saved = next(c.base_url for c in store.context.config().connections if c.id == home)
    assert saved == "http://Home.example/v1"


async def test_a_failed_suggestion_is_in_the_note_history_in_plain_words(store):
    from tests.integration.test_context_enrichment import RULE_CASES, _answer

    context = await configure(store)
    note = await store.create_note(
        CreateNote(title="Planning", body="Casey attended", frontmatter={"date": "2026-10-14"})
    )
    job_id = await context.queue_note(note.id)
    build = next(case[1] for case in RULE_CASES if case[0] == "quote-not-found")

    async def answer(connection, key, assignment, system, evidence, *options):
        return _answer(build(evidence)), {}

    context.provider.suggest = answer
    await context.run_job(context.load_job(job_id))
    raw = context.load_job(job_id).error
    assert "(quote-not-found)" in raw and "Retry the job" in raw

    history = (await store.admin.act("note", {"id": note.id}))["history"]
    (line,) = [entry for entry in history if "could not be written" in entry["text"]]
    assert line["text"] == "Suggestions could not be written for this note."
    # The rule name and the remedy that is not on the page are kept for support only.
    assert line["details"] == raw
    # Not written from a recording, so there is no summary to write again.
    assert line["summary_again"] is False


async def test_a_changed_address_that_does_not_answer_remembers_the_one_that_did(
    store, monkeypatch
):
    from coppermind_store.model_provider import ProviderError

    await configure(store)
    _answers(store, monkeypatch, {"Home": {"text": TEXT, "speech": NO_SPEECH}})
    home = await _add(store, "Home")
    assert store.context.services.get(home)["address_before"] == ""

    async def down(connection, key):
        raise ProviderError("no answer", "provider-connect")

    monkeypatch.setattr(store.context.services, "_run", down)
    first = await store.admin.act(
        "service-save", {"id": home, "name": "Home", "address": "http://typo.example/v1"}
    )
    # Saved but flagged, as before; and the page can now name the address to go back to.
    assert first["answering"] is False and first["moved"] is True
    assert first["service"]["address"] == "typo.example"
    assert first["service"]["address_before"] == "Home.example"

    # A second slip still points back at the address that last worked.
    second = await store.admin.act(
        "service-save", {"id": home, "name": "Home", "address": "http://typo2.example/v1"}
    )
    assert second["service"]["address_before"] == "Home.example"

    # Once something answers, there is nothing to go back to.
    _answers(store, monkeypatch, {"Home": {"text": TEXT, "speech": NO_SPEECH}})
    back = await store.admin.act(
        "service-save", {"id": home, "name": "Home", "address": "http://Home.example/v1"}
    )
    assert back["answering"] is True
    assert back["service"]["address_before"] == ""


async def test_suggestions_response_limit_is_saved_and_validated(store):
    await configure(store)
    assert (await store.admin.act("suggestions", {}))["max_output_tokens"] == 2048
    await store.admin.act("suggestions-response-limit", {"max_output_tokens": "65536"})
    assert (await store.admin.act("suggestions", {}))["max_output_tokens"] == 65536
    with pytest.raises(ValueError):
        await store.admin.act("suggestions-response-limit", {"max_output_tokens": "65537"})
    assert store.context.config().assignments["enrichment"].max_output_tokens == 65536


async def test_suggestions_input_limit_is_saved_and_validated(store):
    await configure(store)
    view = await store.admin.act("suggestions", {})
    assert view["max_input_chars"] == 60000 and view["summary_max_input_chars"] == 200000
    await store.admin.act("suggestions-input-limit", {"max_input_chars": "100000"})
    await store.admin.act("suggestions-input-limit", {"summary_max_input_chars": "500000"})
    view = await store.admin.act("suggestions", {})
    assert view["max_input_chars"] == 100000 and view["summary_max_input_chars"] == 500000
    for bad in (
        {"max_input_chars": "1999"},
        {"max_input_chars": "200001"},
        {"max_input_chars": "many"},
        {"summary_max_input_chars": "2000001"},
        {"max_input_chars": "5000", "summary_max_input_chars": "5000"},
        {},
    ):
        with pytest.raises(ValueError):
            await store.admin.act("suggestions-input-limit", bad)
    assert store.context.config().assignments["enrichment"].max_input_chars == 100000
