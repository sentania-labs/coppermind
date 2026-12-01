"""Notes-native dossiers: durable decisions first, projections and SQL second.

One atomic catalog keeps multi-subject identity decisions crash safe. SQL and
Markdown below the delimiter are disposable mirrors; personal writing is not.
"""

from __future__ import annotations

import asyncio
import base64
import builtins
import hashlib
import html
import json
import os
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, NamedTuple

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert

from coppermind import frontmatter as fm
from coppermind.atomicio import (
    atomic_write_text,
    commit_staged,
    create_exclusive_bytes,
    stage_bytes,
    sync_directory,
)
from coppermind.db.models import EntityRecord, Note, SearchDocument
from coppermind.entities import (
    Entity,
    EntityChange,
    EntityInput,
    EntityLedger,
    EntityQuery,
    Evidence,
    Fact,
    Held,
)
from coppermind.ids import new_id
from coppermind.naming import sanitize_stem
from coppermind.store_protocol import (
    NoteDocument,
    NotFound,
    StoreError,
    ValidationFailed,
    VersionConflict,
)
from coppermind_store.fs import content_hash

if TYPE_CHECKING:
    from coppermind_store.notes import LocalStore

DELIMITER = "<!-- coppermind:dossier -->\n"
MARKER = re.compile(r"(?m)^<!-- coppermind:dossier(?: id=([A-Za-z0-9_-]*))? -->\r?\n")
WIKI_TARGET = re.compile(r"!?\[\[([^\]#|\\]+)")
FACT_LINE = re.compile(r"^- (.*?) <!-- fact:([A-Za-z0-9_-]+) -->$", re.MULTILINE)
# Where what Coppermind keeps below the marker ends. Everything after it is the owner's.
BLOCK_END = "<!-- coppermind:end -->\n"
FACTS_HEADING = "## Facts found in meetings"
FACTS_NOTE = (
    "*Coppermind keeps this list from your reviewed notes. Delete a line to say a fact is "
    "wrong, and it stays gone. Everything above this section is yours.*"
)
# What the ledger keeps to find notes and match accounts by. Obsidian's backlinks already list
# the notes, and the properties already show the domains and the company.
BOOKKEEPING = frozenset({"mentioned", "attended a meeting for", "met with", "domain"})
FOLDERS = ("People", "Companies")


@dataclass(frozen=True)
class Watch:
    """What one complete pass over the notes filesystem lets a page's absence mean.

    Only the reconciler makes one, and only for a pass that read every changed file. Without
    one nothing is concluded from a page that is not there, and nothing its owner wrote on a
    page is acted on: an unmounted, emptied or half-delivered notes filesystem looks exactly
    like every page having been deleted.
    """

    present_since: datetime
    now: datetime
    confirmed: Callable[[datetime], bool]

    def gone(self, since: datetime) -> bool:
        """Whether a page absent since then may be taken as deleted by its owner."""
        return self.confirmed(since)


def dossier_marker(identity: str) -> str:
    return f"<!-- coppermind:dossier id={identity} -->\n"


def dossier_parts(text: str, entity: Entity) -> tuple[str, str]:
    """Split old and new markers; recover a missing marker without dropping bytes."""
    markers = list(MARKER.finditer(text))
    if len(markers) > 1:
        raise ValueError("multiple dossier markers")
    if markers:
        found = markers[0]
        if found.group(1) and found.group(1) != entity.id:
            raise ValueError("dossier marker belongs to another entity")
        return text[: found.start()], text[found.end() :]
    if entity.generated and text.endswith(entity.generated):
        return text[: -len(entity.generated)], entity.generated
    if entity.generated and BLOCK_END in entity.generated and text.count(entity.generated) == 1:
        # The part Coppermind keeps is intact and says where it ends, so what follows it is
        # its owner's writing and the marker belongs just before it.
        at = text.index(entity.generated)
        return text[:at], text[at:]
    if entity.generated == "":
        # A plain page has nothing generated below its marker to recognise it by, so a page
        # that lost the marker is its entity's own only when its properties say so.
        try:
            fields, _ = fm.parse(text)
        except fm.FrontmatterError:
            fields = {}
        if matches_identity(fields, entity, []):
            return text, ""
    raise ValueError("dossier marker is missing; restore it to resume")


def split_block(entity: Entity, block: str) -> tuple[str, str]:
    """What Coppermind generated below the marker, and what the owner wrote after it.

    A plain page generates nothing, so all of it is the owner's. A page that holds a message
    (retired, merged) or an older facts block holds exactly what was written last, and anything
    after that is the owner's. A block that no longer starts with what was written is an edit to
    the generated part, which `observe` reads as corrections, and has no tail.
    """
    written = entity.generated
    if written is None:
        return block, ""
    end = block.find(BLOCK_END)
    if end >= 0:
        # What Coppermind keeps says where it ends, so an edit inside it is never mistaken for
        # the owner's writing after it, and their writing is never read as an edit to it.
        return block[: end + len(BLOCK_END)], block[end + len(BLOCK_END) :]
    if block.startswith(written):
        return written, block[len(written) :]
    return block, ""


def matches_identity(fields: dict[str, Any], entity: Entity, domains: list[str]) -> bool:
    """Exact identity of a page in a store-owned folder: email, or domains, or name with aliases."""

    def strings(key: str) -> set[str]:
        value = fields.get(key, [])
        value = [value] if isinstance(value, str) else value
        return {v for v in value if isinstance(v, str)} if isinstance(value, list) else set()

    if entity.kind == "person":
        return bool((strings("email") | strings("aliases")) & set(entity.emails))
    names = {entity.name, *entity.aliases}
    aliases = fields.get("aliases")
    if domains and strings("domains") == set(domains):
        return True
    name = fields.get("name")
    return (
        isinstance(name, str)
        and name in names
        and isinstance(aliases, list)
        and all(isinstance(a, str) for a in aliases)
        and set(aliases) <= names
    )


class NoteRef(NamedTuple):
    id: str
    title: str
    path: str
    content_hash: str
    frontmatter: dict[str, Any]


def recorded(
    entity: Entity,
    identity: str,
    note: NoteRef,
    version: str,
    predicate: str,
    value: str,
    target: str | None = None,
) -> bool:
    return any(
        f.id == identity
        or (
            f.evidence.note_id == note.id
            and f.evidence.note_hash == note.content_hash
            and f.evidence.extraction_version == version
            and f.predicate == predicate
            and f.value == value
            and f.target == target
        )
        for f in entity.facts
    )


def digest(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, default=str).encode()).hexdigest()


def email(value: str) -> str | None:
    local, separator, domain = value.strip().rpartition("@")
    if not separator or not local or not domain or any(c.isspace() for c in value):
        return None
    if len(value.strip()) > 200:
        return None
    if any(c in value for c in "<>[]\0"):
        return None
    return local + "@" + domain.lower()


def email_name(address: str) -> str:
    """Give an email-only person a readable provisional name."""
    local = address.rsplit("@", 1)[0]
    return " ".join(part.capitalize() for part in re.split(r"[._+\-]+", local) if part) or address


def rewrite_dossier_links(text: str, old: str, new: str) -> str:
    """Change exact wiki targets and preserve every other character."""
    old_path, new_path = old.removesuffix(".md"), new.removesuffix(".md")
    names = {old_path: new_path, Path(old_path).name: Path(new_path).name}
    pattern = re.compile(r"(!?\[\[)([^\]#|\\]+)([^\]]*\]\])")

    def replace(match: re.Match[str]) -> str:
        target = match.group(2)
        extension = ".md" if target.endswith(".md") else ""
        replacement = names.get(target.removesuffix(".md"))
        return (
            match.group(0)
            if replacement is None
            else match.group(1) + replacement + extension + match.group(3)
        )

    return pattern.sub(replace, text)


def safe_path(root: Path, relative: str) -> Path:
    from coppermind_store.removal import resolve

    return resolve(root, relative)


def public(entity: Entity) -> dict[str, Any]:
    return entity.model_dump(
        mode="json",
        exclude={
            "generated",
            "pending",
            "projection_fields",
            "page_move",
            "absent_since",
            "page_deleted",
            "held",
            "typed_domains",
        },
    )


def label(value: str) -> str:
    return html.escape(value.replace("\n", " ").replace("\r", " "), quote=False)


# Personal mail providers. An address at one of these says nothing about where someone works,
# so none of them ever becomes a company or is attached to one. Add to it as they turn up.
PUBLIC_MAIL = frozenset(
    {
        "aim.com",
        "aol.com",
        "att.net",
        "bellsouth.net",
        "btinternet.com",
        "charter.net",
        "comcast.net",
        "cox.net",
        "duck.com",
        "fastmail.com",
        "fastmail.fm",
        "gmail.com",
        "gmx.com",
        "gmx.de",
        "gmx.net",
        "googlemail.com",
        "hey.com",
        "hotmail.co.uk",
        "hotmail.com",
        "icloud.com",
        "live.co.uk",
        "live.com",
        "mac.com",
        "mail.com",
        "me.com",
        "msn.com",
        "outlook.com",
        "pm.me",
        "proton.me",
        "protonmail.com",
        "rocketmail.com",
        "sbcglobal.net",
        "tuta.io",
        "tutanota.com",
        "verizon.net",
        "web.de",
        "yahoo.co.uk",
        "yahoo.com",
        "ymail.com",
        "zoho.com",
    }
)
# A domain fact Coppermind worked out, as against one a note's account name matched or its
# owner typed. These are shown on the company's page, where deleting the line takes it back.
INFERRED = "domain-inferred-v1"
NAMED_FROM = "domain-named-v1"
WORKED_OUT = frozenset({INFERRED, NAMED_FROM})
# What a company's page says when Coppermind could not tell which domain is the company's.
UNCLEAR = "email domain not set"
# The part before these, in a name like example.co.uk, is the organisation's own label.
SECOND_LEVEL = frozenset({"ac", "co", "com", "edu", "gov", "net", "org"})


def domain_name(domain: str) -> str:
    """What to call a company known only by its email domain, until its owner renames it."""
    labels = domain.split(".")
    nested = len(labels) >= 3 and labels[-2] in SECOND_LEVEL and len(labels[-1]) == 2
    core = labels[-3] if nested else labels[-2] if len(labels) >= 2 else domain
    return " ".join(part.capitalize() for part in core.split("-") if part) or domain


DOMAIN = re.compile(r"[a-z0-9-]+(\.[a-z0-9-]+)+")


def squash(value: str) -> str:
    return re.sub(r"[^a-z0-9]", "", value.casefold())


def domain_belongs(domain: str, company: Entity) -> bool:
    parts = domain.rpartition(".")[0]
    labels = set(map(squash, parts.split(".")))
    return domain not in PUBLIC_MAIL and any(
        len(name) >= 3 and name in labels for name in map(squash, [company.name, *company.aliases])
    )


def company_domains(entity: Entity, ledger: EntityLedger) -> list[str]:
    return sorted({f.value for f in active_facts(entity, ledger) if f.predicate == "domain"})


def domain_owners(ledger: EntityLedger) -> dict[str, set[str]]:
    owners: dict[str, set[str]] = {}
    for company in ledger.entities.values():
        if company.kind == "company" and not company.retired_at and not company.redirect:
            for domain in company_domains(company, ledger):
                owners.setdefault(domain, set()).add(company.id)
    return owners


def properties(
    entity: Entity, ledger: EntityLedger, owners: dict[str, set[str]] | None = None
) -> dict[str, Any]:
    result: dict[str, Any] = {
        "aliases": entity.aliases,
        "name": entity.name,
    }
    # An address the page lists that another page still has stays where its owner typed it.
    emails = sorted({*entity.emails, *entity.held})
    if emails:
        result["email"] = emails
    if entity.kind == "company":
        result["domains"] = company_domains(entity, ledger)
    if entity.kind == "person":
        linked = {
            f.target
            for f in active_facts(entity, ledger)
            if f.predicate == "organization"
            and f.target
            and ledger.entities[f.target].kind == "company"
        }
        owners = domain_owners(ledger) if owners is None else owners
        for address in entity.emails:
            matched = owners.get(address.rpartition("@")[2].lower(), set())
            if len(matched) == 1:
                linked |= matched
        # The company's name, as plain text and never a link, so renaming its page breaks nothing.
        result["company"] = sorted(ledger.entities[identity].name for identity in linked)
    return result


def header(entity: Entity, ledger: EntityLedger, owners: dict[str, set[str]] | None = None) -> str:
    return fm.compose(
        properties(entity, ledger, owners),
        f"# {label(entity.name)}\n\n## Scott's Notes\n\n",
    ) + dossier_marker(entity.id)


TITLE = re.compile(r"# [^\n]*\n\n?")
GENERATED_KEYS = {"entity_id", "type", "aliases", "name", "email", "company", "domains"}


def owner_wrote(head: str) -> bool:
    fields, body = fm.parse(head)
    title = TITLE.match(body)
    rest = body[title.end() :] if title else body
    rest = rest.replace("## Scott's Notes\n", "", 1)
    return bool(set(fields) - GENERATED_KEYS) or bool(rest.strip())


def regenerate(entity: Entity, head: str, prior: dict[str, object]) -> str:
    """Make the title say the name, when the title is one Coppermind wrote.

    A title that is not the name Coppermind last wrote there is its owner's own heading, on a
    page they wrote or changed, and stays as it is.
    """
    _, body = fm.parse(head)
    title = TITLE.match(body)
    if title is None:
        return head
    written = prior.get("name")
    current = title.group(0).strip()
    wanted = f"# {label(entity.name)}"
    if current == wanted or not isinstance(written, str) or current != f"# {label(written)}":
        return head
    return head[: len(head) - len(body)] + wanted + "\n\n" + body[title.end() :]


def listed(fields: dict[str, Any], key: str) -> builtins.list[str] | None:
    """A list property as its owner wrote it, or None when the page does not say."""
    value = fields.get(key)
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list):
        return None
    return [item.strip() for item in value if isinstance(item, str) and item.strip()]


def cleared(fields: dict[str, Any], key: str, shown: object) -> bool:
    """Whether its owner removed a list property Coppermind had written, or emptied it.

    Deleting the property, or leaving it with no value, says the same as an empty list: none
    of what it listed recognises this subject any more.
    """
    return isinstance(shown, list) and fields.get(key) is None


def members(key: str, value: object) -> set[str]:
    """What a list property holds, whatever order or letter case its owner typed it in."""
    items = [value] if isinstance(value, str) else value if isinstance(value, list) else []
    found = {item.strip() for item in items if isinstance(item, str) and item.strip()}
    if key == "email":
        return {email(item) or item for item in found}
    if key == "domains":
        return {item.lower() for item in found}
    return found


# What the owner corrects on the page and Coppermind reads back, so the page and the ledger
# say the same thing and the page is only rewritten when they do not.
READ_BACK = frozenset({"email", "aliases", "domains"})


def remove_legacy_identity(head: str, entity: Entity) -> str:
    fields, _ = fm.parse(head)
    block, body = fm.split(head)
    if fields.get("entity_id") == entity.id:
        block = re.sub(r"(?m)^entity_id:[^\r\n]*(?:\r?\n|$)", "", block)
    if fields.get("type") == entity.kind:
        block = re.sub(r"(?m)^type:[^\r\n]*(?:\r?\n|$)", "", block)
    # Keep all other frontmatter and personal body bytes unchanged.
    opening = "---\r\n" if head.startswith("---\r\n") else "---\n"
    closing = "---\r\n" if "\r\n" in head[: len(head) - len(body)] else "---\n"
    return opening + block + closing + body


def rename(entity: Entity, name: str) -> None:
    name = EntityInput.single_line(name)
    if name != entity.name:
        entity.aliases = sorted({*entity.aliases, entity.name} - {name})
        entity.name = name


def active_facts(entity: Entity, ledger: EntityLedger) -> list[Fact]:
    return [
        f
        for f in entity.facts
        if f.state == "confirmed"
        and (
            f.target is None
            or (f.target in ledger.entities and not ledger.entities[f.target].retired_at)
        )
    ]


def fact_text(fact: Fact) -> str:
    value = label(fact.value)
    if fact.predicate == "domain":
        return f"email domain: {value}, worked out from who was there"
    return value if fact.predicate == "note" else f"{label(fact.predicate)}: {value}"


def day(value: str) -> str:
    try:
        found = date.fromisoformat(value[:10])
    except ValueError:
        return ""
    return f"{found.day} {found:%b %Y}"


def fact_source(fact: Fact) -> str:
    """When the note says it happened and which note said it, after the fact itself."""
    parts = [day(fact.evidence.date)]
    if fact.evidence.note_id:
        target = fact.evidence.path.removesuffix(".md")
        name = re.sub(r"[\[\]|#^]", " ", Path(target).name).strip()
        parts.append(f"[[{target}|{name}]]" if name else f"[[{target}]]")
    parts = [part for part in parts if part]
    return f" ({', '.join(parts)})" if parts else ""


def facts_shown(entity: Entity, ledger: EntityLedger) -> builtins.list[Fact]:
    """What a page lists under Facts found in meetings, newest first."""
    active = active_facts(entity, ledger)
    has_domain = any(fact.predicate == "domain" for fact in active)
    shown = [
        fact
        for fact in active
        if (
            fact.predicate not in BOOKKEEPING
            # A domain Coppermind worked out is said on the page, so it can be taken back.
            or (fact.predicate == "domain" and fact.evidence.extraction_version in WORKED_OUT)
        )
        # Once the company has a domain there is nothing left unclear to say.
        and not (fact.predicate == UNCLEAR and has_domain)
        # A person's company is already a property at the top of their page.
        and not (
            fact.predicate == "organization"
            and fact.target
            and ledger.entities[fact.target].kind == "company"
        )
    ]
    return sorted(
        shown,
        key=lambda f: (day(f.evidence.date) and f.evidence.date[:10], f.created_at),
        reverse=True,
    )


def kept_block(entity: Entity, ledger: EntityLedger) -> str:
    """What Coppermind keeps below the marker: the facts it found in reviewed notes."""
    lines: builtins.list[str] = []
    facts = facts_shown(entity, ledger)
    if facts:
        lines += ["", FACTS_HEADING, "", FACTS_NOTE, ""]
        lines += [f"- {fact_text(f)}{fact_source(f)} <!-- fact:{f.id} -->" for f in facts]
    return "\n".join(lines) + "\n" + BLOCK_END if lines else ""


def render(entity: Entity, ledger: EntityLedger, *, search: bool = False) -> str:
    if entity.retired_at:
        return "\nRetired dossier. Restore through the entities API to use it again.\n"
    if entity.redirect:
        target = ledger.entities.get(entity.redirect)
        return (
            f"\nSee [[{target.path.removesuffix('.md')}]].\n" if target else "\nRetired identity.\n"
        )
    if not search:
        # A page has two parts. Its owner's own notes are above the marker and are never
        # touched. Below it Coppermind keeps the facts it found in reviewed notes, and nothing
        # else: Obsidian's backlinks already list the notes that mention the subject.
        return kept_block(entity, ledger)
    lines = ["", "## Coppermind's Notes", ""]
    if entity.aliases:
        lines.extend(["Aliases: " + ", ".join(label(a) for a in entity.aliases), ""])
    if entity.emails:
        lines.extend(["Email: " + ", ".join(label(a) for a in entity.emails), ""])
    facts = active_facts(entity, ledger)
    groups = (
        ("Facts", [f for f in facts if not f.target and f.predicate != "interest"]),
        ("Relationships", [f for f in facts if f.target]),
        ("Interests", [f for f in facts if not f.target and f.predicate == "interest"]),
    )
    for heading, members in groups:
        if not members:
            continue
        lines += [f"### {heading}", ""]
        values: dict[str, set[str]] = {}
        for fact in members:
            values.setdefault(fact.predicate, set()).add(fact.value)
        for fact in members:
            text = f"{label(fact.predicate)}: {label(fact.value)}"
            lines.append(f"- {text} <!-- fact:{fact.id} -->")
            if fact.target:
                lines.append(f"  - [[{ledger.entities[fact.target].path.removesuffix('.md')}]]")
            if len(values[fact.predicate]) > 1 and fact.predicate not in {
                "interest",
                "mentioned",
                "note",
                "attended a meeting for",
                "met with",
                "domain",
            }:
                lines.append("  - Other recorded values are shown with their evidence.")
        lines.append("")
    return "\n".join(lines)


class EntityService:
    def __init__(self, store: LocalStore) -> None:
        self.store = store
        self.root = store.control.store.state_dir / "entities"
        self.lock = asyncio.Lock()
        # Pages already looked for across the notes filesystem since they went absent.
        self._searched: set[str] = set()
        # Whose page properties this pass has taken in, so the page may be brought in step.
        self._taken: set[str] = set()
        # What each page's owner typed inside the part Coppermind keeps, to hand back to them.
        self._strays: dict[str, str] = {}

    def load(self) -> EntityLedger:
        try:
            return EntityLedger.model_validate_json((self.root / "catalog.json").read_bytes())
        except FileNotFoundError:
            return EntityLedger()

    def save(self, ledger: EntityLedger) -> None:
        ledger.revision += 1
        atomic_write_text(self.root / "catalog.json", ledger.model_dump_json(indent=2) + "\n")

    def receipt(self, ledger: EntityLedger, entity: Entity, action: str, **details: Any) -> None:
        entity.version += 1
        ledger.receipts.append(
            {
                "entity_id": entity.id,
                "action": action,
                "version": entity.version,
                "at": datetime.now(UTC).isoformat(),
                **details,
            }
        )

    def make(
        self,
        ledger: EntityLedger,
        request: EntityInput,
        *,
        automatic: bool = False,
        identity: str | None = None,
    ) -> Entity:
        addresses = [email(v) for v in request.emails]
        if any(v is None for v in addresses):
            raise ValidationFailed(["emails must be exact email addresses"])
        emails = sorted({v for v in addresses if v is not None})
        if any(set(emails) & set(e.emails) for e in ledger.entities.values() if not e.redirect):
            raise ValidationFailed(["email already belongs to a dossier; use an identity preview"])
        identity = identity or new_id()
        folder = "People" if request.kind == "person" else "Companies"
        stem = sanitize_stem(request.name)[:90]
        while len(stem.encode("utf-8")) > 220:
            stem = stem[:-1]
        path = f"{folder}/{stem}.md"
        if (
            any(e.path.casefold() == path.casefold() for e in ledger.entities.values())
            or safe_path(self.store.notes_root, path).exists()
        ):
            path = f"{folder}/{stem} {identity}.md"
        entity = Entity(
            **request.model_dump(exclude={"emails"}),
            emails=emails,
            id=identity,
            path=path,
            automatic=automatic,
        )
        ledger.entities[identity] = entity
        return entity

    async def notes(self) -> dict[str, NoteRef]:
        async with self.store.session_factory() as session:
            rows = await session.execute(
                sa.select(
                    Note.id, Note.title, Note.path, Note.content_hash, Note.frontmatter
                ).where(Note.reviewed.is_(True), Note.state == "ok")
            )
            return {
                row.id: NoteRef(
                    row.id, row.title or row.path, row.path, row.content_hash, row.frontmatter
                )
                for row in rows
            }

    def correction(
        self,
        entity: Entity,
        predicate: str,
        value: str,
        raw: bytes,
        previous: Fact | None = None,
        target: str | None = None,
    ) -> Fact:
        fact = Fact(
            id=new_id(),
            predicate=predicate,
            value=value,
            target=target,
            state="confirmed",
            evidence=Evidence(note_hash=content_hash(raw), path=entity.path, quote=value),
            origin="correction",
            supersedes=previous.id if previous else None,
            created_at=datetime.now(UTC),
        )
        if previous:
            previous.state = "withdrawn"
            previous.withdrawn_for = None
        entity.facts.append(fact)
        return fact

    def observe(
        self,
        ledger: EntityLedger,
        entity: Entity,
        watch: Watch | None = None,
        pages: dict[str, dict[str, Any]] | None = None,
    ) -> bytes | None:
        """Read a page and take in what its owner changed on it.

        `pages` collects what each page's properties say, for `read_back` to compare across
        pages once all of them are read. A page that is not there is only noted, and only on
        a pass with a `watch`: what its absence means is decided in `settle`.
        """
        path = safe_path(self.store.notes_root, entity.path)
        if not path.exists():
            if (
                watch is not None
                and entity.generated is not None
                and not entity.retired_at
                and not entity.redirect
                and entity.absent_since is None
            ):
                # Last known present when the previous complete pass began.
                entity.absent_since = watch.present_since
            return None
        entity.absent_since = None
        self._searched.discard(entity.id)
        raw = path.read_bytes()
        text = raw.decode("utf-8")
        if "\0" in text:
            raise ValueError("dossier contains NUL characters")
        fields, _ = fm.parse(text)
        legacy_id = fields.get("entity_id")
        if legacy_id and legacy_id != entity.id:
            raise ValueError("dossier frontmatter belongs to another entity")
        head, block = dossier_parts(text, entity)
        if entity.retired_at and entity.page_deleted and not entity.redirect:
            # Its owner put the page back, which is how they say the deletion was a mistake.
            entity.retired_at, entity.page_deleted = None, False
            self.receipt(ledger, entity, "page restored")
        prior = entity.projection_fields or {}
        if pages is not None:
            pages[entity.id] = fields
        name = fields.get("name")
        if (
            isinstance(name, str)
            and name.strip()
            and name != prior.get("name")
            and name != entity.name
        ):
            rename(entity, name)
            self.receipt(ledger, entity, "page name")
        domains = fields.get("domains")
        if entity.kind == "company" and cleared(fields, "domains", prior.get("domains")):
            domains = []
        if (
            entity.kind == "company"
            and isinstance(domains, list)
            and domains != prior.get("domains")
        ):
            wanted = {
                item.strip().lower()
                for item in domains
                if isinstance(item, str) and DOMAIN.fullmatch(item.strip().lower())
            }
            held = {f.value for f in active_facts(entity, ledger) if f.predicate == "domain"}
            shown = prior.get("domains")
            shown = set(shown) if isinstance(shown, list) else set()
            added = sorted(wanted - held - shown)
            for value in added:
                self.correction(entity, "domain", value, raw)
            # What a typed domain means for a deleted company that had it is decided on a
            # complete pass, so it is remembered until one comes: an index rebuild or an API
            # change reads this page too, and must not use the edit up.
            entity.typed_domains = sorted({*entity.typed_domains, *added})
            removed = [
                fact
                for fact in entity.facts
                if fact.predicate == "domain"
                and fact.state == "confirmed"
                and fact.value in shown
                and fact.value not in wanted
            ]
            for fact in removed:
                fact.state, fact.withdrawn_for = "withdrawn", None
            if added or removed:
                self.receipt(ledger, entity, "page domains")
            if "domains" not in fields or fields["domains"] is None:
                # Nothing is listed there now, so nothing is taken off it a second time.
                entity.projection_fields = {**prior, "domains": []}
                prior = entity.projection_fields
        if entity.pending is not None and (
            block == entity.pending or (entity.pending and block.startswith(entity.pending))
        ):
            entity.generated, entity.pending = entity.pending, None
        # What follows the part Coppermind keeps is the owner's, kept as it is: the end of the
        # page is where anyone clicks to keep writing.
        written, tail = split_block(entity, block)
        entity.personal = owner_wrote(head) or bool(tail.strip())
        if entity.generated and written != entity.generated:
            old = {identity: text for text, identity in FACT_LINE.findall(entity.generated)}
            changed = {identity: text for text, identity in FACT_LINE.findall(written)}
            for fact in list(entity.facts):
                if fact.id not in old or fact.state != "confirmed":
                    continue
                line = changed.get(fact.id)
                if line == old[fact.id]:
                    continue
                if line is None:
                    # Deleting a line is how its owner says the fact is wrong. It stays gone:
                    # the same note never writes it back.
                    fact.state = "withdrawn"
                    fact.withdrawn_for = None
                    continue
                # A rewritten line is the fact as its owner says it. What follows the fact,
                # the date and the note it came from, is not part of what they claim.
                was = html.unescape(old[fact.id])
                claim = html.unescape(line)
                stated = html.unescape(fact_text(fact))
                source = was[len(stated) :] if was.startswith(stated) else ""
                if source and claim.endswith(source):
                    claim = claim[: -len(source)]
                if claim.strip() == stated.strip() or not claim.strip():
                    continue
                predicate, sep, value = claim.strip().partition(": ")
                self.correction(
                    entity,
                    predicate if sep else "note",
                    value if sep else predicate,
                    raw,
                    fact,
                    fact.target,
                )
            # Anything else typed inside the part Coppermind keeps is its owner's writing.
            old_lines = set(entity.generated.splitlines())
            strays: builtins.list[str] = []
            gap = False
            for line in written.splitlines():
                if not line.strip():
                    gap = bool(strays)  # A blank line between two of their own lines stays.
                elif (
                    line in old_lines
                    or line in {FACTS_HEADING, FACTS_NOTE, BLOCK_END.strip()}
                    or FACT_LINE.fullmatch(line)
                ):
                    gap = False
                else:
                    strays += ([""] if gap else []) + [line]
                    gap = False
            self.receipt(ledger, entity, "page correction", note_hash=content_hash(raw))
            if BLOCK_END in entity.generated:
                if strays:
                    # It is handed back to them word for word, after the part Coppermind
                    # keeps, when the page is next written. Until that write lands the page
                    # is read the same way again, so a failed write loses nothing.
                    self._strays[entity.id] = "\n".join(strays) + "\n"
                    return raw
            elif strays:
                # An older page's message (retired, merged): their line is kept as a fact of
                # theirs, in their words.
                self.correction(
                    entity, "note", "\n".join(line for line in strays if line.strip()), raw
                )
            entity.generated, entity.pending = written, None
        return raw

    def prefix(
        self,
        entity: Entity,
        raw: bytes | None,
        ledger: EntityLedger,
        owners: dict[str, set[str]] | None = None,
    ) -> str:
        if raw is None:
            return header(entity, ledger, owners)
        head, _ = dossier_parts(raw.decode(), entity)
        prior = entity.projection_fields or {}
        head = remove_legacy_identity(head, entity)
        head = regenerate(entity, head, prior)
        fields, body = fm.parse(head)
        for key, value in properties(entity, ledger, owners).items():
            if key not in fields:
                # Filled in only on a page that never had it. Deleted by its owner, it stays
                # deleted.
                if key not in prior:
                    head = fm.fill_missing(head, {key: value})
            elif key in READ_BACK:
                # The page may already say this in its owner's own order and spelling. And
                # what its owner has just changed there is theirs until a complete pass has
                # taken it in: any other pass would put the old list back over their edit.
                taken = key == "domains" or entity.id in self._taken
                untouched = key in prior and members(key, fields[key]) == members(key, prior[key])
                if (taken or untouched) and members(key, fields[key]) != members(key, value):
                    head = fm.replace_value_in_place(head, key, value) or head
            elif key in prior and fields[key] == prior[key] and fields[key] != value:
                head = fm.replace_value_in_place(head, key, value) or head
        title = TITLE.match(body)
        if not (body[title.end() :] if title else body).strip():
            # An empty page gets the heading that says where to write. A page with writing
            # on it is all its owner's above the marker, and gets nothing added among it.
            head += "\n## Scott's Notes\n\n"
        if head and not head.endswith("\n"):
            head += "\n"
        return head + dossier_marker(entity.id)

    def projected(
        self,
        entity: Entity,
        written: bytes,
        ledger: EntityLedger,
        owners: dict[str, set[str]] | None,
    ) -> dict[str, object]:
        fields, _ = fm.parse(written.decode())
        held = dict(entity.projection_fields or {})
        for key, value in properties(entity, ledger, owners).items():
            if fields.get(key) == value or (
                key in READ_BACK
                and key in fields
                and members(key, fields[key]) == members(key, value)
            ):
                held[key] = value
        return held

    def project(
        self,
        ledger: EntityLedger,
        entity: Entity,
        seen: dict[str, bytes | None] | None = None,
        owners: dict[str, set[str]] | None = None,
    ) -> None:
        owners = domain_owners(ledger) if owners is None else owners
        try:
            if seen is not None and entity.id in seen:
                raw = seen[entity.id]
            else:
                raw = self.observe(ledger, entity)
                if seen is not None:
                    seen[entity.id] = raw
            if raw is None and (
                entity.retired_at or entity.redirect or entity.generated is not None
            ):
                # A page that was written once and is not there is never written again: its
                # owner deleted it, or the notes filesystem is not all there.
                return
            block = render(entity, ledger)
            below = block + self._strays.pop(entity.id, "")
            if raw is not None:
                # Whatever the owner wrote after the marker stays, after what is generated:
                # a retirement or a merge adds its message in front of it, never in its place.
                below += split_block(entity, dossier_parts(raw.decode(), entity)[1])[1]
            wanted = (self.prefix(entity, raw, ledger, owners) + below).encode()
            if raw == wanted:
                entity.problem = None
                entity.projection_fields = self.projected(entity, wanted, ledger, owners)
                return
            entity.pending = block
            self.save(ledger)  # Persist corrections and the expected replacement before writing.
            path = safe_path(self.store.notes_root, entity.path)
            if raw is None:
                create_exclusive_bytes(path, wanted)
            else:
                staged = stage_bytes(path, wanted)
                try:
                    if path.read_bytes() != raw:
                        return  # Next pass imports the device edit before writing again.
                    commit_staged(staged, path)
                finally:
                    staged.unlink(missing_ok=True)
            entity.generated, entity.pending, entity.problem = block, None, None
            entity.projection_fields = self.projected(entity, wanted, ledger, owners)
        except (OSError, ValueError, UnicodeError, fm.FrontmatterError):
            entity.problem = (
                "Dossier page could not be projected; check its identity, delimiter and path"
            )

    def contribute(
        self,
        ledger: EntityLedger,
        notes: dict[str, NoteRef],
        source_versions: dict[str, dict[str, int]] | None = None,
    ) -> None:
        assignment = self.store.context.config().assignments["enrichment"]
        fields = {"attendees", assignment.attendees_field, assignment.contacts_field} - {"", None}
        attendee_fields = {"attendees", assignment.attendees_field} - {"", None}
        by_email = {
            address: entity
            for entity in ledger.entities.values()
            if not entity.redirect
            for address in entity.emails
        }
        by_path = {e.path.removesuffix(".md"): e for e in ledger.entities.values()}
        by_company: dict[str, list[Entity]] = {}
        for known in ledger.entities.values():
            if known.kind == "company":
                for name in {known.name.casefold(), *(a.casefold() for a in known.aliases)}:
                    by_company.setdefault(name, []).append(known)
        # The owner's own domains are never a customer's. Until they are set, nothing is
        # worked out from who was in a note: every meeting would look like two companies.
        general = self.store.control.settings().general
        own = {
            str(domain).lower()
            for key in ("work_domains", "personal_domains")
            for domain in getattr(general, key, None) or []
        }

        def stands(fact: Fact) -> bool:
            """Whether a domain fact still holds: its note, if it has one, still says so."""
            held = notes.get(fact.evidence.note_id or "")
            return fact.state == "confirmed" and (
                not fact.evidence.note_id
                or (held is not None and held.content_hash == fact.evidence.note_hash)
            )

        def settled(company: Entity, domain: str | None = None) -> bool:
            """Whether a company's domain is already known, or its owner has said what it is
            not: either way there is nothing left for Coppermind to work out."""
            return any(
                fact.predicate == "domain"
                and (domain is None or fact.value == domain)
                and (stands(fact) or (fact.state == "withdrawn" and fact.withdrawn_for is None))
                for fact in company.facts
            )

        # Which live companies each domain belongs to, and the domains of companies whose
        # page was deleted: those stay deleted, so their domain never makes them again.
        owners: dict[str, set[str]] = {}
        gone: set[str] = set()
        for known in ledger.entities.values():
            if known.kind != "company" or known.redirect:
                continue
            for fact in known.facts:
                if fact.predicate == "domain" and stands(fact):
                    if known.retired_at:
                        gone.add(fact.value)
                    else:
                        owners.setdefault(fact.value, set()).add(known.id)

        def give_domain(
            note: NoteRef, company: Entity, domain: str, version: str, quote: str
        ) -> None:
            identity = digest([note.id, note.content_hash, company.id, domain, version])
            if settled(company, domain) or any(f.id == identity for f in company.facts):
                return
            company.facts.append(
                Fact(
                    id=identity,
                    predicate="domain",
                    value=domain,
                    state="confirmed",
                    origin="metadata",
                    created_at=datetime.now(UTC),
                    evidence=Evidence(
                        note_id=note.id,
                        note_hash=note.content_hash,
                        path=note.path,
                        date=str(note.frontmatter.get("date", "")),
                        quote=quote,
                        extraction_version=version,
                    ),
                )
            )
            company.version += 1
            owners.setdefault(domain, set()).add(company.id)

        def say_unclear(note: NoteRef, company: Entity, why: str) -> None:
            identity = digest([note.id, note.content_hash, company.id, "domain-unclear-v1"])
            if any(
                f.id == identity
                # One line per company and reason, whichever note says it; a line its owner
                # deleted is not said again by any note.
                or (
                    f.predicate == UNCLEAR
                    and f.value == why
                    and (
                        (f.state == "withdrawn" and f.withdrawn_for is None)
                        or (
                            f.state == "confirmed"
                            and (current := notes.get(f.evidence.note_id or "")) is not None
                            and current.content_hash == f.evidence.note_hash
                        )
                    )
                )
                for f in company.facts
            ):
                return
            company.facts.append(
                Fact(
                    id=identity,
                    predicate=UNCLEAR,
                    value=why,
                    state="confirmed",
                    origin="metadata",
                    created_at=datetime.now(UTC),
                    evidence=Evidence(
                        note_id=note.id,
                        note_hash=note.content_hash,
                        path=note.path,
                        date=str(note.frontmatter.get("date", "")),
                        extraction_version="domain-unclear-v1",
                    ),
                )
            )
            company.version += 1

        # What this pass finds each note saying of whom. A relationship a note gave once holds
        # only while it still does: a company brought in by a person's address goes when the
        # domain is taken off its page, though the note has not changed.
        said: set[tuple[str, str, str, str | None]] = set()

        for note in notes.values():
            mentions: dict[str, Entity] = {}
            attendees: dict[str, Entity] = {}

            for key, values in note.frontmatter.items():
                if not isinstance(values, list):
                    continue
                for value in values:
                    if not isinstance(value, str):
                        continue
                    entity: Entity | None = None
                    if value.startswith("[[") and value.endswith("]]"):
                        entity = by_path.get(value[2:-2].split("|", 1)[0].removesuffix(".md"))
                    elif key in fields and (address := email(value)):
                        entity = by_email.get(address)
                        if entity is None and digest(address) not in ledger.suppressed:
                            entity = self.make(
                                ledger,
                                EntityInput(
                                    kind="person",
                                    name=email_name(address),
                                    emails=[address],
                                    aliases=[address],
                                ),
                                automatic=True,
                            )
                            by_email[address] = entity
                    while entity and entity.redirect:
                        entity = ledger.entities.get(entity.redirect)
                    if entity and not entity.retired_at:
                        mentions[entity.id] = entity
                        if key in attendee_fields and entity.kind == "person":
                            attendees[entity.id] = entity
            accounts = note.frontmatter.get(self.store.control.schema().role("account_key"), [])
            if isinstance(accounts, str):
                accounts = [accounts]
            companies: dict[str, Entity] = {}
            if isinstance(accounts, list):
                for account in accounts:
                    if not isinstance(account, str) or not account.strip():
                        continue
                    name = account.strip()
                    if len(name) > 200 or any(c in name for c in "\n\r\0"):
                        continue
                    if name.startswith("[[") and name.endswith("]]"):
                        target = by_path.get(name[2:-2].split("|", 1)[0].removesuffix(".md"))
                        while target and target.redirect:
                            target = ledger.entities.get(target.redirect)
                        if target and target.kind == "company" and not target.retired_at:
                            companies[target.id] = target
                            mentions[target.id] = target
                        continue
                    matches: dict[str, Entity] = {}
                    for match in by_company.get(name.casefold(), []):
                        while match.redirect and match.redirect in ledger.entities:
                            match = ledger.entities[match.redirect]
                        matches[match.id] = match
                    live = [m for m in matches.values() if not m.retired_at and not m.redirect]
                    if len(live) > 1 or (matches and not live):
                        continue
                    if live:
                        company = live[0]
                    elif digest(["company", name, note.id]) not in ledger.suppressed:
                        company = self.make(
                            ledger, EntityInput(kind="company", name=name), automatic=True
                        )
                        by_company.setdefault(name.casefold(), []).append(company)
                    else:
                        continue
                    companies[company.id] = company
                    mentions[company.id] = company
            # The companies the note names, as against the ones its people's addresses bring.
            named = dict(companies)
            # Where the people who are not the owner's own write from, personal mail aside.
            outside: dict[str, builtins.list[str]] = {}
            for person in attendees.values():
                for address in person.emails:
                    domain = address.rpartition("@")[2].lower()
                    if domain not in own and domain not in PUBLIC_MAIL:
                        outside.setdefault(domain, []).append(address)
            if own and not named:
                # A domain nobody has yet, in a note that names no company: a company named
                # from the domain, until its owner renames the page.
                for domain in sorted(outside):
                    if owners.get(domain) or domain in gone or not DOMAIN.fullmatch(domain):
                        continue
                    name = domain_name(domain)
                    called = by_company.get(name.casefold(), [])
                    known_as = {
                        found.id: found
                        for match in called
                        if (found := self.resolved(ledger, match)) is not None
                    }
                    live = [m for m in known_as.values() if not m.retired_at and not m.redirect]
                    if len(live) > 1 or (called and not live):
                        continue  # Two it could be, or one its owner deleted: not guessed.
                    if live:
                        company = live[0]
                    elif digest(["company", name, note.id]) in ledger.suppressed:
                        continue
                    else:
                        company = self.make(
                            ledger, EntityInput(kind="company", name=name), automatic=True
                        )
                        by_company.setdefault(name.casefold(), []).append(company)
                    give_domain(note, company, domain, NAMED_FROM, outside[domain][0])
            # Everyone at a company's domain belongs to that company in any note, whether
            # or not the note names it.
            for domain in sorted(outside):
                holders = owners.get(domain, set())
                if len(holders) == 1:
                    company = ledger.entities[next(iter(holders))]
                    companies[company.id] = company
                    mentions[company.id] = company
            for person in attendees.values():
                for company in companies.values():
                    for subject, other, predicate in (
                        (person, company, "attended a meeting for"),
                        (company, person, "met with"),
                    ):
                        said.add((subject.id, note.id, predicate, other.id))
                        identity = digest(
                            [note.id, note.content_hash, subject.id, other.id, "account-v1"]
                        )
                        if recorded(
                            subject, identity, note, "account-v1", predicate, other.name, other.id
                        ):
                            continue
                        subject.facts.append(
                            Fact(
                                id=identity,
                                predicate=predicate,
                                value=other.name,
                                target=other.id,
                                state="confirmed",
                                origin="metadata",
                                created_at=datetime.now(UTC),
                                evidence=Evidence(
                                    note_id=note.id,
                                    note_hash=note.content_hash,
                                    path=note.path,
                                    date=str(note.frontmatter.get("date", "")),
                                    extraction_version="account-v1",
                                ),
                            )
                        )
                        subject.version += 1
            for company in companies.values():
                for person in attendees.values():
                    for address in person.emails:
                        domain = address.rpartition("@")[2].lower()
                        if domain in own or not domain_belongs(domain, company):
                            continue
                        identity = digest(
                            [note.id, note.content_hash, company.id, domain, "domain-v1"]
                        )
                        if any(
                            f.id == identity
                            or (
                                f.predicate == "domain"
                                and f.value == domain
                                and (f.state == "confirmed" or f.withdrawn_for is None)
                                and not (
                                    f.state == "confirmed"
                                    and f.evidence.note_id
                                    and (
                                        f.evidence.note_id not in notes
                                        or notes[f.evidence.note_id].content_hash
                                        != f.evidence.note_hash
                                    )
                                )
                            )
                            for f in company.facts
                        ):
                            continue
                        company.facts.append(
                            Fact(
                                id=identity,
                                predicate="domain",
                                value=domain,
                                state="confirmed",
                                origin="metadata",
                                created_at=datetime.now(UTC),
                                evidence=Evidence(
                                    note_id=note.id,
                                    note_hash=note.content_hash,
                                    path=note.path,
                                    date=str(note.frontmatter.get("date", "")),
                                    quote=address,
                                    extraction_version="domain-v1",
                                ),
                            )
                        )
                        company.version += 1
                        owners.setdefault(domain, set()).add(company.id)
            # A company the note names whose domain is not known yet, and everyone from
            # outside writing from one domain nobody has: that domain is the company's.
            # Anything less clear is left unset and said on the company's page.
            fresh = [company for company in named.values() if not settled(company)]
            if own and len(fresh) == 1 and outside:
                company = fresh[0]
                unowned = sorted(
                    d
                    for d in outside
                    if not owners.get(d) and d not in gone and DOMAIN.fullmatch(d)
                )
                taken = sorted(d for d in outside if owners.get(d, set()) - {company.id})
                if len(unowned) == 1 and not taken:
                    give_domain(note, company, unowned[0], INFERRED, outside[unowned[0]][0])
                elif len(unowned) > 1 or (unowned and taken):
                    say_unclear(
                        note,
                        company,
                        "people from "
                        + " and ".join(sorted({*unowned, *taken}))
                        + " were at this meeting, so Coppermind did not pick one. "
                        "Add the right one to domains at the top of this page.",
                    )
                elif taken and not unowned:
                    theirs = sorted(
                        ledger.entities[i].name for d in taken for i in owners[d] if i != company.id
                    )
                    say_unclear(
                        note,
                        company,
                        f"{' and '.join(taken)} already belongs to {' and '.join(theirs)}, so it "
                        "was not given to this company too. Change domains on either page if "
                        "that is wrong.",
                    )
            for entity in mentions.values():
                said.add((entity.id, note.id, "mentioned", None))
                identity = digest([note.id, note.content_hash, entity.id, "metadata-v1"])
                if recorded(entity, identity, note, "metadata-v1", "mentioned", note.title):
                    continue
                entity.facts.append(
                    Fact(
                        id=identity,
                        predicate="mentioned",
                        value=note.title,
                        state="confirmed",
                        origin="metadata",
                        created_at=datetime.now(UTC),
                        evidence=Evidence(
                            note_id=note.id,
                            note_hash=note.content_hash,
                            path=note.path,
                            date=str(note.frontmatter.get("date", "")),
                            extraction_version="metadata-v1",
                        ),
                    )
                )
                entity.version += 1
        for entity in ledger.entities.values():
            for fact in entity.facts:
                if not fact.evidence.note_id:
                    continue
                supporting = notes.get(fact.evidence.note_id)
                current_sources = (source_versions or {}).get(fact.evidence.note_id)
                sources_changed = (
                    bool(fact.evidence.source_versions)
                    and current_sources is not None
                    and current_sources != fact.evidence.source_versions
                )
                # Only between subjects that are still there: a deleted or merged one is not
                # read from notes at all, and what it had is kept for when it comes back.
                far = ledger.entities.get(fact.target) if fact.target else None
                lapsed = (
                    fact.evidence.extraction_version in {"account-v1", "metadata-v1"}
                    and (entity.id, fact.evidence.note_id, fact.predicate, fact.target) not in said
                    and not (entity.retired_at or entity.redirect)
                    and (
                        fact.target is None
                        or (far is not None and not (far.retired_at or far.redirect))
                    )
                )
                if (
                    supporting is None
                    or supporting.content_hash != fact.evidence.note_hash
                    or sources_changed
                    or lapsed
                ):
                    if fact.state == "confirmed":
                        fact.state = "withdrawn"
                        fact.withdrawn_for = "evidence"
                        entity.version += 1
                    continue
                if fact.state == "withdrawn" and fact.withdrawn_for == "evidence":
                    fact.state = "confirmed"
                    fact.withdrawn_for = None
                    entity.version += 1
                if fact.state == "confirmed" and fact.evidence.path != supporting.path:
                    fact.evidence.path = supporting.path

    async def migrate(self, ledger: EntityLedger) -> None:
        """Keep a stable mapping from the old email view and explicit contact corrections."""
        migrated = {r.get("legacy") for r in ledger.receipts if r.get("legacy")}
        by_email = {
            address: e for e in ledger.entities.values() if not e.redirect for address in e.emails
        }
        for legacy, record in self.store.context.read("dossiers", {}).items():
            if legacy in migrated:
                continue
            entity = by_email.get(record.get("address"))
            if entity:
                ledger.receipts.append({"legacy": legacy, "entity_id": entity.id})
        corrections = self.store.context.read("contact_corrections", {})
        if not corrections:
            return
        contacts = (await asyncio.to_thread(self.store.context.archive.catalog)).contacts()
        for contact_id, correction in corrections.items():
            key = "contact:" + contact_id + ":" + digest(correction)
            if key in migrated:
                continue
            addresses = await asyncio.to_thread(contacts.addresses, contact_id)
            matched = {by_email[a].id for a in addresses if a in by_email}
            if len(matched) != 1:
                continue  # A name or an ambiguous alias never becomes an identity guess.
            entity = ledger.entities[matched.pop()]
            if correction.get("name"):
                entity.name = correction["name"]
            target_id = correction.get("same_as")
            if target_id:
                target_addresses = await asyncio.to_thread(contacts.addresses, target_id)
                targets = {by_email[a].id for a in target_addresses if a in by_email}
                if len(targets) == 1:
                    target = ledger.entities[targets.pop()]
                    if target.id != entity.id:
                        target.emails = sorted(set(target.emails + entity.emails))
                        target.aliases = sorted(
                            set(target.aliases + entity.aliases + [entity.name])
                        )
                        target.facts.extend(entity.facts)
                        entity.redirect = target.id
                        from coppermind_store.voice_store import VoiceStore

                        VoiceStore(self.store.context).purge({entity.id}, set())
                        target.version += 1
            self.receipt(ledger, entity, "legacy contact correction", legacy=key)

    async def follow(self, note: NoteDocument, before_hash: str) -> None:
        """A store-owned filing rewrite carries unchanged quoted claims to its new bytes."""
        async with self.store.maintenance.shared(), self.lock:
            ledger = self.load()
            changed = False
            updated_entities: set[str] = set()
            metadata = [
                json.dumps(value, ensure_ascii=False, default=str)
                for value in note.frontmatter.values()
            ]
            for entity in ledger.entities.values():
                for fact in entity.facts:
                    ev = fact.evidence
                    if ev.note_id != note.id:
                        continue
                    texts = metadata if fact.origin == "metadata" else [note.body]
                    moved = ev.path != note.path
                    rewritten = ev.note_hash == before_hash and (
                        not ev.quote
                        or ev.source_versions
                        or any(ev.quote in text for text in texts)
                    )
                    if moved or rewritten:
                        ev.path = note.path
                        if rewritten:
                            ev.note_hash = note.content_hash
                        entity.version += 1
                        changed = True
                        updated_entities.add(entity.id)
            if changed:
                self.save(ledger)
                # Dossier pages carry path-qualified evidence links. Refresh
                # them as part of filing, rather than leaving stale links until
                # the next reconciliation pass.
                for entity_id in sorted(updated_entities):
                    self.project(ledger, ledger.entities[entity_id])
                self.save(ledger)
            for job in self.store.context.jobs():
                if (
                    job.purpose == "dossier"
                    and job.note_id == note.id
                    and job.note_hash == before_hash
                ):
                    job.note_hash, job.path = note.content_hash, note.path
                    self.store.context.save_job(job)

    def move_checkpoint(self, step: str) -> None:
        """Test seam for interruption between durable migration steps."""

    async def migrate_page_paths(self, ledger: EntityLedger) -> dict[str, str]:
        """Resume journaled email-page moves while the filing lock is held."""
        index: dict[str, dict[str, set[str]]] | None = None
        unreadable: list[str] = []
        blocked: dict[str, str] = {}
        for entity in list(ledger.entities.values()):
            if entity.retired_at or entity.redirect:
                continue
            if entity.page_move is None:
                old_stem = Path(entity.path).stem
                legacy = any(
                    old_stem == f"{sanitize_stem(address)[:90]} {entity.id}"
                    for address in entity.emails
                )
                if not legacy or any(
                    receipt.get("entity_id") == entity.id and receipt.get("action") == "page moved"
                    for receipt in ledger.receipts
                ):
                    continue
                folder = "People" if entity.kind == "person" else "Companies"
                stem = sanitize_stem(entity.name)[:90]
                while len(stem.encode("utf-8")) > 210:
                    stem = stem[:-1]
                new = f"{folder}/{stem}.md"
                if (
                    any(
                        e.id != entity.id and e.path.casefold() == new.casefold()
                        for e in ledger.entities.values()
                    )
                    or safe_path(self.store.notes_root, new).exists()
                ):
                    new = f"{folder}/{stem} {entity.id}.md"
                old_file = safe_path(self.store.notes_root, entity.path)
                if not old_file.exists():
                    continue
                original = old_file.read_bytes()
                if index is None:
                    index, unreadable = await self.link_index(ledger)
                old_target = entity.path.removesuffix(".md")
                holders = [
                    index[target]
                    for target in (old_target, Path(old_target).name)
                    if target in index
                ]
                pages = sorted(set(unreadable).union(*(h["blocked"] for h in holders)))
                if pages:
                    blocked[entity.id] = (
                        "These pages could not be updated or scanned for links to this dossier: "
                        + ", ".join(pages[:3])
                        + (f" and {len(pages) - 3} more" if len(pages) > 3 else "")
                        + "; resolve them and the move resumes"
                    )
                    continue
                linked_notes = set().union(*(h["note"] for h in holders))
                linked_dossiers = set().union(*(h["dossier"] for h in holders)) - {entity.id}
                notes = sorted(
                    {f.evidence.note_id for f in entity.facts if f.evidence.note_id}
                    | set(linked_notes)
                )
                dossiers = sorted(
                    {
                        e.id
                        for e in ledger.entities.values()
                        if e.id != entity.id and any(f.target == entity.id for f in e.facts)
                    }
                    | set(linked_dossiers)
                )
                entity.page_move = {
                    "old": entity.path,
                    "new": new,
                    "original": base64.b64encode(original).decode(),
                    "notes": notes,
                    "dossiers": dossiers,
                    "snapshots": {},
                }
                self.save(ledger)
                self.move_checkpoint("intent")
            plan = entity.page_move
            old, new = plan["old"], plan["new"]
            old_file = safe_path(self.store.notes_root, old)
            new_file = safe_path(self.store.notes_root, new)
            original = base64.b64decode(plan["original"], validate=True)
            if not new_file.exists():
                if not old_file.exists() or old_file.read_bytes() != original:
                    entity.problem = (
                        "Dossier changed during its move; retry after resolving the copies"
                    )
                    continue
                create_exclusive_bytes(new_file, original)
            elif new_file.read_bytes() != original:
                entity.problem = "Dossier move destination changed; resolve the copies"
                continue
            self.move_checkpoint("copy")
            for note_id in plan["notes"]:
                await self._rewrite_move_note(ledger, entity, note_id)
            for identity in plan["dossiers"]:
                other = ledger.entities.get(identity)
                if other and not other.retired_at:
                    self._rewrite_move_dossier(ledger, entity, other)
            self.move_checkpoint("links")
            atomic_write_text(
                self.root / "moves" / f"{entity.id}.json",
                json.dumps(plan, ensure_ascii=False, sort_keys=True) + "\n",
            )
            if old_file.exists():
                if old_file.read_bytes() != original or new_file.read_bytes() != original:
                    entity.problem = "Dossier changed during its move; resolve the copies"
                    continue
                old_file.unlink()
                sync_directory(old_file.parent)
            self.move_checkpoint("remove")
            entity.path, entity.page_move, entity.problem = new, None, None
            self.receipt(ledger, entity, "email page migrated", old_path=old)
            self.save(ledger)
            self.move_checkpoint("complete")
        return blocked

    async def link_index(
        self, ledger: EntityLedger
    ) -> tuple[dict[str, dict[str, set[str]]], list[str]]:
        root = self.store.notes_root
        async with self.store.session_factory() as session:
            rows = (await session.execute(sa.select(Note.id, Note.path, Note.state))).all()
        candidates = [
            ("note" if row.state == "ok" else "blocked", row.id, row.path) for row in rows
        ] + [("dossier", e.id, e.path) for e in ledger.entities.values() if not e.retired_at]

        def scan() -> tuple[dict[str, dict[str, set[str]]], list[str]]:
            index: dict[str, dict[str, set[str]]] = {}
            unreadable: list[str] = []
            for kind, identity, relative in candidates:
                try:
                    text = safe_path(root, relative).read_text(encoding="utf-8")
                except FileNotFoundError:
                    continue
                except (OSError, UnicodeError):
                    unreadable.append(relative)
                    continue
                except ValueError:
                    continue
                for target in {item.removesuffix(".md") for item in WIKI_TARGET.findall(text)}:
                    index.setdefault(target, {"note": set(), "dossier": set(), "blocked": set()})[
                        kind
                    ].add(relative if kind == "blocked" else identity)
            return index, unreadable

        return await asyncio.to_thread(scan)

    def _move_replace(
        self, ledger: EntityLedger, entity: Entity, path: Path
    ) -> tuple[bytes, bytes]:
        plan = entity.page_move
        assert plan is not None
        for _ in range(5):
            raw = path.read_bytes()
            changed = rewrite_dossier_links(raw.decode("utf-8"), plan["old"], plan["new"]).encode(
                "utf-8"
            )
            if raw == changed:
                return raw, raw
            plan["snapshots"][str(path.relative_to(self.store.notes_root))] = base64.b64encode(
                raw
            ).decode()
            self.save(ledger)
            staged = stage_bytes(path, changed)
            try:
                if path.read_bytes() != raw:
                    continue
                commit_staged(staged, path)
                return raw, changed
            finally:
                staged.unlink(missing_ok=True)
        raise ValueError("A linked page kept changing during the dossier move")

    async def _rewrite_move_note(self, ledger: EntityLedger, entity: Entity, identity: str) -> None:
        from coppermind_store.indexer import index_note
        from coppermind_store.notes import _jsonable, _mirror_columns, _title_of

        plan = entity.page_move
        assert plan is not None

        async with (
            self.store._lock_for(identity),
            self.store.session_factory() as session,
            session.begin(),
        ):
            row = await session.get(Note, identity)
            if row is None or row.state != "ok":
                return
            path = safe_path(self.store.notes_root, row.path)
            before, after = self._move_replace(ledger, entity, path)
            if before == after:
                snapshot = plan["snapshots"].get(row.path)
                if not snapshot:
                    return
                saved = base64.b64decode(snapshot, validate=True)
                if (
                    rewrite_dossier_links(saved.decode(), plan["old"], plan["new"]).encode()
                    != after
                ):
                    return
                before = saved
            fields, body = fm.parse(after.decode("utf-8"))
            digest_after = content_hash(after)
            now = datetime.now(UTC)
            await session.execute(
                sa.update(Note)
                .where(Note.id == identity)
                .values(
                    content_hash=digest_after,
                    size_bytes=len(after),
                    mtime=now,
                    frontmatter=_jsonable(fields),
                    **_mirror_columns(fields, self.store.control.schema()),
                    updated_at=now,
                )
            )
            await index_note(
                session,
                note_id=identity,
                path=row.path,
                title=_title_of(body, path),
                body=body,
                version=digest_after,
                now=now,
                notes_folder=self.store.control.settings().notes.notes_folder,
            )
            for subject in ledger.entities.values():
                for fact in subject.facts:
                    if (
                        fact.evidence.note_id == identity
                        and fact.evidence.note_hash == content_hash(before)
                    ):
                        fact.evidence.note_hash = digest_after
                        fact.evidence.quote = rewrite_dossier_links(
                            fact.evidence.quote,
                            plan["old"],
                            plan["new"],
                        )
            for job in self.store.context.jobs():
                if job.note_id == identity and job.note_hash == content_hash(before):
                    job.note_hash = digest_after
                    self.store.context.save_job(job)
            self.save(ledger)

    def _rewrite_move_dossier(self, ledger: EntityLedger, entity: Entity, other: Entity) -> None:
        plan = entity.page_move
        assert plan is not None
        path = safe_path(self.store.notes_root, other.path)
        if not path.exists():
            return
        before, after = self._move_replace(ledger, entity, path)
        if before == after:
            snapshot = plan["snapshots"].get(other.path)
            if snapshot:
                saved = base64.b64decode(snapshot, validate=True)
                if (
                    rewrite_dossier_links(saved.decode(), plan["old"], plan["new"]).encode()
                    == after
                ):
                    before = saved
        if before != after and other.generated is not None:
            try:
                _, old_block = dossier_parts(before.decode(), other)
                _, new_block = dossier_parts(after.decode(), other)
            except ValueError:
                return
            if other.generated == old_block:
                other.generated = new_block
                self.save(ledger)

    def adopt_company_pages(self, ledger: EntityLedger) -> None:
        """Give each company that has no page of its own the page its owner already wrote.

        A company gets a page in `Companies/`. Where its owner already keeps one, named for
        the company or one of its aliases, that page becomes the company's: it gets the hidden
        marker at its end and nothing else is touched, so everything on it stays the owner's.
        One page and one company have to match each other and nothing else, or nothing is
        claimed and the company is given a page of its own beside it.
        """
        waiting = [
            e
            for e in ledger.entities.values()
            if e.kind == "company" and e.generated is None and not e.retired_at and not e.redirect
        ]
        if not waiting:
            return
        folder = safe_path(self.store.notes_root, "Companies")
        taken = {e.path.casefold() for e in ledger.entities.values() if e.generated is not None}
        candidates: dict[str, tuple[str, Any, set[str]]] = {}
        if folder.is_dir():
            for path in sorted(folder.rglob("*.md")):
                relative = path.relative_to(self.store.notes_root).as_posix()
                if path.is_symlink() or not path.is_file() or relative.casefold() in taken:
                    continue
                try:
                    text = path.read_text(encoding="utf-8")
                    fields, _ = fm.parse(text)
                except (OSError, UnicodeError, fm.FrontmatterError):
                    continue
                markers = builtins.list(MARKER.finditer(text))
                if len(markers) > 1 or "\0" in text:
                    continue
                names = {path.stem.casefold()}
                if isinstance(fields.get("name"), str):
                    names.add(fields["name"].strip().casefold())
                # None: no marker at all. "": a marker from before markers carried an id,
                # whose page says whose it is in its properties, if it says at all.
                marker = (markers[0].group(1) or fields.get("entity_id") or "") if markers else None
                if not markers and fields.get("entity_id"):
                    continue  # An older page of some other subject: not a page to claim.
                candidates[relative] = (text, marker, names)
        claims: dict[str, builtins.list[Entity]] = {}
        for entity in waiting:
            names = {entity.name.casefold(), *(a.casefold() for a in entity.aliases)}
            own = [r for r, (_, marker, _) in candidates.items() if marker == entity.id]
            for relative in own or [
                r
                for r, (_, marker, found) in candidates.items()
                if not marker and (r == entity.path or found & names)
            ]:
                claims.setdefault(relative, []).append(entity)
        for relative, claimants in claims.items():
            entity = claimants[0]
            if len(claimants) > 1 or sum(entity in found for found in claims.values()) > 1:
                continue
            text, marker, _ = candidates[relative]
            path = safe_path(self.store.notes_root, relative)
            try:
                if marker is None:
                    wanted = text + ("" if text.endswith("\n") or not text else "\n")
                    staged = stage_bytes(path, (wanted + dossier_marker(entity.id)).encode())
                    try:
                        if path.read_bytes() != text.encode():
                            continue  # Its owner is writing in it right now. Next pass.
                        commit_staged(staged, path)
                    finally:
                        staged.unlink(missing_ok=True)
            except OSError:
                continue
            # Whatever already follows the marker is treated as the owner's, never replaced.
            entity.path, entity.generated, entity.pending = relative, "", None
            entity.projection_fields, entity.problem = None, None
            self.receipt(ledger, entity, "page adopted")

    def mark_deleted_pages(self, ledger: EntityLedger) -> None:
        """Know which retired subjects went because their page was deleted, from before
        that was recorded on the subject itself."""
        unmarked = {
            e.id
            for e in ledger.entities.values()
            if e.retired_at and not e.page_deleted and not e.redirect
        }
        if not unmarked:
            return
        last: dict[str, str] = {}
        for receipt in ledger.receipts:
            if receipt.get("entity_id") in unmarked and receipt.get("action") in {
                "page deleted",
                "retire",
                "restore",
            }:
                last[receipt["entity_id"]] = receipt["action"]
        for identity, action in last.items():
            if action == "page deleted":
                ledger.entities[identity].page_deleted = True

    @staticmethod
    def resolved(ledger: EntityLedger, entity: Entity) -> Entity | None:
        """The subject an identity stands for now, through any merges."""
        found: Entity | None = entity
        hops = 0
        while found is not None and found.redirect and hops < len(ledger.entities):
            found, hops = ledger.entities.get(found.redirect), hops + 1
        return found

    def absorb(
        self, ledger: EntityLedger, entity: Entity, target: Entity, *, voice_follows: bool
    ) -> None:
        """Make `entity` part of `target`: its facts, names and addresses, and what points at it.

        The one merge, whether an agent asked for it with a preview or the owner did it by
        hand in their notes. The merged identity stays as a redirect, so a note that still
        names it is read as naming the target, and a later split can take the facts out again.
        """
        positions = {fact.id: index for index, fact in enumerate(target.facts)}
        for fact in entity.facts:
            index = positions.get(fact.id)
            if index is None:
                positions[fact.id] = len(target.facts)
                target.facts.append(fact.model_copy(deep=True))
            elif target.facts[index].state == "withdrawn" and fact.state == "confirmed":
                # A split leaves a withdrawn copy behind; merging back restores the live one.
                target.facts[index] = fact.model_copy(deep=True)
        target.aliases = sorted(set(target.aliases + entity.aliases + [entity.name]))
        target.emails = sorted(set(target.emails + entity.emails))
        entity.redirect = target.id
        from coppermind_store.voice_store import VoiceStore

        if voice_follows:
            VoiceStore(self.store.context).merge_person(entity.id, target.id)
        else:
            VoiceStore(self.store.context).purge({entity.id}, set())
        for other in ledger.entities.values():
            for fact in other.facts:
                if fact.target == entity.id:
                    fact.target = target.id
                    other.version += 1

    def fold(self, ledger: EntityLedger, gone: Entity, keep: Entity, why: str) -> None:
        """The owner deleted one page and kept another that says it is the same subject.

        Everything known about the deleted one follows to the kept one, the saved voice
        included, and notes that linked the deleted page are pointed at the kept one on the
        way out of this pass. The receipt lists what came across, which is what a split needs
        to take it back out. Nothing on the kept page changes but its properties.
        """
        facts = [f.id for f in gone.facts]
        emails, names = list(gone.emails), sorted({gone.name, *gone.aliases})
        self.absorb(ledger, gone, keep, voice_follows=True)
        # Its own name is not also an alias of it.
        keep.aliases = [a for a in keep.aliases if a != keep.name]
        for address in emails:
            keep.held.pop(address, None)
        gone.absent_since, gone.page_deleted, gone.held = None, True, {}
        if gone.generated is not None:
            # Notes that link the deleted page are pointed at the kept one: see repoint_links.
            gone.page_move = {"fold": True, "old": gone.path, "snapshots": {}}
        self.receipt(
            ledger, gone, "folded by hand", target=keep.id, why=why, facts=facts, emails=emails
        )
        self.receipt(
            ledger,
            keep,
            "folded by hand",
            source=gone.id,
            why=why,
            facts=facts,
            emails=emails,
            names=names,
        )

    def read_back(
        self, ledger: EntityLedger, pages: dict[str, dict[str, Any]], watch: Watch
    ) -> None:
        """Take in the `email`, `aliases` and `domains` each page's owner changed by hand.

        What a page lists is what recognises its subject. Everything taken off a page is
        dropped first, across all pages, so an address moved from one page to another in one
        sitting simply moves. Then what was added is taken in. An address or name that
        belongs to someone whose page is deleted folds them into this page. An address
        another page still lists is left with both, and nothing is written on either page.
        """
        live = [
            e
            for e in ledger.entities.values()
            if e.id in pages and not e.retired_at and not e.redirect
        ]
        self._taken = {e.id for e in live}
        changed: set[str] = set()
        for entity in live:
            prior = entity.projection_fields or {}
            fields = pages[entity.id]
            emptied = []
            shown = prior.get("aliases")
            page = listed(fields, "aliases")
            if cleared(fields, "aliases", shown):
                page = []
                emptied.append("aliases")
            if page is not None and isinstance(shown, list):
                dropped = (set(shown) & set(entity.aliases)) - set(page)
                if dropped:
                    entity.aliases = [a for a in entity.aliases if a not in dropped]
                    changed.add(entity.id)
            shown = prior.get("email")
            page = listed(fields, "email")
            if entity.kind == "person" and cleared(fields, "email", shown):
                page = []
                emptied.append("email")
            if entity.kind == "person" and page is not None and isinstance(shown, list):
                stated = members("email", page)
                dropped = (set(shown) & set(entity.emails)) - stated
                if dropped:
                    entity.emails = [a for a in entity.emails if a not in dropped]
                    changed.add(entity.id)
            if emptied:
                # A property its owner deleted lists nothing now, so nothing is taken off
                # it a second time if the subject is given that value again some other way.
                entity.projection_fields = {**prior, **dict.fromkeys(emptied, [])}
        # Which pages list each address, and which carry each name: something two pages say
        # is never settled in favour of either.
        listing: dict[str, set[str]] = {}
        naming: dict[str, set[str]] = {}
        for entity in live:
            typed = (listed(pages[entity.id], "email") or []) + (
                listed(pages[entity.id], "aliases") or []
            )
            if entity.kind == "person":
                for address in {a for a in map(email, typed) if a} | set(entity.emails):
                    listing.setdefault(address, set()).add(entity.id)
            for name in {
                entity.name,
                *entity.aliases,
                *(listed(pages[entity.id], "aliases") or []),
            }:
                naming.setdefault(entity.kind + ":" + name.casefold(), set()).add(entity.id)
        for entity in live:
            if entity.redirect:
                continue  # Folded into another page earlier in this same pass.
            fields = pages[entity.id]
            added_names = [
                name
                for name in listed(fields, "aliases") or []
                if name not in entity.aliases
                and name != entity.name
                and len(name) <= 200
                and not any(c in name for c in "\n\r\0")
            ]
            if added_names and len(entity.aliases) + len(added_names) <= 100:
                entity.aliases = sorted({*entity.aliases, *added_names})
                changed.add(entity.id)
            else:
                added_names = []
            stated = set()
            if entity.kind == "person":
                # An address typed among the aliases recognises the person as well.
                typed = (listed(fields, "email") or []) + added_names
                stated = {a for a in map(email, typed) if a}
                on_page = {a for a in map(email, listed(fields, "email") or []) if a}
                for address in sorted(set(entity.held) - on_page):
                    del entity.held[address]
            for address in sorted(stated - set(entity.emails)):
                other = next(
                    (
                        e
                        for e in ledger.entities.values()
                        if e.id != entity.id and not e.redirect and address in e.emails
                    ),
                    None,
                )
                if listing.get(address, set()) - {entity.id} or (
                    other is not None and not other.retired_at
                ):
                    # Another page lists it too. Neither is given it, and nobody is merged.
                    if address not in entity.held:
                        entity.held[address] = Held(since=watch.now)
                elif other is None:
                    entity.held.pop(address, None)
                    if len(entity.emails) < 100:
                        entity.emails = sorted({*entity.emails, address})
                        changed.add(entity.id)
                elif other.retired_at and other.page_deleted:
                    # That person's page is deleted, and only this page has their address.
                    self.fold(ledger, other, entity, "address")
            # A name just added to this page that was the name of a deleted page, or for a
            # company a domain just typed here that a deleted company had: the same subject,
            # as long as this is the only page that says so.
            names = {
                name.casefold()
                for name in added_names
                if naming.get(entity.kind + ":" + name.casefold()) == {entity.id}
            }
            sharing = domain_owners(ledger)
            typed_domains = {
                domain for domain in entity.typed_domains if sharing.get(domain) == {entity.id}
            }
            entity.typed_domains = []
            for other in list(ledger.entities.values()):
                if (
                    other.id == entity.id
                    or other.kind != entity.kind
                    or other.redirect
                    or not (other.retired_at and other.page_deleted)
                ):
                    continue
                if other.name.casefold() in names:
                    self.fold(ledger, other, entity, "name")
                elif typed_domains & set(company_domains(other, ledger)):
                    self.fold(ledger, other, entity, "domain")
        for identity in sorted(changed):
            self.receipt(ledger, ledger.entities[identity], "page properties")

    def settle(
        self,
        ledger: EntityLedger,
        pages: dict[str, dict[str, Any]],
        seen: dict[str, bytes | None],
        watch: Watch,
    ) -> None:
        """Decide what a deleted page means, once its absence may be believed.

        If exactly one page that is still there says it is the same subject, the deleted one
        folds into it: by listing one of the deleted page's addresses (a company: sharing a
        domain), or its name as an alias, or by having the same exact name as a deleted page
        that had no address of its own. Otherwise it is simply removed, and stays removed.
        """
        present = [
            e
            for e in ledger.entities.values()
            if seen.get(e.id) is not None and not e.retired_at and not e.redirect
        ]
        tended = [
            e
            for e in ledger.entities.values()
            if e.generated is not None and not e.retired_at and not e.redirect
        ]
        for gone in list(ledger.entities.values()):
            if (
                gone.absent_since is None
                or gone.retired_at
                or gone.redirect
                or seen.get(gone.id, b"") is not None
                or not watch.gone(gone.absent_since)
            ):
                continue
            others = [e for e in present if e.kind == gone.kind and e.id != gone.id]
            if not others and sum(e.kind == gone.kind for e in tended) > 1:
                # Every page of its kind is gone at once. That is a folder that did not
                # arrive, not its owner deleting everyone, whatever the other notes say.
                continue
            if gone.kind == "person":
                marks = set(gone.emails)
                by_mark = [e for e in others if marks & set(e.held)]
            else:
                marks = set(company_domains(gone, ledger))
                by_mark = [e for e in others if marks & set(company_domains(e, ledger))]
            name = gone.name.casefold()
            # A page that lists the deleted one's name among its aliases says they are the
            # same. A page that merely has the same name says so only for someone who had
            # nothing but a name: two people with their own addresses can share one.
            by_name = [
                e
                for e in others
                if name in {a.casefold() for a in e.aliases}
                or (name == e.name.casefold() and not gone.emails)
            ]
            if len(by_mark) == 1:
                self.fold(
                    ledger, gone, by_mark[0], "address" if gone.kind == "person" else "domain"
                )
            elif not by_mark and len(by_name) == 1:
                self.fold(ledger, gone, by_name[0], "name")
            else:
                gone.retired_at, gone.page_deleted, gone.absent_since = (
                    datetime.now(UTC),
                    True,
                    None,
                )
                gone.held = {}
                from coppermind_store.voice_store import VoiceStore

                VoiceStore(self.store.context).purge({gone.id}, set())
                self.receipt(ledger, gone, "page deleted")

    def removed_namesake(
        self, ledger: EntityLedger, kind: str, name: str
    ) -> tuple[Entity | None, bool]:
        """Where a mention by name alone goes when a page with that exact name was deleted.

        Returns the subject to use, and whether the mention is refused. A deleted page stays
        deleted: the name lands on the page its subject was folded into, or on the one page
        that carries the name now, and otherwise on nobody. It never makes the page again.
        """
        key = name.strip().casefold()
        gone = [
            e
            for e in ledger.entities.values()
            if e.kind == kind and e.name.casefold() == key and (e.redirect or e.retired_at)
        ]
        if not gone:
            return None, False
        targets = {
            e.id: e
            for e in ledger.entities.values()
            if e.kind == kind
            and not e.retired_at
            and not e.redirect
            and key in {e.name.casefold(), *(a.casefold() for a in e.aliases)}
        }
        for entity in gone:
            target = self.resolved(ledger, entity)
            if target is not None and not target.retired_at and not target.redirect:
                targets[target.id] = target
        if len(targets) == 1:
            return next(iter(targets.values())), False
        return None, True

    async def repoint_links(self, ledger: EntityLedger) -> None:
        """Point notes that linked a folded page at the page it was folded into.

        Runs with the filing lock held, after the fold is saved, and picks up where it left
        off: a note that cannot be rewritten now is tried again on the next pass, and until
        then its link still reads as the kept subject, because the deleted one redirects.
        """
        from coppermind.store_protocol import StoreError as Failure

        index: dict[str, dict[str, set[str]]] | None = None
        for entity in list(ledger.entities.values()):
            plan = entity.page_move
            if not plan or not plan.get("fold"):
                continue
            keep = self.resolved(ledger, entity)
            if keep is None or keep.id == entity.id or keep.retired_at or keep.redirect:
                entity.page_move = None  # Split apart or removed since: nothing to point at.
                self.save(ledger)
                continue
            plan["new"] = keep.path
            if "notes" not in plan:
                if index is None:
                    index, _ = await self.link_index(ledger)
                old = plan["old"].removesuffix(".md")
                holders = [index[t] for t in (old, Path(old).name) if t in index]
                plan["notes"] = sorted(set().union(*(h["note"] for h in holders)))
                # The kept page is its owner's: a link they wrote there is left as written.
                plan["dossiers"] = sorted(
                    set().union(*(h["dossier"] for h in holders)) - {entity.id, keep.id}
                )
                self.save(ledger)
            try:
                for note_id in plan["notes"]:
                    await self._rewrite_move_note(ledger, entity, note_id)
                for identity in plan["dossiers"]:
                    other = ledger.entities.get(identity)
                    if other and not other.retired_at and not other.redirect:
                        self._rewrite_move_dossier(ledger, entity, other)
            except (OSError, ValueError, UnicodeError, fm.FrontmatterError, Failure):
                continue
            entity.page_move = None
            self.receipt(
                ledger, entity, "links repointed", notes=len(plan["notes"]), new_path=keep.path
            )
            self.save(ledger)

    async def refresh_locked(self, ledger: EntityLedger, watch: Watch | None = None) -> None:
        before = ledger.model_dump_json()
        self._taken, self._strays = set(), {}
        self.adopt_company_pages(ledger)
        self.mark_deleted_pages(ledger)
        for entity in ledger.entities.values():
            if entity.kind == "person" and entity.automatic and entity.name in entity.emails:
                address = entity.name
                entity.name = email_name(address)
                entity.aliases = sorted(set(entity.aliases + [address]))
                self.receipt(ledger, entity, "readable email name")
        # Obsidian moves a page without changing its identity. Find missing pages by
        # their entity_id before treating absence as a deletion.
        absent = {
            e.id: e
            for e in ledger.entities.values()
            if e.generated is not None
            and not e.retired_at
            and not e.redirect
            and e.page_move is None
            and not safe_path(self.store.notes_root, e.path).exists()
        }
        # Reading every file to find a moved page is done when a page first goes absent, and
        # once more before its absence is taken as a deletion, not on every pass in between.
        missing = {
            identity: e
            for identity, e in absent.items()
            if identity not in self._searched
            or (watch is not None and e.absent_since is not None and watch.gone(e.absent_since))
        }
        self._searched |= set(missing)
        found: dict[str, list[str]] = {identity: [] for identity in missing}
        guessed: dict[str, list[str]] = {identity: [] for identity in missing}
        ambiguous: set[str] = set()
        if missing:
            from coppermind_store.reconciler import _IGNORED_DIRECTORIES

            trash = self.store.control.settings().notes.trash_folder.strip("/")
            root = self.store.notes_root
            for parent, directories, files in os.walk(root, followlinks=False):
                relative_parent = Path(parent).relative_to(root).as_posix()
                directories[:] = [
                    name
                    for name in directories
                    if name not in _IGNORED_DIRECTORIES
                    and (name if relative_parent == "." else f"{relative_parent}/{name}") != trash
                ]
                for name in files:
                    if not name.endswith(".md"):
                        continue
                    path = Path(parent) / name
                    try:
                        if path.is_symlink():
                            continue
                        text = path.read_text()
                        fields, _ = fm.parse(text)
                        markers = list(MARKER.finditer(text))
                        if len(markers) > 1:
                            continue
                        identity = markers[0].group(1) if markers else None
                        legacy_id = fields.get("entity_id")
                        if identity and legacy_id and identity != legacy_id:
                            continue
                        identity = identity or legacy_id
                        relative = path.relative_to(root)
                        if isinstance(identity, str) and identity in found:
                            found[identity].append(relative.as_posix())
                        elif not identity and relative.parts[0] in FOLDERS:
                            matches = [
                                e.id
                                for e in ledger.entities.values()
                                if e.generated
                                and text.endswith(e.generated)
                                and matches_identity(
                                    fields,
                                    e,
                                    company_domains(e, ledger) if e.kind == "company" else [],
                                )
                            ]
                            if len(matches) > 1:
                                ambiguous.update(i for i in matches if i in found)
                            elif matches and matches[0] in guessed:
                                guessed[matches[0]].append(relative.as_posix())
                    except (OSError, UnicodeError, fm.FrontmatterError):
                        continue
            for identity, paths in found.items():
                paths[:] = paths or guessed[identity]
                entity = missing[identity]
                if identity in ambiguous:
                    entity.problem = (
                        "Dossier identity matches multiple pages; resolve the ambiguity"
                    )
                    continue
                if len(paths) == 1:
                    old = entity.path
                    entity.path = paths[0]
                    old_stem = Path(old).stem
                    new_stem = Path(entity.path).stem
                    if old_stem != new_stem:
                        rename(entity, new_stem)
                    self.receipt(ledger, entity, "page moved", old_path=old)
                elif len(paths) > 1:
                    entity.problem = "Multiple pages have this dossier identity; resolve the copies"
        # Import device corrections before adding/retracting metadata contributions.
        seen: dict[str, bytes | None] = {}
        pages: dict[str, dict[str, Any]] = {}
        for entity in list(ledger.entities.values()):
            if entity.page_move is not None:
                continue
            if entity.id in ambiguous:
                continue
            if entity.id in found and len(found[entity.id]) > 1:
                continue
            try:
                seen[entity.id] = self.observe(ledger, entity, watch, pages)
            except (OSError, ValueError, UnicodeError, fm.FrontmatterError):
                entity.problem = "Dossier page identity, delimiter or path needs repair"
        if watch is not None:
            # What the owner corrected by hand: only on a pass that saw the whole notes
            # filesystem, because it concludes things from pages that are not there.
            self.read_back(ledger, pages, watch)
            self.settle(ledger, pages, seen, watch)
        notes = await self.notes()
        source_notes = {
            fact.evidence.note_id
            for entity in ledger.entities.values()
            for fact in entity.facts
            if fact.evidence.source_versions and fact.evidence.note_id in notes
        }
        versions = {}
        for identity in source_notes:
            try:
                versions[identity] = (await self.store.context.selected_sources(identity))[0]
            except NotFound:
                versions[identity] = {}
            except StoreError:
                continue
        self.contribute(ledger, notes, versions)
        await self.migrate(ledger)
        # A company a note has just named may already have a page its owner wrote.
        self.adopt_company_pages(ledger)
        owners = domain_owners(ledger)
        for entity in ledger.entities.values():
            if entity.page_move is not None:
                continue
            if entity.id in ambiguous:
                continue
            if entity.id in found and len(found[entity.id]) > 1:
                continue
            self.project(ledger, entity, seen, owners)
        if ledger.model_dump_json() != before:
            self.save(ledger)
        await self.mirror(ledger, seen)

    async def refresh(self, watch: Watch | None = None) -> None:
        """Bring pages and the ledger together.

        `watch` comes from a complete reconciliation pass and is what lets a page's absence be
        believed, and its owner's corrections on other pages be acted on. Every other caller
        leaves it out, and then a page that is not there is neither removed nor written again.
        """
        async with self.store.maintenance.shared(), self.store._filing_lock, self.lock:
            ledger = self.load()
            await self.refresh_locked(ledger, watch)
            revision = ledger.revision
            blocked = await self.migrate_page_paths(ledger)
            await self.repoint_links(ledger)
            if ledger.revision != revision:
                await self.refresh_locked(ledger, watch)
            if blocked:
                for identity, problem in blocked.items():
                    ledger.entities[identity].problem = problem
                self.save(ledger)

    def personal_text(self, entity: Entity, seen: dict[str, bytes | None] | None = None) -> str:
        if seen is not None and entity.id in seen:
            raw = seen[entity.id]
            if not raw:
                return ""
            try:
                head, block = dossier_parts(raw.decode(), entity)
                return fm.parse(head)[1] + split_block(entity, block)[1]
            except (ValueError, UnicodeError, fm.FrontmatterError):
                return ""
        try:
            text = safe_path(self.store.notes_root, entity.path).read_text()
            fields, _ = fm.parse(text)
            if fields.get("entity_id") not in (None, entity.id):
                return ""
            head, block = dossier_parts(text, entity)
            return fm.parse(head)[1] + split_block(entity, block)[1]
        except (OSError, ValueError, UnicodeError, fm.FrontmatterError):
            return ""

    async def mirror(
        self, ledger: EntityLedger, seen: dict[str, bytes | None] | None = None
    ) -> None:
        async with self.store.session_factory() as session, session.begin():
            await session.execute(
                sa.delete(EntityRecord).where(EntityRecord.id.not_in(ledger.entities))
            )
            await session.execute(
                sa.delete(SearchDocument).where(
                    SearchDocument.kind == "entity", SearchDocument.ref_id.not_in(ledger.entities)
                )
            )
            held_records = {
                row.id: (row.kind, row.name, row.version, row.active, row.record)
                for row in (await session.execute(sa.select(EntityRecord))).scalars()
            }
            held_documents = {
                row.ref_id: (row.path, row.title, row.body, row.version)
                for row in (
                    await session.execute(
                        sa.select(SearchDocument).where(SearchDocument.kind == "entity")
                    )
                ).scalars()
            }
            for entity in ledger.entities.values():
                record = public(entity)
                inactive = bool(entity.retired_at or entity.redirect)
                body = (
                    None
                    if inactive
                    else self.personal_text(entity, seen) + render(entity, ledger, search=True)
                )
                values = dict(
                    id=entity.id,
                    kind=entity.kind,
                    name=entity.name,
                    version=entity.version,
                    active=not inactive,
                    record=record,
                )
                if held_records.get(entity.id) != (
                    entity.kind,
                    entity.name,
                    entity.version,
                    not inactive,
                    record,
                ):
                    stmt = insert(EntityRecord).values(**values)
                    await session.execute(
                        stmt.on_conflict_do_update(index_elements=[EntityRecord.id], set_=values)
                    )
                if body is None:
                    await session.execute(
                        sa.delete(SearchDocument).where(
                            SearchDocument.kind == "entity", SearchDocument.ref_id == entity.id
                        )
                    )
                    continue
                if held_documents.get(entity.id) == (
                    entity.path,
                    entity.name,
                    body,
                    str(entity.version),
                ):
                    continue
                values = dict(
                    kind="entity",
                    ref_id=entity.id,
                    path=entity.path,
                    title=entity.name,
                    body=body,
                    version=str(entity.version),
                    indexed_at=datetime.now(UTC),
                )
                stmt = insert(SearchDocument).values(**values)
                await session.execute(
                    stmt.on_conflict_do_update(
                        index_elements=[SearchDocument.kind, SearchDocument.ref_id], set_=values
                    )
                )

    async def list(self, query: EntityQuery) -> dict[str, Any]:
        async with self.store.maintenance.shared(), self.lock:
            ledger = self.load()
            signature = digest(query.model_dump(exclude={"cursor", "limit"}))[:16]
            after = ""
            if query.cursor:
                prefix, _, after = query.cursor.partition(":")
                if prefix != signature:
                    raise ValidationFailed(["cursor belongs to different entity filters"])
            items = []
            for entity in sorted(ledger.entities.values(), key=lambda e: e.id):
                if (
                    entity.id <= after
                    or bool(entity.retired_at or entity.redirect) != query.retired
                ):
                    continue
                if query.kind and entity.kind != query.kind:
                    continue
                if query.alias and query.alias.casefold() not in {
                    a.casefold() for a in entity.aliases
                }:
                    continue
                haystack = " ".join([entity.name, *entity.aliases, *entity.emails]).casefold()
                if query.q.casefold() not in haystack:
                    continue
                if (query.relationship or query.target) and not any(
                    (not query.relationship or f.predicate == query.relationship)
                    and (not query.target or f.target == query.target)
                    for f in active_facts(entity, ledger)
                ):
                    continue
                items.append(public(entity))
            page = items[: query.limit]
            cursor = signature + ":" + page[-1]["id"] if len(items) > query.limit else None
            return {"items": page, "next_cursor": cursor}

    async def get(self, identity: str) -> dict[str, Any]:
        async with self.store.maintenance.shared(), self.lock:
            ledger = self.load()
            if identity not in ledger.entities:
                raise NotFound(identity)
            return public(ledger.entities[identity]) | {
                "personal_text": self.personal_text(ledger.entities[identity])
            }

    async def create(self, request: EntityInput) -> dict[str, Any]:
        async with self.store.maintenance.shared(), self.lock:
            ledger = self.load()
            entity = self.make(ledger, request)
            self.receipt(ledger, entity, "created")
            # A company its owner already wrote a page for takes that page, not a second one.
            self.adopt_company_pages(ledger)
            self.save(ledger)
            self.project(ledger, entity)
            self.save(ledger)
            await self.mirror(ledger)
            return public(entity)

    async def change(self, identity: str, change: EntityChange) -> dict[str, Any]:
        async with self.store.maintenance.shared(), self.lock:
            ledger = self.load()
            await self.refresh_locked(ledger)
            if identity not in ledger.entities:
                raise NotFound(identity)
            entity = ledger.entities[identity]
            if entity.version != change.version:
                raise VersionConflict(str(entity.version))
            if (entity.retired_at or entity.redirect) and change.action != "restore":
                raise ValidationFailed(["restore this dossier before changing it"])
            if change.action in {"merge", "merge-preview", "split", "split-preview"}:
                return await self.identity(ledger, entity, change)
            fact = next((f for f in entity.facts if f.id == change.fact_id), None)
            if change.action in {"correct", "withdraw"} and fact is None:
                raise ValidationFailed(["fact_id must name a fact on this dossier"])
            if change.target and (
                change.target not in ledger.entities
                or ledger.entities[change.target].retired_at
                or ledger.entities[change.target].redirect
            ):
                raise ValidationFailed(["target must name an active dossier"])
            if change.action == "rename":
                rename(entity, change.name or "")
            elif change.action == "aliases":
                candidate = EntityInput(
                    kind=entity.kind,
                    name=entity.name,
                    aliases=entity.aliases if change.aliases is None else change.aliases,
                    emails=entity.emails if change.emails is None else change.emails,
                )
                addresses = [email(a) for a in candidate.emails]
                if None in addresses or any(
                    set(addresses) & set(e.emails)
                    for e in ledger.entities.values()
                    if e.id != identity and not e.redirect
                ):
                    raise ValidationFailed(
                        ["email is invalid or already belongs to another dossier"]
                    )
                entity.aliases, entity.emails = candidate.aliases, [a for a in addresses if a]
            elif change.action == "claim":
                if not change.note_id or not change.quote.strip():
                    raise ValidationFailed(
                        ["claims need a reviewed note and an exact prose quotation"]
                    )
                note = await self.store.get_note(change.note_id)
                if (
                    note.frontmatter.get(self.store.control.schema().role("reviewed_key"))
                    is not True
                    or change.quote not in note.body
                ):
                    raise ValidationFailed(["claim evidence must quote the current reviewed note"])
                entity.facts.append(
                    Fact(
                        id=new_id(),
                        predicate=change.predicate,
                        value=change.value,
                        target=change.target,
                        state="confirmed",
                        origin="prose",
                        created_at=datetime.now(UTC),
                        evidence=Evidence(
                            note_id=note.id,
                            path=note.path,
                            note_hash=note.content_hash,
                            quote=change.quote,
                            date=str(note.frontmatter.get("date", "")),
                            extraction_version="agent-v1",
                        ),
                    )
                )
            elif change.action == "add":
                # A fact its owner typed in Admin. It stands on their word, like a correction.
                self.correction(
                    entity, change.predicate, change.value, change.model_dump_json().encode()
                )
            elif change.action == "correct":
                self.correction(
                    entity,
                    change.predicate,
                    change.value,
                    change.model_dump_json().encode(),
                    fact,
                    change.target,
                )
            elif change.action == "withdraw":
                assert fact is not None
                fact.state = "withdrawn"
                fact.withdrawn_for = None
            elif change.action == "retire":
                entity.retired_at, entity.page_deleted = datetime.now(UTC), False
                from coppermind_store.voice_store import VoiceStore

                VoiceStore(self.store.context).purge({entity.id}, set())
            elif change.action == "restore":
                if entity.redirect:
                    raise ValidationFailed(
                        ["merged IDs remain redirects; preview a split to separate facts"]
                    )
                entity.retired_at, entity.page_deleted = None, False
                # Explicit restore permits recreation of a deleted page.
                if not safe_path(self.store.notes_root, entity.path).exists():
                    entity.generated, entity.pending = None, None
            self.receipt(ledger, entity, change.action, fact_id=change.fact_id)
            self.save(ledger)
            self.project(ledger, entity)
            self.save(ledger)
            await self.mirror(ledger)
            return public(entity)

    async def identity(
        self, ledger: EntityLedger, entity: Entity, change: EntityChange
    ) -> dict[str, Any]:
        splitting = change.action.startswith("split")
        target = ledger.entities.get(change.target or "")
        if not splitting and (
            target is None
            or target.id == entity.id
            or target.retired_at
            or target.redirect
            or target.kind != entity.kind
        ):
            raise ValidationFailed(["choose another active dossier of the same kind"])
        if splitting and (
            not change.name
            or not change.fact_ids
            or not set(change.fact_ids) <= {f.id for f in entity.facts}
        ):
            raise ValidationFailed(["split requires a new name and facts from this dossier"])
        selected = [f for f in entity.facts if not splitting or f.id in change.fact_ids]
        preview = {
            "subject": entity.id,
            "target": target.id if target else None,
            "name": change.name,
            "emails": change.emails,
            "facts": [f.id for f in selected],
            "notes": sorted({f.evidence.note_id for f in selected if f.evidence.note_id}),
            "revision": ledger.revision,
        }
        token = digest(preview)
        if change.action.endswith("-preview"):
            return {"preview": token, "affected": preview, "version": entity.version}
        if change.preview != token:
            raise ValidationFailed(["identity preview changed; preview again before applying"])
        if splitting:
            target = self.make(ledger, EntityInput(kind=entity.kind, name=change.name or ""))
            target.facts.extend(f.model_copy(deep=True) for f in selected)
            for fact in selected:
                fact.state = "withdrawn"
                fact.withdrawn_for = None
            if change.emails:
                if not set(change.emails) <= set(entity.emails):
                    raise ValidationFailed(["split emails must belong to the original dossier"])
                target.emails = sorted(set(change.emails))
                entity.emails = [a for a in entity.emails if a not in change.emails]
        else:
            assert target is not None
            self.absorb(ledger, entity, target, voice_follows=False)
        self.receipt(ledger, entity, change.action, target=target.id, preview=token)
        self.receipt(ledger, target, change.action, source=entity.id)
        self.save(ledger)
        for item in ledger.entities.values():
            self.project(ledger, item)
        self.save(ledger)
        await self.mirror(ledger)
        return public(target)

    def orphaned_by(self, note_ids: set[str]) -> builtins.list[Entity]:
        """Automatic subjects whose only support is in these notes, so they go with them.

        A person or company the owner wrote on, or kept by a correction, stays.
        """
        found = []
        for entity in self.load().entities.values():
            orphan = (
                entity.automatic
                and not entity.personal
                and not entity.redirect
                and bool(entity.facts)
                and all(
                    f.origin != "correction" and f.evidence.note_id in note_ids
                    for f in entity.facts
                )
            )
            if not orphan:
                continue
            path = safe_path(self.store.notes_root, entity.path)
            if path.exists():
                text = path.read_text()
                if len(list(MARKER.finditer(text))) != 1:
                    continue
                try:
                    head, block = dossier_parts(text, entity)
                    wrote = owner_wrote(head)
                    written, tail = split_block(entity, block)
                except (ValueError, fm.FrontmatterError):
                    continue
                if wrote or tail.strip() or written not in {entity.generated, entity.pending}:
                    continue  # A fresh device edit is personal work, even before reconciliation.
            found.append(entity)
        return found

    def purge(
        self, note_ids: set[str], entity_ids: set[str], token: str, *, suppress: bool = True
    ) -> None:
        """Idempotent scrubbing. The caller holds the context and ledger locks.

        `suppress` keeps a removed identity from being made again out of old metadata. A
        subject that only went because its last supporting note was deleted is not that:
        a later note naming the same person must be able to bring them back.
        """
        ledger = self.load()
        if any(r.get("purge") == token for r in ledger.receipts):
            return
        from coppermind_store.voice_store import VoiceStore

        VoiceStore(self.store.context).purge(entity_ids, note_ids)
        for recording in self.store.context.recordings.jobs():
            if self.store.context.recordings.parent_note_id(recording) in note_ids:
                (self.store.context.root / "voice-pending" / (recording.id + ".json")).unlink(
                    missing_ok=True
                )
        for snapshot in (self.root / "moves").glob("*.json"):
            snapshot.unlink()
        for identity in entity_ids:
            entity = ledger.entities.pop(identity, None)
            if entity and suppress:
                ledger.suppressed.extend(digest(address) for address in entity.emails)
                ledger.suppressed.extend(
                    digest([entity.kind, entity.name, f.evidence.note_id])
                    for f in entity.facts
                    if f.evidence.note_id
                )
        for entity in ledger.entities.values():
            entity.facts = [
                f
                for f in entity.facts
                if f.evidence.note_id not in note_ids and f.target not in entity_ids
            ]
            if entity.redirect in entity_ids:
                entity.retired_at, entity.page_deleted = datetime.now(UTC), False
                entity.redirect = None
            entity.version += 1
        ledger.receipts = [
            r
            for r in ledger.receipts
            if r.get("entity_id") not in entity_ids
            and r.get("target") not in entity_ids
            and r.get("source") not in entity_ids
            and r.get("note_id") not in note_ids
        ]
        ledger.suppressed = sorted(set(ledger.suppressed))
        # Remove the legacy mirrors and per-note context records too.
        for name in ("finalized", "associations", "calendar-followups"):
            records = self.store.context.read(name, {})
            for identity in note_ids:
                records.pop(identity, None)
            self.store.context.write(name, records)
        for identity in note_ids:
            for folder in ("review-completions", "meeting-summaries"):
                (self.store.context.root / folder / (identity + ".json")).unlink(missing_ok=True)
        for path in (self.store.context.root / "association-corrections").glob("*.json"):
            if json.loads(path.read_bytes()).get("note_id") in note_ids:
                path.unlink()
        for job in self.store.context.jobs():
            if job.note_id in note_ids:
                (self.store.context.root / "jobs" / (job.id + ".json")).unlink(missing_ok=True)
                continue
            dossiers = job.evidence.get("dossiers", [])
            if any(
                d["id"] in entity_ids
                or any(f["evidence"].get("note_id") in note_ids for f in d.get("facts", []))
                for d in dossiers
            ):
                # Context snapshots must not keep quotations from purged supporting notes.
                job.evidence.pop("dossiers", None)
                job.result = None
                job.pending_approval = None
                job.decisions = []
                job.state = "stale"
                job.set_error("Supporting dossier evidence was purged; regenerate suggestions")
                self.store.context.save_job(job)
        self.store.context.write("dossiers", {})
        self.save(ledger)
        for entity in ledger.entities.values():
            self.project(ledger, entity)
            # Retired pages may be absent, but their old projection cache must not
            # retain quotations from a purged supporting note.
            if entity.retired_at:
                entity.generated, entity.pending = None, None
        ledger.receipts.append({"purge": token})
        self.save(ledger)
