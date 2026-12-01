"""People corrected by hand in the notes filesystem: no screen, no button, no preview.

Their owner fixes a person where they read about them. They put the right details on the
page they keep, delete the pages they do not want, and the store works out the rest. Every
person here is made up.
"""

import pytest
from coppermind_store.entities import dossier_marker
from coppermind_store.reconciler import reconcile_once
from coppermind_store.voice_store import VoiceStore

from coppermind.entities import EntityChange, EntityInput
from coppermind.store_protocol import CreateNote
from tests.integration.by_hand import (
    page,
    pass_and_wait,
    properties,
    set_property,
    time_passes,
    witness,
)
from tests.integration.test_context_enrichment import configure
from tests.integration.test_dossier_enrichment import provider


async def person(store, name, address=None):
    return await store.entities.create(
        EntityInput(kind="person", name=name, emails=[address] if address else [])
    )


def record(store, entity):
    return store.entities.load().entities[entity["id"]]


def people_pages(store):
    return sorted(p.name for p in (store.notes_root / "People").iterdir())


async def meeting(store, title, *attendees, body="A meeting.", date="2026-11-20"):
    return await store.create_note(
        CreateNote(
            title=title,
            body=body,
            frontmatter={"reviewed": True, "date": date, "attendees": list(attendees)},
        )
    )


def landed_on(store, note):
    """Whose record holds what this note said, by the name on their page."""
    return sorted(
        e.name
        for e in store.entities.load().entities.values()
        if not e.redirect
        and any(f.evidence.note_id == note.id and f.state == "confirmed" for f in e.facts)
    )


async def three_of_one_person(store):
    """One person who turned up three times, each with a different address."""
    keep = await person(store, "Dana Reyes", "dana@one.test")
    second = await person(store, "Dana Reyes", "dana@two.test")
    third = await person(store, "Dana R Reyes", "dana@three.test")
    return keep, second, third


async def test_an_address_and_a_name_added_to_a_page_recognise_that_person(store):
    dana = await person(store, "Dana Reyes", "dana@one.test")
    set_property(store, dana, "email", ["dana@one.test", "Dana@Two.TEST"])
    set_property(store, dana, "aliases", ["D. Reyes"])
    typed = page(store, dana).read_text()
    await pass_and_wait(store)
    assert sorted(record(store, dana).emails) == sorted(["dana@one.test", "Dana@two.test"])
    assert record(store, dana).aliases == ["D. Reyes"]
    # The page already says it, in its owner's own spelling, so it is not rewritten.
    assert page(store, dana).read_text() == typed
    note = await meeting(store, "Later", "Dana@two.test")
    await reconcile_once(store)
    assert landed_on(store, note) == ["Dana Reyes"]
    assert people_pages(store) == ["Dana Reyes.md"]


async def test_an_address_or_name_taken_off_a_page_stops_recognising_that_person(store):
    dana = await store.entities.create(
        EntityInput(
            kind="person",
            name="Dana Reyes",
            emails=["dana@one.test", "old@gone.test"],
            aliases=["Dee", "D. Reyes"],
        )
    )
    set_property(store, dana, "email", ["dana@one.test"])
    set_property(store, dana, "aliases", ["Dee"])
    await pass_and_wait(store)
    assert record(store, dana).emails == ["dana@one.test"]
    assert record(store, dana).aliases == ["Dee"]
    assert properties(store, dana)["email"] == ["dana@one.test"]


async def test_an_address_moved_from_one_page_to_another_simply_moves(store):
    dana = await person(store, "Dana Reyes", "dana@one.test")
    other = await store.entities.create(
        EntityInput(kind="person", name="Sam Okoro", emails=["sam@one.test", "shared@one.test"])
    )
    set_property(store, other, "email", ["sam@one.test"])
    set_property(store, dana, "email", ["dana@one.test", "shared@one.test"])
    await pass_and_wait(store)
    assert record(store, dana).emails == ["dana@one.test", "shared@one.test"]
    assert record(store, other).emails == ["sam@one.test"]
    assert "about:" not in page(store, dana).read_text()


@pytest.mark.parametrize("order", ["add then delete", "delete then add", "all at once"])
async def test_three_pages_for_one_person_become_one(store, order):
    keep, second, third = await three_of_one_person(store)
    voice = VoiceStore(store.context)
    voice.confirm(
        third["id"], "note", "today", 30, [{"model": "m", "version": "v", "vector": [1, 0]}]
    )
    old_link = "People/Dana R Reyes"
    linked = await store.create_note(
        CreateNote(
            title="Earlier",
            body=f"Talked to [[{old_link}]] about the rollout.",
            frontmatter={"reviewed": True, "date": "2026-11-01", "attendees": [f"[[{old_link}]]"]},
        )
    )
    await reconcile_once(store)
    current = await store.entities.get(third["id"])
    await store.entities.change(
        third["id"],
        EntityChange(
            version=current["version"],
            action="claim",
            predicate="role",
            value="Network lead",
            note_id=linked.id,
            quote="Talked to",
        ),
    )
    path = page(store, keep)
    path.write_text(path.read_text().replace("Notes\n\n", "Notes\n\nPrefers mornings.\n\n"))
    await reconcile_once(store)
    before = page(store, keep).read_text()
    everything = ["dana@one.test", "dana@two.test", "dana@three.test"]

    def delete_extras():
        page(store, second).unlink()
        page(store, third).unlink()

    if order == "add then delete":
        set_property(store, keep, "email", everything)
        await reconcile_once(store)
        delete_extras()
    elif order == "delete then add":
        delete_extras()
        await reconcile_once(store)
        set_property(store, keep, "email", everything)
    else:
        set_property(store, keep, "email", everything)
        delete_extras()
    await pass_and_wait(store)

    kept = record(store, keep)
    assert kept.emails == sorted(everything)
    assert "Dana R Reyes" in kept.aliases
    assert record(store, second).redirect == keep["id"]
    assert record(store, third).redirect == keep["id"]
    assert people_pages(store) == ["Dana Reyes.md"]
    # What was known about them, the notes that linked them and their saved voice follow.
    assert any(f.evidence.note_id == linked.id for f in kept.facts)
    assert len(voice.summary(keep["id"])["signatures"]) == 1
    text = (store.notes_root / (await store.get_note(linked.id)).path).read_text()
    assert old_link not in text and text.count("[[People/Dana Reyes]]") == 2
    # Nothing in their part of the kept page changed but its properties, and the facts
    # Coppermind keeps below it now include what was found about the pages that went.
    marker = dossier_marker(keep["id"])
    after = page(store, keep).read_text()
    assert before.endswith("Prefers mornings.\n\n" + marker)
    assert (
        after.split(marker)[0].split("---\n", 2)[2] == before.split("---\n", 2)[2][: -len(marker)]
    )
    assert "- role: Network lead (1 Nov 2026, " in after.split(marker)[1]
    assert sorted(properties(store, keep)["email"]) == sorted(everything)
    # A later note that names any of the three addresses lands on the kept page.
    for address in everything:
        note = await meeting(store, "After " + address, address)
        await reconcile_once(store)
        assert landed_on(store, note) == ["Dana Reyes"]
    assert people_pages(store) == ["Dana Reyes.md"]
    # A fold says what came across, which is what a split needs to take it back out.
    receipt = next(
        r
        for r in store.entities.load().receipts
        if r.get("action") == "folded by hand" and r.get("source") == third["id"]
    )
    assert receipt["emails"] == ["dana@three.test"] and receipt["facts"]


async def test_a_fold_is_undone_with_a_split(store):
    keep, second, _ = await three_of_one_person(store)
    note = await meeting(store, "Theirs", "dana@two.test")
    await reconcile_once(store)
    set_property(store, keep, "email", ["dana@one.test", "dana@two.test"])
    page(store, second).unlink()
    await pass_and_wait(store)
    receipt = next(
        r
        for r in store.entities.load().receipts
        if r.get("action") == "folded by hand" and r.get("source") == second["id"]
    )
    current = await store.entities.get(keep["id"])
    request = dict(
        version=current["version"],
        name="Dana Reyes the second",
        fact_ids=receipt["facts"],
        emails=receipt["emails"],
    )
    preview = await store.entities.change(
        keep["id"], EntityChange(action="split-preview", **request)
    )
    apart = await store.entities.change(
        keep["id"], EntityChange(action="split", preview=preview["preview"], **request)
    )
    assert apart["emails"] == ["dana@two.test"]
    assert any(f["evidence"]["note_id"] == note.id for f in apart["facts"])
    assert record(store, keep).emails == ["dana@one.test"]


async def test_an_address_added_long_after_a_page_was_deleted_still_folds(store):
    keep, _, third = await three_of_one_person(store)
    note = await meeting(store, "Theirs", "dana@three.test")
    page(store, third).unlink()
    await pass_and_wait(store)
    assert record(store, third).retired_at and not record(store, third).redirect
    set_property(store, keep, "email", ["dana@one.test", "dana@three.test"])
    await reconcile_once(store)
    assert record(store, third).redirect == keep["id"]
    assert any(f.evidence.note_id == note.id for f in record(store, keep).facts)


async def test_a_name_added_to_a_page_folds_in_the_deleted_page_of_that_name(store):
    keep = await person(store, "Dana Reyes", "dana@one.test")
    other = await person(store, "Dana R Reyes")
    page(store, other).unlink()
    await pass_and_wait(store)
    assert not record(store, other).redirect
    set_property(store, keep, "aliases", ["Dana R Reyes"])
    await reconcile_once(store)
    assert record(store, other).redirect == keep["id"]


async def test_a_deleted_page_with_the_kept_pages_exact_name_folds_into_it(store):
    keep = await person(store, "Dana Reyes", "dana@one.test")
    twin = await person(store, "Dana Reyes")
    assert page(store, twin).name != "Dana Reyes.md"
    page(store, twin).unlink()
    await pass_and_wait(store)
    assert record(store, twin).redirect == keep["id"]
    assert record(store, keep).aliases == []


async def test_a_deleted_page_that_two_pages_could_be_is_simply_removed(store):
    first = await person(store, "Dana Reyes", "dana@one.test")
    second = await person(store, "Dana Reyes", "dana@two.test")
    third = await person(store, "Dana Reyes")
    page(store, third).unlink()
    await pass_and_wait(store)
    assert record(store, third).retired_at and not record(store, third).redirect
    assert not record(store, first).redirect and not record(store, second).redirect


async def test_an_address_another_page_still_has_is_left_with_both_and_said_once(store):
    dana = await person(store, "Dana Reyes", "dana@one.test")
    sam = await person(store, "Sam Okoro", "sam@one.test")
    set_property(store, dana, "email", ["dana@one.test", "sam@one.test"])
    await witness(store)
    await reconcile_once(store)
    # Nothing moved, nothing merged, and the address stays where it was typed.
    assert record(store, dana).emails == ["dana@one.test"]
    assert record(store, sam).emails == ["sam@one.test"]
    assert properties(store, dana)["email"] == ["dana@one.test", "sam@one.test"]
    # Not said at once: they may be about to delete the other page.
    assert "sam@one.test is also on" not in page(store, dana).read_text()
    await time_passes(store)
    await reconcile_once(store)
    text = page(store, dana).read_text()
    line = next(row for row in text.splitlines() if "is also on" in row)
    assert line.startswith(
        "sam@one.test is also on [[People/Sam Okoro]], so Coppermind left both people as they are."
    )
    assert "You can delete this line." in line
    assert text.index(line) > text.index(dossier_marker(dana["id"]))
    assert "is also on" not in page(store, sam).read_text()
    # A later mention still lands on the person who has the address.
    note = await meeting(store, "Later", "sam@one.test")
    await reconcile_once(store)
    assert landed_on(store, note) == ["Sam Okoro"]
    # Deleted by its owner, the line is not written again.
    path = page(store, dana)
    path.write_text("\n".join(row for row in path.read_text().splitlines() if row != line) + "\n")
    await reconcile_once(store)
    await time_passes(store)
    await reconcile_once(store)
    assert "is also on" not in path.read_text()
    assert properties(store, dana)["email"] == ["dana@one.test", "sam@one.test"]


async def test_the_line_goes_when_the_other_page_is_deleted_and_the_two_become_one(store):
    dana = await person(store, "Dana Reyes", "dana@one.test")
    sam = await person(store, "D Reyes", "dana@two.test")
    set_property(store, dana, "email", ["dana@one.test", "dana@two.test"])
    await pass_and_wait(store)
    assert "is also on" in page(store, dana).read_text()
    page(store, sam).unlink()
    await pass_and_wait(store)
    assert record(store, sam).redirect == dana["id"]
    assert "is also on" not in page(store, dana).read_text()
    assert record(store, dana).emails == ["dana@one.test", "dana@two.test"]


async def test_the_line_goes_when_the_address_is_taken_back_off_the_page(store):
    dana = await person(store, "Dana Reyes", "dana@one.test")
    await person(store, "Sam Okoro", "sam@one.test")
    set_property(store, dana, "email", ["dana@one.test", "sam@one.test"])
    await pass_and_wait(store)
    assert "is also on" in page(store, dana).read_text()
    set_property(store, dana, "email", ["dana@one.test"])
    await reconcile_once(store)
    assert "is also on" not in page(store, dana).read_text()
    assert "coppermind:end" not in page(store, dana).read_text()


async def test_a_deleted_person_does_not_come_back_by_address(store):
    dana = await person(store, "Dana Reyes", "dana@one.test")
    page(store, dana).unlink()
    await pass_and_wait(store)
    assert record(store, dana).retired_at
    note = await meeting(store, "Later", "dana@one.test")
    await reconcile_once(store)
    assert landed_on(store, note) == []
    assert not (store.notes_root / "People").exists() or people_pages(store) == []


async def named_in(store, context, title, name):
    """A reviewed note whose text names someone, read by the fact extractor."""
    body = f"{name} said the rollout is on track."
    provider(
        context,
        {
            "entities": [{"ref": "p", "kind": "person", "name": name, "quote": body}],
            "claims": [{"subject": "p", "predicate": "role", "value": "lead", "quote": body}],
        },
    )
    note = await store.create_note(
        CreateNote(title=title, body=body, frontmatter={"reviewed": True, "date": "2026-11-20"})
    )
    job = context.load_job(await context.queue_reviewed(note.id))
    await context.run_job(job)
    assert job.state == "applied", job.error
    return note


async def test_someone_who_is_not_a_person_does_not_come_back_by_name(store):
    context = await configure(store)
    await named_in(store, context, "First", "Aryks Vole")
    misheard = next(e for e in store.entities.load().entities.values() if e.kind == "person")
    assert people_pages(store) == ["Aryks Vole.md"]
    (store.notes_root / misheard.path).unlink()
    await pass_and_wait(store)
    later = await named_in(store, context, "Second", "Aryks Vole")
    await reconcile_once(store)
    assert landed_on(store, later) == []
    assert people_pages(store) == []
    assert [e.name for e in store.entities.load().entities.values()] == ["Aryks Vole"]


async def test_a_name_that_was_folded_into_another_page_lands_there(store):
    context = await configure(store)
    await named_in(store, context, "First", "Dana R Reyes")
    twin = next(e for e in store.entities.load().entities.values() if e.kind == "person")
    keep = await person(store, "Dana Reyes", "dana@one.test")
    set_property(store, keep, "aliases", ["Dana R Reyes"])
    (store.notes_root / twin.path).unlink()
    await pass_and_wait(store)
    assert store.entities.load().entities[twin.id].redirect == keep["id"]
    later = await named_in(store, context, "Second", "Dana R Reyes")
    await reconcile_once(store)
    assert landed_on(store, later) == ["Dana Reyes"]
    assert people_pages(store) == ["Dana Reyes.md"]


async def test_a_deleted_page_put_back_brings_the_person_back(store):
    dana = await person(store, "Dana Reyes", "dana@one.test")
    path = page(store, dana)
    saved = path.read_text()
    path.unlink()
    await pass_and_wait(store)
    assert record(store, dana).retired_at
    path.write_text(saved)
    await reconcile_once(store)
    assert not record(store, dana).retired_at
    assert "Retired" not in path.read_text()
    note = await meeting(store, "Later", "dana@one.test")
    await reconcile_once(store)
    assert landed_on(store, note) == ["Dana Reyes"]


async def test_the_name_typed_in_the_properties_renames_the_file_and_its_links(store):
    eric = await person(store, "Eric EM Murphy", "eric@one.test")
    linked = await store.create_note(
        CreateNote(
            title="Earlier",
            body="Met [[People/Eric EM Murphy]].",
            frontmatter={"reviewed": True, "attendees": ["[[People/Eric EM Murphy]]"]},
        )
    )
    set_property(store, eric, "name", "Eric Murphy")
    await pass_and_wait(store)
    renamed = record(store, eric)
    assert (renamed.name, renamed.path) == ("Eric Murphy", "People/Eric Murphy.md")
    assert renamed.aliases == ["Eric EM Murphy"]
    assert people_pages(store) == ["Eric Murphy.md"]
    assert "# Eric Murphy\n" in page(store, eric).read_text()
    text = (store.notes_root / (await store.get_note(linked.id)).path).read_text()
    assert text.count("[[People/Eric Murphy]]") == 2 and "Eric EM" not in text
    await reconcile_once(store)
    assert people_pages(store) == ["Eric Murphy.md"]


async def test_renaming_the_file_changes_the_name_in_the_properties(store):
    eric = await person(store, "Eric EM Murphy", "eric@one.test")
    path = page(store, eric)
    path.rename(path.with_name("Eric Murphy.md"))
    await pass_and_wait(store)
    renamed = record(store, eric)
    assert (renamed.name, renamed.path) == ("Eric Murphy", "People/Eric Murphy.md")
    assert properties(store, eric)["name"] == "Eric Murphy"
    assert "# Eric Murphy\n" in page(store, eric).read_text()


async def test_a_name_another_page_has_waits_for_that_page_to_go(store):
    eric = await person(store, "Eric EM Murphy", "eric@one.test")
    twin = await person(store, "Eric Murphy")
    set_property(store, eric, "name", "Eric Murphy")
    await pass_and_wait(store)
    assert record(store, eric).name == "Eric Murphy"
    assert people_pages(store) == ["Eric EM Murphy.md", "Eric Murphy.md"]
    page(store, twin).unlink()
    await pass_and_wait(store)
    assert record(store, twin).redirect == eric["id"]
    await reconcile_once(store)
    assert people_pages(store) == ["Eric Murphy.md"]
    assert record(store, eric).path == "People/Eric Murphy.md"


# Safety: none of this may act on a notes filesystem that is not all there.


async def test_a_page_that_is_not_there_is_left_alone_without_a_complete_pass(store):
    dana = await person(store, "Dana Reyes", "dana@one.test")
    voice = VoiceStore(store.context)
    voice.confirm(
        dana["id"], "note", "today", 30, [{"model": "m", "version": "v", "vector": [1, 0]}]
    )
    page(store, dana).unlink()
    # An agent's change, a search index rebuild and a pass that could not read every file
    # all refresh people, and none of them may conclude anything from a missing page.
    await store.entities.refresh()
    await store.entities.refresh()
    current = record(store, dana)
    assert not current.retired_at and current.absent_since is None
    assert not page(store, dana).exists()
    assert len(voice.summary(dana["id"])["signatures"]) == 1


async def test_a_deleted_page_waits_for_the_notes_filesystem_to_be_vouched_for(store):
    keep, second, _ = await three_of_one_person(store)
    voice = VoiceStore(store.context)
    voice.confirm(
        second["id"], "note", "today", 30, [{"model": "m", "version": "v", "vector": [1, 0]}]
    )
    set_property(store, keep, "email", ["dana@one.test", "dana@two.test"])
    page(store, second).unlink()
    # No note is on the notes filesystem to say it is the real one, however long this lasts.
    await reconcile_once(store)
    assert record(store, second).absent_since
    await time_passes(store)
    await reconcile_once(store)
    assert not record(store, second).redirect and not record(store, second).retired_at
    # A note that arrives after the page went vouches for nothing: the store writes a new
    # note onto an empty mount point as readily as onto the real notes filesystem.
    await witness(store)
    await reconcile_once(store)
    await time_passes(store)
    await reconcile_once(store)
    current = record(store, second)
    assert not current.redirect and not current.retired_at
    assert len(voice.summary(second["id"])["signatures"]) == 1
    assert record(store, keep).emails == ["dana@one.test"]


async def test_a_deleted_page_is_not_acted_on_before_the_wait_is_over(store):
    keep, second, _ = await three_of_one_person(store)
    await witness(store)
    set_property(store, keep, "email", ["dana@one.test", "dana@two.test"])
    page(store, second).unlink()
    await reconcile_once(store)
    await reconcile_once(store)
    assert not record(store, second).redirect and not record(store, second).retired_at
    assert not page(store, second).exists()  # and it is not written back in the meantime
    await time_passes(store)
    await reconcile_once(store)
    assert record(store, second).redirect == keep["id"]


async def test_a_page_that_comes_back_before_the_wait_is_over_was_never_deleted(store):
    keep, second, _ = await three_of_one_person(store)
    await witness(store)
    set_property(store, keep, "email", ["dana@one.test", "dana@two.test"])
    path = page(store, second)
    saved = path.read_text()
    path.unlink()
    await reconcile_once(store)
    assert record(store, second).absent_since
    path.write_text(saved)
    await reconcile_once(store)
    await time_passes(store)
    await reconcile_once(store)
    current = record(store, second)
    assert not current.redirect and not current.retired_at and current.absent_since is None
    assert record(store, keep).emails == ["dana@one.test"]


async def test_an_emptied_notes_filesystem_removes_nobody(store):
    """An unmounted or emptied notes filesystem looks like every page being deleted."""
    keep, second, third = await three_of_one_person(store)
    notes = [await meeting(store, f"Note {n}", "dana@one.test") for n in range(3)]
    await reconcile_once(store)
    for entity in (keep, second, third):
        page(store, entity).unlink()
    for note in notes:
        (store.notes_root / (await store.get_note(note.id)).path).unlink()
    await reconcile_once(store)
    await time_passes(store)
    await reconcile_once(store)
    for entity in (keep, second, third):
        assert not record(store, entity).retired_at and not record(store, entity).redirect
    assert not (store.notes_root / "People").exists() or people_pages(store) == []


async def test_an_edit_is_not_put_back_by_a_pass_that_cannot_take_it_in(store):
    """Enrichment, an API change and an index rebuild all write pages between complete passes."""
    dana = await store.entities.create(
        EntityInput(kind="person", name="Dana Reyes", emails=["dana@one.test"], aliases=["Dee"])
    )
    other = await person(store, "Sam Okoro", "sam@one.test")
    set_property(store, dana, "email", ["dana@one.test", "dana@two.test"])
    set_property(store, dana, "aliases", [])
    typed = page(store, dana).read_text()
    await store.entities.refresh()
    current = await store.entities.get(other["id"])
    await store.entities.change(
        other["id"], EntityChange(version=current["version"], action="rename", name="Sam O")
    )
    await store.entities.refresh()
    assert page(store, dana).read_text() == typed
    await pass_and_wait(store)
    assert record(store, dana).emails == ["dana@one.test", "dana@two.test"]
    assert record(store, dana).aliases == []
    assert page(store, dana).read_text() == typed


async def test_an_address_two_kept_pages_list_goes_to_neither_when_its_page_is_deleted(store):
    first = await person(store, "Dana Reyes", "dana@one.test")
    second = await person(store, "Dee Reyes", "dee@one.test")
    gone = await person(store, "D Reyes", "shared@one.test")
    set_property(store, first, "email", ["dana@one.test", "shared@one.test"])
    set_property(store, second, "email", ["dee@one.test", "shared@one.test"])
    page(store, gone).unlink()
    await pass_and_wait(store)
    await pass_and_wait(store)
    # Coppermind does not pick one of them, on this pass or any later one.
    assert record(store, gone).retired_at and not record(store, gone).redirect
    assert record(store, first).emails == ["dana@one.test"]
    assert record(store, second).emails == ["dee@one.test"]
    assert "shared@one.test is also on [[People/Dee Reyes]]" in page(store, first).read_text()
    # Taken off one page, it belongs to the other, and the deleted person folds in there.
    set_property(store, second, "email", ["dee@one.test"])
    await reconcile_once(store)
    assert record(store, gone).redirect == first["id"]
    assert record(store, first).emails == ["dana@one.test", "shared@one.test"]
    assert "is also on" not in page(store, first).read_text()


async def test_two_people_with_one_name_and_their_own_addresses_are_never_folded(store):
    """An address like info@ gives two different people the same provisional name."""
    await meeting(store, "One", "info@norvale.test")
    await meeting(store, "Two", "info@brightwater.test")
    await reconcile_once(store)
    both = [e for e in store.entities.load().entities.values() if e.kind == "person"]
    assert [e.name for e in both] == ["Info", "Info"]
    (store.notes_root / both[0].path).unlink()
    await pass_and_wait(store)
    ledger = store.entities.load().entities
    assert ledger[both[0].id].retired_at and not ledger[both[0].id].redirect
    assert ledger[both[1].id].emails == both[1].emails


async def test_only_the_people_folder_missing_removes_nobody(store):
    """A folder that did not arrive is not its owner deleting everyone in it."""
    keep, second, third = await three_of_one_person(store)
    notes = [await meeting(store, f"Note {n}", "dana@one.test") for n in range(3)]
    await reconcile_once(store)
    for entity in (keep, second, third):
        page(store, entity).unlink()
    await pass_and_wait(store)
    await pass_and_wait(store)
    for entity in (keep, second, third):
        assert not record(store, entity).retired_at and not record(store, entity).redirect
    assert people_pages(store) == []
    for note in notes:
        assert (store.notes_root / (await store.get_note(note.id)).path).exists()


@pytest.mark.parametrize("edited", ["before the copy", "old after the copy", "new after the copy"])
async def test_typing_in_a_page_while_it_is_renamed_keeps_the_typing(store, monkeypatch, edited):
    eric = await person(store, "Eric EM Murphy", "eric@one.test")
    set_property(store, eric, "name", "Eric Murphy")
    people = store.notes_root / "People"
    step = {"before the copy": "intent"}.get(edited, "copy")
    target = "Eric Murphy.md" if edited == "new after the copy" else "Eric EM Murphy.md"
    done: list[str] = []

    def typing(at):
        if at == step and not done:
            done.append(at)
            path = people / target
            path.write_text(path.read_text() + "Typed during the rename.\n")

    monkeypatch.setattr(store.entities, "move_checkpoint", typing)
    await witness(store)
    await reconcile_once(store)
    await reconcile_once(store)
    await reconcile_once(store)
    assert done and people_pages(store) == ["Eric Murphy.md"]
    current = record(store, eric)
    assert current.path == "People/Eric Murphy.md" and current.page_move is None
    assert not current.problem
    assert page(store, eric).read_text().endswith("Typed during the rename.\n")


async def test_an_address_of_a_person_retired_through_the_api_is_not_taken_over(store):
    dana = await person(store, "Dana Reyes", "dana@one.test")
    sam = await person(store, "Sam Okoro", "sam@one.test")
    current = store.entities.load().entities[dana["id"]]
    await store.entities.change(
        dana["id"], EntityChange(version=current.version, action="retire")
    )
    set_property(store, sam, "email", ["sam@one.test", "dana@one.test"])
    await pass_and_wait(store)
    assert record(store, sam).emails == ["sam@one.test"]
    assert not record(store, dana).redirect
    assert record(store, dana).emails == ["dana@one.test"]


async def test_a_page_deleted_then_restored_and_retired_through_the_api_stays_retired(store):
    dana = await person(store, "Dana Reyes", "dana@one.test")
    page(store, dana).unlink()
    await pass_and_wait(store)
    assert record(store, dana).retired_at
    current = record(store, dana)
    await store.entities.change(
        dana["id"], EntityChange(version=current.version, action="restore")
    )
    current = record(store, dana)
    await store.entities.change(
        dana["id"], EntityChange(version=current.version, action="retire")
    )
    await pass_and_wait(store)
    assert record(store, dana).retired_at
