"""A company has a page in Companies/, corrected by hand the way a person's page is.

It is where its owner keeps what they know about a customer. Every company here is made up.
"""

from coppermind_store.entities import BLOCK_END, dossier_marker
from coppermind_store.reconciler import reconcile_once

from coppermind import frontmatter as fm
from coppermind.entities import EntityInput
from coppermind.store_protocol import CreateNote
from tests.integration.by_hand import page, pass_and_wait, properties, set_property


async def company(store, name, **more):
    return await store.entities.create(EntityInput(kind="company", name=name, **more))


def record(store, entity):
    return store.entities.load().entities[entity["id"]]


def companies(store):
    return [e for e in store.entities.load().entities.values() if e.kind == "company"]


def company_pages(store):
    return sorted(p.name for p in (store.notes_root / "Companies").iterdir())


async def account_note(store, title, account, *attendees):
    return await store.create_note(
        CreateNote(
            title=title,
            body="A meeting.",
            frontmatter={
                "reviewed": True,
                "date": "2026-11-20",
                "account": [account],
                "attendees": list(attendees),
            },
        )
    )


def landed_on(store, note):
    return sorted(
        e.name
        for e in companies(store)
        if not e.redirect
        and any(f.evidence.note_id == note.id and f.state == "confirmed" for f in e.facts)
    )


async def test_a_company_gets_a_plain_page_with_what_recognises_it(store):
    await account_note(store, "First", "Norvale", "kim.adeyemi@norvale.test")
    await reconcile_once(store)
    made = companies(store)[0]
    assert made.path == "Companies/Norvale.md"
    text = (store.notes_root / made.path).read_text()
    assert fm.parse(text)[0] == {"aliases": [], "name": "Norvale", "domains": ["norvale.test"]}
    assert text.endswith("# Norvale\n\n## Scott's Notes\n\n" + dossier_marker(made.id))


async def test_companies_known_before_they_had_pages_get_them(store):
    """What an upgrade finds: companies in the ledger, no page for any of them."""
    names = [f"Customer {n}" for n in range(14)]
    for name in names:
        await company(store, name)
    ledger = store.entities.load()
    for entity in ledger.entities.values():
        (store.notes_root / entity.path).unlink()
        entity.generated = entity.pending = entity.projection_fields = None
    store.entities.save(ledger)
    await reconcile_once(store)
    assert company_pages(store) == sorted(f"{name}.md" for name in names)
    assert all(not e.problem and not e.retired_at for e in companies(store))


async def test_the_page_its_owner_already_wrote_becomes_the_companys_page(store):
    folder = store.notes_root / "Companies"
    folder.mkdir()
    own = folder / "Brightwater.md"
    written = "They use ACI.\n\nOn ACI 6.1.2 as of 21 Aug.\n"
    own.write_text(written)
    # The company was known before, under a file name the owner's page had already taken.
    ledger = store.entities.load()
    made = store.entities.make(ledger, EntityInput(kind="company", name="Brightwater"))
    assert made.path != "Companies/Brightwater.md"
    store.entities.save(ledger)
    await reconcile_once(store)
    await reconcile_once(store)
    adopted = companies(store)[0]
    assert adopted.path == "Companies/Brightwater.md" and not adopted.problem
    # One page, theirs, with every word where it was.
    assert company_pages(store) == ["Brightwater.md"]
    text = own.read_text()
    fields, body = fm.parse(text)
    assert fields == {"aliases": [], "name": "Brightwater", "domains": []}
    assert body == written + dossier_marker(adopted.id)
    assert adopted.personal
    # And it is the company's page from then on.
    note = await account_note(store, "Later", "Brightwater", "jo.lind@brightwater.test")
    await reconcile_once(store)
    assert landed_on(store, note) == ["Brightwater"]
    assert properties(store, {"id": adopted.id})["domains"] == ["brightwater.test"]
    assert fm.parse(own.read_text())[1].startswith(written + dossier_marker(adopted.id))


async def test_a_page_written_before_the_company_was_known_is_adopted_when_it_is(store):
    folder = store.notes_root / "Companies"
    folder.mkdir()
    own = folder / "Brightwater.md"
    own.write_text("---\ntier: gold\n---\n# Brightwater Group\n\nThey use ACI.\n")
    note = await account_note(store, "First", "Brightwater")
    await reconcile_once(store)
    adopted = companies(store)[0]
    assert adopted.path == "Companies/Brightwater.md"
    assert company_pages(store) == ["Brightwater.md"]
    fields, body = fm.parse(own.read_text())
    assert fields == {"tier": "gold", "aliases": [], "name": "Brightwater", "domains": []}
    # Their own heading is theirs: it is not replaced with the company's name.
    assert body.startswith("# Brightwater Group\n\nThey use ACI.\n" + dossier_marker(adopted.id))
    assert landed_on(store, note) == ["Brightwater"]


async def test_a_page_two_companies_could_be_is_not_claimed_by_either(store):
    folder = store.notes_root / "Companies"
    folder.mkdir()
    own = folder / "Brightwater.md"
    own.write_text("Mine.\n")
    ledger = store.entities.load()
    store.entities.make(ledger, EntityInput(kind="company", name="Brightwater"))
    store.entities.make(ledger, EntityInput(kind="company", name="Other", aliases=["Brightwater"]))
    store.entities.save(ledger)
    await reconcile_once(store)
    assert own.read_text() == "Mine.\n"
    assert len(company_pages(store)) == 3


async def test_renaming_a_companys_page_renames_the_company(store):
    acme = await company(store, "Norvale Power")
    path = page(store, acme)
    path.rename(path.with_name("Norvale Energy.md"))
    await pass_and_wait(store)
    renamed = record(store, acme)
    assert (renamed.name, renamed.aliases) == ("Norvale Energy", ["Norvale Power"])
    assert properties(store, acme)["name"] == "Norvale Energy"
    # A note that still uses the old account name lands on the same company.
    note = await account_note(store, "Later", "Norvale Power")
    await reconcile_once(store)
    assert landed_on(store, note) == ["Norvale Energy"]
    assert company_pages(store) == ["Norvale Energy.md"]


async def test_an_alias_or_domain_added_to_a_companys_page_recognises_it(store):
    acme = await company(store, "Norvale Power")
    set_property(store, acme, "aliases", ["Norvale"])
    set_property(store, acme, "domains", ["norvale.test"])
    await pass_and_wait(store)
    assert record(store, acme).aliases == ["Norvale"]
    note = await account_note(store, "Later", "Norvale", "kim.adeyemi@norvale.test")
    await reconcile_once(store)
    assert landed_on(store, note) == ["Norvale Power"]
    assert len(companies(store)) == 1
    kim = next(e for e in store.entities.load().entities.values() if e.kind == "person")
    assert properties(store, {"id": kim.id})["company"] == ["Norvale Power"]


async def test_a_deleted_duplicate_company_folds_into_the_page_that_has_its_name(store):
    keep = await company(store, "Norvale Power")
    extra = await company(store, "Norvale Power Inc")
    earlier = await account_note(store, "Earlier", "Norvale Power Inc")
    linked = await store.create_note(
        CreateNote(title="Linked", body="See [[Companies/Norvale Power Inc]].\n")
    )
    await reconcile_once(store)
    before = page(store, keep).read_text()
    set_property(store, keep, "aliases", ["Norvale Power Inc"])
    page(store, extra).unlink()
    await pass_and_wait(store)
    assert record(store, extra).redirect == keep["id"]
    assert any(f.evidence.note_id == earlier.id for f in record(store, keep).facts)
    assert company_pages(store) == ["Norvale Power.md"]
    assert page(store, keep).read_text().split("---\n", 2)[2] == before.split("---\n", 2)[2]
    text = (store.notes_root / (await store.get_note(linked.id)).path).read_text()
    assert "See [[Companies/Norvale Power]]." in text
    later = await account_note(store, "Later", "Norvale Power Inc")
    await reconcile_once(store)
    assert landed_on(store, later) == ["Norvale Power"]
    assert company_pages(store) == ["Norvale Power.md"]


async def test_a_deleted_duplicate_company_folds_into_the_one_with_its_domain(store):
    await account_note(store, "One", "Norvale", "kim.adeyemi@norvale.test")
    await account_note(store, "Two", "Nor-Vale", "kim.adeyemi@norvale.test")
    await reconcile_once(store)
    keep = next(e for e in companies(store) if e.name == "Norvale")
    extra = next(e for e in companies(store) if e.name == "Nor-Vale")
    assert properties(store, {"id": extra.id})["domains"] == ["norvale.test"]
    (store.notes_root / extra.path).unlink()
    await pass_and_wait(store)
    assert store.entities.load().entities[extra.id].redirect == keep.id
    assert "Nor-Vale" in store.entities.load().entities[keep.id].aliases


async def test_a_deleted_company_stays_deleted(store):
    await account_note(store, "First", "Norvale Power")
    await reconcile_once(store)
    made = companies(store)[0]
    (store.notes_root / made.path).unlink()
    await pass_and_wait(store)
    assert companies(store)[0].retired_at
    later = await account_note(store, "Later", "Norvale Power")
    await reconcile_once(store)
    assert landed_on(store, later) == []
    assert len(companies(store)) == 1 and company_pages(store) == []


async def test_a_company_page_lists_facts_found_in_meetings(store):
    acme = await company(store, "Norvale Power")
    note = await store.create_note(
        CreateNote(
            title="Platform review",
            body="They are on ACI 6.1.2.",
            frontmatter={"reviewed": True, "date": "2026-08-21"},
        )
    )
    await reconcile_once(store)
    current = await store.entities.get(acme["id"])
    from coppermind.entities import EntityChange

    await store.entities.change(
        acme["id"],
        EntityChange(
            version=current["version"],
            action="claim",
            predicate="platform",
            value="ACI 6.1.2",
            note_id=note.id,
            quote="They are on ACI 6.1.2.",
        ),
    )
    text = page(store, acme).read_text()
    below = text.split(dossier_marker(acme["id"]))[1]
    assert "## Facts found in meetings" in below
    link = "[[" + (await store.get_note(note.id)).path.removesuffix(".md") + "|Platform review]]"
    assert f"- platform: ACI 6.1.2 (21 Aug 2026, {link}) <!-- fact:" in below
    assert below.endswith(BLOCK_END)


async def test_a_page_adopted_by_an_alias_keeps_its_own_heading_and_file_name(store):
    folder = store.notes_root / "Companies"
    folder.mkdir()
    own = folder / "Brightwater.md"
    written = "---\nname: Brightwater\n---\n# Brightwater\n\nThey use ACI.\n"
    own.write_text(written)
    made = await company(store, "Brightwater Group", aliases=["Brightwater"])
    await reconcile_once(store)
    await pass_and_wait(store)
    adopted = record(store, made)
    assert adopted.path == "Companies/Brightwater.md"
    assert company_pages(store) == ["Brightwater.md"]
    # What the page already called the company is its name, as on any page.
    assert (adopted.name, adopted.aliases) == ("Brightwater", ["Brightwater Group"])
    assert fm.parse(own.read_text())[1].startswith("# Brightwater\n\nThey use ACI.\n")


async def test_a_company_made_through_the_api_takes_the_page_its_owner_wrote(store):
    folder = store.notes_root / "Companies"
    folder.mkdir()
    (folder / "Brightwater.md").write_text("They use ACI.\n")
    made = await company(store, "Brightwater")
    assert made["path"] == "Companies/Brightwater.md"
    assert company_pages(store) == ["Brightwater.md"]
    assert fm.parse((folder / "Brightwater.md").read_text())[1].startswith("They use ACI.\n")


async def test_an_older_page_with_a_marker_that_has_no_id_is_not_given_a_second_one(store):
    folder = store.notes_root / "Companies"
    folder.mkdir()
    own = folder / "Brightwater.md"
    own.write_text("# Brightwater\n\nMine.\n<!-- coppermind:dossier -->\nTyped below.\n")
    made = await company(store, "Brightwater")
    await reconcile_once(store)
    text = own.read_text()
    assert text.count("coppermind:dossier") == 1 and dossier_marker(made["id"]) in text
    assert "Mine.\n" in text and text.endswith("Typed below.\n")
    assert not record(store, made).problem


async def test_the_domains_property_deleted_from_a_companys_page_clears_its_domains(store):
    await account_note(store, "First", "Norvale", "kim.adeyemi@norvale.test")
    await reconcile_once(store)
    made = companies(store)[0]
    assert properties(store, {"id": made.id})["domains"] == ["norvale.test"]
    path = store.notes_root / made.path
    path.write_text(fm.patch(path.read_text(), {}, unset=["domains"]))
    typed = path.read_text()
    await reconcile_once(store)
    await reconcile_once(store)
    held = [
        f.state for f in store.entities.load().entities[made.id].facts if f.predicate == "domain"
    ]
    assert held == ["withdrawn"]
    assert path.read_text() == typed


async def test_a_domain_typed_after_the_other_company_was_deleted_still_folds_it_in(store):
    """And what the owner meant survives a refresh that is not a reconciliation pass."""
    await account_note(store, "One", "Norvale")
    await account_note(store, "Two", "Nor-Vale", "kim.adeyemi@norvale.test")
    await reconcile_once(store)
    keep = next(e for e in companies(store) if e.name == "Norvale")
    extra = next(e for e in companies(store) if e.name == "Nor-Vale")
    assert properties(store, {"id": keep.id})["domains"] == []
    (store.notes_root / extra.path).unlink()
    await pass_and_wait(store)
    gone = store.entities.load().entities[extra.id]
    assert gone.retired_at and not gone.redirect
    set_property(store, {"id": keep.id}, "domains", ["norvale.test"])
    # An index rebuild or an API change reads the page before the next complete pass does.
    await store.entities.refresh()
    await store.entities.refresh()
    assert not store.entities.load().entities[extra.id].redirect
    await reconcile_once(store)
    assert store.entities.load().entities[extra.id].redirect == keep.id
    assert "Nor-Vale" in store.entities.load().entities[keep.id].aliases
    assert store.entities.load().entities[keep.id].typed_domains == []
