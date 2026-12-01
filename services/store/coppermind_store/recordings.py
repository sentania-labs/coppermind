"""Recording intake: audio handed in on its own, transcribed by a service, filed for review.

The recording arrives as an artifact (the staged upload path takes files of hundreds of
MiB), then `POST /v1/recordings` names it. That makes a transcription job, kept as one
small file under `<state>/context/recordings/`, and a worker loop of its own picks the
jobs up one at a time. It is a separate loop from the enrichment worker because one
recording can take many minutes on a CPU service, and nothing else should wait for it.

The call itself is `ModelProvider.transcribe`, so it gets the machinery the model calls
get: the wait limit counts silence rather than total time, a failure that may pass backs off
before the whole recording is sent again, and every failure is a plain message with a stable
rule name.

When the service answers, the speaker segments are kept as given and filed through the
ordinary ingest as the note's source (`transcript.txt` to read, `transcript.json` with the
timings), which lands a note in Review like any other intake. The recording stays an
artifact, cited from the note until review and filing. A transcript is saved before
the note is filed, so a failure after that point retries without transcribing again.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import logging
import math
import random
import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal
from zoneinfo import ZoneInfo

import sqlalchemy as sa
from pydantic import Field, ValidationError

from coppermind.context_config import ContextModel, FeatureAssignment
from coppermind.db.models import Note
from coppermind.recording_writeup import RecordingBoundary
from coppermind.schema import parse_note_time
from coppermind.store_protocol import (
    ArtifactMissing,
    CreateNote,
    IngestArtifact,
    IngestNote,
    IngestRequest,
    IngestSource,
    RecordingRequest,
    RecordingStatus,
    ReplaceNote,
    StoreError,
    ValidationFailed,
)
from coppermind_store import artifacts
from coppermind_store.model_provider import ProviderError
from coppermind_store.notes import _build_frontmatter

if TYPE_CHECKING:
    from coppermind_store.context_service import ContextService
    from coppermind_store.enrichment_models import EnrichmentJob

log = logging.getLogger(__name__)

# How much of a failed reply is kept, as for enrichment jobs.
REPLY_KEPT = 4000
# A failed attempt sends the whole recording again, so the wait before the next one starts
# at half an hour and doubles with each attempt.
RETRY_BACKOFF_S = 1800
# A service that answers "busy" is working for someone else: that is a wait, not a failed
# attempt. It is asked again after its Retry-After, or a couple of minutes with jitter, and
# given up on only after a day of being busy without a break.
BUSY_WAIT_S = 120
BUSY_LIMIT_S = 24 * 3600
BUSY_RULE = "transcription-busy"
DELETED_RULE = "recording-deleted"
BUSY_MESSAGE = "Waiting for the transcription service, which is busy."
NOT_SET_UP = (
    "Transcription is off, so this recording cannot be written up yet. "
    "In Admin open Transcription, choose a service and turn it on."
)
# How much of a transcript the recording page shows; the whole text is in the note's source.
DETAIL_TRANSCRIPT_CHARS = 200_000
AUDIO_REMOVAL_ATTEMPTS = 3
AUDIO_KEPT_SHARED = "Kept because another note still uses this recording."
SUMMARY_PENDING = "_Transcribed from a recording. Review the transcript and summary suggestions._"
SUMMARY_PENDING_EARLIER = "_Transcribed from a recording. The summary has not been written yet._"


class TranscriptionJob(ContextModel):
    id: str
    artifact_id: str
    # The revision accepted. A newer revision of the artifact is a different recording and
    # is never substituted for it; 0 marks a job saved before revisions were pinned.
    artifact_revision: int = 0
    filename: str
    mime_type: str
    size_bytes: int
    title: str
    provider: str
    external_source_id: str
    origin: str = ""
    captured_at: str = ""
    metadata: dict[str, Any] = Field(default_factory=dict)
    frontmatter: dict[str, Any] = Field(default_factory=dict)
    state: Literal["queued", "running", "succeeded", "failed"] = "queued"
    attempts: int = 0
    attempt_limit: int = Field(default=2, ge=1, le=3)
    error: str = ""
    error_rule: str = ""
    # What was wrong with a refused write-up, in words that never repeat the model's.
    error_detail: str = ""
    field_problems: list[dict[str, str]] = Field(default_factory=list)
    reply: str = Field(default="", max_length=REPLY_KEPT)
    retry_after: str = ""
    # When the service first answered busy in the current run of busy answers.
    busy_since: str = ""
    # True once the service's transcript is saved. A retry then files it without sending
    # the recording again.
    transcribed: bool = False
    generation_mode: Literal["legacy", "markdown-v1"] = "legacy"
    stage: str = "Transcribing"
    boundaries: list[RecordingBoundary] = Field(default_factory=list)
    # No longer used; kept so intake files saved by an earlier version still load.
    transcription_generation: int = 0
    remote_job_id: str = ""
    remote_job_started: float = 0
    remote_job_resubmits: int = 0
    created_at: str
    started_at: str = ""
    succeeded_at: str = ""
    # When the latest attempt failed. Cleared when the intake is tried again or succeeds.
    failed_at: str = ""
    usage: dict[str, Any] = Field(default_factory=dict)
    note_id: str = ""
    note_path: str = ""
    source_id: str = ""
    audio_removed: bool = False
    audio_removal_error: str = ""
    audio_removal_retry_after: str = ""
    audio_removal_attempts: int = 0
    audio_kept: str = ""
    # Set when someone removes a failed intake from the waiting list. A retry clears it.
    dismissed: bool = False

    @property
    def audio_removal_stuck(self) -> bool:
        return (
            self.state == "succeeded"
            and not self.audio_removed
            and self.audio_removal_attempts >= AUDIO_REMOVAL_ATTEMPTS
        )

    def set_error(
        self,
        message: str = "",
        rule: str = "",
        *,
        reply: str = "",
        retry_after: str = "",
        detail: str = "",
    ) -> None:
        if rule.startswith("writeup-"):
            from coppermind.recording_writeup import failure_message

            message = failure_message(rule, detail)
        self.error, self.error_rule, self.error_detail = message, rule, detail
        self.reply, self.retry_after = reply[:REPLY_KEPT], retry_after

    @property
    def display_error(self) -> str:
        from coppermind.recording_writeup import failure_message

        return (
            failure_message(self.error_rule, self.error_detail)
            if self.error_rule.startswith("writeup-")
            else self.error
        )

    def status(self) -> RecordingStatus:
        return RecordingStatus(
            id=self.id,
            state=self.state,
            stage=self.stage,
            boundaries=self.boundaries,
            artifact_id=self.artifact_id,
            attempts=self.attempts,
            attempt_limit=self.attempt_limit,
            error=self.display_error,
            error_rule=self.error_rule,
            retry_after=self.retry_after,
            created_at=self.created_at,
            succeeded_at=self.succeeded_at,
            note_id=self.note_id,
            note_path=self.note_path,
            source_id=self.source_id,
            provider=self.provider,
            external_source_id=self.external_source_id,
            title=self.title,
        )


def _now() -> str:
    return datetime.now(UTC).isoformat()


def job_id(provider: str, external_source_id: str) -> str:
    """One job per provider and external id, so a second request finds the first."""
    return hashlib.sha256(json.dumps([provider, external_source_id]).encode()).hexdigest()


def _clock(seconds: float) -> str:
    whole = int(seconds)
    return f"{whole // 3600:02d}:{whole % 3600 // 60:02d}:{whole % 60:02d}"


def render_transcript(transcript: dict[str, Any]) -> str:
    """One line per segment, the speaker label exactly as the service gave it."""
    lines = []
    for segment in transcript["segments"]:
        stamp = f"[{_clock(segment['start'])}] " if segment["start"] is not None else ""
        lines.append(f"{stamp}{segment['speaker'] or 'Unknown speaker'}: {segment['text']}")
    return "\n".join(lines) + "\n"


class Recordings:
    def __init__(self, context: ContextService) -> None:
        self.context = context
        self.worker_error = ""

    # -- state ---------------------------------------------------------------------------

    def jobs(self) -> list[TranscriptionJob]:
        found = []
        for path in sorted((self.context.root / "recordings").glob("*.json")):
            try:
                found.append(TranscriptionJob.model_validate_json(path.read_bytes()))
            except (OSError, ValidationError):
                log.warning("recording job file %s is unreadable", path.name)
        return found

    def load(self, identity: str) -> TranscriptionJob:
        if len(identity) != 64 or any(c not in "0123456789abcdef" for c in identity):
            raise ValueError("invalid recording identity")
        path = self.context.root / "recordings" / f"{identity}.json"
        try:
            return TranscriptionJob.model_validate_json(path.read_bytes())
        except FileNotFoundError as exc:
            raise ValueError("no such recording intake") from exc

    def save(self, job: TranscriptionJob) -> None:
        with contextlib.suppress(ValueError):
            saved = self.load(job.id)
            if saved.error_rule == DELETED_RULE and job.error_rule != DELETED_RULE:
                job.audio_removed = job.audio_removed or saved.audio_removed
                job.dismissed = True
                if job.state != "succeeded":
                    job.state = "failed"
                    job.set_error(saved.error, DELETED_RULE)
        self.context.write(f"recordings/{job.id}", job.model_dump(mode="json"))

    def assignment(self) -> FeatureAssignment | None:
        return self.context.config().assignments.get("transcription")

    def ready(self) -> FeatureAssignment:
        assignment = self.assignment()
        # A model name is optional: a service that runs one model is not asked for its name.
        if assignment is None or not (assignment.enabled and assignment.connection):
            raise ValueError(NOT_SET_UP)
        return assignment

    def accepting(self) -> bool:
        try:
            self.ready()
        except ValueError:
            return False
        return True

    def enabled(self) -> bool:
        assignment = self.assignment()
        return bool(assignment and assignment.enabled)

    async def detail(self, payload: dict[str, Any]) -> dict[str, Any]:
        """One intake in full, for its page: the readable transcript and the technical facts."""
        job = self.load(str(payload.get("id", "")))
        transcript = ""
        if job.source_id:
            try:
                source = await self.context.store.get_source(job.source_id)
                document = await self.context.store.get_source_artifact(
                    job.source_id, source.current_revision, "transcript.txt"
                )
                transcript = document.content or ""
            except StoreError:
                pass
        if not transcript and job.transcribed:
            saved = self.context.read(self.transcript_path(job), None)
            if isinstance(saved, dict):
                transcript = render_transcript(saved)
        note_id = self.parent_note_id(job)
        return {
            **job.model_dump(mode="json", exclude={"frontmatter", "metadata"}),
            "note_id": note_id,
            **await self.note_info(note_id),
            "can_retry": (job.state == "failed" and self.enabled()) or job.audio_removal_stuck,
            "audio_removal_stuck": job.audio_removal_stuck,
            "transcript": transcript[:DETAIL_TRANSCRIPT_CHARS],
            "transcript_cut": len(transcript) > DETAIL_TRANSCRIPT_CHARS,
        }

    async def note_info(self, note_id: str) -> dict[str, Any]:
        """Read the note's current location and review state, not its intake location."""
        if not note_id:
            return {"note_status": "unavailable", "note_path": ""}
        try:
            note = await self.context.store.get_note(note_id)
        except StoreError:
            return {"note_status": "unavailable", "note_path": ""}
        reviewed = (
            note.frontmatter.get(self.context.store.control.schema().role("reviewed_key")) is True
        )
        status = "filed" if reviewed and note.filed else "reviewed" if reviewed else "unreviewed"
        return {"note_status": status, "note_path": note.path}

    def parent_note_id(self, job: TranscriptionJob) -> str:
        if job.source_id:
            receipt = self.context.read("recording-merges/" + job.source_id, {})
            if receipt.get("state") == "complete" and receipt.get("target_id"):
                return str(receipt["target_id"])
        return job.note_id

    def listing(self) -> list[dict[str, Any]]:
        """The newest intakes for the Jobs list: what each is, where it stands and why."""
        newest = sorted(self.jobs(), key=lambda item: item.created_at, reverse=True)[:100]
        return [
            {
                **item.model_dump(
                    mode="json",
                    exclude={"metadata", "frontmatter", "usage", "reply", "mime_type"},
                ),
                "note_id": self.parent_note_id(item),
                "can_retry": (item.state == "failed" and self.enabled())
                or item.audio_removal_stuck,
                "audio_removal_stuck": item.audio_removal_stuck,
            }
            for item in newest
        ]

    @staticmethod
    def retry_pending(job: TranscriptionJob) -> bool:
        return bool(
            job.retry_after
            and job.attempts < job.attempt_limit
            and not repeats_only(job.error_rule)
        )

    def rejected_field_problems(self, job: TranscriptionJob) -> list[dict[str, str]]:
        if job.field_problems:
            return job.field_problems
        try:
            schema = self.context.store.control.schema()
            fields = {
                **job.frontmatter,
                schema.role("sources_key"): ["00000000000000000000000000"],
                schema.role("reviewed_key"): False,
            }
            note = CreateNote(title=job.title, body=SUMMARY_PENDING, frontmatter=fields)
            captured = datetime.fromisoformat(job.captured_at) if job.captured_at else None
            frontmatter = _build_frontmatter(
                note,
                schema,
                self.context.store.control.settings(),
                "00000000000000000000000000",
                captured_at=captured,
                from_ingest=True,
            )
            return schema.field_problems(frontmatter)
        except Exception:
            log.warning("Could not recheck rejected recording fields")
            return []

    async def waiting(self) -> dict[str, Any]:
        assignment = self.assignment()
        enabled = bool(assignment and assignment.enabled)
        paused = bool(assignment and assignment.paused)
        ready = bool(assignment and enabled and assignment.connection)
        reviewed_key = self.context.store.control.schema().role("reviewed_key")
        meetings, failed, processing = [], [], []
        seen = set()
        jobs = await asyncio.to_thread(self.jobs)
        latest = (
            self.latest_enrichment()
            if any(job.generation_mode != "markdown-v1" and job.note_id for job in jobs)
            else {}
        )
        for job in sorted(jobs, key=lambda item: item.created_at, reverse=True):
            if job.state in {"queued", "running"}:
                processing.append(self.progress_line(job, ready=ready, paused=paused))
            elif (
                job.state == "succeeded"
                and job.note_id
                and not job.audio_removed
                and job.note_id not in seen
            ):
                seen.add(job.note_id)
                try:
                    note = await self.context.store.get_note(job.note_id)
                except StoreError:
                    continue
                if note.frontmatter.get(reviewed_key) is not True:
                    meetings.append(
                        {"title": note.title, "path": note.path, "date": job.captured_at}
                    )
            elif job.state == "failed" and not job.dismissed:
                retrying = self.retry_pending(job)
                field_problems = (
                    self.rejected_field_problems(job) if job.error_rule == "note-rejected" else []
                )
                guidance = failure_guidance(job)
                if guidance:
                    message, retry_offered = guidance
                    if retry_offered and not ready:
                        message += " " + SET_UP_FIRST
                else:
                    message = failure_reason(job.error_rule)
                    retry_offered = True
                    if not ready:
                        message += " " + SET_UP_FIRST
                    elif paused:
                        message += " A retry will start when transcription resumes."
                    elif retrying:
                        message += " The app will try again automatically."
                    else:
                        message += " Try the recording again."
                scheduled = enabled and not paused and job.attempts < job.attempt_limit
                summary_failed = job.error_rule.startswith("writeup-")
                failed.append(
                    {
                        "id": job.id,
                        "title": job.title or job.filename,
                        "message": SUMMARY_DID_NOT_FINISH if summary_failed else message,
                        "detail": job.display_error if summary_failed else "",
                        "stage": job.stage,
                        "field_problems": field_problems,
                        "field_problems_unavailable": job.error_rule == "note-rejected"
                        and not field_problems,
                        "retry_after": job.retry_after if scheduled else "",
                        "can_retry": ready and retry_offered,
                        "can_dismiss": not retrying,
                    }
                )
        return {
            "meetings": meetings,
            "failed": failed,
            "processing": processing,
            "missing_summaries": await self.missing_summaries(jobs),
            "recordings": [
                {
                    **self.report(job, latest),
                    "title": job.title,
                    "can_retry": job.state == "failed" and ready,
                }
                for job in jobs
                if not job.dismissed
            ],
        }

    async def missing_summaries(
        self, jobs: list[TranscriptionJob] | None = None
    ) -> list[dict[str, Any]]:
        """Notes written from a recording whose summary could not be written, newest first.

        A note the owner has reviewed is theirs and is left alone, as is one a newer
        recording note merged into; both are the rules Write the summary again keeps.
        """
        jobs = await asyncio.to_thread(self.jobs) if jobs is None else jobs
        candidates = [
            job
            for job in jobs
            if job.generation_mode != "markdown-v1"
            and job.state == "succeeded"
            and job.note_id
            and job.source_id
        ]
        if not candidates:
            return []
        latest = self.latest_enrichment()
        reviewed_key = self.context.store.control.schema().role("reviewed_key")
        items: list[dict[str, Any]] = []
        ready: bool | None = None
        seen: set[str] = set()
        for job in sorted(candidates, key=lambda item: item.created_at, reverse=True):
            if job.note_id in seen or self.parent_note_id(job) != job.note_id:
                continue
            seen.add(job.note_id)
            summary = self.summary_of(job, latest)
            if summary["summary_state"] != "failed":
                continue
            try:
                note = await self.context.store.get_note(job.note_id)
            except StoreError:
                continue
            if note.frontmatter.get(reviewed_key) is True:
                continue
            if ready is None:
                ready = self.context.store.admin.notes.summary_service_state() == "on"
            why = summary["summary_error"] or "The AI service did not give a usable summary."
            items.append(
                {
                    "id": note.id,
                    "title": note.title,
                    "path": note.path,
                    "date": job.captured_at,
                    "message": why
                    + (
                        " Press Resummarize on its card to write it again from the same transcript."
                        if ready
                        else " Turn suggestions on and make sure the AI service answers, then "
                        "retry."
                    ),
                    "can_retry": ready,
                }
            )
        return items

    def progress_line(self, job: TranscriptionJob, *, ready: bool, paused: bool) -> dict[str, Any]:
        """One recording still on its way to a note, with its latest known state in plain words."""
        if not ready:
            message = NOT_SET_UP
        elif paused:
            message = "Transcription is paused. This recording continues when it resumes."
        elif job.error_rule == BUSY_RULE:
            message = BUSY_MESSAGE
        elif job.state == "running" and job.transcribed:
            message = "Transcribed. Writing it into a note."
        elif job.state == "running":
            message = "Being transcribed. This can take a while for a long recording."
        elif job.attempts:
            message = "The last try did not work. Coppermind will try again by itself."
        else:
            message = "Waiting for its turn to be transcribed."
        return {
            "id": job.id,
            "title": job.title or job.filename,
            "state": job.state,
            "message": message,
            "since": job.started_at or job.created_at,
        }

    async def save_assignment(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Choose the connection and model that transcribe recordings, and switch it on."""
        given = FeatureAssignment.model_validate(payload["assignment"])
        async with self.context.lock:
            config = self.context.config()
            self.context.check_revision(config, payload)
            if given.connection:
                connection = self.context.connection(given.connection)
                if connection.provider == "anthropic":
                    raise ValueError(
                        "Anthropic does not offer transcription. Choose an OpenAI-compatible "
                        "connection."
                    )
            if given.enabled and not given.connection:
                raise ValueError("choose a service before turning transcription on")
            old = config.assignments.get("transcription") or FeatureAssignment()
            config.assignments["transcription"] = FeatureAssignment(
                connection=given.connection,
                model=given.model.strip(),
                enabled=given.enabled,
                paused=given.paused,
                wait_s=given.wait_s,
                job_limit_s=given.job_limit_s
                if "job_limit_s" in given.model_fields_set
                else old.job_limit_s,
                attempts=given.attempts,
                response_format=given.response_format,
                automatic_after=old.automatic_after,
            )
            self.context.save_config(config)
        return {"saved": "transcription"}

    # -- intake --------------------------------------------------------------------------

    async def accept(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Queue a stored recording for transcription; the same request answers the same job."""
        try:
            request = RecordingRequest.model_validate(payload)
        except ValidationError as exc:
            raise ValueError(
                "; ".join(f"{'.'.join(str(p) for p in e['loc'])}: {e['msg']}" for e in exc.errors())
            ) from exc
        identity = job_id(request.provider, request.external_source_id)
        # An intake already accepted answers first: replaying a request must still find its job
        # after transcription is switched off or the recording is removed.
        async with self.context.lock:
            try:
                existing = self.load(identity)
            except ValueError:
                existing = None
        if existing is not None:
            return self.replay(existing, request)
        assignment = self.ready()
        try:
            _, revision = await asyncio.to_thread(
                artifacts.current_file, self.context.store, request.artifact_id
            )
        except ArtifactMissing as exc:
            raise ValueError(
                f"artifact_id: no stored file with id {request.artifact_id}. Upload the "
                "recording first (POST /v1/staged for a large one), then name its id here."
            ) from exc
        mime = str(revision.get("mime_type") or "")
        if not mime.startswith("audio/"):
            raise ValueError(
                f"artifact_id: this file is {mime or 'of an unknown type'}, not a recording. "
                "Send the audio with an audio media type."
            )
        accepted_revision = revision["revision"]
        async with self.context.lock:
            existing = None
            with contextlib.suppress(ValueError):
                existing = self.load(identity)
            if existing is not None:
                return self.replay(existing, request)
            # Cleanup may have retired the artifact while this request was waiting.
            try:
                _, revision = await asyncio.to_thread(
                    artifacts.current_file, self.context.store, request.artifact_id
                )
            except ArtifactMissing as exc:
                raise ValueError("artifact_id: the recording is no longer available.") from exc
            if revision["revision"] != accepted_revision:
                raise ValueError("artifact_id: the recording changed; submit the request again.")
            job = TranscriptionJob(
                id=identity,
                generation_mode="markdown-v1",
                artifact_id=request.artifact_id,
                artifact_revision=int(revision["revision"]),
                filename=str(revision["filename"]),
                mime_type=mime,
                size_bytes=int(revision["size_bytes"]),
                title=request.title,
                provider=request.provider,
                external_source_id=request.external_source_id,
                origin=request.origin or "api",
                captured_at=request.captured_at.isoformat() if request.captured_at else "",
                metadata=request.metadata,
                frontmatter=request.frontmatter,
                attempt_limit=assignment.attempts,
                created_at=_now(),
            )
            self.save(job)
        return self.report(job)

    def replay(self, existing: TranscriptionJob, request: RecordingRequest) -> dict[str, Any]:
        if existing.artifact_id != request.artifact_id:
            raise ValueError(
                "external_source_id: this provider and id already belong to a different "
                "recording. Use a new external_source_id for new material."
            )
        return self.report(existing)

    def summary_of(self, job: TranscriptionJob, latest: dict[str, EnrichmentJob]) -> dict[str, Any]:
        """Where the summary stands, apart from the transcript. A recording written up in one
        step has its summary in the note it files; an older one has it written afterwards by a
        suggestions job, the newest of which `latest` holds for the note."""
        state, error, rule, attempts, finished = "pending", "", "", 0, ""
        if job.generation_mode == "markdown-v1":
            written = bool(self.context.read("recording-writeups/" + job.id, {}).get("body"))
            if job.state == "succeeded" or written:
                state, finished, attempts = "succeeded", job.succeeded_at, job.attempts
            elif (
                job.error_rule.startswith("writeup-")
                and job.state == "failed"
                and (job.attempts >= job.attempt_limit or repeats_only(job.error_rule))
            ):
                state, rule, attempts = "failed", job.error_rule, job.attempts
                error, finished = job.display_error, job.failed_at
            elif job.state == "running" and job.stage in {"Writing up", "Saving note"}:
                state, attempts = "running", job.attempts
        elif job.state == "succeeded" and job.note_id:
            enrichment = latest.get(job.note_id)
            if enrichment is None:
                enabled = self.context.config().assignments["enrichment"].enabled
                state = "pending" if enabled else "skipped"
            else:
                attempts, finished = enrichment.attempts, enrichment.finished_at
                ended = enrichment.ended
                if ended == "succeeded":
                    written = enrichment.result and enrichment.result.meeting_summary
                    state = "succeeded" if written else "skipped"
                elif ended == "failed":
                    state, rule = "failed", enrichment.error_rule
                    error = enrichment.plain or enrichment.error
                elif ended == "skipped":
                    state = "skipped"
                elif enrichment.state == "running":
                    state = "running"
        return {
            "summary_state": state,
            "summary_error": error,
            "summary_error_rule": rule,
            "summary_attempts": attempts,
            "summary_finished_at": finished,
        }

    def latest_enrichment(self) -> dict[str, EnrichmentJob]:
        newest: dict[str, EnrichmentJob] = {}
        for item in sorted(self.context.jobs(), key=lambda item: item.created_at):
            if item.purpose != "dossier":
                newest[item.note_id] = item
        return newest

    def report(
        self, job: TranscriptionJob, latest: dict[str, EnrichmentJob] | None = None
    ) -> dict[str, Any]:
        """One recording's status with where its summary stands."""
        if latest is None and job.generation_mode != "markdown-v1" and job.note_id:
            latest = self.latest_enrichment()
        return {**job.status().model_dump(mode="json"), **self.summary_of(job, latest or {})}

    async def listing_page(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Recordings, newest first, optionally only those in one `state`, from one `provider`
        or with one `external_source_id`, a page at a time."""
        unknown = set(payload) - {"state", "provider", "external_source_id", "limit", "cursor"}
        if unknown:
            raise ValueError("unknown filter: " + ", ".join(sorted(unknown)))
        state = payload.get("state")
        if state not in {None, "queued", "running", "succeeded", "failed"}:
            raise ValueError("state: use queued, running, succeeded or failed")
        limit = payload.get("limit", 50)
        if type(limit) is not int or not 1 <= limit <= 200:
            raise ValueError("limit: use a number from 1 to 200")
        jobs = [
            job
            for job in await asyncio.to_thread(self.jobs)
            if (state is None or job.state == state)
            and (payload.get("provider") in {None, job.provider})
            and (payload.get("external_source_id") in {None, job.external_source_id})
        ]
        jobs.sort(key=lambda job: (job.created_at, job.id), reverse=True)
        cursor = payload.get("cursor")
        if cursor:
            if not isinstance(cursor, str) or "|" not in cursor:
                raise ValueError("cursor: not one this service gave")
            after = tuple(cursor.split("|", 1))
            jobs = [job for job in jobs if (job.created_at, job.id) < after]
        page = jobs[:limit]
        latest = self.latest_enrichment() if any(job.note_id for job in page) else {}
        more = len(jobs) > limit
        return {
            "items": [await self.resolved(job, latest) for job in page],
            "next_cursor": f"{page[-1].created_at}|{page[-1].id}" if more else None,
        }

    async def resolved(
        self, job: TranscriptionJob, latest: dict[str, EnrichmentJob] | None = None
    ) -> dict[str, Any]:
        """The status, with the note a merged recording now lives in rather than the retired
        generated one."""
        result = self.report(job, latest)
        parent = self.parent_note_id(job)
        if parent != job.note_id:
            result["note_id"] = parent
            result["note_path"] = (await self.note_info(parent))["note_path"]
        return result

    async def status(self, payload: dict[str, Any]) -> dict[str, Any]:
        return await self.resolved(self.load(str(payload.get("id", ""))))

    async def retry(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Queue a failed intake again with fresh attempts; a saved transcript is reused."""
        async with self.context.lock:
            job = self.load(str(payload.get("id", "")))
            if job.audio_removal_stuck and not payload.get("failed_only"):
                job.audio_removal_attempts, job.audio_removal_retry_after = 0, ""
                job.audio_removal_error = ""
                self.save(job)
                return {"job": job.id}
            if job.state != "failed":
                raise ValueError("only a failed recording can be retried")
            self.ready()
            job.state, job.attempts, job.busy_since, job.failed_at = "queued", 0, "", ""
            job.remote_job_id, job.remote_job_started, job.remote_job_resubmits = "", 0, 0
            job.set_error()
            job.dismissed = False
            self.save(job)
        return {"job": job.id}

    async def dismiss(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Take a failed intake off the waiting list. Nothing is deleted."""
        async with self.context.lock:
            job = self.load(str(payload.get("id", "")))
            if job.state != "failed":
                raise ValueError("only a failed recording can be dismissed")
            if self.retry_pending(job):
                raise ValueError("the app will try this recording again by itself")
            job.dismissed = True
            self.save(job)
        return {"job": job.id}

    # -- worker --------------------------------------------------------------------------

    async def run(self) -> None:
        while True:
            worked = False
            try:
                worked = await self.tick()
                self.worker_error = ""
            except asyncio.CancelledError:
                raise
            except Exception:
                self.worker_error = (
                    "The recording worker stopped unexpectedly and will try again shortly."
                )
                log.exception("recording worker failed")
            if not worked:
                await asyncio.sleep(10)

    async def apply_deferred_voices(self) -> bool:
        """Rewrite speaker names held back while their note's review was unfinished."""
        from coppermind_store.voice_relabel import apply_deferred
        from coppermind_store.voice_store import VoiceStore

        if not VoiceStore(self.context).deferred_relabels():
            return False
        async with self.context.lifecycle.lock, self.context.lock:
            return await apply_deferred(self.context)

    async def tick(self) -> bool:
        """Run the oldest job that is due. True when one ran."""
        try:
            if await self.apply_deferred_voices():
                return True
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("deferred voice relabel failed")
        for job in sorted(await asyncio.to_thread(self.jobs), key=lambda item: item.created_at):
            if job.state == "succeeded" and not job.audio_removed:
                if job.audio_removal_stuck:
                    continue
                if job.audio_removal_retry_after and job.audio_removal_retry_after > _now():
                    continue
                if await self.remove_reviewed_audio(job):
                    return True
        assignment = self.assignment()
        if assignment is None or not assignment.enabled or assignment.paused:
            return False
        for known in sorted(await asyncio.to_thread(self.jobs), key=lambda item: item.created_at):
            job = self.load(known.id)
            if job.state == "succeeded" or job.error_rule == DELETED_RULE:
                continue
            if job.state == "running":
                # The store stopped mid-call. That is not a failed attempt: asking again polls
                # the saved remote job, or sends the recording again under the same
                # Idempotency-Key if the service lost it or is still busy.
                self.interrupt(job)
                self.save(job)
            if job.state == "failed" and job.attempts < job.attempt_limit:
                if job.retry_after and job.retry_after > _now():
                    continue
                if repeats_only(job.error_rule):
                    continue
                job.state = "queued"
            if job.state == "queued":
                if job.retry_after and job.retry_after > _now():
                    continue
                await self.run_job(job, assignment)
                return True
        return False

    @staticmethod
    def interrupt(job: TranscriptionJob) -> None:
        job.state, job.attempts = "queued", max(0, job.attempts - 1)
        job.set_error()

    @staticmethod
    def wait_for_service(job: TranscriptionJob, exc: ProviderError) -> None:
        """The service said busy: ask again soon without using up an attempt."""
        now = datetime.now(UTC)
        job.attempts = max(0, job.attempts - 1)
        since = datetime.fromisoformat(job.busy_since) if job.busy_since else now
        job.busy_since = since.isoformat()
        if (now - since).total_seconds() >= BUSY_LIMIT_S:
            job.state = "failed"
            prefix = str(exc).split(" failed:", 1)[0] + ": " if str(exc).startswith("Part ") else ""
            job.set_error(
                prefix + "The transcription service stayed busy for 24 hours, so the app stopped "
                "asking. Press Retry when it is free.",
                "transcription-busy-limit",
            )
            return
        wait = exc.retry_after or BUSY_WAIT_S * random.uniform(1.0, 1.5)
        job.state = "queued"
        job.set_error(
            str(exc) if str(exc).startswith("Part ") else BUSY_MESSAGE,
            BUSY_RULE,
            retry_after=(now + timedelta(seconds=wait)).isoformat(),
        )

    async def remove_reviewed_audio(self, job: TranscriptionJob) -> bool:
        """Remove only the accepted revision after its nonempty transcript is filed."""
        async with self.context.lock:
            return await self._remove_reviewed_audio(job)

    async def _remove_reviewed_audio(self, job: TranscriptionJob) -> bool:
        store = self.context.store
        try:
            if not job.transcribed or not job.note_id:
                return False
            merge = (
                self.context.read("recording-merges/" + job.source_id, {}) if job.source_id else {}
            )
            if merge and merge.get("state") != "complete":
                return False
            note_id = self.parent_note_id(job)
            async with store.session_factory() as session:
                row = await session.get(Note, note_id)
            if (
                row is not None
                and self.context.read("review-completions/" + note_id, {}).get("state")
                == "applying"
            ):
                return False
            if row is None:
                if not await self._purged(note_id):
                    return False
            elif not (row.filed and row.reviewed):
                return False
            deleted = row is None
            if await self.shared_audio(job):
                return self._keep_audio(job, AUDIO_KEPT_SHARED)
            transcript = await asyncio.to_thread(self.saved_transcript, job)
            if not any(
                str(segment.get("text") or "").strip()
                for segment in transcript.get("segments", [])
                if isinstance(segment, dict)
            ):
                return False
            if deleted:
                await self._remove_audio(job)
                return self._audio_removed(job)
            note = await store.get_note(note_id)
            reviewed_key = store.control.schema().role("reviewed_key")
            if note.frontmatter.get(reviewed_key) is not True or not note.filed:
                return False
            try:
                manifest = await asyncio.to_thread(artifacts.read_manifest, store, job.artifact_id)
            except ArtifactMissing:
                manifest = None
            link = None
            facts = f"size: {job.size_bytes} bytes"
            if manifest is not None:
                revision = artifacts._current_revision(manifest)
                if not job.artifact_revision or revision.get("revision") != job.artifact_revision:
                    raise ValueError("The recording has changed since it was accepted.")
                link = artifacts.link_for(
                    manifest.get("path"), str(manifest["title"]), manifest.get("url")
                )
                facts = f"SHA-256: {revision['sha256']}; size: {revision['size_bytes']} bytes"
            duration = transcript.get("duration")
            length = f"{duration} seconds" if duration is not None else "unknown"
            receipt = f"Audio is scheduled for removal after review. {facts}; length: {length}."
            pointer = job.metadata.get("archive_url")
            if pointer:
                receipt += f" Archive: {pointer}"
            finished = receipt.replace("is scheduled for removal", "was removed")
            if receipt not in note.body and finished not in note.body:
                artifacts_key = store.control.schema().optional_role("artifacts_key")
                if merge:
                    marker = f"<!-- coppermind-recording:{job.source_id} -->"
                    note = await store.settle_recording_audio(
                        note_id,
                        job.artifact_id,
                        marker if marker in note.body else "",
                        f"\n{receipt}\n\n{marker}",
                        note.content_hash,
                    )
                else:
                    body = (
                        note.body.replace(link, receipt)
                        if link and link in note.body
                        else note.body + "\n\n" + receipt + "\n"
                    )
                    fields = dict(note.frontmatter)
                    cited = fields.get(artifacts_key)
                    if isinstance(cited, list):
                        fields[artifacts_key] = [item for item in cited if item != job.artifact_id]
                    note = await store.replace_note(
                        note_id,
                        ReplaceNote(frontmatter=fields, body=body),
                        note.content_hash,
                    )
            # Serialize against API note edits and recheck both the file and filing mirror.
            from coppermind_store.notes import _bytes_at

            relative, path = await store._locate(note_id)
            async with store._lock_for(note_id):
                _, fields, _ = _bytes_at(
                    note_id, relative, path, store.control.schema(), note.content_hash
                )
                async with store.session_factory() as session:
                    row = await session.get(Note, note_id)
                    if (
                        not row
                        or not row.filed
                        or not row.reviewed
                        or fields.get(reviewed_key) is not True
                    ):
                        return False
                await self._remove_audio(job)
            note = await store.get_note(note_id)
            if receipt in note.body:
                if merge:
                    await store.settle_recording_audio(
                        note_id, "", receipt, finished, note.content_hash
                    )
                else:
                    await store.replace_note(
                        note_id,
                        ReplaceNote(
                            frontmatter=note.frontmatter, body=note.body.replace(receipt, finished)
                        ),
                        note.content_hash,
                    )
            return self._audio_removed(job)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("recording audio removal failed for %s", job.id)
            job.audio_removal_attempts += 1
            job.audio_removal_error = "The reviewed recording could not be removed."
            job.audio_removal_retry_after = (
                datetime.now(UTC) + timedelta(minutes=5 * job.audio_removal_attempts)
            ).isoformat()
            self.save(job)
            return True

    async def _remove_audio(self, job: TranscriptionJob) -> None:
        with contextlib.suppress(ArtifactMissing):
            await artifacts.remove_recording_audio(
                self.context.store, job.artifact_id, job.artifact_revision
            )

    def _audio_removed(self, job: TranscriptionJob) -> bool:
        (self.context.root / "voice-pending" / (job.id + ".json")).unlink(missing_ok=True)
        job.audio_removed, job.audio_kept = True, ""
        job.audio_removal_error, job.audio_removal_retry_after = "", ""
        job.audio_removal_attempts = 0
        self.save(job)
        return True

    def _keep_audio(self, job: TranscriptionJob, reason: str) -> bool:
        if job.audio_kept != reason or job.audio_removal_error or job.audio_removal_attempts:
            job.audio_kept, job.audio_removal_error = reason, ""
            job.audio_removal_retry_after, job.audio_removal_attempts = "", 0
            self.save(job)
        return False

    async def _purged(self, note_id: str) -> bool:
        """A missing database row means removed only when no note file carries the identity."""
        index = self.context.store._identity_index
        if not index.fresh():
            await index.refresh()
        found = index.lookup(note_id)
        return found is not None and not found

    async def shared_audio(self, job: TranscriptionJob) -> bool:
        """Whether another unfinished intake, or any other note, still uses this audio."""
        store = self.context.store

        async def finished(note_id: str) -> bool:
            async with store.session_factory() as session:
                row = await session.get(Note, note_id)
            if row is None:
                return await self._purged(note_id)
            return bool(row.filed and row.reviewed)

        for other in await asyncio.to_thread(self.jobs):
            if (
                other.id == job.id
                or other.artifact_id != job.artifact_id
                or other.audio_removed
                or other.error_rule == DELETED_RULE
            ):
                continue
            if other.state != "succeeded" or not await finished(self.parent_note_id(other)):
                return True
        async with store.session_factory() as session:
            # Deleted and missing notes remain restorable and can still need the audio.
            citing = (
                await session.scalars(
                    sa.select(Note.id).where(Note.artifact_ids.overlap([job.artifact_id]))
                )
            ).all()
        own = {
            note_id
            for other in await asyncio.to_thread(self.jobs)
            if other.artifact_id == job.artifact_id
            for note_id in (other.note_id, self.parent_note_id(other))
        }
        return any(note_id not in own for note_id in citing)

    async def run_job(self, job: TranscriptionJob, assignment: FeatureAssignment) -> None:
        from coppermind_store.context_service import TIMEOUT_BACKOFF_S

        job.state, job.started_at = "running", _now()
        job.dismissed = False
        job.attempts += 1
        job.set_error()
        self.save(job)

        def later() -> str:
            if job.attempts >= job.attempt_limit:
                return ""
            return (datetime.now(UTC) + timedelta(seconds=TIMEOUT_BACKOFF_S)).isoformat()

        busy = False
        try:
            transcript = (
                self.saved_transcript(job) if job.transcribed else await self.transcribe(job)
            )
            await self.file_note(job, transcript)
            job.state, job.succeeded_at = "succeeded", _now()
            job.stage = "Note ready"
            job.set_error()
        except asyncio.CancelledError:
            self.interrupt(job)
            self.save(job)
            raise
        except ProviderError as exc:
            if exc.rule == BUSY_RULE:
                busy = True
                self.wait_for_service(job, exc)
            else:
                wait = (
                    (
                        datetime.now(UTC)
                        + timedelta(seconds=RETRY_BACKOFF_S * 2 ** (job.attempts - 1))
                    ).isoformat()
                    if not repeats_only(exc.rule) and job.attempts < job.attempt_limit
                    else ""
                )
                job.state = "failed"
                job.set_error(
                    str(exc),
                    exc.rule,
                    reply=exc.reply,
                    retry_after=wait,
                    detail=getattr(exc, "detail", ""),
                )
        except ArtifactMissing:
            job.state = "failed"
            job.set_error(
                "The stored recording was removed before the note could cite it. The transcript "
                "is kept and the note is filed without that citation."
                if job.transcribed
                else "The stored recording is gone, so there is nothing to transcribe. "
                "Upload it again under a new external id.",
                "recording-missing",
            )
        except ValidationFailed as exc:
            job.state = "failed"
            job.field_problems = exc.field_problems
            job.set_error(
                "The note could not be filed: " + "; ".join(exc.errors)[:500] + ". The transcript "
                "is kept. The note fields are fixed once the recording is accepted, so a retry "
                "succeeds only after the schema is changed; otherwise upload the recording "
                "again under a new external id, which transcribes it again.",
                "note-rejected",
            )
        except (StoreError, OSError) as exc:
            job.state = "failed"
            job.set_error(
                f"Filing the note failed ({type(exc).__name__}). The transcript is kept; "
                "retry once the store is healthy."
                if job.transcribed
                else f"The stored recording could not be read ({type(exc).__name__}). The audio "
                "is kept; retry once the store is healthy.",
                "filing-failed" if job.transcribed else "recording-unreadable",
                retry_after=later(),
            )
        except ValueError as exc:
            job.state = "failed"
            job.set_error(
                ("The note could not be filed: " if job.transcribed else "") + str(exc)[:500],
                "recording-not-ready",
                retry_after=later(),
            )
        except Exception:
            job.state = "failed"
            job.set_error(
                "Transcription stopped unexpectedly. Your recording is still saved"
                + (" and so is its transcript" if job.transcribed else "")
                + ". Try again; if it fails again, open details.",
                "job-error",
                retry_after=later(),
            )
            log.exception("recording job %s failed unexpectedly", job.id)
        if not busy:
            job.busy_since = ""
        if job.state == "failed":
            job.failed_at = _now()
            log.warning(
                "recording job %s failed: rule=%s attempts=%s", job.id, job.error_rule, job.attempts
            )
        elif job.state == "succeeded":
            job.failed_at = ""
            log.info("recording job %s outcome=succeeded attempts=%s", job.id, job.attempts)
        self.save(job)

    def transcript_path(self, job: TranscriptionJob) -> str:
        return f"recording-transcripts/{job.id}"

    def saved_transcript(self, job: TranscriptionJob) -> dict[str, Any]:
        transcript = self.context.read(self.transcript_path(job), None)
        if not isinstance(transcript, dict):
            job.transcribed = False
            raise ProviderError(
                "The saved transcript could not be read, so the recording will be transcribed "
                "again.",
                "transcript-lost",
                waiting=True,
            )
        return transcript

    async def calendar_speaker_hint(self, job: TranscriptionJob) -> int | None:
        """Use a linked event, or an unambiguous same-day title, as an upper bound."""
        from types import SimpleNamespace

        from coppermind_store.recording_writeup import local_instant

        fields = dict(job.frontmatter)
        date_key = self.context.store.control.schema().role("date_key")
        zone = ZoneInfo(self.context.store.control.settings().general.timezone)
        captured = local_instant(job.captured_at, zone)
        if not parse_note_time(fields.get(date_key)).valid and captured:
            # The note date is local time without an offset; the offset form finds nothing.
            fields[date_key] = captured.replace(tzinfo=None, microsecond=0).isoformat()
        events = await self.context.calendar_candidates(SimpleNamespace(frontmatter=fields))
        assignment = self.context.config().assignments["enrichment"]
        linked = fields.get(assignment.event_key(fields)) if assignment.event_field else None
        if linked:
            candidates = [event for event in events if event["event_id"] == linked]
        else:
            candidates = [
                event
                for event in events
                if event["title"].strip().casefold() == job.title.strip().casefold()
            ]
        if len(candidates) != 1:
            return None
        count = len(candidates[0].get("people", []))
        return count if count > 0 else None

    async def transcribe(self, job: TranscriptionJob) -> dict[str, Any]:
        assignment = self.assignment()
        assert assignment is not None
        try:
            connection = self.context.connection(assignment.connection)
        except ValueError as exc:
            raise ProviderError(
                "No AI service is chosen for transcription: "
                f"{exc}. Open Transcription in Admin and choose one.",
                "connection-missing",
            ) from exc
        path, revision = await asyncio.to_thread(
            artifacts.current_file,
            self.context.store,
            job.artifact_id,
            job.artifact_revision or None,
        )

        duration = job.metadata.get("duration_seconds")
        if (
            isinstance(duration, bool)
            or not isinstance(duration, (int, float))
            or not math.isfinite(duration)
            or duration <= 0
        ):
            duration = None
        speakers = job.metadata.get("num_speakers")
        if isinstance(speakers, bool) or not isinstance(speakers, int) or speakers < 1:
            speakers = None
        maximum = None
        if speakers is None:
            try:
                maximum = await self.calendar_speaker_hint(job)
            except Exception:
                log.warning("calendar speaker hint unavailable for %s", job.id, exc_info=True)
                maximum = None

        def save_remote(remote_id: str, started: float, resubmits: int, message: str) -> None:
            job.remote_job_id, job.remote_job_started, job.remote_job_resubmits = (
                remote_id,
                started,
                resubmits,
            )
            job.set_error(message, "transcription-recovering" if message else "")
            self.save(job)

        from coppermind_store.voice_store import VoiceStore

        voice_enabled = VoiceStore(self.context).recognition_enabled()
        from coppermind_store import audio_parts

        try:
            actual_duration = await audio_parts.duration(path)
        except ProviderError:
            # Let the service handle formats it understands that ffprobe does not,
            # unless metadata already proves this recording needs splitting.
            if duration is not None and duration > assignment.job_limit_s:
                raise
            actual_duration = 0
        options = dict(
            num_speakers=speakers,
            max_speakers=maximum,
            include_speaker_embeddings=voice_enabled,
        )
        if actual_duration <= assignment.job_limit_s:
            transcript, usage = await self.context.provider.transcribe(
                connection,
                self.context.key(connection.id),
                assignment,
                path,
                filename=job.filename,
                mime_type=job.mime_type,
                size_bytes=int(revision["size_bytes"]),
                job_id=job.id,
                remote_job_id=job.remote_job_id,
                job_started=job.remote_job_started,
                job_resubmits=job.remote_job_resubmits,
                job_update=save_remote,
                duration_seconds=duration,
                **options,
            )
        else:
            # Leave a second of headroom for the service's duration measurement.
            part_length = assignment.job_limit_s - 1
            count = math.ceil(actual_duration / part_length)
            transcript = {
                "language": "",
                "duration": actual_duration,
                "segments": [],
                "speakers": [],
            }
            usage = {"model": assignment.model}
            silence: ProviderError | None = None
            with tempfile.TemporaryDirectory(prefix="coppermind-audio-") as directory:
                for index in range(count):
                    start = index * part_length
                    length = min(part_length, actual_duration - start)
                    part = Path(directory) / f"part-{index + 1}"
                    try:
                        part, part_mime = await audio_parts.cut(
                            path, part, start, length, job.filename
                        )
                        result, part_usage = await self.context.provider.transcribe(
                            connection,
                            self.context.key(connection.id),
                            assignment,
                            part,
                            filename=part.name,
                            mime_type=part_mime,
                            size_bytes=part.stat().st_size,
                            job_id=hashlib.sha256(
                                f"{job.id}:{part_length}:{index}".encode()
                            ).hexdigest(),
                            duration_seconds=length,
                            **options,
                        )
                    except ProviderError as exc:
                        if exc.rule in NO_SPEECH_RULES:
                            silence = exc
                            continue
                        raise ProviderError(
                            f"Part {index + 1} of {count} failed: {exc}",
                            exc.rule,
                            reply=exc.reply,
                            waiting=exc.waiting,
                            retry_after=exc.retry_after,
                        ) from exc
                    except OSError as exc:
                        raise ProviderError(
                            f"Part {index + 1} of {count} could not be prepared.",
                            "recording-unreadable",
                        ) from exc
                    finally:
                        part.unlink(missing_ok=True)
                    if not transcript["language"]:
                        transcript["language"] = result.get("language", "")
                    for segment in result["segments"]:
                        segment["speaker"] = (
                            f"Part {index + 1}: {segment['speaker']}" if segment["speaker"] else ""
                        )
                        for key in ("start", "end"):
                            if segment[key] is not None:
                                segment[key] += start
                        transcript["segments"].append(segment)
                    for speaker in result.get("speakers", []):
                        if isinstance(speaker, dict) and isinstance(speaker.get("label"), str):
                            transcript["speakers"].append(
                                {**speaker, "label": f"Part {index + 1}: {speaker['label']}"}
                            )
                    for key, value in part_usage.items():
                        if isinstance(value, int) and not isinstance(value, bool):
                            usage[key] = usage.get(key, 0) + value
            if not transcript["segments"] and silence is not None:
                raise silence
        pending = transcript.pop("speakers", [])
        async with self.context.lock:
            if voice_enabled and VoiceStore(self.context).recognition_enabled():
                self.context.write("voice-pending/" + job.id, pending)
        transcript["model"] = assignment.model
        self.context.write(self.transcript_path(job), transcript)
        job.remote_job_id, job.remote_job_started, job.remote_job_resubmits = "", 0, 0
        job.transcribed, job.usage = True, usage
        self.save(job)
        return transcript

    async def with_references(
        self, job: TranscriptionJob, writeup: dict[str, Any], body: str
    ) -> str:
        """The write-up followed by its references, one block at the very bottom. The link to
        the transcript is placed when the note is filed, once its place is known."""
        from coppermind.recording_writeup import SOURCE_LINK_TOKEN, references_block

        audio = None
        try:
            paths = await artifacts.known_paths(self.context.store, [job.artifact_id])
            manifest = await asyncio.to_thread(
                artifacts.read_manifest, self.context.store, job.artifact_id
            )
            audio = artifacts.link_for(
                paths.get(job.artifact_id), str(manifest["title"]), manifest.get("url")
            )
        except (ValidationFailed, KeyError, OSError):
            # Filing reports a missing recording itself, as it always has.
            pass
        return (
            body.rstrip("\n")
            + "\n\n"
            + references_block(
                transcript=SOURCE_LINK_TOKEN,
                audio=audio,
                calendar=writeup.get("calendar_status")
                or "not matched, the recording title was used",
            )
        )

    async def file_note(self, job: TranscriptionJob, transcript: dict[str, Any]) -> None:
        """File the transcript as a source and a note in Review, and cite the recording."""
        from coppermind_store.speaker_names import rename_speakers, speaker_labels
        from coppermind_store.voice_store import VoiceStore

        async with self.context.lock:
            voice = VoiceStore(self.context)
            voice_map = self.context.read("voice-mappings/" + job.id, {})
            if voice.recognition_enabled() and not voice_map:
                pending = self.context.read("voice-pending/" + job.id, [])
                by_label = {
                    speaker["label"]: speaker
                    for speaker in pending
                    if isinstance(speaker, dict) and isinstance(speaker.get("label"), str)
                }
                people = self.context.store.entities.load().entities
                settings = self.context.read("voice-settings", {"strong": 0.60, "maybe": 0.45})
                named: dict[str, str] = {}
                named_ids: dict[str, str] = {}
                if job.generation_mode == "markdown-v1":
                    for label, speaker in by_label.items():
                        strong = [
                            m
                            for m in voice.match(speaker.get("embeddings", []), **settings)
                            if m["strength"] == "strong"
                        ]
                        if len(strong) == 1:
                            person = people.get(strong[0]["person_id"])
                            if (
                                person
                                and person.kind == "person"
                                and not person.retired_at
                                and not person.redirect
                            ):
                                named[label] = person.name
                                named_ids[label] = person.id
                    # Separate diarized voices in one part must not acquire the same name.
                    from coppermind_store.voice_store import _part

                    named = {
                        label: name
                        for label, name in named.items()
                        if sum(
                            n == name and _part(other) == _part(label) for other, n in named.items()
                        )
                        == 1
                    }
                for label in speaker_labels(transcript):
                    speaker = by_label.get(label, {})
                    if label in named:
                        voice_map[label] = named[label]
                        voice.record_named_match("recording:" + job.id, label, named_ids[label])
                        continue
                    identity = voice.capture_unknown(
                        "recording:" + job.id,
                        label,
                        _now(),
                        speaker.get("speech_seconds"),
                        speaker.get("embeddings", []),
                    )
                    if identity:
                        voice_map[label] = voice.unknown_summaries()[identity]["name"]
                    elif job.generation_mode == "markdown-v1":
                        voice_map[label] = f"Unknown voice {len(voice_map) + 1} (recording-local)"
                self.context.write("voice-mappings/" + job.id, voice_map)
                # Who each recognised name is, so the note can link their dossier.
                self.context.write(
                    "voice-basis/" + job.id,
                    {named[label]: named_ids[label] for label in named if label in voice_map},
                )
            if job.generation_mode == "markdown-v1" and not voice_map:
                voice_map = {
                    label: f"Unknown voice {i} (recording-local)"
                    for i, label in enumerate(speaker_labels(transcript), 1)
                }
                self.context.write("voice-mappings/" + job.id, voice_map)
            if voice_map:
                voice.set_segments("recording:" + job.id, transcript)
                transcript = rename_speakers(transcript, voice_map)
        title, body = job.title, SUMMARY_PENDING
        from coppermind_store import filled_in

        frontmatter = dict(job.frontmatter)
        wrote: dict[str, Any] = {}
        if job.generation_mode == "markdown-v1":
            from coppermind_store.recording_writeup import generate

            job.stage = "Writing up"
            self.save(job)
            writeup = await generate(self.context, job, transcript, voice_map)
            title, body, transcript = writeup["title"], writeup["body"], writeup["transcript"]
            # The note arrives filled in: what the owner gave with the recording stays, and
            # the write-up's answers go into everything else.
            wrote = filled_in.fill(
                self.context,
                frontmatter,
                filled_in.answers(self.context, writeup),
                {},
                filled_in.event_of(writeup),
            )
            frontmatter = {**frontmatter, **wrote}
            body = await self.with_references(job, writeup, body)
            job.boundaries = [RecordingBoundary.model_validate(b) for b in writeup["boundaries"]]
            job.stage = "Saving note"
            self.save(job)
        captured = datetime.fromisoformat(job.captured_at) if job.captured_at else None
        request = IngestRequest(
            source=IngestSource(
                provider=job.provider,
                external_source_id=(
                    f"recording:{job.id}:{job.artifact_revision}"
                    if job.generation_mode == "markdown-v1"
                    else job.external_source_id
                ),
                source_type="transcript",
                origin=job.origin,
                captured_at=captured,
                metadata={
                    **job.metadata,
                    "recording_artifact_id": job.artifact_id,
                    "transcription_model": transcript.get("model", ""),
                    **(
                        {"generation_mode": job.generation_mode}
                        if job.generation_mode == "markdown-v1"
                        else {}
                    ),
                },
                artifacts=[
                    IngestArtifact(
                        name="transcript.txt",
                        mime_type="text/plain",
                        content=render_transcript(transcript),
                    ),
                    IngestArtifact(
                        name="transcript.json",
                        mime_type="application/json",
                        content=json.dumps(transcript, ensure_ascii=False, indent=1),
                    ),
                ],
            ),
            note=IngestNote(title=title, body=body, frontmatter=frontmatter),
        )
        # Once filing is durable, replay must not restore an older transcript over
        # a later explicit speaker correction.
        if job.generation_mode != "markdown-v1" or not (job.note_id and job.source_id):
            result = await self.context.store.ingest(request)
            merge = self.context.read("recording-merges/" + result.source.id, {})
            if merge.get("state") != "complete":
                job.note_id, job.note_path = result.note.id, result.note.path
            job.source_id = result.source.id
            if wrote and job.note_id == result.note.id:
                made = await self.context.store.get_note(job.note_id)
                filled_in.remember(self.context, job.note_id, made.frontmatter, wrote)
        else:
            merge = self.context.read("recording-merges/" + job.source_id, {})
        async with self.context.lock:
            VoiceStore(self.context).bind_recording("recording:" + job.id, job.note_id)
            pending = self.context.read("voice-pending/" + job.id, [])
            for speaker in pending:
                if isinstance(speaker, dict):
                    speaker["label"] = voice_map.get(speaker.get("label"), speaker.get("label"))
            if pending:
                self.context.write("voice-pending/" + job.id, pending)
        self.save(job)
        if merge.get("state") == "complete":
            return
        try:
            await artifacts.known_paths(self.context.store, [job.artifact_id])
        except ValidationFailed as exc:
            raise ArtifactMissing(job.artifact_id) from exc
        await artifacts.cite(self.context.store, job.note_id, [job.artifact_id])
        if job.generation_mode == "markdown-v1":
            key = "recording-writeups/" + job.id
            saved = self.context.read(key, {})
            if "filed_body" not in saved:
                saved["filed_body"] = (await self.context.store.get_note(job.note_id)).body
                self.context.write(key, saved)
            # A provisional voice can be named after generation but before filing.
            # File the saved receipt first, then apply that explicit correction through
            # the same conservative relabel path used for an already filed note.
            from coppermind_store.voice_relabel import relabel_recording

            async with self.context.lock:
                current = self.context.read("voice-mappings/" + job.id, {})
                for label, old in saved.get("voice_map", {}).items():
                    new = current.get(label, old)
                    if new == old:
                        continue
                    positions = [
                        i
                        for i, segment in enumerate(saved["transcript"]["segments"])
                        if segment.get("speaker") == old
                    ]
                    await relabel_recording(
                        self.context,
                        {
                            "note_id": job.note_id,
                            "source_id": job.source_id,
                            "label": label,
                            "segments": positions,
                        },
                        old,
                        new,
                    )


# A refusal that the same request would only repeat is not tried again by itself. The
# transcription service's refusals are named `transcription-http-<status>`; only 5xx, 408
# and 429 are named plain `transcription-http`, and those can pass.
NO_AUTOMATIC_RETRY = frozenset(
    {
        "provider-too-long",
        "transcription-audio_unreadable",
        "transcription-no_speech",
        "transcription-too_long",
        "transcription-provider",
        "transcript-empty",
        "transcript-flat",
        "transcript-no-speakers",
        "recording-missing",
        "transcription-busy-limit",
        "transcription-unfinished",
        "note-rejected",
        "connection-missing",
    }
)


NO_SPEECH_RULES = frozenset({"transcription-no_speech", "transcript-empty"})


def repeats_only(rule: str) -> bool:
    return (
        rule in NO_AUTOMATIC_RETRY
        or rule.startswith("transcription-http-")
        or (rule.startswith("writeup-") and rule != "writeup-transient")
    )


SET_UP_FIRST = "Set up and turn on transcription before retrying."
# What the Review screen says of a recording whose summary failed; the reason is the hover detail.
SUMMARY_DID_NOT_FINISH = "The summary did not finish. The recording and transcript are safe."
_RESEND = "the same way recordings normally arrive."
_CHECK_SERVICE = "Check the transcription connection and model in settings, then retry."

# Every refusal in NO_AUTOMATIC_RETRY gets its own next step, so the companion never tells
# someone to try again when trying again would only repeat the refusal. The flag says
# whether Retry can succeed once the stated fix is made; where the recording itself has to
# change, only sending a new one helps and Retry is not offered.
FAILURE_GUIDANCE: dict[str, tuple[str, bool]] = {
    "transcription-audio_unreadable": (
        f"The recording could not be read. Send a readable audio file again {_RESEND}",
        False,
    ),
    "transcription-no_speech": (
        f"No speech was found. Send a corrected recording again {_RESEND}",
        False,
    ),
    "transcription-too_long": (
        "The recording is too long for the transcription service. Send a shorter recording "
        "or split it, or change the transcription model or its limit, then send it again.",
        False,
    ),
    "provider-too-long": (
        "The recording is too long for the transcription service. Send a shorter recording "
        "or split it, or change the transcription model or its limit, then send it again.",
        False,
    ),
    "recording-missing": (
        f"The stored recording is missing. Send the recording again {_RESEND}",
        False,
    ),
    "transcript-empty": (
        "The transcription service returned no speech. Check the recording and send it "
        "again, or change the transcription settings and retry.",
        True,
    ),
    "transcript-flat": (
        "The transcription service returned text without separate speakers. Check the "
        "recording and send it again, or choose a service and reply format that label "
        "speakers and retry.",
        True,
    ),
    "transcript-no-speakers": (
        "The transcription service did not label any speaker. Check the recording and send "
        "it again, or choose a service and reply format that does and retry.",
        True,
    ),
    "transcription-provider": (
        "The transcription service could not accept the recording. " + _CHECK_SERVICE,
        True,
    ),
    "connection-missing": (
        "The transcription connection is not set up. " + _CHECK_SERVICE,
        True,
    ),
    "transcription-busy-limit": (
        "The transcription service stayed busy. " + _CHECK_SERVICE,
        True,
    ),
    "transcription-unfinished": (
        "The transcription service never finished this recording. " + _CHECK_SERVICE,
        True,
    ),
    "note-rejected": (
        "The meeting note's fields were rejected. The transcript is saved. Retry will only "
        "work after the vault's field rules are changed. Otherwise, send the recording "
        "again with corrected fields.",
        True,
    ),
}


def failure_guidance(job: TranscriptionJob) -> tuple[str, bool] | None:
    if job.error_rule == "recording-missing" and job.transcribed:
        return None
    if job.error_rule.startswith("transcription-http-"):
        return (
            "The transcription service could not accept the recording. " + _CHECK_SERVICE,
            True,
        )
    return FAILURE_GUIDANCE.get(job.error_rule)


def failure_reason(rule: str) -> str:
    if rule == "recording-missing":
        return (
            "The stored recording was removed before the note could cite it. "
            "The transcript is kept."
        )
    if rule == "filing-failed":
        return "The transcript was saved, but the meeting note could not be filed."
    if rule == "recording-unreadable":
        return "The stored recording could not be read."
    return "Transcription could not finish."
