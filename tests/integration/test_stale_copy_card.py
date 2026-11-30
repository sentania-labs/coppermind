"""A card for a note that has a copy goes as soon as the copy is settled, however it was."""

from __future__ import annotations

import re

import pytest
from coppermind_store.notes import LocalStore
from coppermind_store.reconciler import note_collisions, reconcile_once

from coppermind.store_protocol import CreateNote, ValidationFailed
from tests.integration.test_review_leftovers import FILED, LEFTOVER, _filed_note, _leftover


async def _cards(store: LocalStore) -> list[dict]:
    return await store.admin.notes.stuck(await store.get_problems())


async def _with_a_copy(store: LocalStore) -> str:
    """A filed note and an edited copy of it left in Review, as the last scan recorded them."""
    note_id, data = await _filed_note(store)
    _leftover(store, data + b"\nWritten on the phone.\n")
    await reconcile_once(store)
    (card,) = await _cards(store)
    assert card["id"] == note_id and card["kind"] == "copy"
    assert (await store.admin.notes.detail({"id": note_id}))["stuck"] == "copy"
    return note_id


async def test_deleting_the_copy_by_hand_clears_the_card_before_the_next_scan(store):
    note_id = await _with_a_copy(store)

    (store.notes_root / LEFTOVER).unlink()

    assert await _cards(store) == []
    assert await note_collisions(store, note_id) == []
    assert "stuck" not in await store.admin.notes.detail({"id": note_id})
    await reconcile_once(store)
    assert await _cards(store) == []


async def test_giving_the_copy_an_identity_of_its_own_clears_the_card(store):
    await _with_a_copy(store)
    copy = store.notes_root / LEFTOVER
    copy.write_text(re.sub(r"(?m)^id:.*\n", "", copy.read_text()))

    assert await _cards(store) == []
    await reconcile_once(store)
    assert await _cards(store) == []


async def test_a_copy_still_there_keeps_its_card(store):
    await _with_a_copy(store)

    await reconcile_once(store)

    (card,) = await _cards(store)
    assert card["copies"] == [LEFTOVER]


async def test_a_stale_record_never_outlives_its_files(store):
    """Whatever left the record behind, a card is shown only while Compare can open."""
    note_id = await _with_a_copy(store)
    (store.notes_root / LEFTOVER).unlink()
    # The scan that would have dropped the record never ran, or ran and failed.
    assert await store.get_problems() != []

    assert await _cards(store) == []
    with pytest.raises(ValidationFailed, match="no longer has a copy"):
        await store.admin.notes.resolve_copy({"id": note_id, "choice": "original"})


async def test_a_note_moved_by_hand_still_opens_on_the_two_files_that_remain(store):
    """Its own file is no longer at the recorded path, and the card still opens."""
    note_id, data = await _filed_note(store)
    _leftover(store, data + b"\nWritten on the phone.\n")
    await reconcile_once(store)
    (store.notes_root / FILED).rename(store.notes_root / "Notes/2026/2026-11/Renamed.md")
    await reconcile_once(store)

    (card,) = await _cards(store)
    detail = await store.admin.notes.detail({"id": note_id})
    assert detail["stuck"] == "copy"
    assert detail["original"]["path"] == "Notes/2026/2026-11/Renamed.md"
    assert detail["copy"]["path"] == LEFTOVER
    assert card["copies"] == [LEFTOVER]

    await store.admin.notes.resolve_copy({"id": note_id, "choice": "original"})
    assert not (store.notes_root / LEFTOVER).exists()
    assert (store.notes_root / "Notes/2026/2026-11/Renamed.md").exists()
    assert await _cards(store) == []


async def test_a_plain_duplicate_compares_the_note_with_its_copy_and_not_with_itself(store):
    note = await store.create_note(CreateNote(title="Dup", frontmatter={"type": "reference"}))
    await reconcile_once(store)
    (store.notes_root / "Review/Dup copy.md").write_bytes(
        (store.notes_root / note.path).read_bytes()
    )
    await reconcile_once(store)

    detail = await store.admin.notes.detail({"id": note.id})

    assert detail["original"]["path"] == "Review/Dup.md"
    assert detail["copy"]["path"] == "Review/Dup copy.md"
    await store.admin.notes.resolve_copy({"id": note.id, "choice": "original"})
    assert (store.notes_root / "Review/Dup.md").exists()
    assert not (store.notes_root / "Review/Dup copy.md").exists()
    assert await _cards(store) == []


async def test_keeping_the_copy_by_hand_clears_the_card_before_the_next_scan(store):
    """The owner deleted the filed note and moved the copy into its place in Obsidian."""
    await _with_a_copy(store)
    kept = store.notes_root / FILED.replace("Notes/", "Kept/")
    kept.parent.mkdir(parents=True)
    (store.notes_root / LEFTOVER).rename(kept)
    (store.notes_root / FILED).unlink()

    assert await _cards(store) == []
    await reconcile_once(store)
    assert await _cards(store) == []


async def test_deleting_the_filed_note_by_hand_leaves_no_card_for_the_copy_left(store):
    note_id = await _with_a_copy(store)
    (store.notes_root / FILED).unlink()

    assert await _cards(store) == []
    assert "stuck" not in await store.admin.notes.detail({"id": note_id})


async def test_a_differing_copy_with_a_broken_properties_block_keeps_its_card(store):
    """The scan still reads the identity out of a broken block, so the card stays."""
    note_id = await _with_a_copy(store)
    copy = store.notes_root / LEFTOVER
    copy.write_text(copy.read_text().replace("tags: []\n", "tags: [unclosed\n"))
    await reconcile_once(store)

    (card,) = await _cards(store)
    assert card["id"] == note_id and card["copies"] == [LEFTOVER]
    detail = await store.admin.notes.detail({"id": note_id})
    assert detail["stuck"] == "copy"
    assert detail["copy"]["path"] == LEFTOVER
