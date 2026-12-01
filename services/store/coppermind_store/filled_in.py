"""Notes arrive filled in: what a recording's write-up answers goes straight into the waiting
note's properties.

The write-up gives the note's type, account and tags. The voices it recognised and the meeting
it matched give the attendees and the meeting. Each answer goes in only where the owner has not
put something of their own: a blank Coppermind never filled, a value the schema gives every note,
or a value Coppermind itself filled and the owner has not changed or cleared since. So writing a
note up again refreshes what Coppermind filled and leaves everything the owner typed, changed or
cleared alone.

`what-was-filled` keeps, per note, the value Coppermind last put in each property. That is the
only record of who wrote a value, and nothing about it is shown to the owner.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from typing import Any

import sqlalchemy as sa

from coppermind.db.models import Note
from coppermind.naming import sanitize_folder
from coppermind.schema import FrontmatterSchema, field_suggestion_changes
from coppermind.store_protocol import PatchFrontmatter, ReplaceNote
from coppermind_store.dossier_context import blank

log = logging.getLogger("coppermind.store.filled_in")

FILLED = "what-was-filled/"
# An invited list longer than this is a company-wide event, not who was in the room.
MOST_INVITED = 25


def _answered(saved: dict[str, Any], field: str) -> Any:
    for item in saved.get("suggestions", []):
        if item.get("field") == field and not blank(item.get("value")):
            return item["value"]
    return None


def _entities(context: Any) -> list[Any]:
    return [
        e
        for e in context.store.entities.load().entities.values()
        if e.kind == "person" and not e.retired_at and not e.redirect
    ]


def _link(person: Any) -> str:
    return "[[" + person.path.removesuffix(".md") + "]]" if person.path else person.name


def attendees(context: Any, saved: dict[str, Any]) -> list[str]:
    """Who was there: the people whose voices were recognised, and the people on the invitation
    of the meeting the recording matched. An invitee nobody knows is written by the name the
    invitation gives, or left out; an address is never written. A name two people share is left
    out: it does not say which of them it was."""
    people = _entities(context)
    by_name: dict[str, list[Any]] = {}
    by_email: dict[str, Any] = {}
    for person in people:
        by_name.setdefault(person.name, []).append(person)
        for email in person.emails:
            by_email.setdefault(email.casefold(), person)
    found: list[str] = []

    def add(value: str) -> None:
        if value and value not in found:
            found.append(value)

    for name in dict.fromkeys(saved.get("voice_map", {}).values()):
        group = by_name.get(name, [])
        if len(group) == 1:
            add(_link(group[0]))
    event = (saved.get("calendar") or {}).get("event") or {}
    invited = event.get("people") or []
    if len(invited) <= MOST_INVITED:
        for who in invited:
            address = str(who.get("address", "")).partition(":")[2]
            person = by_email.get(address.casefold())
            if person is not None:
                add(_link(person))
            else:
                shown = str(who.get("name") or "").strip()
                if shown and "@" not in shown:
                    add(shown)
    return found


def event_of(saved: dict[str, Any]) -> dict[str, Any] | None:
    """The calendar meeting a write-up matched, as the write-up saved it."""
    event = (saved.get("calendar") or {}).get("event")
    return event if isinstance(event, dict) and event else None


def _address(who: dict[str, Any]) -> str:
    raw = str(who.get("address") or "").strip()
    address = raw.partition(":")[2].strip() if raw.lower().startswith("mailto:") else raw
    return address if "@" in address else ""


def _domain(address: str) -> str:
    return address.rpartition("@")[2].strip().lower() if "@" in address else ""


def _class_of(domains: set[str], work: set[str], personal: set[str]) -> str:
    """Where a person stands: `work` or `personal` when any of their addresses is on one of the
    owner's own domains (work first), `outside` when they have addresses and none is, and ``
    when nothing is known about them."""
    if not domains:
        return ""
    if domains & work:
        return "work"
    if domains & personal:
        return "personal"
    return "outside"


def _known_person(people: list[Any], value: str) -> Any:
    """The person a note's attendee entry names: their page link, or a name only one has."""
    link = value.strip().removeprefix("[[").removesuffix("]]").partition("|")[0]
    for person in people:
        if person.path and person.path.removesuffix(".md") == link:
            return person
    named = [person for person in people if person.name == value.strip()]
    return named[0] if len(named) == 1 else None


def who_is_there(
    context: Any, frontmatter: dict[str, Any], event: dict[str, Any] | None
) -> set[str]:
    """Which kinds of people a note involves, by email domain against the owner's own domains
    (the work and personal lists in settings): `work`, `personal` and `outside`.

    The people are everyone on the matched meeting's invitation, by the address it gives, and
    everyone the note lists as an attendee who is a known person with an address. A person with
    no address, a name nobody has an address for and a calendar room say nothing."""
    general = context.store.control.settings().general
    work, personal = set(general.work_domains), set(general.personal_domains)
    found: set[str] = set()

    def add(domains: set[str]) -> None:
        if kind := _class_of(domains, work, personal):
            found.add(kind)

    for who in (event or {}).get("people") or []:
        domain = _domain(_address(who)) if isinstance(who, dict) else ""
        if domain and not domain.endswith("calendar.google.com"):
            add({domain})
    field = context.config().assignments["enrichment"].attendees_field or "attendees"
    listed = frontmatter.get(field)
    people = _entities(context)
    for value in listed if isinstance(listed, list) else []:
        person = _known_person(people, value) if isinstance(value, str) else None
        if person is not None:
            add({d for a in person.emails if (d := _domain(a))})
    return found


def worked_out(
    context: Any, frontmatter: dict[str, Any], event: dict[str, Any] | None
) -> str | None:
    """What a note's context is, or None when nothing says.

    A personal note (its type is personal) is personal. Otherwise it is by who is there, against
    the owner's own domains: anyone outside them makes the note external; everyone on the work
    domains, or on work and personal domains together, is internal; only personal domains is
    personal. With no domains set, or no one on the note or its meeting with an address, nothing
    says, and the note keeps what it has or has none."""
    schema = context.store.control.schema()
    if frontmatter.get(schema.role("type_key")) == "personal":
        return "personal"
    general = context.store.control.settings().general
    if not (general.work_domains or general.personal_domains):
        return None
    kinds = who_is_there(context, frontmatter, event)
    if not kinds:
        return None
    if "outside" in kinds:
        return "external"
    return "internal" if "work" in kinds else "personal"


def answers(context: Any, saved: dict[str, Any]) -> dict[str, Any]:
    """The values for the note's properties from a write-up, by the property's own name. Only
    properties the note schema has are named."""
    schema = context.store.control.schema()
    assignment = context.config().assignments["enrichment"]
    have = {key.name for key in schema.keys}
    found: dict[str, Any] = {}
    account = _answered(saved, "account")
    kind = _answered(saved, "type")
    tags = _answered(saved, "tags")
    if account:
        found[schema.role("account_key")] = account if isinstance(account, list) else [account]
        # An account means a customer meeting, and a customer meeting is work.
        kind = kind or "work"
    if kind:
        found[schema.role("type_key")] = kind
    if tags:
        tags = schema.normalize_tags(tags if isinstance(tags, list) else [tags])
        if schema.tag_mode == "closed":
            tags = [t for t in tags if t in schema.tags]
        if tags:
            found[schema.role("tags_key")] = tags
    # The properties Coppermind owns for people and the meeting are filled whenever the note
    # has them, whether or not the owner ever turned the suggestion step on.
    attendees_field = assignment.attendees_field or "attendees"
    event_field = assignment.event_field or "meeting"
    people = attendees(context, saved)
    if people:
        found[attendees_field] = people
    event = ((saved.get("calendar") or {}).get("event") or {}).get("event_id")
    if event:
        found[event_field] = event
    return {key: value for key, value in found.items() if key in have}


def untouched(schema: FrontmatterSchema, key: str, current: Any, filled: dict[str, Any]) -> bool:
    """Whether the owner has not put their own value here. A value Coppermind filled that the
    owner has since cleared is theirs now: clearing it is a choice."""
    if key in filled and not blank(filled[key]):
        return current == filled[key]
    if blank(current):
        return True
    default = next((k.default for k in schema.keys if k.name == key), None)
    return not blank(default) and current == default


def fill(
    context: Any,
    frontmatter: dict[str, Any],
    found: dict[str, Any],
    filled: dict[str, Any],
    event: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """The properties to write: each answer whose place is untouched, and that the note's
    schema accepts. Nothing the owner typed or changed is in it.

    `event` is the meeting the note matched. With the other answers in place, the note's context
    is worked out from the note as it will stand and goes in under the same rule."""
    schema = context.store.control.schema()
    changes: dict[str, Any] = {}
    # A note that is only being made has not been given the values the schema gives every note
    # yet; the rules are checked as if it had.
    given = {k.name: k.default for k in schema.keys if k.default is not None}
    refused = set(schema.invalid_keys({**given, **frontmatter}))
    assignment = context.config().assignments["enrichment"]
    for key, value in found.items():
        # A note that still carries the old meeting property is filled under that name, so it
        # never ends up with both.
        if key == assignment.event_field:
            key = assignment.event_key(frontmatter)
        current = frontmatter.get(key)
        if current == value or not untouched(schema, key, current, filled):
            continue
        probe = {**given, **frontmatter, **changes, key: value}
        if (set(schema.invalid_keys(probe)) - refused) or schema.tag_problems(probe, frontmatter):
            continue
        changes[key] = value
    context_key = schema.role("context_key")
    if context_key in {k.name for k in schema.keys}:
        value = worked_out(context, {**frontmatter, **changes}, event)
        current = frontmatter.get(context_key)
        if value and current != value and untouched(schema, context_key, current, filled):
            probe = {**given, **frontmatter, **changes, context_key: value}
            if not (set(schema.invalid_keys(probe)) - refused):
                changes[context_key] = value
    return changes


def recorded(context: Any, note_id: str) -> dict[str, Any]:
    return dict(context.read(FILLED + note_id, {}))


def remember(context: Any, note_id: str, frontmatter: dict[str, Any], keys: Any) -> None:
    """Keep what the note now says in each property Coppermind answered for."""
    kept = recorded(context, note_id)
    kept.update({key: frontmatter.get(key) for key in keys})
    context.write(FILLED + note_id, kept)


UPGRADED = "filled-in-upgrade"


async def keep_job_current(context: Any, before: Any, after: Any) -> None:
    """After Coppermind writes a note's properties, the pending suggestions made for the note as
    it was still hold for the note as it is: a write that only fills properties must not make
    them stale, or the summary and the speaker choices they carry would be lost."""
    for job in context.jobs():
        if (
            job.note_id == after.id
            and job.purpose != "dossier"
            and job.state == "suggested"
            and job.note_hash == before.content_hash
        ):
            job.note_hash = after.content_hash
            job.evidence_hash = await context.note_evidence_hash(after)
            context.save_job(job)


CONTEXT_FILLED = "context-filled-in"
CONTEXT_ATTEMPTS = "context-filled-in-attempts"
CONTEXT_ATTEMPT_LIMIT = 6
CONTEXT_RETRY_AFTER = timedelta(minutes=5)


async def add_missing_context(context: Any) -> int:
    """Once, give the notes Coppermind wrote while it wrote no context a context, by the same
    rule as any other note, and touch nothing else in them. A note that has a context keeps it
    whatever it says. It waits until the owner has set their own domains in Admin: until then
    nothing could be said, and the one pass is not spent. A note that fails for a reason that
    could pass later (the calendar not ready, an edit in progress) leaves the pass open to run
    again after a while, up to a few times, and then the pass ends. Returns how many notes got
    one."""
    if context.read(CONTEXT_FILLED, None) is not None:
        return 0
    tried = context.read(CONTEXT_ATTEMPTS, None) or {}
    attempts = int(tried.get("attempts", 0))
    if attempts and datetime.now(UTC) - datetime.fromisoformat(tried["at"]) < CONTEXT_RETRY_AFTER:
        return 0
    general = context.store.control.settings().general
    if not (general.work_domains or general.personal_domains):
        return 0
    schema = context.store.control.schema()
    key = schema.role("context_key")
    added = failed = 0
    async with context.lock:
        jobs = [
            job
            for job in context.recordings.jobs()
            if job.note_id and job.source_id and job.generation_mode == "markdown-v1"
        ]
    for job in jobs:
        try:
            note = await context.store.get_note(job.note_id)
            if not blank(note.frontmatter.get(key)):
                continue
            event = await _named_meeting(
                context, note, event_of(context.read("recording-writeups/" + job.id, {}))
            )
            kept = recorded(context, note.id)
            changes = fill(context, note.frontmatter, {}, kept, event)
            if set(changes) != {key}:
                continue
            await context.store.patch_frontmatter(
                note.id, PatchFrontmatter(set=changes), if_match=note.content_hash
            )
            after = await context.store.get_note(note.id)
            remember(context, note.id, after.frontmatter, [key])
            await keep_job_current(context, note, after)
            added += 1
        except Exception:  # noqa: BLE001
            failed += 1
            log.exception("a note could not be given a context")
    attempts += 1
    now = datetime.now(UTC).isoformat()
    if failed and attempts < CONTEXT_ATTEMPT_LIMIT:
        log.warning("%d notes could not be given a context; trying again later", failed)
        context.write(CONTEXT_ATTEMPTS, {"attempts": attempts, "at": now})
        return added
    if failed:
        log.warning("%d notes could not be given a context; giving up", failed)
    context.write(CONTEXT_FILLED, {"at": now, "notes": added, "failed": failed})
    return added


async def _named_meeting(
    context: Any, note: Any, saved: dict[str, Any] | None
) -> dict[str, Any] | None:
    """The meeting the note names now. The write-up's saved meeting is used only while it is that
    one: choosing another meeting, or none, at review changes the note and not the write-up, and
    a context must follow the note the owner has."""
    assignment = context.config().assignments["enrichment"]
    named = note.frontmatter.get(assignment.event_key(note.frontmatter))
    if not named or not isinstance(named, str):
        return None
    if saved is not None and saved.get("event_id") == named:
        return saved
    return await _meeting_of(context, note)


async def _meeting_of(context: Any, note: Any) -> dict[str, Any] | None:
    """The calendar meeting a note names, or None when it names none or the calendar has no such
    meeting. A calendar that cannot answer raises, so the caller can tell it from no meeting."""
    assignment = context.config().assignments["enrichment"]
    named = note.frontmatter.get(assignment.event_key(note.frontmatter))
    if not named or not isinstance(named, str):
        return None
    events = await context.calendar_candidates(note)
    return next((e for e in events if e.get("event_id") == named), None)


def set_owned_fields(context: Any) -> None:
    """Make sure the properties for people and the meeting are mapped. A deployment that never
    turned the suggestion step on has them empty, and then naming a speaker at review would
    leave the attendees alone."""
    config = context.config()
    enrichment = config.assignments["enrichment"]
    wanted = {
        "attendees_field": "attendees",
        "event_field": "meeting",
    }
    missing = {name: value for name, value in wanted.items() if not getattr(enrichment, name)}
    if not missing:
        return
    context.store.admin.features.ensure_owned_properties()
    for name, value in missing.items():
        setattr(enrichment, name, value)
    context.save_config(config)


def declined(job: Any, schema: FrontmatterSchema) -> set[str]:
    """The properties whose answer the owner has already settled on this note: rejected, or
    taken. Everything in a job the owner closed with 'reject remaining' counts."""
    if job is None or job.result is None:
        return set()
    decided = job.decided
    return {
        item.field
        for index, item in enumerate(job.result.suggestions)
        if item.kind == "field" and (job.state == "rejected" or index in decided)
    }


async def upgrade(context: Any) -> int:
    """Once, when Coppermind is first started with notes that arrive filled in: fill the notes
    already waiting in Review with the answers that were waiting for the owner to accept, where
    the owner has put nothing of their own and has not rejected the answer. Returns how many
    notes were filled in."""
    if context.read(UPGRADED, None) is not None:
        return 0
    async with context.lock:
        set_owned_fields(context)
    folder = sanitize_folder(context.store.control.settings().notes.review_folder)
    filled = 0
    if folder:
        async with context.store.session_factory() as session:
            ids = list(
                (
                    await session.scalars(
                        sa.select(Note.id).where(
                            Note.state == "ok",
                            Note.reviewed.is_(False),
                            Note.path.startswith(f"{folder}/"),
                        )
                    )
                ).all()
            )
        newest: dict[str, Any] = {}
        for job in sorted(context.jobs(), key=lambda j: j.created_at):
            if job.purpose != "dossier" and job.result:
                newest[job.note_id] = job
        written = {
            r.note_id: r
            for r in context.recordings.jobs()
            if r.note_id and r.source_id and r.generation_mode == "markdown-v1"
        }
        for note_id in ids:
            try:
                filled += await _fill_waiting(context, note_id, newest.get(note_id), written)
            except Exception:  # noqa: BLE001
                log.exception("the waiting note %s could not be filled in", note_id)
    context.write(UPGRADED, {"at": datetime.now(UTC).isoformat(), "notes": filled})
    return filled


async def _fill_waiting(context: Any, note_id: str, job: Any, written: dict[str, Any]) -> int:
    note = await context.store.get_note(note_id)
    schema = context.store.control.schema()
    found: dict[str, Any] = {}
    recording = written.get(note_id)
    settled = declined(job, schema)
    if recording is not None:
        saved = context.read("recording-writeups/" + recording.id, {})
        # An answer the owner rejected is never filled in, whichever way it reached the note.
        saved = {
            **saved,
            "suggestions": [
                item
                for item in saved.get("suggestions", [])
                if schema.roles.get(f"{item.get('field')}_key") not in settled
            ],
        }
        found = {k: v for k, v in answers(context, saved).items() if k not in settled}
    if job is not None and job.state == "suggested":
        allowed = context.allowed_fields(note_id)
        decided = {d.get("index") for d in job.decisions}
        for index, item in enumerate(job.result.suggestions):
            if item.kind == "field" and item.field in allowed and index not in decided:
                changes, _ = field_suggestion_changes(
                    note.frontmatter, schema, item.field, item.value
                )
                found.update({k: v for k, v in changes.items() if k not in found})
    kept = recorded(context, note_id)
    saved = context.read("recording-writeups/" + recording.id, {}) if recording else {}
    changes = fill(context, note.frontmatter, found, kept, event_of(saved))
    if not changes:
        return 0
    await context.store.replace_note(
        note_id,
        ReplaceNote(frontmatter={**note.frontmatter, **changes}, body=note.body),
        if_match=note.content_hash,
    )
    after = await context.store.get_note(note_id)
    remember(context, note_id, after.frontmatter, changes)
    await keep_job_current(context, note, after)
    return 1
