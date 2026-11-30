"""Helpers for tests of pages their owner corrects by hand in the notes filesystem."""

from datetime import timedelta

import sqlalchemy as sa
from coppermind_store.reconciler import ABSENCE_CONFIRMED_AFTER, reconcile_once

from coppermind import frontmatter as fm
from coppermind.db.models import Note
from coppermind.store_protocol import CreateNote

LONG_ENOUGH = ABSENCE_CONFIRMED_AFTER + timedelta(minutes=1)


async def witness(store) -> None:
    """A note the mirror already knows, so the notes filesystem can be seen to be there."""
    async with store.session_factory() as session:
        known = (await session.execute(sa.select(sa.func.count()).select_from(Note))).scalar()
    if not known:
        await store.create_note(CreateNote(title="Witness", body="An ordinary note.\n"))


async def time_passes(store, span: timedelta = LONG_ENOUGH) -> None:
    """Make every note, every absence and the store's own watch `span` older than they are."""
    async with store.session_factory() as session, session.begin():
        await session.execute(sa.update(Note).values(first_seen_at=Note.first_seen_at - span))
        await session.execute(
            sa.update(Note).where(Note.state == "missing").values(updated_at=Note.updated_at - span)
        )
    store._absence_quiet_since -= span
    ledger = store.entities.load()
    for entity in ledger.entities.values():
        if entity.absent_since:
            entity.absent_since -= span
        for held in entity.held.values():
            held.since -= span
    store.entities.save(ledger)


async def pass_and_wait(store) -> dict:
    """A complete pass, the wait a deleted page is given, and the pass that then acts on it."""
    await witness(store)
    await reconcile_once(store)
    await time_passes(store)
    return await reconcile_once(store)


def page(store, entity):
    """The page a person or company has now, whatever it was called when it was made."""
    identity = entity["id"] if isinstance(entity, dict) else entity.id
    return store.notes_root / store.entities.load().entities[identity].path


def properties(store, entity) -> dict:
    return fm.parse(page(store, entity).read_text())[0]


def set_property(store, entity, key, value) -> None:
    """Change one property the way Obsidian's properties panel does."""
    path = page(store, entity)
    text = path.read_text()
    if key in fm.parse(text)[0]:
        changed = fm.replace_value_in_place(text, key, value)
        assert changed is not None
        path.write_text(changed)
    else:
        path.write_text(fm.fill_missing(text, {key: value}))
