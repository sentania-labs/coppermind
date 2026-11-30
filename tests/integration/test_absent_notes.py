"""A note its owner deleted is removed without a card, and a notes filesystem that only looks
emptied removes nothing.

Git recording the removal settles a note at once. These are the notes Git cannot speak for:
one made and deleted between two snapshots, one moved before it was deleted, a whole folder
with history off. They go once they have stayed absent on complete scans of a notes
filesystem that still looks whole.
"""

from __future__ import annotations

import json
import os
import shutil
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import sqlalchemy as sa
from coppermind_store import filing
from coppermind_store.admin_notes import GONE
from coppermind_store.notes import LocalStore
from coppermind_store.reconciler import ABSENCE_CONFIRMED_AFTER, reconcile_once

from coppermind.db.models import Note
from coppermind.store_protocol import CreateNote, NoteQuery, NotesFilesystemUnavailable
from tests.integration.test_delete_once import commit, git

LONG_ENOUGH = ABSENCE_CONFIRMED_AFTER + timedelta(minutes=1)


async def time_passes(store: LocalStore, span: timedelta = LONG_ENOUGH) -> None:
    """Make every note, every absence and the store's own quiet `span` older than they are."""
    async with store.session_factory() as session, session.begin():
        await session.execute(sa.update(Note).values(first_seen_at=Note.first_seen_at - span))
        await session.execute(
            sa.update(Note).where(Note.state == "missing").values(updated_at=Note.updated_at - span)
        )
    store._absence_quiet_since -= span


async def states(store: LocalStore) -> dict[str, str]:
    async with store.session_factory() as session:
        return {row.title: row.state for row in (await session.scalars(sa.select(Note))).all()}


async def cards(store: LocalStore) -> list[dict]:
    return await store.admin.notes.stuck(await store.get_problems())


async def notes(store: LocalStore, *titles: str, folder: str = "") -> list:
    made = []
    for title in titles:
        note = await store.create_note(CreateNote(title=title, body=f"{title} body.\n"))
        if folder:
            target = store.notes_root / folder / Path(note.path).name
            target.parent.mkdir(parents=True, exist_ok=True)
            (store.notes_root / note.path).rename(target)
        made.append(note)
    if folder:
        await reconcile_once(store)
    return made


async def test_a_note_git_never_held_is_removed_after_staying_absent(store: LocalStore):
    """Made and deleted between two snapshots: no commit will ever record its removal."""
    kept, doomed = await notes(store, "Kept", "Made and deleted")
    git(store.notes_root, "init", "-q")
    (store.notes_root / doomed.path).unlink()

    first = await reconcile_once(store)

    assert (first["missing"], first["deleted"]) == (1, 0)
    assert await states(store) == {"Kept": "ok", "Made and deleted": "missing"}
    assert await cards(store) == []

    await time_passes(store)
    later = await reconcile_once(store)

    assert later["deleted"] == 1
    assert await states(store) == {"Kept": "ok"}
    assert await cards(store) == []
    assert (await store.get_note(kept.id)).path == kept.path


async def test_a_whole_folder_deleted_in_obsidian_is_removed_without_a_card(store: LocalStore):
    await notes(store, "Kept")
    research = await notes(store, *(f"Research {n}" for n in range(1, 13)), folder="Research")
    git(store.notes_root, "init", "-q")
    commit(store.notes_root)
    shutil.rmtree(store.notes_root / "Research")

    # Before the Git helper has recorded anything: absent, and nobody is asked.
    assert (await reconcile_once(store))["missing"] == len(research)
    assert await cards(store) == []

    commit(store.notes_root)
    counts = await reconcile_once(store)

    assert counts["deleted"] == len(research)
    assert await states(store) == {"Kept": "ok"}
    assert await cards(store) == []


async def test_a_whole_folder_is_removed_with_history_off_too(store: LocalStore):
    await notes(store, "Kept")
    await notes(store, "One", "Two", "Three", folder="Research")
    shutil.rmtree(store.notes_root / "Research")
    await reconcile_once(store)

    await time_passes(store)
    counts = await reconcile_once(store)

    assert counts["deleted"] == 3
    assert await states(store) == {"Kept": "ok"}


async def test_a_note_moved_and_then_deleted_before_git_saw_the_move_is_removed(
    store: LocalStore,
):
    """Git records the removal at the old path; the mirror last saw the note at the new one."""
    _, moved = await notes(store, "Kept", "Moved then deleted")
    git(store.notes_root, "init", "-q")
    commit(store.notes_root)
    (store.notes_root / "Elsewhere").mkdir()
    (store.notes_root / moved.path).rename(store.notes_root / "Elsewhere" / "Moved.md")
    assert (await reconcile_once(store))["moved"] == 1
    (store.notes_root / "Elsewhere" / "Moved.md").unlink()
    commit(store.notes_root)

    assert (await reconcile_once(store))["deleted"] == 0
    await time_passes(store)

    assert (await reconcile_once(store))["deleted"] == 1
    assert await states(store) == {"Kept": "ok"}


async def test_a_note_absent_for_less_than_the_wait_is_kept(store: LocalStore):
    _, doomed = await notes(store, "Kept", "Just gone")
    (store.notes_root / doomed.path).unlink()
    await reconcile_once(store)

    await time_passes(store, ABSENCE_CONFIRMED_AFTER - timedelta(minutes=2))

    assert (await reconcile_once(store))["deleted"] == 0
    assert (await states(store))["Just gone"] == "missing"


async def test_an_emptied_notes_filesystem_removes_nothing(store: LocalStore):
    """Every known note absent at once is an unavailable volume, not a deletion."""
    made = await notes(store, "One", "Two", "Three")
    held = {note.path: (store.notes_root / note.path).read_bytes() for note in made}
    for path in held:
        (store.notes_root / path).unlink()
    await reconcile_once(store)

    await time_passes(store)
    counts = await reconcile_once(store)

    assert counts["deleted"] == 0
    assert set((await states(store)).values()) == {"missing"}
    assert await cards(store) == []
    # The files come back and every note is an ordinary note again, records intact.
    for path, data in held.items():
        (store.notes_root / path).write_bytes(data)
    await reconcile_once(store)
    assert set((await states(store)).values()) == {"ok"}


async def test_an_emptied_notes_filesystem_removes_nothing_even_when_git_records_it(
    store: LocalStore,
):
    """The Git helper snapshots an emptied volume as faithfully as a real deletion."""
    made = await notes(store, "One", "Two", "Three")
    git(store.notes_root, "init", "-q")
    commit(store.notes_root)
    for note in made:
        (store.notes_root / note.path).unlink()
    (store.notes_root / "left.txt").write_text("Something for Git to hold.\n")
    commit(store.notes_root)

    counts = await reconcile_once(store)

    assert counts["deleted"] == 0
    assert set((await states(store)).values()) == {"missing"}


async def test_a_note_arriving_on_an_emptied_notes_filesystem_vouches_for_nothing(
    store: LocalStore,
):
    """Coppermind writes a new note onto an empty mount point as readily as onto the real one."""
    made = await notes(store, "One", "Two", "Three")
    for note in made:
        (store.notes_root / note.path).unlink()
    await reconcile_once(store)
    await time_passes(store)
    await store.create_note(CreateNote(title="Written after", body="A recording came in.\n"))

    assert (await reconcile_once(store))["deleted"] == 0
    await time_passes(store)
    assert (await reconcile_once(store))["deleted"] == 0

    assert await states(store) == {
        "One": "missing",
        "Two": "missing",
        "Three": "missing",
        "Written after": "ok",
    }


async def test_a_note_arriving_before_the_first_scan_of_an_emptied_filesystem_vouches_for_nothing(
    store: LocalStore,
):
    """The window between the volume emptying and the scan that notices is no exception."""
    made = await notes(store, "One", "Two", "Three")
    git(store.notes_root, "init", "-q")
    commit(store.notes_root)
    await reconcile_once(store)
    for note in made:
        (store.notes_root / note.path).unlink()
    await store.create_note(CreateNote(title="Written after", body="A recording came in.\n"))
    commit(store.notes_root)

    assert (await reconcile_once(store))["deleted"] == 0
    await time_passes(store)
    assert (await reconcile_once(store))["deleted"] == 0

    assert await states(store) == {
        "One": "missing",
        "Two": "missing",
        "Three": "missing",
        "Written after": "ok",
    }


async def test_a_note_arriving_does_not_let_git_empty_the_mirror_either(store: LocalStore):
    made = await notes(store, "One", "Two", "Three")
    git(store.notes_root, "init", "-q")
    commit(store.notes_root)
    for note in made:
        (store.notes_root / note.path).unlink()
    await reconcile_once(store)
    await time_passes(store)
    await store.create_note(CreateNote(title="Written after", body="A recording came in.\n"))
    commit(store.notes_root)

    assert (await reconcile_once(store))["deleted"] == 0
    assert set((await states(store)).values()) == {"missing", "ok"}


async def test_an_incomplete_scan_removes_nothing(store: LocalStore):
    _, doomed = await notes(store, "Kept", "Gone")
    (store.notes_root / doomed.path).unlink()
    await reconcile_once(store)
    await time_passes(store)
    # A file still being delivered: its bytes could belong to any note, so the pass defers.
    (store.notes_root / "Arriving.md").write_text("Still being written.\n")

    counts = await reconcile_once(store, quiet_period_s=3600)

    assert counts["deferred"] == 1
    assert counts["deleted"] == 0
    assert (await states(store))["Gone"] == "missing"


async def test_a_deferred_scan_starts_the_wait_over(store: LocalStore):
    """A note already absent long enough is not removed by the first complete scan after it.

    A scan that deferred a file was watching a notes filesystem still being delivered, so
    it cannot count towards the unbroken watch that lasting absence needs.
    """
    _, doomed = await notes(store, "Kept", "Gone")
    (store.notes_root / doomed.path).unlink()
    await reconcile_once(store)
    await time_passes(store)
    arriving = store.notes_root / "Arriving.md"
    arriving.write_text("Still being written.\n")
    assert (await reconcile_once(store, quiet_period_s=3600))["deferred"] == 1
    arriving.unlink()

    complete = await reconcile_once(store)

    assert (complete["deferred"], complete["deleted"]) == (0, 0)
    assert (await states(store))["Gone"] == "missing"
    # Watched without a break for the whole wait, the same note is then removed.
    await time_passes(store)
    assert (await reconcile_once(store))["deleted"] == 1
    assert await states(store) == {"Kept": "ok"}


async def test_a_failed_scan_starts_the_wait_over(store: LocalStore):
    """The notes filesystem went away for a pass: what was seen before it proves nothing now."""
    _, doomed = await notes(store, "Kept", "Gone")
    (store.notes_root / doomed.path).unlink()
    await reconcile_once(store)
    await time_passes(store)
    elsewhere = store.notes_root.with_name("notes-unmounted")
    store.notes_root.rename(elsewhere)
    with pytest.raises(NotesFilesystemUnavailable):
        await reconcile_once(store)
    elsewhere.rename(store.notes_root)

    complete = await reconcile_once(store)

    assert (complete["deferred"], complete["deleted"]) == (0, 0)
    assert (await states(store))["Gone"] == "missing"
    await time_passes(store)
    assert (await reconcile_once(store))["deleted"] == 1
    assert await states(store) == {"Kept": "ok"}


async def test_notes_still_coming_back_hold_the_absent_ones(store: LocalStore):
    """A notes filesystem being restored: what is still absent may only be next in line."""
    made = await notes(store, "Kept", "Back first", "Back later")
    held = {note.title: (note.path, (store.notes_root / note.path).read_bytes()) for note in made}
    for title in ("Back first", "Back later"):
        (store.notes_root / held[title][0]).unlink()
    await reconcile_once(store)
    await time_passes(store)
    path, data = held["Back first"]
    (store.notes_root / path).write_bytes(data)

    counts = await reconcile_once(store)

    assert counts["deleted"] == 0
    assert await states(store) == {"Kept": "ok", "Back first": "ok", "Back later": "missing"}
    # Nothing more comes back for the whole wait, so the one still absent was deleted.
    await time_passes(store)
    assert (await reconcile_once(store))["deleted"] == 1


async def test_cards_an_earlier_release_left_clear_by_themselves_after_an_upgrade(
    store: LocalStore,
):
    """Missing for weeks, one of them already answered: gone without a button, after the wait."""
    _, old, answered = await notes(store, "Kept", "Old card", "Old card answered")
    for note in (old, answered):
        (store.notes_root / note.path).unlink()
    weeks_ago = datetime.now(UTC) - timedelta(days=21)
    async with store.session_factory() as session, session.begin():
        # Every one of them is a note the store has known for months.
        await session.execute(sa.update(Note).values(first_seen_at=weeks_ago - timedelta(days=60)))
        await session.execute(
            sa.update(Note)
            .where(Note.id.in_([old.id, answered.id]))
            .values(state="missing", state_reason="not observed", updated_at=weeks_ago)
        )
    store.context.write(GONE, [answered.id])

    # The first pass of the upgraded store: the owner's earlier word is enough for one, and
    # the other waits until this process has watched the notes filesystem stay whole.
    assert (await reconcile_once(store))["deleted"] == 1
    assert await states(store) == {"Kept": "ok", "Old card": "missing"}
    assert await cards(store) == []
    assert store.context.read(GONE, []) == []

    store._absence_quiet_since -= LONG_ENOUGH

    assert (await reconcile_once(store))["deleted"] == 1
    assert await states(store) == {"Kept": "ok"}


async def file_one(store: LocalStore):
    await notes(store, "Kept")
    note = await store.create_note(
        CreateNote(
            title="Filed",
            frontmatter={"date": "2026-09-01", "type": "reference", "reviewed": True},
        )
    )
    assert (await filing.file_reviewed(store))["filed"] == 1
    return note, (await store.get_note(note.id)).path


async def filed_then_vanished(store: LocalStore):
    """A note whose file disappears while filing still has it part way: its journal says so."""
    note, path = await file_one(store)
    journal = store.control.store.state_dir / "filing" / f"{note.id}.json"
    plan = json.loads(journal.read_text())
    assert plan["copies"]
    journal.write_text(json.dumps({**plan, "complete": False}))
    (store.notes_root / path).unlink()
    await reconcile_once(store)
    return note, path


async def test_a_note_deleted_after_it_was_filed_goes_without_asking_its_owner(
    store: LocalStore,
):
    note, path = await file_one(store)
    (store.notes_root / path).unlink()
    await reconcile_once(store)

    assert await cards(store) == []
    detail = await store.admin.act("note", {"id": note.id})
    assert detail["asks"] is False
    row = (await store.list_notes(NoteQuery(state="missing"))).items[0]
    assert not (row.state_reason or "").startswith(filing.VANISHED)
    await time_passes(store)

    assert (await reconcile_once(store))["deleted"] == 1
    assert await states(store) == {"Kept": "ok"}


async def test_a_note_that_vanished_while_being_filed_is_the_one_its_owner_is_asked_about(
    store: LocalStore,
):
    note, path = await filed_then_vanished(store)
    await time_passes(store)

    counts = await reconcile_once(store)

    assert counts["deleted"] == 0
    (card,) = await cards(store)
    assert (card["id"], card["kind"]) == (note.id, "missing")
    detail = await store.admin.act("note", {"id": note.id})
    assert (detail["asks"], detail["can_restore"], detail["gone"]) == (True, True, False)
    # Bringing it back is still there to choose, once nothing in the folder is still settling.
    an_hour_ago = datetime.now(UTC).timestamp() - 3600
    for file in store.notes_root.rglob("*.md"):
        os.utime(file, (an_hour_ago, an_hour_ago))
    await store.admin.act("note-restore", {"id": note.id})
    assert (store.notes_root / path).exists()
    assert await cards(store) == []


async def test_a_note_filing_had_part_way_with_no_copy_left_still_waits_for_its_owner(
    store: LocalStore,
):
    """Lasting absence never removes it: the journal may be all that is left of the move."""
    _, note = await notes(store, "Kept", "Mid filing")
    journal = store.control.store.state_dir / "filing" / f"{note.id}.json"
    journal.parent.mkdir(parents=True, exist_ok=True)
    journal.write_text(json.dumps({"complete": False, "copies": []}))
    (store.notes_root / note.path).unlink()
    await reconcile_once(store)
    await time_passes(store)

    assert (await reconcile_once(store))["deleted"] == 0

    (card,) = await cards(store)
    assert (card["id"], card["kind"]) == (note.id, "missing")
    detail = await store.admin.act("note", {"id": note.id})
    assert (detail["asks"], detail["can_restore"]) == (True, False)
    assert journal.exists()


async def test_saying_it_is_gone_on_purpose_removes_it_on_the_next_scan(store: LocalStore):
    note, _ = await filed_then_vanished(store)

    await store.admin.act("note-gone", {"id": note.id})

    assert await cards(store) == []
    assert (await store.admin.act("note", {"id": note.id}))["gone"] is True
    assert (await reconcile_once(store))["deleted"] == 1
    assert await states(store) == {"Kept": "ok"}
    assert not (store.control.store.state_dir / "filing" / f"{note.id}.json").exists()
    assert store.context.read(GONE, []) == []


async def test_the_owners_word_is_forgotten_when_the_file_comes_back(store: LocalStore):
    _, doomed = await notes(store, "Kept", "Back again")
    path = store.notes_root / doomed.path
    data = path.read_bytes()
    path.unlink()
    await reconcile_once(store)
    store.context.write(GONE, [doomed.id])
    path.write_bytes(data)

    counts = await reconcile_once(store)

    assert counts["deleted"] == 0
    assert (await states(store))["Back again"] == "ok"
    assert store.context.read(GONE, []) == []
    # A later disappearance is judged afresh, not by the old word.
    path.unlink()
    assert (await reconcile_once(store))["deleted"] == 0


async def test_a_missing_note_is_never_listed_for_its_owner_however_old(store: LocalStore):
    _, doomed = await notes(store, "Kept", "Gone")
    (store.notes_root / doomed.path).unlink()
    await reconcile_once(store)
    await time_passes(store, timedelta(days=30))
    # Looked at before the next scan has had its turn: still no card.
    assert await cards(store) == []
    assert (await store.list_notes(NoteQuery(state="missing"))).items[0].id == doomed.id
