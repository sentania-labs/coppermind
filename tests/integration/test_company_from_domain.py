"""A person's company comes from their email domain, and a new company's domain from a note.

Coppermind works these out from who was at a meeting, once it knows which domains are the
owner's own, and says what it worked out on the company's page where it can be taken back.
Every person and company here is made up.
"""

from coppermind_store.entities import dossier_marker
from coppermind_store.reconciler import reconcile_once

from coppermind.entities import EntityInput, EntityQuery
from coppermind.store_protocol import CreateNote
from tests.integration.by_hand import page, pass_and_wait, properties, set_property

ME = "me@homeoffice.test"


def my_domains(store, work=("homeoffice.test",), personal=()):
    current = store.control.store.read("settings")
    body = dict(current.body)
    body.pop("revision", None)
    body["general"] = {
        **body["general"],
        "work_domains": list(work),
        "personal_domains": list(personal),
    }
    store.control.store.write("settings", body, if_revision=current.revision)


async def meeting(store, title, *attendees, account=None, date="2026-11-20"):
    frontmatter = {"reviewed": True, "date": date, "attendees": list(attendees)}
    if account:
        frontmatter["account"] = [account]
    return await store.create_note(
        CreateNote(title=title, body="A meeting.", frontmatter=frontmatter)
    )


def companies(store):
    return {
        e.name: e
        for e in store.entities.load().entities.values()
        if e.kind == "company" and not e.retired_at and not e.redirect
    }


def person(store, address):
    return next(e for e in store.entities.load().entities.values() if address in e.emails)


def domains(store, company):
    return sorted(
        f.value for f in company.facts if f.predicate == "domain" and f.state == "confirmed"
    )


def company_pages(store):
    folder = store.notes_root / "Companies"
    return sorted(p.name for p in folder.iterdir()) if folder.exists() else []


def lines(store, company):
    text = (store.notes_root / company.path).read_text().split(dossier_marker(company.id))[1]
    return [row.split(" <!--")[0] for row in text.splitlines() if "<!-- fact:" in row]


async def test_everyone_at_a_companys_domain_belongs_to_it_with_or_without_an_account(store):
    made = await store.entities.create(EntityInput(kind="company", name="Norvale Power"))
    set_property(store, made, "domains", ["norvale.test"])
    note = await meeting(store, "Catch up", "kim.adeyemi@norvale.test", ME)
    await reconcile_once(store)
    kim = person(store, "kim.adeyemi@norvale.test")
    assert properties(store, {"id": kim.id})["company"] == ["Norvale Power"]
    company = companies(store)["Norvale Power"]
    assert any(f.predicate == "met with" and f.evidence.note_id == note.id for f in company.facts)
    assert list(companies(store)) == ["Norvale Power"]


async def test_a_new_companys_domain_is_worked_out_from_who_was_there(store):
    my_domains(store)
    note = await meeting(
        store,
        "Kickoff",
        ME,
        "jo.lind@brightwater.test",
        "sam.okoro@brightwater.test",
        account="Brightwater Utilities",
    )
    await reconcile_once(store)
    company = companies(store)["Brightwater Utilities"]
    assert domains(store, company) == ["brightwater.test"]
    assert properties(store, {"id": company.id})["domains"] == ["brightwater.test"]
    # Said on the page as something Coppermind worked out, with the note it came from.
    link = "[[" + (await store.get_note(note.id)).path.removesuffix(".md") + "|Kickoff]]"
    assert lines(store, company) == [
        f"- email domain: brightwater.test, worked out from who was there (20 Nov 2026, {link})"
    ]
    # The owner is not a customer, and the people who are belong to the company.
    assert list(companies(store)) == ["Brightwater Utilities"]
    jo = person(store, "jo.lind@brightwater.test")
    assert properties(store, {"id": jo.id})["company"] == ["Brightwater Utilities"]
    me = person(store, ME)
    assert properties(store, {"id": me.id})["company"] == []
    # And it holds still: another pass adds nothing.
    before = (store.notes_root / company.path).read_text()
    await reconcile_once(store)
    assert (store.notes_root / company.path).read_text() == before


async def test_deleting_the_line_takes_the_worked_out_domain_back_for_good(store):
    my_domains(store)
    await meeting(store, "Kickoff", ME, "jo.lind@brightwater.test", account="Brightwater Utilities")
    await reconcile_once(store)
    company = companies(store)["Brightwater Utilities"]
    path = store.notes_root / company.path
    wrong = next(row for row in path.read_text().splitlines() if "email domain:" in row)
    path.write_text(path.read_text().replace(wrong + "\n", ""))
    await reconcile_once(store)
    await meeting(store, "Second", ME, "jo.lind@brightwater.test", account="Brightwater Utilities")
    await reconcile_once(store)
    company = companies(store)["Brightwater Utilities"]
    assert domains(store, company) == []
    assert properties(store, {"id": company.id})["domains"] == []
    assert lines(store, company) == []
    jo = person(store, "jo.lind@brightwater.test")
    assert properties(store, {"id": jo.id})["company"] == []


async def test_a_domain_the_owner_takes_off_the_page_is_not_worked_out_again(store):
    my_domains(store)
    await meeting(store, "Kickoff", ME, "jo.lind@brightwater.test", account="Brightwater Utilities")
    await reconcile_once(store)
    company = companies(store)["Brightwater Utilities"]
    set_property(store, {"id": company.id}, "domains", ["brightwater-group.test"])
    await reconcile_once(store)
    await meeting(store, "Second", ME, "jo.lind@brightwater.test", account="Brightwater Utilities")
    await reconcile_once(store)
    company = companies(store)["Brightwater Utilities"]
    assert domains(store, company) == ["brightwater-group.test"]
    assert properties(store, {"id": company.id})["domains"] == ["brightwater-group.test"]


async def test_a_domain_with_no_company_named_makes_one_until_it_is_renamed(store):
    my_domains(store)
    await meeting(store, "Intro call", ME, "pat.moreau@quill-harbor.test")
    await reconcile_once(store)
    company = companies(store)["Quill Harbor"]
    assert company.path == "Companies/Quill Harbor.md"
    assert domains(store, company) == ["quill-harbor.test"]
    pat = person(store, "pat.moreau@quill-harbor.test")
    assert properties(store, {"id": pat.id})["company"] == ["Quill Harbor"]
    # Renamed by its owner, it is the same company, and the domain does not make another.
    path = store.notes_root / company.path
    path.rename(path.with_name("Quill Harbor Logistics.md"))
    await pass_and_wait(store)
    later = await meeting(store, "Follow up", ME, "pat.moreau@quill-harbor.test")
    await reconcile_once(store)
    assert list(companies(store)) == ["Quill Harbor Logistics"]
    company = companies(store)["Quill Harbor Logistics"]
    assert any(f.evidence.note_id == later.id for f in company.facts)
    assert properties(store, {"id": pat.id})["company"] == ["Quill Harbor Logistics"]
    assert company_pages(store) == ["Quill Harbor Logistics.md"]


async def test_a_company_made_from_a_domain_stays_deleted(store):
    my_domains(store)
    await meeting(store, "Intro call", ME, "pat.moreau@quill-harbor.test")
    await reconcile_once(store)
    company = companies(store)["Quill Harbor"]
    (store.notes_root / company.path).unlink()
    await pass_and_wait(store)
    await meeting(store, "Follow up", ME, "pat.moreau@quill-harbor.test")
    await reconcile_once(store)
    assert companies(store) == {} and company_pages(store) == []


async def test_personal_mail_never_becomes_or_attaches_to_a_company(store):
    my_domains(store)
    await meeting(store, "Coffee", ME, "robin.tanaka@gmail.com", "lee@proton.me")
    await meeting(store, "Kickoff", ME, "alex.ferro@outlook.com", account="Brightwater Utilities")
    await reconcile_once(store)
    assert list(companies(store)) == ["Brightwater Utilities"]
    company = companies(store)["Brightwater Utilities"]
    assert domains(store, company) == [] and lines(store, company) == []
    robin = person(store, "robin.tanaka@gmail.com")
    assert properties(store, {"id": robin.id})["company"] == []


async def test_the_owners_own_domains_are_never_customers(store):
    my_domains(store, work=("homeoffice.test",), personal=("family.test",))
    await meeting(store, "Team sync", ME, "colleague@homeoffice.test", "sibling@family.test")
    # A note that names the owner's own company does not hand it their domain either.
    await meeting(store, "All hands", ME, "colleague@homeoffice.test", account="Homeoffice")
    await reconcile_once(store)
    assert list(companies(store)) == ["Homeoffice"]
    assert domains(store, companies(store)["Homeoffice"]) == []
    colleague = person(store, "colleague@homeoffice.test")
    assert properties(store, {"id": colleague.id})["company"] == []


async def test_nothing_is_worked_out_until_the_owners_domains_are_known(store):
    await meeting(store, "Intro call", ME, "pat.moreau@quill-harbor.test")
    await meeting(store, "Kickoff", ME, "jo.lind@brightwater.test", account="Brightwater Utilities")
    await reconcile_once(store)
    assert list(companies(store)) == ["Brightwater Utilities"]
    company = companies(store)["Brightwater Utilities"]
    assert domains(store, company) == [] and lines(store, company) == []


async def test_people_from_several_outside_domains_are_not_guessed_between(store):
    my_domains(store)
    note = await meeting(
        store,
        "Joint review",
        ME,
        "jo.lind@brightwater.test",
        "pat.moreau@quill-harbor.test",
        account="Brightwater Utilities",
    )
    await reconcile_once(store)
    company = companies(store)["Brightwater Utilities"]
    assert domains(store, company) == []
    link = "[[" + (await store.get_note(note.id)).path.removesuffix(".md") + "|Joint review]]"
    assert lines(store, company) == [
        "- email domain not set: people from brightwater.test and quill-harbor.test were at "
        "this meeting, so Coppermind did not pick one. Add the right one to domains at the top "
        f"of this page. (20 Nov 2026, {link})"
    ]
    assert list(companies(store)) == ["Brightwater Utilities"]
    # Its owner says which, on the page, and the line has nothing left to say.
    set_property(store, {"id": company.id}, "domains", ["brightwater.test"])
    await reconcile_once(store)
    await reconcile_once(store)
    company = companies(store)["Brightwater Utilities"]
    assert domains(store, company) == ["brightwater.test"] and lines(store, company) == []


async def test_a_second_company_named_on_a_domain_another_has_is_left_unset(store):
    my_domains(store)
    await meeting(store, "Kickoff", ME, "jo.lind@brightwater.test", account="Brightwater Utilities")
    await reconcile_once(store)
    await meeting(store, "Other", ME, "sam.okoro@brightwater.test", account="Brightwater Holdings")
    await reconcile_once(store)
    first, second = (
        companies(store)["Brightwater Utilities"],
        companies(store)["Brightwater Holdings"],
    )
    assert domains(store, first) == ["brightwater.test"] and domains(store, second) == []
    assert [row.split(" (")[0] for row in lines(store, second)] == [
        "- email domain not set: brightwater.test already belongs to Brightwater Utilities, so "
        "it was not given to this company too. Change domains on either page if that is wrong."
    ]
    # Everyone at the domain still belongs to the one company that has it.
    sam = person(store, "sam.okoro@brightwater.test")
    assert properties(store, {"id": sam.id})["company"] == ["Brightwater Utilities"]
    # Deleted by its owner, the line is not said again.
    path = page(store, {"id": second.id})
    said = next(row for row in path.read_text().splitlines() if "email domain not set" in row)
    path.write_text(path.read_text().replace(said + "\n", ""))
    await reconcile_once(store)
    await reconcile_once(store, full=True)
    assert lines(store, companies(store)["Brightwater Holdings"]) == []


async def test_two_notes_naming_one_company_say_the_unclear_line_once_and_a_deletion_sticks(store):
    my_domains(store)
    await meeting(store, "Kickoff", ME, "jo.lind@brightwater.test", account="Brightwater Utilities")
    await reconcile_once(store)
    await meeting(store, "Other", ME, "sam.okoro@brightwater.test", account="Brightwater Holdings")
    await meeting(
        store, "Other again", ME, "kit.vale@brightwater.test", account="Brightwater Holdings"
    )
    await reconcile_once(store)
    holdings = companies(store)["Brightwater Holdings"]
    assert len(lines(store, holdings)) == 1
    path = page(store, {"id": holdings.id})
    said = next(row for row in path.read_text().splitlines() if "email domain not set" in row)
    path.write_text(path.read_text().replace(said + "\n", ""))
    await reconcile_once(store)
    await meeting(store, "Third", ME, "ana.reyes@brightwater.test", account="Brightwater Holdings")
    await reconcile_once(store)
    await reconcile_once(store, full=True)
    assert lines(store, companies(store)["Brightwater Holdings"]) == []


async def test_a_domain_named_like_a_company_already_known_goes_to_that_company(store):
    my_domains(store)
    await store.entities.create(EntityInput(kind="company", name="Quill Harbor"))
    await meeting(store, "Intro", ME, "pat.reyes@quill-harbor.test")
    await reconcile_once(store)
    assert list(companies(store)) == ["Quill Harbor"]
    company = companies(store)["Quill Harbor"]
    assert domains(store, company) == ["quill-harbor.test"]
    pat = person(store, "pat.reyes@quill-harbor.test")
    assert properties(store, {"id": pat.id})["company"] == ["Quill Harbor"]


def said(entity, note, *predicates):
    return sorted(
        {
            f.predicate
            for f in entity.facts
            if f.state == "confirmed"
            and f.evidence.note_id == note.id
            and f.predicate in predicates
        }
    )


def attended(store, who, note):
    ledger = store.entities.load()
    return sorted(
        ledger.entities[f.target].name
        for f in who.facts
        if f.state == "confirmed"
        and f.evidence.note_id == note.id
        and f.predicate == "attended a meeting for"
    )


async def test_taking_a_domain_off_a_company_takes_back_what_only_the_domain_said(store):
    my_domains(store)
    utilities = await store.entities.create(
        EntityInput(kind="company", name="Brightwater Utilities")
    )
    set_property(store, utilities, "domains", ["brightwater.test"])
    norvale = await store.entities.create(EntityInput(kind="company", name="Norvale Power"))
    set_property(store, norvale, "domains", ["norvale.test"])
    note = await meeting(
        store, "Joint call", ME, "jo.lind@brightwater.test", account="Norvale Power"
    )
    await reconcile_once(store)
    # The note names Norvale; Jo's address is what brings Brightwater in.
    assert said(companies(store)["Brightwater Utilities"], note, "met with", "mentioned") == [
        "mentioned",
        "met with",
    ]
    jo = person(store, "jo.lind@brightwater.test")
    assert attended(store, jo, note) == ["Brightwater Utilities", "Norvale Power"]

    set_property(store, utilities, "domains", [])
    await reconcile_once(store)
    assert said(companies(store)["Brightwater Utilities"], note, "met with", "mentioned") == []
    jo = person(store, "jo.lind@brightwater.test")
    assert attended(store, jo, note) == ["Norvale Power"]
    assert properties(store, {"id": jo.id})["company"] == []
    met = await store.entities.list(
        EntityQuery(kind="company", relationship="met with", target=jo.id)
    )
    assert [item["name"] for item in met["items"]] == ["Norvale Power"]
    # What the note itself says is untouched, and the domain put back brings the rest back.
    assert said(companies(store)["Norvale Power"], note, "met with", "mentioned") == [
        "mentioned",
        "met with",
    ]
    set_property(store, utilities, "domains", ["brightwater.test"])
    await reconcile_once(store)
    assert said(companies(store)["Brightwater Utilities"], note, "met with", "mentioned") == [
        "mentioned",
        "met with",
    ]
    jo = person(store, "jo.lind@brightwater.test")
    assert attended(store, jo, note) == ["Brightwater Utilities", "Norvale Power"]
