"""Notes as Admin shows them: where a note is, why one is stuck, and the fix.

Admin never opens the notes filesystem. Everything here is the store reading
its own mirror and files, and every change is the store making it, so the store
stays the one writer. Nothing is changed unless a person pressed the button for
it: a stuck note is reported with both files untouched until then.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

import sqlalchemy as sa

from coppermind import frontmatter as fm
from coppermind.atomicio import atomic_write_bytes, create_exclusive_bytes, sync_directory
from coppermind.db.models import Note
from coppermind.ids import is_valid_id
from coppermind.naming import sanitize_folder
from coppermind.store_protocol import (
    NotFound,
    PathCollision,
    ProblemInfo,
    RestoreNote,
    StoreError,
    ValidationFailed,
)
from coppermind_store.admin_features import feature_state
from coppermind_store.ai_services import UNREACHABLE, Refused
from coppermind_store.filing import VANISHED
from coppermind_store.fs import content_hash, resolve
from coppermind_store.note_lifecycle import SETTLING
from coppermind_store.reconciler import ABSENCE_CONFIRMED_AFTER, SAID_GONE

if TYPE_CHECKING:
    from coppermind_store.notes import LocalStore

# Problems that are about one note and need its owner, by the kind the store records.
STUCK_KINDS = {
    "filing": "notfiled",
    "collision": "copy",
    "missing": "missing",
    "unparsed": "unreadable",
    "unreadable_note": "unreadable",
}
# A note deleted on a device is first seen as missing. Its records are removed once Git has
# recorded the removal, a few minutes at most, and otherwise once it has stayed absent this
# long. Until then nothing is said about it: it is being dealt with.
MISSING_GRACE = ABSENCE_CONFIRMED_AFTER
# The reason the scan records for a page Coppermind keeps about a person or a company.
OWN_PAGE = "dossier marker"
# The summary a note had before "Write the summary again", kept until the note is reviewed.
EARLIER_SUMMARY = "meeting-summaries-earlier/"
# Missing notes their owner has said are gone on purpose. The next scan removes them.
GONE = SAID_GONE


def _recent(since: datetime) -> bool:
    return datetime.now(UTC) - since < MISSING_GRACE


# The two ways a note's date stops it being filed. A date edited while filing was under way
# ("note review or date changed during filing") is a short race, not a missing date.
DATE_PROBLEMS = ("a note date is required in date", "UTC offset", "expected a valid date")


def why_not_filed(error: str) -> tuple[str, str]:
    """Why a reviewed note was not filed: a short code Admin can act on, and plain words."""
    if error.startswith("ValueError") and any(said in error for said in DATE_PROBLEMS):
        return "date", "It has no date Coppermind can read, and notes are filed by date."
    if error == "SourceRevisionNeedsReview":
        return "source", (
            "The recording or document it was written from changed after you reviewed it."
        )
    if error in {"NotesFilesystemUnavailable", "PermissionError", "OSError"}:
        return "disk", "Coppermind could not write to the folder it belongs in."
    return "other", "Coppermind keeps trying by itself."


def _now() -> str:
    return datetime.now(UTC).isoformat()


def words(text: str) -> int:
    return len(text.split())


def copy_path(reason: str) -> str:
    """The path a recorded collision is about. The reason always starts with it."""
    from coppermind_store.reconciler import collision_path

    return collision_path(reason)


class AdminNotes:
    def __init__(self, store: LocalStore) -> None:
        self.store = store

    # -- files Admin itself takes away -------------------------------------------------------

    async def _take_away(self, relative: str) -> None:
        """Remove one file from the notes filesystem. Nothing is kept: Git history is the copy."""
        path = resolve(self.store.notes_root, relative)
        await asyncio.to_thread(path.unlink)
        await asyncio.to_thread(sync_directory, path.parent)

    # -- lists ---------------------------------------------------------------------------

    async def _rows(self, *conditions: Any, limit: int = 500) -> list[Note]:
        async with self.store.session_factory() as session:
            return list(
                (
                    await session.scalars(
                        sa.select(Note)
                        .where(*conditions)
                        .order_by(Note.first_seen_at.desc())
                        .limit(limit)
                    )
                ).all()
            )

    async def _titles(self, ids: set[str]) -> dict[str, Note]:
        if not ids:
            return {}
        async with self.store.session_factory() as session:
            rows = (await session.scalars(sa.select(Note).where(Note.id.in_(sorted(ids))))).all()
        return {row.id: row for row in rows}

    async def stuck(self, problems: list[ProblemInfo]) -> list[dict[str, Any]]:
        """Every note Coppermind could not deal with by itself, one entry per note."""
        found: dict[str, dict[str, Any]] = {}
        gone = set(self.store.context.read(GONE, []))
        for problem in problems:
            kind = STUCK_KINDS.get(problem.kind)
            if kind is None or not problem.note_id:
                continue
            if kind == "missing" and (
                problem.note_id in gone or not problem.reason.startswith(VANISHED)
            ):
                # A note that left the notes filesystem is removed without anyone being asked.
                # The one that needs its owner vanished while Coppermind was filing it: only
                # they can say whether to bring it back or that it is gone.
                continue
            if kind == "notfiled" and SETTLING in self._filing_error(problem.note_id):
                # Reviewed a moment ago and about to be filed. Nothing for anyone to fix.
                continue
            entry = found.setdefault(
                problem.note_id,
                {"id": problem.note_id, "kind": kind, "reason": problem.reason, "copies": []},
            )
            if kind == "copy":
                entry["kind"] = "copy"
                path = copy_path(problem.reason)
                if path:
                    entry["copies"].append(path)
        rows = await self._titles(set(found))
        out = []
        for note_id, entry in found.items():
            row = rows.get(note_id)
            if entry["kind"] == "copy":
                # The record is the last scan's view. The card stays only while Compare could
                # still be opened on it, so one settled since, however, is gone at once.
                files = await self._copy_files(note_id, row) if row else None
                if files is None:
                    continue
                entry["copies"] = [other["path"] for other in files[1]]
            entry["title"] = (row.title if row else None) or Path(row.path if row else note_id).stem
            entry["path"] = row.path if row else ""
            entry["when"] = (row.mtime or row.updated_at).isoformat() if row else ""
            if entry["kind"] == "notfiled":
                entry["why"], entry["reason"] = why_not_filed(self._filing_error(note_id))
            out.append(entry)
        # Notes the store refused to take on are files, not notes yet: named by their path.
        for problem in problems:
            if problem.kind == "adoption":
                out.append(
                    {
                        "id": "",
                        "kind": "cannot_add",
                        "title": Path(problem.reference).stem,
                        "path": problem.reference,
                        "reason": problem.reason,
                        "action": problem.action or "",
                        "copies": [],
                        "when": "",
                    }
                )
        return out

    def _filing_error(self, note_id: str) -> str:
        journal = self.store.control.store.state_dir / "filing" / f"{note_id}.json"
        try:
            return str(json.loads(journal.read_bytes()).get("error") or "")
        except (OSError, ValueError):
            return ""

    async def waiting(self) -> list[dict[str, Any]]:
        asked = {job.note_id for job in self.store.context.jobs() if job.purpose != "dossier"}
        without = {
            note["id"]: note["why"] for note in await self.store.admin.features.older_notes()
        }
        rows = await self._rows(Note.state == "ok", Note.reviewed.is_(False))
        return [
            {
                "id": row.id,
                "title": row.title or Path(row.path).stem,
                "path": row.path,
                "arrived": row.first_seen_at.isoformat(),
                # "before": waiting since before suggestions were on. "failed": the answer
                # could not be used. "soon": new, and asked for within a minute. "": it has them.
                "no_suggestions": without.get(row.id) or ("" if row.id in asked else "soon"),
            }
            for row in rows
        ]

    async def left_alone(self) -> list[dict[str, str]]:
        exclusions = self.store.control.read_reconciler_exclusions()
        return [
            {"title": Path(path).stem, "path": path, "why": reason}
            for path, reason in sorted(exclusions.items())
            # The pages Coppermind keeps about people and companies are its own pages, shown
            # under People and voices. They are not files of the owner's being left alone.
            if reason != OWN_PAGE
        ]

    async def find(self, query: str) -> list[dict[str, Any]]:
        """Every note whose name contains the words typed."""
        text = query.strip()
        if not text:
            return []
        pattern = "%" + text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        rows = await self._rows(
            sa.or_(Note.title.ilike(pattern, escape="\\"), Note.path.ilike(pattern, escape="\\")),
            limit=50,
        )
        return [self._summary(row) for row in rows]

    def _summary(self, row: Note) -> dict[str, Any]:
        state = (
            "missing"
            if row.state == "missing"
            else "filed"
            if row.reviewed and row.filed
            else "reviewed"
            if row.reviewed
            else "waiting"
        )
        return {
            "id": row.id,
            "title": row.title or Path(row.path).stem,
            "path": row.path,
            "state": state,
            "arrived": row.first_seen_at.isoformat(),
            "changed": (row.mtime or row.updated_at).isoformat(),
        }

    async def counts(self) -> dict[str, int]:
        async with self.store.session_factory() as session:
            waiting = await session.scalar(
                sa.select(sa.func.count()).where(Note.state == "ok", Note.reviewed.is_(False))
            )
            total = await session.scalar(sa.select(sa.func.count()).where(Note.state == "ok"))
        return {"waiting": int(waiting or 0), "total": int(total or 0)}

    # -- one note ------------------------------------------------------------------------

    async def _file_facts(self, relative: str) -> dict[str, Any] | None:
        try:
            path = resolve(self.store.notes_root, relative)
            data = await asyncio.to_thread(path.read_bytes)
            stat = await asyncio.to_thread(path.stat)
        except (OSError, ValueError):
            return None
        schema = self.store.control.schema()
        text = data.decode("utf-8", errors="replace")
        try:
            properties, body = fm.parse(data.decode("utf-8"))
            identity = properties.get(schema.role("id_key"))
        except (fm.FrontmatterError, UnicodeDecodeError):
            # Broken properties still carry the identity the scan reads from them, so a copy
            # with a broken block stays a copy.
            from coppermind_store.reconciler import _identity_from_broken

            identity = _identity_from_broken(text, schema)
            body = text
        return {
            "path": relative,
            "id": identity,
            "name": Path(relative).stem,
            "folder": str(Path(relative).parent),
            "edited": datetime.fromtimestamp(stat.st_mtime, tz=UTC).isoformat(),
            "words": words(body),
            # What the file held when it was looked at, so an action can be held to it.
            "hash": content_hash(data),
            "body": body,
        }

    async def _copy_files(
        self, note_id: str, row: Note
    ) -> tuple[dict[str, Any], list[dict[str, Any]]] | None:
        """The note's file and the files that copy it, as they are on disk now, or None.

        None when nothing is left to choose between: the copy was deleted, or given an
        identity of its own, since the scan that recorded it. The note's own file is the one
        at the path the mirror records. A person may have moved it by hand since, and then
        it is the file outside Review, so Compare can still open on the two files that remain.
        """
        from coppermind_store.reconciler import note_collisions

        paths = list(
            dict.fromkeys(
                path
                for reason in await note_collisions(self.store, note_id)
                if (path := copy_path(reason))
            )
        )
        if not paths:
            return None
        original = await self._file_facts(row.path)
        if original is None:
            review = sanitize_folder(self.store.control.settings().notes.review_folder)
            facts = [
                f for path in paths if (f := await self._file_facts(path)) and f["id"] == note_id
            ]
            facts.sort(key=lambda f: f["path"].startswith(review + "/"))
            if len(facts) < 2:
                return None
            return facts[0], facts[1:]
        # A file that no longer carries the identity is not a copy any more, whatever it was.
        others = [
            f
            for path in paths
            if path != row.path and (f := await self._file_facts(path)) and f["id"] == note_id
        ]
        return (original, others) if others else None

    async def detail(self, payload: dict[str, Any]) -> dict[str, Any]:
        note_id = _note_id(payload)
        async with self.store.session_factory() as session:
            row = await session.get(Note, note_id)
        if row is None:
            raise NotFound(note_id)
        result = self._summary(row)
        result["reviewed"] = row.reviewed
        result["history"] = await self._history(row)
        error = self._filing_error(note_id)
        files = await self._copy_files(note_id, row) if row.state == "ok" else None
        if files:
            original, others = files
            result["stuck"] = "copy"
            result["original"] = _without_body(original)
            result["copy"] = _without_body(others[0])
            result["difference"] = _difference(original["body"], others[0]["body"])
            result["original_filed"] = bool(row.reviewed and row.filed)
        elif SETTLING in error and row.state == "ok" and row.reviewed:
            result["settling"] = True
        elif error and row.state == "ok" and row.reviewed:
            result["stuck"] = "notfiled"
            result["filing_error"] = error
            result["why"], result["reason"] = why_not_filed(error)
        elif row.state == "missing":
            result["stuck"] = "missing"
            result["gone"] = note_id in set(self.store.context.read(GONE, []))
            result["recent"] = _recent(row.updated_at)
            try:
                await self.store.preview_note_restore(note_id)
                result["can_restore"] = True
            except StoreError:
                result["can_restore"] = False
            # The one missing note its owner is asked about: it vanished while it was being
            # filed. Any other is removed by itself.
            result["asks"] = (row.state_reason or "").startswith(VANISHED)
        elif row.state == "unparsed":
            result["stuck"] = "unreadable"
            result["reason"] = row.state_reason or ""
        return result

    async def _history(self, row: Note) -> list[dict[str, str]]:
        """What happened to one note, as sentences, oldest first.

        A line may carry `details` (raw text, for support only) and `summary_again` (the
        review page of this note offers Write the summary again).
        """
        events: list[tuple[str, str]] = []
        extras: dict[tuple[str, str], dict[str, Any]] = {}
        recording = next(
            (
                job
                for job in self.store.context.recordings.jobs()
                if job.note_id == row.id and job.succeeded_at
            ),
            None,
        )
        events.append(
            (
                row.first_seen_at.isoformat(),
                f'Arrived from the recording "{recording.title}".' if recording else "Arrived.",
            )
        )
        for job in sorted(self.store.context.jobs(), key=lambda item: item.created_at):
            if job.note_id != row.id:
                continue
            if job.purpose == "dossier":
                if job.state == "failed" and job.ended == "failed" and job.plain:
                    # Nothing from this note reached the pages about its people and companies.
                    line = (
                        job.created_at,
                        "The people and companies in this note could not be added to their pages.",
                    )
                    events.append(line)
                    extras[line] = {"plain": job.plain}
                continue
            filled = [d for d in job.decisions if d.get("action") in {"approved", "applied"}]
            if job.succeeded_at:
                line = (
                    job.succeeded_at,
                    f"Suggestions filled in {len(filled)} blank{'' if len(filled) == 1 else 's'}."
                    if filled
                    else "Suggestions were written.",
                )
                events.append(line)
                if job.trimmed:
                    # A long note is read in part; the owner is told which part and what to do.
                    extras[line] = {"plain": job.trimmed}
            elif job.state == "failed" and job.error:
                # The job's own wording names an internal rule and a remedy that is not on the
                # page, so it stays behind Details for support.
                line = (job.created_at, "Suggestions could not be written for this note.")
                events.append(line)
                assignment = self.store.context.config().assignments["enrichment"]
                newest = self._latest_job(row.id)
                extras[line] = {
                    "details": job.error,
                    "plain": job.plain,
                    "problems": job.problems,
                    "answer": job.reply if job.problems else "",
                    "summary_again": recording is not None
                    and recording.generation_mode == "legacy"
                    and not row.reviewed,
                    # A plain note has no summary to write again; it can ask for suggestions
                    # again, when this is its newest attempt and suggestions are on.
                    "get_suggestions": recording is None
                    and not row.reviewed
                    and newest is not None
                    and newest.id == job.id
                    and assignment.enabled
                    and not assignment.paused,
                    "note_id": row.id,
                }
        review = self.store.control.store.state_dir / "reviews" / f"{row.id}.json"
        if row.reviewed and review.exists():
            stamp = datetime.fromtimestamp(review.stat().st_mtime, tz=UTC).isoformat()
            events.append((stamp, "You marked it reviewed."))
        journal = self.store.control.store.state_dir / "filing" / f"{row.id}.json"
        if journal.exists():
            stamp = datetime.fromtimestamp(journal.stat().st_mtime, tz=UTC).isoformat()
            with contextlib.suppress(OSError, ValueError):
                plan = json.loads(journal.read_bytes())
                if SETTLING in str(plan.get("error")):
                    events.append((stamp, "Waiting a moment for the file to stop changing."))
                elif plan.get("error"):
                    events.append((stamp, "Could not be filed."))
                elif plan.get("complete"):
                    events.append((stamp, f"Filed in {plan.get('folder', 'its folder')}."))
        events.sort(key=lambda item: item[0])
        return [{"at": at, "text": text, **extras.get((at, text), {})} for at, text in events]

    # -- fixes ---------------------------------------------------------------------------

    async def _file_now(self, note_id: str) -> dict[str, Any]:
        """Try filing one note straight away and say what became of it."""
        from coppermind_store.filing import file_note

        journal = self.store.control.store.state_dir / "filing" / f"{note_id}.json"
        try:
            async with self.store._filing_lock:
                done = await file_note(self.store, note_id)
        except Exception as exc:  # noqa: BLE001 - the reason is recorded exactly as filing does
            state: dict[str, Any] = (
                json.loads(journal.read_bytes()) if journal.exists() else {"note_id": note_id}
            )
            state["attempts"] = int(state.get("attempts", 0)) + 1
            state["error"] = (
                f"{type(exc).__name__}: {exc}"
                if type(exc) is ValueError and str(exc)
                else type(exc).__name__
            )
            atomic_write_bytes(journal, json.dumps(state).encode(), mode=0o600)
            return {"filed": False, "error": state["error"], "settling": SETTLING in state["error"]}
        if not done:
            return {
                "filed": False,
                "error": "The note is not marked reviewed yet, so it is not filed.",
                "settling": False,
            }
        note = await self.store.get_note(note_id)
        return {"filed": True, "path": note.path, "name": Path(note.path).stem}

    async def check_again(self, payload: dict[str, Any]) -> dict[str, Any]:
        return await self._file_now(_note_id(payload))

    async def _mark_missing(self, note_id: str) -> None:
        """Say in the mirror, at once, that a file Admin removed is gone."""
        from coppermind_store.reconciler import MISSING_REASON

        async with self.store.session_factory() as session, session.begin():
            await session.execute(
                sa.update(Note)
                .where(Note.id == note_id)
                .values(state="missing", state_reason=MISSING_REASON, updated_at=datetime.now(UTC))
            )

    async def resolve_copy(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Settle a note that has a copy: keep both, keep the original, or keep the copy."""
        note_id, choice = _note_id(payload), str(payload["choice"])
        detail = await self.detail({"id": note_id})
        if detail.get("stuck") != "copy":
            raise ValidationFailed(["This note no longer has a copy."])
        original, copy = detail["original"], detail["copy"]
        schema = self.store.control.schema()
        copy_file = resolve(self.store.notes_root, copy["path"])
        if choice == "both":
            # The copy gives up the identity it shares, so the next scan takes it on as a
            # note of its own that has not been reviewed.
            data = await asyncio.to_thread(copy_file.read_bytes)
            text = fm.patch(
                data.decode("utf-8"),
                {schema.role("reviewed_key"): False},
                unset=[schema.role("id_key")],
            )
            await asyncio.to_thread(atomic_write_bytes, copy_file, text.encode("utf-8"))
        elif choice == "original":
            await self._take_away(copy["path"])
        elif choice == "copy":
            data = await asyncio.to_thread(copy_file.read_bytes)
            review = sanitize_folder(self.store.control.settings().notes.review_folder)
            text = fm.patch(data.decode("utf-8"), {schema.role("reviewed_key"): False})
            target = resolve(self.store.notes_root, f"{review}/{original['name']}.md")
            original_file = resolve(self.store.notes_root, original["path"])
            # Checked before anything moves: a name that is taken by a third file leaves
            # both the original and the copy exactly where they are.
            if target not in {copy_file, original_file} and target.exists():
                raise PathCollision(f"{review}/{original['name']}.md")
            await self._take_away(original["path"])
            await asyncio.to_thread(create_or_replace, copy_file, target, text.encode("utf-8"))
        else:
            raise ValidationFailed(["Choose what to do with the copy."])
        await self._rescan()
        return {"choice": choice, "original": original["name"], "copy": copy["name"]}

    async def _rescan(self) -> None:
        from coppermind_store.reconciler import reconcile_once

        with contextlib.suppress(StoreError):
            await reconcile_once(self.store, full=True, quiet_period_s=0)

    async def restore(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Bring back a missing note from the last filing copy Coppermind saved of it."""
        note_id = _note_id(payload)
        preview = await self.store.preview_note_restore(note_id)
        result = await self.store.restore_note(
            note_id, RestoreNote(token=preview.token, confirmation=f"Restore {note_id}")
        )
        return {"title": Path(result.path).stem, "path": result.path}

    # -- the meeting summary of a note written from a recording ------------------------------

    def _recording_of(self, note_id: str) -> Any:
        return next(
            (
                job
                for job in self.store.context.recordings.jobs()
                if job.note_id == note_id and job.source_id
            ),
            None,
        )

    def _latest_job(self, note_id: str) -> Any:
        jobs = [
            job
            for job in self.store.context.jobs()
            if job.note_id == note_id and job.purpose != "dossier"
        ]
        return max(jobs, key=lambda job: job.created_at, default=None)

    async def summary(self, payload: dict[str, Any]) -> dict[str, Any]:
        """The summary proposed for a note written from a recording, and the one before it."""
        note_id = _note_id(payload)
        context = self.store.context
        if (
            self._recording_of(note_id) is None
            or self._recording_of(note_id).generation_mode == "markdown-v1"
        ):
            return {"recording": False}
        job = self._latest_job(note_id)
        proposed = (
            job.result.meeting_summary.model_dump()
            if job and job.result and job.result.meeting_summary and job.state == "suggested"
            else None
        )
        earlier = context.read(EARLIER_SUMMARY + note_id, None)
        async with self.store.session_factory() as session:
            row = await session.get(Note, note_id)
        if earlier and row is not None and row.reviewed:
            # Once a note is reviewed, the summary it did not use is no longer kept.
            (context.root / (EARLIER_SUMMARY + note_id + ".json")).unlink(missing_ok=True)
            earlier = None
        if earlier and not self._still_usable(earlier.get("job_id", "")):
            # The note changed after that summary was written, so it can no longer be added.
            earlier = None
        assignment = context.config().assignments["enrichment"]
        service = self.store.admin.features._service(assignment.connection)  # noqa: SLF001
        return {
            "recording": True,
            "proposed": proposed,
            # Kept from before "Write the summary again", until the note is reviewed.
            "earlier": earlier["summary"] if earlier and earlier["summary"] != proposed else None,
            # The review that carried the earlier summary. Marking the note reviewed with the
            # earlier summary goes through it when there is no newer one to go through.
            "earlier_job": earlier["job_id"] if earlier else "",
            "writing": bool(job and job.state in {"queued", "running"}),
            "failed": bool(job and job.state == "failed"),
            "waiting_on_service": bool(
                job and job.state == "failed" and job.error_rule in UNREACHABLE
            ),
            "state": feature_state(assignment, service),
            "service": service,
        }

    def _still_usable(self, job_id: str) -> bool:
        """Whether the review that carried a summary can still be completed with it."""
        try:
            job = self.store.context.load_job(job_id)
        except (OSError, ValueError, KeyError):
            return False
        return job.state == "suggested" and bool(job.result and job.result.meeting_summary)

    def summary_service_state(self) -> str:
        """Whether the AI service that writes summaries is on and answering."""
        assignment = self.store.context.config().assignments["enrichment"]
        service = self.store.admin.features._service(assignment.connection)  # noqa: SLF001
        return feature_state(assignment, service)

    async def summary_again(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Write a fresh summary from the same transcript, with the instructions as they are now.

        This is the ordinary "fresh suggestions" request, so there is one way a summary is
        made. The recording is not sent anywhere again: the transcript already written is
        what gets summarized. The summary proposed until now is kept so its owner can still
        choose it, and nothing reaches the note until they mark it reviewed.
        """
        note_id = _note_id(payload)
        context = self.store.context
        async with self.store.session_factory() as session:
            row = await session.get(Note, note_id)
        if row is None or row.state != "ok":
            raise NotFound(note_id)
        if row.reviewed:
            raise Refused(
                "note",
                "This note has already been reviewed, so its summary is yours now and "
                "Coppermind does not write it again.",
            )
        if (
            self._recording_of(note_id) is None
            or self._recording_of(note_id).generation_mode == "markdown-v1"
        ):
            raise Refused(
                "note", "This note was not written from a recording, so it has no summary."
            )
        state = self.summary_service_state()
        if state != "on":
            raise Refused(
                "service",
                {
                    "none": "Suggestions are off, and the summary is written by the same "
                    "AI service. Turn suggestions on first.",
                    "paused": "Suggestions are paused, and the summary is written by the "
                    "same AI service. Resume them first.",
                }.get(
                    state,
                    "The AI service that writes summaries is not answering. Test it, and "
                    "write the summary again when it answers.",
                ),
            )
        job = self._latest_job(note_id)
        if job and job.state in {"queued", "running"}:
            return {"title": row.title or Path(row.path).stem, "already": True}
        if job and job.state == "suggested" and job.result and job.result.meeting_summary:
            context.write(
                EARLIER_SUMMARY + note_id,
                {
                    "summary": job.result.meeting_summary.model_dump(),
                    "job_id": job.id,
                    "kept_at": _now(),
                },
            )
        await context.queue_note(note_id, force=True, fresh=True)
        return {"title": row.title or Path(row.path).stem, "already": False}

    async def gone_on_purpose(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Take its owner's word that a missing note is gone on purpose.

        The next complete scan that still finds its file absent removes what Coppermind
        kept about it, the copy filing took included. If the file is back by then, the
        note is an ordinary note again and the word is forgotten.
        """
        note_id = _note_id(payload)
        async with self.store.session_factory() as session:
            row = await session.get(Note, note_id)
        if row is None or row.state != "missing":
            raise ValidationFailed(["That note is not missing any more."])
        async with self.store.context.lock:
            known = {item.id for item in await self._rows(Note.state == "missing")}
            # Notes that came back or were removed drop off the list by themselves.
            kept = [item for item in self.store.context.read(GONE, []) if item in known]
            if note_id not in kept:
                kept.append(note_id)
            self.store.context.write(GONE, kept)
        return {"title": row.title or Path(row.path).stem}

    async def remove_file(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Delete a note: its file leaves the notes filesystem, and its records follow."""
        note_id = _note_id(payload)
        async with self.store.session_factory() as session:
            row = await session.get(Note, note_id)
        if row is None or row.state != "ok":
            raise NotFound(note_id)
        title = row.title or Path(row.path).stem
        await self._take_away(row.path)
        await self._mark_missing(note_id)
        return {"title": title}


def _note_id(payload: dict[str, Any]) -> str:
    note_id = str(payload.get("id", ""))
    if not is_valid_id(note_id):
        raise ValidationFailed(["That note is no longer listed."])
    return note_id


def create_or_replace(source: Path, target: Path, data: bytes) -> None:
    """Write the note under its new name, then take the old name away."""
    if source == target:
        atomic_write_bytes(target, data)
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    create_exclusive_bytes(target, data)
    source.unlink()
    sync_directory(source.parent)


def _without_body(facts: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in facts.items() if key not in {"body", "id"}}


def _difference(original: str, copy: str) -> dict[str, Any]:
    """What differs between two versions of a note, as the lines only one of them has."""
    first, second = original.splitlines(), copy.splitlines()
    only_copy = [line for line in second if line.strip() and line not in first]
    only_original = [line for line in first if line.strip() and line not in second]
    return {
        "only_copy": only_copy[:5],
        "only_original": only_original[:5],
        "more": max(0, len(only_copy) - 5) + max(0, len(only_original) - 5),
        "same": not only_copy and not only_original,
    }
