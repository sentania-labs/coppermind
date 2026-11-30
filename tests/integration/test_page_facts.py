"""The two parts of a page: facts found in meetings, and the part that is its owner's.

Coppermind keeps the first from reviewed notes. It never edits, reorders or removes the
second. Every person and company here is made up.
"""

from coppermind_store.entities import BLOCK_END, FACTS_HEADING, dossier_marker
from coppermind_store.reconciler import reconcile_once

from coppermind.entities import EntityChange, EntityInput
from coppermind.store_protocol import CreateNote, PatchFrontmatter, SearchQuery
from tests.integration.by_hand import page


async def subject(store, kind="person"):
    name = "Dana Reyes" if kind == "person" else "Norvale Power"
    return await store.entities.create(EntityInput(kind=kind, name=name))


async def found_in(store, entity, title, date, predicate, value):
    """A reviewed note that says one thing about someone, taken up as a fact."""
    note = await store.create_note(
        CreateNote(
            title=title,
            body=f"{predicate}: {value}.",
            frontmatter={"reviewed": True, "date": date},
        )
    )
    current = await store.entities.get(entity["id"])
    await store.entities.change(
        entity["id"],
        EntityChange(
            version=current["version"],
            action="claim",
            predicate=predicate,
            value=value,
            note_id=note.id,
            quote=f"{predicate}: {value}.",
        ),
    )
    return note


def parts(store, entity):
    head, _, below = page(store, entity).read_text().partition(dossier_marker(entity["id"]))
    return head, below


def fact_lines(store, entity):
    return [row for row in parts(store, entity)[1].splitlines() if "<!-- fact:" in row]


def facts(store, entity):
    return {
        f.value: f.state
        for f in store.entities.load().entities[entity["id"]].facts
        if f.predicate not in {"mentioned"}
    }


async def test_a_page_with_nothing_found_yet_is_only_its_owners(store):
    dana = await subject(store)
    head, below = parts(store, dana)
    assert head.endswith("# Dana Reyes\n\n## Scott's Notes\n\n") and below == ""


async def test_a_new_reviewed_note_adds_a_fact_newest_first_with_its_date_and_note(store):
    for kind in ("person", "company"):
        entity = await subject(store, kind)
        older = await found_in(
            store, entity, f"August {kind}", "2026-08-21", "platform", "ACI 6.1.2"
        )
        head, below = parts(store, entity)
        assert below.startswith(f"\n{FACTS_HEADING}\n\n*Coppermind keeps this list")
        assert below.endswith(BLOCK_END)
        assert len(fact_lines(store, entity)) == 1
        newer = await found_in(
            store, entity, f"October {kind}", "2026-10-02", "platform", "ACI 6.2"
        )
        lines = fact_lines(store, entity)
        assert [line.split(" <!--")[0] for line in lines] == [
            f"- platform: ACI 6.2 (2 Oct 2026, "
            f"[[{newer.path.removesuffix('.md')}|October {kind}]])",
            f"- platform: ACI 6.1.2 (21 Aug 2026, "
            f"[[{older.path.removesuffix('.md')}|August {kind}]])",
        ]
        # The part above the marker is exactly what it was.
        assert parts(store, entity)[0] == head


async def test_a_fact_line_deleted_stays_deleted(store):
    for kind in ("person", "company"):
        entity = await subject(store, kind)
        note = await found_in(
            store, entity, f"August {kind}", "2026-08-21", "platform", "ACI 6.1.2"
        )
        await found_in(store, entity, f"October {kind}", "2026-10-02", "platform", "ACI 6.2")
        path = page(store, entity)
        wrong = next(row for row in fact_lines(store, entity) if "ACI 6.1.2" in row)
        path.write_text(path.read_text().replace(wrong + "\n", ""))
        await reconcile_once(store)
        assert facts(store, entity) == {"ACI 6.1.2": "withdrawn", "ACI 6.2": "confirmed"}
        assert len(fact_lines(store, entity)) == 1 and "ACI 6.1.2" not in path.read_text()
        # The same note, read again or edited elsewhere, does not write it back.
        await store.entities.refresh()
        await reconcile_once(store, full=True)
        assert "ACI 6.1.2" not in path.read_text()
        assert facts(store, entity)["ACI 6.1.2"] == "withdrawn"
        # Nor does marking the note reviewed a second time.
        current = await store.get_note(note.id)
        await store.patch_frontmatter(
            note.id, PatchFrontmatter(set={"reviewed": False}), current.content_hash
        )
        current = await store.get_note(note.id)
        await store.patch_frontmatter(
            note.id, PatchFrontmatter(set={"reviewed": True}), current.content_hash
        )
        await reconcile_once(store, full=True)
        assert "ACI 6.1.2" not in path.read_text()


async def test_the_owners_part_is_never_edited_reordered_or_removed(store):
    dana = await subject(store)
    await found_in(store, dana, "August", "2026-08-21", "platform", "ACI 6.1.2")
    path = page(store, dana)
    marker = dossier_marker(dana["id"])
    line = fact_lines(store, dana)[0]
    # They copy a fact into their own notes, reword another, and write around both.
    mine = (
        "Likes a short agenda.\n\n"
        f"{line}\n"
        "- platform: ACI 6.1.2, upgrading in the spring\n\n"
        "## My own heading\n\nMore of mine.\n\n"
    )
    path.write_text(path.read_text().replace(marker, mine + marker))
    head = path.read_text().split(marker)[0]
    await reconcile_once(store)
    await found_in(store, dana, "October", "2026-10-02", "platform", "ACI 6.2")
    current = await store.entities.get(dana["id"])
    await store.entities.change(
        dana["id"], EntityChange(version=current["version"], action="aliases", aliases=["Dee"])
    )
    await reconcile_once(store, full=True)
    after = path.read_text().split(marker)[0]
    assert after.split("---\n", 2)[2] == head.split("---\n", 2)[2]
    assert len(fact_lines(store, dana)) == 2
    assert facts(store, dana) == {"ACI 6.1.2": "confirmed", "ACI 6.2": "confirmed"}


async def test_writing_after_the_facts_is_the_owners_too(store):
    dana = await subject(store)
    await found_in(store, dana, "August", "2026-08-21", "platform", "ACI 6.1.2")
    path = page(store, dana)
    path.write_text(path.read_text() + "Typed at the very end.\n")
    await reconcile_once(store)
    await found_in(store, dana, "October", "2026-10-02", "platform", "ACI 6.2")
    text = path.read_text()
    assert text.endswith(BLOCK_END + "Typed at the very end.\n")
    assert len(fact_lines(store, dana)) == 2
    # Deleting a line above it does not turn their writing into a fact, or move it.
    wrong = next(row for row in fact_lines(store, dana) if "ACI 6.1.2" in row)
    path.write_text(path.read_text().replace(wrong + "\n", ""))
    await reconcile_once(store)
    assert path.read_text().endswith(BLOCK_END + "Typed at the very end.\n")
    assert facts(store, dana) == {"ACI 6.1.2": "withdrawn", "ACI 6.2": "confirmed"}


async def test_a_fact_line_rewritten_in_place_is_the_fact_as_its_owner_says_it(store):
    dana = await subject(store)
    await found_in(store, dana, "August", "2026-08-21", "platform", "ACI 6.1.2")
    path = page(store, dana)
    path.write_text(path.read_text().replace("platform: ACI 6.1.2 (", "platform: ACI 6.1.4 ("))
    await reconcile_once(store)
    assert facts(store, dana) == {"ACI 6.1.2": "withdrawn", "ACI 6.1.4": "confirmed"}
    assert [row.split(" <!--")[0] for row in fact_lines(store, dana)] == ["- platform: ACI 6.1.4"]
    await reconcile_once(store)
    assert facts(store, dana) == {"ACI 6.1.2": "withdrawn", "ACI 6.1.4": "confirmed"}


async def test_only_facts_are_listed_and_search_still_finds_them(store):
    dana = await store.entities.create(
        EntityInput(kind="person", name="Dana Reyes", emails=["dana@norvale.test"])
    )
    await store.create_note(
        CreateNote(
            title="Customer meeting",
            body="A meeting.",
            frontmatter={
                "reviewed": True,
                "date": "2026-11-01",
                "account": ["Norvale"],
                "attendees": ["dana@norvale.test"],
            },
        )
    )
    await reconcile_once(store)
    # Being at a meeting is not a fact about someone: backlinks already show the note.
    assert parts(store, dana)[1] == ""
    await found_in(store, dana, "August", "2026-08-21", "role", "Network lead")
    below = parts(store, dana)[1]
    assert [row.split(" (")[0] for row in fact_lines(store, dana)] == ["- role: Network lead"]
    for absent in ("mentioned", "attended a meeting for", "met with", "Relationships"):
        assert absent not in below
    hits = await store.search(SearchQuery(q="Network lead"), entities=True)
    assert [h.id for h in hits.items if h.kind == "entity"] == [dana["id"]]


async def test_writing_typed_inside_the_list_is_handed_back_word_for_word(store):
    dana = await subject(store)
    await found_in(store, dana, "August", "2026-08-21", "platform", "ACI 6.1.2")
    path = page(store, dana)
    # Pressing Enter at the end of the list and typing lands before the hidden end line.
    mine = "- my own bullet & more\n\nA paragraph of mine.\n"
    path.write_text(path.read_text().replace(BLOCK_END, mine + BLOCK_END))
    await reconcile_once(store)
    await found_in(store, dana, "October", "2026-10-02", "platform", "ACI 6.2")
    assert path.read_text().endswith(BLOCK_END + mine)
    assert len(fact_lines(store, dana)) == 2
    assert facts(store, dana) == {"ACI 6.1.2": "confirmed", "ACI 6.2": "confirmed"}


async def test_deleting_the_whole_list_keeps_what_was_written_after_it(store):
    dana = await subject(store)
    await found_in(store, dana, "August", "2026-08-21", "platform", "ACI 6.1.2")
    path = page(store, dana)
    marker = dossier_marker(dana["id"])
    mine = "First paragraph.\n\nSecond paragraph, with <angle> & ampersand.\n"
    head = path.read_text().split(marker)[0]
    # Everything Coppermind kept is selected and deleted, hidden end line and all.
    path.write_text(head + marker + mine)
    await reconcile_once(store)
    await reconcile_once(store)
    assert path.read_text() == head + marker + mine
    assert facts(store, dana) == {"ACI 6.1.2": "withdrawn"}
