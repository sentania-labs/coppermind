"""Whole transcript to owner-reviewed prose through a real store and loopback model."""

import json
from typing import Any

import httpx
import pytest
from coppermind_store.model_provider import ModelProvider
from coppermind_store.recordings import (
    SUMMARY_PENDING,
    SUMMARY_PENDING_EARLIER,
    TranscriptionJob,
    render_transcript,
)

from coppermind.store_protocol import (
    IngestArtifact,
    IngestNote,
    IngestRequest,
    IngestSource,
    PatchFrontmatter,
    ReplaceNote,
)
from tests.integration.test_context_enrichment import configure
from tests.integration.test_speaker_names import standin as model_standin

standin = model_standin

PROPOSAL = {
    "summary": "The team discussed the launch and the final delivery date.",
    "decisions": "- Launch on Friday.",
    "action_items": "- Speaker 1: Send the release plan.",
}


async def setup_recording(store, standin, *, limit=200000, failure=None, recording_body=None):
    context = await configure(store)
    await context.setup_lifecycle({"revision": context.config().revision})
    transcript = {
        "segments": [
            {"start": 0, "speaker": "Speaker 1", "text": "Opening. " + "Discussion. " * 14000},
            {
                "start": 3599,
                "speaker": "Speaker 1",
                "text": "Launch Friday. I will send the release plan.",
            },
        ]
    }
    text = render_transcript(transcript)
    if recording_body is not None:
        from tests.integration.test_recordings import store_audio

        recording = TranscriptionJob(
            id="a" * 64,
            artifact_id=await store_audio(store),
            filename="meeting.m4a",
            mime_type="audio/mp4",
            size_bytes=1,
            title="Planning",
            provider="test-audio",
            external_source_id="summary-test",
            state="succeeded",
            transcribed=True,
            created_at="2026-10-14T14:00:00+00:00",
        )
        await context.recordings.file_note(recording, transcript)
        filed = await store.get_note(recording.note_id)
        assert SUMMARY_PENDING + "\n" in filed.body
        note = await store.replace_note(
            filed.id,
            ReplaceNote(
                frontmatter=filed.frontmatter,
                body=filed.body.replace(SUMMARY_PENDING + "\n", recording_body, 1),
            ),
            filed.content_hash,
        )
    else:
        result = await store.ingest(
            IngestRequest(
                source=IngestSource(
                    provider="test-audio",
                    external_source_id="summary-test",
                    source_type="transcript",
                    artifacts=[
                        IngestArtifact(name="transcript.txt", mime_type="text/plain", content=text),
                        IngestArtifact(
                            name="transcript.json",
                            mime_type="application/json",
                            content=json.dumps(transcript),
                        ),
                    ],
                ),
                note=IngestNote(
                    title="Planning",
                    body="My own meeting notes.\n",
                    frontmatter={"date": "2026-10-14T09:00:00"},
                ),
            )
        )
        context.recordings.save(
            TranscriptionJob(
                id="a" * 64,
                artifact_id="b" * 64,
                filename="meeting.wav",
                mime_type="audio/wav",
                size_bytes=1,
                title="Planning",
                provider="test-audio",
                external_source_id="summary-test",
                state="succeeded",
                transcribed=True,
                created_at="2026-10-14T14:00:00+00:00",
                note_id=result.note.id,
                note_path=result.note.path,
                source_id=result.source.id,
            )
        )
        note = await store.get_note(result.note.id)
    requests = []
    rejected: list[bool] = []
    drift = {"on": False}

    def model(request):
        payload = json.loads(request.content)
        # The evidence is the first user message; a corrected ask adds turns after it.
        evidence = json.loads(payload["messages"][1]["content"])
        requests.append(evidence)
        assert payload["model"] == "test-model"
        output: dict[str, Any]
        if "transcript" in evidence:
            assert evidence["transcript"] == text  # entire 168k input, including the ending
            if failure == "context":
                return httpx.Response(400, json={"error": {"message": "context length exceeded"}})
            if failure == "filtered":
                return httpx.Response(
                    200,
                    json={
                        "choices": [{"finish_reason": "content_filter", "message": {"content": ""}}]
                    },
                )
            if failure == "incomplete":
                return httpx.Response(
                    200,
                    json={
                        "choices": [{"finish_reason": "length", "message": {"content": "{"}}],
                        "usage": {
                            "completion_tokens": 2048,
                            "completion_tokens_details": {"reasoning_tokens": 2000},
                        },
                    },
                )
            output = {"summary": 42} if failure == "shape" else PROPOSAL
            if failure == "shape-once" and not rejected:
                rejected.append(True)
                output = {"summary": 42}
            if failure == "fenced":
                fenced = "Here is the summary:\n```json\n" + json.dumps(output) + "\n```"
                return httpx.Response(
                    200,
                    json={"choices": [{"finish_reason": "stop", "message": {"content": fenced}}]},
                )
            drift["on"] = failure == "drift"
        elif failure == "primary" and not rejected:
            rejected.append(True)
            output = {
                "suggestions": [
                    {"kind": "field", "field": "type", "entity_ids": ["nope"], "reason": "x"}
                ],
                "unresolved": [],
            }
        else:
            output = {"suggestions": [], "unresolved": []}
        return httpx.Response(
            200,
            json={
                "choices": [{"finish_reason": "stop", "message": {"content": json.dumps(output)}}]
            },
        )

    standin["handler"] = model
    config = context.config()
    config.assignments["enrichment"].summary_max_input_chars = limit
    connection = next(
        c for c in config.connections if c.id == config.assignments["enrichment"].connection
    )
    connection.base_url = standin["url"]
    context.save_config(config)
    context.provider = ModelProvider()
    evidence = context.evidence

    async def drifting(job):
        found = await evidence(job)
        if drift["on"]:
            drift["on"] = False
            found = {**found, "note": {**found["note"], "body": found["note"]["body"] + "!"}}
        return found

    context.evidence = drifting
    job = context.load_job(await context.queue_note(note.id))
    await context.run_job(job)
    return context, note, job, requests


@pytest.mark.parametrize(
    "mode", ["apply", "earlier-placeholder", "edited-placeholder", "empty", "reject", "direct"]
)
async def test_recording_placeholder_is_removed_only_when_applying_kept_summary(
    store, standin, mode
):
    placeholder = {
        "earlier-placeholder": SUMMARY_PENDING_EARLIER,
        "edited-placeholder": SUMMARY_PENDING + " Edited.",
    }.get(mode, SUMMARY_PENDING)
    owner_text = "\nOwner notes.\n\n> " + SUMMARY_PENDING + "\n"
    original = placeholder + "\n" + owner_text
    context, note, job, _ = await setup_recording(store, standin, recording_body=original)
    assert job.state == "suggested", job.error
    if mode == "direct":
        await store.patch_frontmatter(
            note.id, PatchFrontmatter(set={"reviewed": True}), note.content_hash
        )
        reviewed = await store.get_note(note.id)
        assert reviewed.frontmatter["reviewed"] is True
        assert reviewed.body == note.body
        return
    kept = {**PROPOSAL, "decisions": "- Ship Monday.", "action_items": ""}
    payload = {
        "note_id": note.id,
        "if_match": note.content_hash,
        "job_id": job.id,
        "selected": [],
        "confirmation": "Complete review",
    }
    if mode != "reject":
        payload["meeting_summary"] = {key: "" for key in kept} if mode == "empty" else kept
    receipt = await context.complete_review(payload)
    reviewed = await store.get_note(note.id)
    assert reviewed.frontmatter["reviewed"] is True
    if mode in {"empty", "reject"}:
        assert reviewed.body == note.body
    else:
        prefix = (
            note.body.replace(placeholder + "\n", "", 1)
            if mode in {"apply", "earlier-placeholder"}
            else note.body
        )
        assert reviewed.body == (
            prefix + "\n\n## Summary\n\n" + kept["summary"] + "\n\n## Decisions\n\n- Ship Monday.\n"
        )
    assert await context.complete_review(payload) == receipt
    assert (await store.get_note(note.id)).content_hash == reviewed.content_hash


@pytest.mark.parametrize("mode", ["keep", "edit", "reject", "interrupted", "stale"])
async def test_full_transcript_summary_waits_for_owner_and_replays_once(
    store, standin, monkeypatch, mode
):
    context, note, job, requests = await setup_recording(store, standin)
    assert job.state == "suggested", job.error
    assert sum("transcript" in request for request in requests) == 1
    assert (await store.get_note(note.id)).body == note.body
    assert context.load_job(job.id).result.meeting_summary.model_dump() == PROPOSAL
    detail = await context.lifecycle_detail({"note_id": note.id})
    assert detail["meeting_summary"] == PROPOSAL
    kept = dict(PROPOSAL)
    if mode == "edit":
        kept.update(
            summary="Owner corrected summary.", decisions="", action_items="- Casey: send plan."
        )
    payload = {
        "note_id": note.id,
        "if_match": note.content_hash,
        "job_id": job.id,
        "selected": [],
        "meeting_summary": None if mode == "reject" else kept,
        "confirmation": "Complete review",
    }
    if mode == "stale":
        await store.replace_note(
            note.id,
            ReplaceNote(frontmatter=note.frontmatter, body="Later owner text."),
            note.content_hash,
        )
        with pytest.raises(ValueError, match="note changed"):
            await context.complete_review(payload)
        assert (await store.get_note(note.id)).body == "Later owner text.\n"
        return
    if mode == "interrupted":
        replace = store.replace_note

        async def interrupted(*args, **kwargs):
            await replace(*args, **kwargs)
            raise RuntimeError("crash after filesystem write")

        monkeypatch.setattr(store, "replace_note", interrupted)
        with pytest.raises(RuntimeError, match="crash"):
            await context.complete_review(payload)
        monkeypatch.setattr(store, "replace_note", replace)
    receipt = await context.complete_review(payload)
    assert receipt["state"] == "complete"
    if mode == "reject":
        # The persisted pre-summary receipt contract must remain replayable.
        from coppermind_store.context_service import fingerprint

        legacy = {
            "note_id": note.id,
            "if_match": note.content_hash,
            "job_id": job.id,
            "selected": [],
            "speaker_choices": None,
            "manual_speakers": None,
            "manual_source_revision": None,
            "manual_source_id": None,
            "accept_link_risk": None,
        }
        assert receipt["request"] == fingerprint(legacy)
    reviewed = await store.get_note(note.id)
    assert reviewed.frontmatter["reviewed"] is True
    assert reviewed.body.startswith(note.body)
    if mode == "reject":
        assert reviewed.body == note.body
    else:
        assert reviewed.body.count("## Summary") == 1
        assert kept["summary"] in reviewed.body
        assert kept["action_items"] in reviewed.body
        assert ("## Decisions" in reviewed.body) == (mode != "edit")
    assert await context.complete_review(payload) == receipt
    assert (await store.get_note(note.id)).content_hash == reviewed.content_hash


@pytest.mark.parametrize(
    "failure,rule",
    [
        ("limit", "summary-input-limit"),
        ("context", "model-too-long"),
        ("shape", "answer-shape"),
    ],
)
async def test_summary_failures_are_durable_problems_with_no_partial_note(
    store, standin, failure, rule
):
    context, note, job, requests = await setup_recording(
        store,
        standin,
        limit=60000 if failure == "limit" else 200000,
        failure=failure,
    )
    assert job.state == "failed", job.error
    assert rule in job.error_rule
    assert context.load_job(job.id).error == job.error
    assert (await store.get_note(note.id)).body == note.body
    assert any(
        item["id"] == job.id for item in (await context.attention({}))["failed_jobs"]["items"]
    )
    if failure == "limit":
        assert not any("transcript" in request for request in requests)
        assert requests == []
        assert "the summary limit is 60,000" in job.error
        assert "No partial transcript was sent" in job.error
        assert "summary_max_input_chars" in job.error
    else:
        sent = sum("transcript" in request for request in requests)
        # A refusal that says the text is too long is not retried; a wrong shape is asked
        # again once, told what was wrong.
        assert sent == (1 if failure == "context" else 2)


async def test_raising_summary_limit_retries_the_whole_transcript(store, standin):
    context, note, job, requests = await setup_recording(store, standin, limit=60000)
    assert job.state == "failed"
    config = context.config()
    config.assignments["enrichment"].summary_max_input_chars = 300000
    context.save_config(config)
    fresh = context.load_job(await context.queue_note(note.id, force=True))
    await context.run_job(fresh)
    assert fresh.state == "suggested", fresh.error
    assert sum("transcript" in request for request in requests) == 1


async def test_summary_limit_edit_keeps_pending_suggestions_reviewable(store, standin):
    context, note, job, requests = await setup_recording(store, standin)
    assert job.state == "suggested", job.error
    before = context.config_hash()
    config = context.config()
    config.assignments["enrichment"].summary_max_input_chars = 500000
    config.assignments["enrichment"].summary_timeout_s = 1200
    context.save_config(config)
    assert context.config_hash() == before
    await context.tick()
    assert [item.id for item in context.jobs()] == [job.id]
    receipt = await context.complete_review(
        {
            "note_id": note.id,
            "if_match": note.content_hash,
            "job_id": job.id,
            "selected": [],
            "meeting_summary": PROPOSAL,
            "confirmation": "Complete review",
        }
    )
    assert receipt["state"] == "complete"
    assert sum("transcript" in request for request in requests) == 1


async def test_summary_limit_change_retries_only_a_summary_that_failed_on_it(store, standin):
    context, note, job, requests = await setup_recording(store, standin, limit=60000)
    assert job.state == "failed" and job.error_rule == "summary-input-limit"
    await context.tick()
    assert [item.id for item in context.jobs()] == [job.id]
    config = context.config()
    config.assignments["enrichment"].summary_max_input_chars = 300000
    context.save_config(config)
    await context.tick()
    jobs = sorted(context.jobs(), key=lambda item: item.created_at)
    assert [item.state for item in jobs] == ["failed", "suggested"]
    assert sum("transcript" in request for request in requests) == 1


@pytest.mark.parametrize(
    "purpose,earlier_state",
    [("calendar", "suggested"), ("initial", "suggested"), ("initial", "stale")],
)
async def test_automatic_requeue_carries_the_summary_without_another_read(
    store, standin, purpose, earlier_state
):
    context, note, first, requests = await setup_recording(store, standin)
    assert first.state == "suggested", first.error
    if earlier_state != first.state:
        first.state = earlier_state
        context.save_job(first)
    refresh = context.load_job(await context.queue_note(note.id, force=True))
    refresh.purpose = purpose
    context.save_job(refresh)
    await context.run_job(refresh)
    assert refresh.state == "suggested", refresh.error
    assert sum("transcript" in request for request in requests) == 1
    detail = await context.lifecycle_detail({"note_id": note.id})
    assert detail["job_id"] == refresh.id
    assert detail["meeting_summary"] == PROPOSAL


@pytest.mark.parametrize("failure,state", [("primary", "failed"), ("drift", "stale")])
async def test_finished_summary_survives_a_job_that_fails_afterwards(
    store, standin, failure, state
):
    context, note, first, requests = await setup_recording(store, standin, failure=failure)
    assert first.state == state, first.error
    reads = sum("transcript" in request for request in requests)
    assert reads == (0 if failure == "primary" else 1)
    stored = context.read("meeting-summaries/" + note.id, {})
    assert (stored.get("summary") == PROPOSAL) == (failure == "drift")
    retry = context.load_job(await context.queue_note(note.id, force=True))
    await context.run_job(retry)
    assert retry.state == "suggested", retry.error
    assert sum("transcript" in request for request in requests) == 1
    detail = await context.lifecycle_detail({"note_id": note.id})
    assert detail["meeting_summary"] == PROPOSAL


async def test_failed_fresh_request_stays_fresh_until_a_new_summary_is_stored(store, standin):
    context, note, first, requests = await setup_recording(store, standin)
    assert first.state == "suggested", first.error
    config = context.config()
    config.assignments["enrichment"].summary_timeout_s = 1234
    context.save_config(config)
    context.provider = ModelProvider(
        httpx.MockTransport(lambda request: (_ for _ in ()).throw(httpx.ConnectError("down")))
    )
    fresh = context.load_job(await context.queue_note(note.id, force=True, fresh=True))
    await context.run_job(fresh)
    assert fresh.state == "failed"
    retry = context.load_job((await context.retry_job({"id": fresh.id}))["job"])
    assert retry.fresh is True


async def test_owner_requested_fresh_suggestions_read_the_transcript_again(store, standin):
    context, note, first, requests = await setup_recording(store, standin)
    assert first.state == "suggested", first.error
    fresh = context.load_job(await context.queue_note(note.id, force=True, fresh=True))
    await context.run_job(fresh)
    assert fresh.state == "suggested", fresh.error
    assert sum("transcript" in request for request in requests) == 2


async def test_calendar_refresh_reads_again_when_the_transcript_revision_changed(store, standin):
    context, note, first, requests = await setup_recording(store, standin)
    assert first.state == "suggested", first.error
    corrected = "Corrected transcript. Launch Monday."
    await store.ingest(
        IngestRequest(
            source=IngestSource(
                provider="test-audio",
                external_source_id="summary-test",
                source_type="transcript",
                artifacts=[
                    IngestArtifact(
                        name="transcript.txt", mime_type="text/plain", content=corrected
                    ),
                    IngestArtifact(
                        name="transcript.json",
                        mime_type="application/json",
                        content=json.dumps(
                            {"segments": [{"start": 0, "speaker": "Speaker 1", "text": corrected}]}
                        ),
                    ),
                ],
            ),
            note=IngestNote(
                title="Planning",
                body="My own meeting notes.\n",
                frontmatter={"date": "2026-10-14T09:00:00"},
            ),
        )
    )
    reread: dict[str, Any] = {**PROPOSAL, "summary": "Launch moved to Monday."}
    seen = []

    def model(request):
        evidence = json.loads(json.loads(request.content)["messages"][-1]["content"])
        seen.append(evidence)
        output = reread if "transcript" in evidence else {"suggestions": [], "unresolved": []}
        return httpx.Response(
            200,
            json={
                "choices": [{"finish_reason": "stop", "message": {"content": json.dumps(output)}}]
            },
        )

    standin["handler"] = model
    refresh = context.load_job(await context.queue_note(note.id, force=True))
    refresh.purpose = "calendar"
    context.save_job(refresh)
    await context.run_job(refresh)
    assert refresh.state == "suggested", refresh.error
    assert [e["transcript"] for e in seen if "transcript" in e] == [corrected]
    detail = await context.lifecycle_detail({"note_id": note.id})
    assert detail["job_id"] == refresh.id
    assert detail["meeting_summary"] == reread


async def test_summary_silence_uses_long_wait_and_records_retry_backoff(store, standin):
    context, note, _, _ = await setup_recording(store, standin)
    config = context.config()
    config.assignments["enrichment"].summary_timeout_s = 1234
    context.save_config(config)

    def timeout(request):
        evidence = json.loads(json.loads(request.content)["messages"][-1]["content"])
        if "transcript" in evidence:
            assert request.extensions["timeout"]["read"] == 1234
            raise httpx.ReadTimeout("synthetic silence", request=request)
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "finish_reason": "stop",
                        "message": {"content": json.dumps({"suggestions": [], "unresolved": []})},
                    }
                ]
            },
        )

    context.provider = ModelProvider(httpx.MockTransport(timeout))
    job = context.load_job(await context.queue_note(note.id, force=True, fresh=True))
    await context.run_job(job)
    assert job.state == "failed"
    assert job.attempts == 1
    assert job.retry_after
    assert "1234" in job.error
    assert "Meeting summary failed" in job.error
    assert context.load_job(job.id).error == job.error
    assert (await store.get_note(note.id)).body == note.body


async def test_incomplete_summary_keeps_usage_and_is_not_retried(store, standin):
    context, _, job, requests = await setup_recording(store, standin, failure="incomplete")
    assert job.state == "failed"
    assert job.error_rule == "provider-incomplete"
    assert job.usage["completion_tokens"] == 2048
    assert job.usage["reasoning_tokens"] == 2000
    assert job.attempts == job.attempt_limit == 1
    await context.tick()
    assert len(requests) == 2


async def test_a_reply_stopped_for_another_reason_is_retried_up_to_the_attempts(store, standin):
    context, _, job, requests = await setup_recording(store, standin, failure="filtered")
    assert job.state == "failed"
    assert job.error_rule == "provider-incomplete"
    assert job.attempts == 1
    assert job.attempt_limit > 1
    await context.tick()
    assert context.load_job(job.id).attempts == 2
    assert sum("transcript" in request for request in requests) >= 2


async def test_a_wrongly_shaped_summary_is_asked_for_again_with_what_was_wrong(store, standin):
    context, note, job, requests = await setup_recording(store, standin, failure="shape-once")
    assert job.state == "suggested", job.error
    assert job.result.meeting_summary.model_dump() == PROPOSAL
    assert sum("transcript" in request for request in requests) == 2
    assert job.attempts == 2


async def test_a_summary_inside_a_fence_with_a_sentence_before_it_is_used(store, standin):
    context, note, job, requests = await setup_recording(store, standin, failure="fenced")
    assert job.state == "suggested", job.error
    assert job.result.meeting_summary.model_dump() == PROPOSAL
    assert sum("transcript" in request for request in requests) == 1
    assert any("around the answer" in r for r in job.repairs)


async def test_a_refused_summary_names_the_part_and_keeps_the_answer(store, standin):
    context, note, job, requests = await setup_recording(store, standin, failure="shape")
    assert job.error_rule == "answer-shape"
    assert job.problems[0]["path"] == "meeting_summary.summary"
    assert job.problems[0]["reason"] == "must be text"
    assert job.plain == ("The model's answer could not be used. The Summary section must be text.")
    assert job.reply == '{"summary": 42}'


async def test_a_recording_over_the_summary_limit_says_why_in_plain_words_where_he_reviews(
    store, standin
):
    context, note, job, requests = await setup_recording(store, standin, limit=60000)
    assert job.state == "failed" and job.error_rule == "summary-input-limit"
    # It is tried again as before, and said to the owner once the tries are used.
    await context.tick()
    job = context.load_job(job.id)
    assert job.attempts == job.attempt_limit
    assert requests == []
    assert "is set to read 60,000 at once for a summary" in job.plain
    assert "summary_max_input_chars" in job.plain and "write the summary yourself" in job.plain
    assert context.review_notes.fill_in(job) == {"text": job.plain, "problem": True}
    # The original failure and its retry on a changed limit are untouched.
    assert "No partial transcript was sent" in job.error
