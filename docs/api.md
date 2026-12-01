# Coppermind API surface (approved plan)

This is the full interface surface from the approved plan: every route,
every scope, and how errors are shaped, so someone could build a client or
rebuild the service from this document alone if they had to. It is the
design as approved, not a status report; what is actually live today is
[STATUS.md](../STATUS.md), and [roadmap.md](roadmap.md) says what is next.
The story behind these decisions is [architecture.md](architecture.md).

## Conventions that hold across every route

- Base path `/v1`. Authentication is `Authorization: Bearer cm_<key_id>_<secret>`.
  The `cm_` prefix exists so an automated secret scanner can recognize a
  leaked key on sight. Keys are hashed (argon2) and shown exactly once, at
  creation.
- Every route except `POST /v1/pair` (see [Companion pairing](#companion-pairing))
  needs a scope: `sources:read`, `sources:write`, `notes:read`,
  `notes:write`, `notes:move`, `notes:delete`, `artifacts:read`,
  `artifacts:write`, `artifacts:delete`, `journal:read`, `journal:write`,
  `search:read`, `admin:read`, `admin:write`, `entities:read`,
  `entities:write`. A key missing the right scope gets 403, not a filtered
  response. The bootstrap default key and a key created with no `--scope` hold
  every scope except `entities:read` and `entities:write`,
  which are granted only when named. The retired `admin:purge` scope grants
  nothing; a stored key that carries it still loads. Keys minted before the artifact scopes
  existed do not gain them; mint a key that holds them. `artifacts:delete`
  is separate from `artifacts:write`: a key that hands in files cannot remove
  them, and a key minted before it existed must be given it to call `DELETE
  /v1/artifacts/{id}`.
- Admin's own pages use a signed session cookie and a CSRF form token; Admin
  has no `/v1` routes of its own.
- Every non-2xx response is the same shape: `{"error": "<code>", "message":
  "<human text>", ...extra fields the specific error needs}`.
- Listing endpoints page with an opaque cursor: `?cursor=<opaque>&limit=<1 to
  200, default 50>`, returning `{"items": [...], "next_cursor": "..." or
  null}`. Note cursors use permanent identities, so paging is stable across renames.
  Source cursors use the first-ingested timestamp and source identity. Invalid
  source cursors, including timestamps without a UTC offset, return 422
  `validation_error`. Search cursors resume after the last hit by rank and
  then by kind and identifier, and are tied to the `q` they paged: sending one
  with a different `q` answers 422 `validation_error`. An edit that changes a
  note's rank between pages can move it across the page boundary.

### Error codes

| Code | HTTP status | Meaning |
|---|---|---|
| `validation_error` | 422 | The request body or a field failed validation |
| `unauthorized` | 401 | Missing or invalid API key |
| `forbidden` | 403 | Valid key, wrong scope |
| `not_found` | 404 | No such note, source, or resource |
| `version_conflict` | 409 | `If-Match` did not match the current file; carries `current_version` |
| `precondition_required` | 428 | A write that requires `If-Match` was sent without it |
| `path_collision` | 409 | The target path already exists; carries `existing_path` |
| `payload_too_large` | 413 | Over a configured size limit; carries `limit_bytes` |
| `gone` | 410 | The resource existed but was deliberately removed (a tombstoned source) |
| `method_not_allowed` | 405 | A mutating verb against a read-only resource, such as any write to `/v1/sources/**` |
| `metadata_unavailable` | 503 | PostgreSQL is down and the operation needs it. That covers listing, search, and Admin mutations, but also an ordinary note read, create, or replace by ID: resolving a note's path goes through the mirror, so those stop too. Only a file edited directly on the notes filesystem, outside the API, keeps working |
| `notes_filesystem_unavailable` | 503 | The notes filesystem cannot be read as a whole, such as a missing root or an unreadable subfolder, and the operation needs to walk it. Retry once the volume is healthy |
| `store_unavailable` | 503 | The store service itself cannot be reached |
| `already_running` | 409 | A job of the same kind is already in progress |

## Dossiers

`GET /v1/entities` and `GET /v1/entities/{id}` require `entities:read` and
`notes:read`, because dossiers quote reviewed notes. A fact whose evidence comes
from a transcript or other source returns an empty `quote` with
`quote_withheld: true` unless the key also holds `sources:read`. `POST /v1/entities` and
`POST /v1/entities/{id}` additionally require `entities:write`. Changes carry
the current integer `version`. See the
[dossier contract](dossiers.md#agent-api) for filters, corrections, evidenced
claims, and merge/split previews. No existing API key gains these scopes. Voice
recognition routes (`/v1/entities/{id}/voice` and `/v1/entities/voice/...`) are
described under [voice recognition](dossiers.md#voice-recognition).

Entity search hits require both `notes:read` and `entities:read`. Unauthorized
kinds are excluded before retrieval, ranking and pagination. Entity hits have `kind: entity` and
link to a person's `People/` page; a company has no page. Dossier permissions never grant
access to source artifacts.

## Notes and folders

| Method and path | Scope | What it does | Success | Failure |
|---|---|---|---|---|
| `POST /v1/notes` | `notes:write` (also `journal:write` when `type: journal`) | Create a note from `{title, body, frontmatter{}, folder?}` | 201, note document, `ETag` header | 422; 409 `path_collision` |
| `GET /v1/notes/{id}` | `notes:read` | Read a note. `Accept: application/json` returns the document shape; `text/markdown` returns the raw file | 200, `ETag: "sha256:<bytes hash>"` | 404; 503 `notes_filesystem_unavailable` |
| `PUT /v1/notes/{id}` | `notes:write` | Replace a note's frontmatter and body. Requires `If-Match` | 200, new `ETag` | 404; 409 `version_conflict`; 428 without `If-Match` |
| `PATCH /v1/notes/{id}/frontmatter` | `notes:write` | Change named frontmatter fields only, via `{set:{...}, unset:[...]}`. Setting `reviewed: true` is how "mark reviewed" works | 200 | 404; 409; 422 for a value outside the shipped vocabulary |
| `GET /v1/notes` | `notes:read` | List and filter by `folder, reviewed, type, context, account, from, to, tag, state`. `account` matches a note whose `account` list has that name among its entries. `from` and `to` are inclusive days (`YYYY-MM-DD`) taken from the note's `date`, whether it is a date or a date-and-time | 200, page of summaries | 503 `metadata_unavailable` if PostgreSQL is down, never a silently empty page |
| `POST /v1/notes/{id}/move` | `notes:move` | Move to another folder, keeping the filename; `If-Match` optional. A folder that differs from an existing one only by case takes its spelling, and the current folder is a no-op | 200, `{path}` | 404; 409 `path_collision`; 422 |
| `POST /v1/notes/{id}/rename` | `notes:write` | Rename the note's title; `If-Match` required. Links to it are not rewritten, and that gap is deliberate, not a bug | 200, `{path}` | 404; 409 |
| `DELETE /v1/notes/{id}` | `notes:delete` | Move the note to the trash folder; `If-Match` required | 200, `{trash_path}` | 404; 409 |
| `GET /v1/notes/{id}/sources` | `notes:read`, `sources:read` | List the sources a note cites, each as `{id, projection_path}` with the projection page its manifest records; citations come from the current mirrored frontmatter | 200, a list | 404 for an unknown note; 503 `metadata_unavailable` |
| `GET /v1/folders` | `notes:read` | The folder tree with note counts | 200 | |

## Declared frontmatter filters

`GET /v1/notes` and `GET /v1/search` accept an optional URL-encoded JSON
`filter` parameter. For example, send this JSON as the parameter value:

```json
{"all":[{"field":"attendees","op":"contains","value":"Alice"},{"field":"date","op":"gte","value":"2026-10-01"}]}
```

The field names must exist in the current schema. All clauses and all legacy
filters are combined with AND. At most 20 clauses and 8 KiB of URL-encoded JSON
are accepted. Strings and enums use case-sensitive `eq`; booleans and integers
use typed `eq` without coercion. Dates use canonical `YYYY-MM-DD` with `eq`,
`gte`, or `lte` (inclusive). Lists use `contains` for exact element membership,
not substring matching. Multiple clauses on a list require every requested
member. List elements may be JSON values because the schema does not restrict
their element type. Top-level null, unknown fields, invalid operators or types,
and reversed date ranges return 422. Missing, null, and invalid stored values
never match. No note body or frontmatter is rewritten by filtering or backfill.

Declaring or changing a field automatically schedules a typed-index rebuild.
Until it finishes, queries involving that field return 503
`field_index_not_ready` with a `job_id`, never misleading empty results.
Unchanged ready fields remain queryable. Rebuilding retries a failed job or
reconstructs this derived index. Requests made
while a refresh is running are persisted for the next pass and survive restart. The
worker checks for schema changes every ten seconds. A rebuild uses a database
write barrier of up to 30 seconds plus a two-second lock acquisition timeout;
metadata writes can wait, while readers retain the previous committed index.
A timeout rolls back the rebuild and requires an Admin retry. This is a bounded
full-generation rebuild, not a general job scheduler or an unlimited import job.

Filtered cursors bind the normalized clause order, all other filters, and the
schema revision. Changing these returns 409 `filter_cursor_conflict`: restart
from the first page. Page size may change. Listing retains immutable-ID ordering
through renames; pages reflect live data rather than a frozen export. Existing
listing state rules remain unchanged, including explicitly queried missing notes. Search retains its reviewed/filed gate; a custom filter matches
notes only, never generated source pages.

The internal Admin calls are `POST /internal/v1/field-index/status?offset=0`
and `POST /internal/v1/field-index/rebuild` (202). They require the internal
token. In Admin, Settings, Search's Rebuild search button rebuilds this index
together with the text index, behind the Admin session and CSRF token. Index rows are maintained in the same transaction as mirror writes;
metadata reconstruction repopulates them. Migration 0009 adds only derived
tables and a trigger. Its downgrade removes those objects without changing notes.

## Schema

| Method and path | Scope | What it does | Success | Failure |
|---|---|---|---|---|
| `GET /v1/schema` | `notes:read` | The rules every write is held to, as the store reads them from `/data/state/schema.yaml`: `revision`, `schema_version`, `fields[]` (each with `name`, `kind`, `required`, `required_when {key, values}` or null, `default`, `description`, `guidance`, and `allowed_values[] {value, meaning}`, empty when any value of the kind is accepted), the `roles` map, and `tags {mode, listed[] {tag, meaning, aliases[]}, aliases {alias: tag}}`. Agents and the enricher read field and tag guidance here | 200 | 503 `store_unavailable`; 500 when the schema file cannot be read, never a bundled default in its place |

Tags follow these rules on every store write: create, ingest, replace,
frontmatter patch, and the reconciler's adoption of a device-created note.
An alias is replaced by its canonical tag and a repeated tag is dropped,
keeping the order the caller or person gave; a list with neither is written
as sent. With `mode: open` (the default) any tag is accepted. With
`mode: closed` a write that adds a tag which is neither listed nor an alias of
a listed tag answers 422 `validation_error`; a tag the note already carries is
never refused, and adoption never refuses a device-created note over its tags.
Adoption rewrites only the tag lines of the file, leaving every other byte and
line ending as it was, and leaves a tag list with a comment inside it as the
person wrote it.

For workflow callers, see [n8n intake](n8n-intake.md) for the current JSON
contract and the separately labeled staged-bundle proposal. Review and filing
requirements are recorded in [decision 002](decisions/002-review-and-organization.md).

Note documents and list items include `filed`, `filing_error` (the last error,
otherwise null), and `filing_attempts` (completed or failed filing attempts,
excluding checks of already-filed notes). Filing errors count only reviewed
notes still present; successful retries clear them. Status includes
`filing_queue_depth` for reviewed, present notes awaiting filing, including errors.
`filing_ready_depth` excludes notes currently failing. `filing_estimated_drain_s`
applies only to that ready work and is null when progress has stalled or no
measurement exists. `filing_last_progress_at` records the latest successful filing;
`filing_stalled` signals a ready queue with no recent progress. Problems names each
failed note, its attempt count, and a plain explanation with a suggested remedy.

Reads follow a moved note's identity when its recorded path is stale. An `ok`
listing omits files that have disappeared or cannot be parsed until the next
reconciliation records their state. A file that exists but cannot be read is also
left out, paging continues past it, and Problems names the note (`unreadable_note`)
until it can be read again. If the notes filesystem as a whole cannot be read, the
listing and a read by ID that has to follow a moved note's identity fail with the
standard `503` `notes_filesystem_unavailable` error, which can be retried once the
volume is healthy, instead of returning a partial page or a 500. The status counters
and Problems keep a note's unreadable-note notice open while the volume cannot be read
rather than failing.
Problems includes missing notes with their `state_reason` and durable path
notices naming the observed and indexed paths.
While filing is in flight, its journal holds hash-checked note copies; they are
dropped once filing settles, and a deleted note's journal goes with it. When a
note vanishes between paths while its filing is unfinished, treating it as
deleted requires Git evidence of removal of a journaled origin or its owner's
word in Admin; otherwise it stays missing and the reason names the last known
hash and why evidence is unavailable. A note whose filing finished and that is
deleted afterwards is judged like any other.
Any other missing note is removed by the store on its own: at once when Git
records its removal, and otherwise after 15 minutes of absence on complete scans,
in both cases only while another note vouches for the notes filesystem (see
[deleting a note](data-and-settings.md#deleting-a-note)). Nothing is kept to
restore a removed note from; it is recovered from the Git history of the notes
filesystem by hand for now. For a missing note, `GET /v1/notes/{id}/recovery`
(`notes:read`) previews and
`POST /v1/notes/{id}/restore` (`notes:read` and `notes:write`) explicitly restores it from its verified matching filing copy without
claiming a committed removal (`evidence_pending: true`, empty `removal_commit`).
Confirmation is bound to the note ID, destination and content hash, and restore
never overwrites a file. When no matching copy exists, Admin explains how to
restore the original file and ID from a device or backup. A path notice
reports a disagreement that is still open and clears when the index and the file
agree again or the note is gone.

## Sources (read-only by design)

Sources are immutable once ingested; nothing here ever changes one after the
fact, which is why every mutating verb on a source route is refused rather
than routed anywhere.

| Method and path | Scope | What it does | Success | Failure |
|---|---|---|---|---|
| `POST /v1/ingest` | `sources:write`, `notes:write` | Create a source bundle and its opening note. The files land first; if the database commit that follows fails, the completed bundle, note, and claim are kept rather than rolled back, and a retry repairs the mirror without duplicating anything | 201 on first creation; 200 `created: false` on an identical replay (the supported way to retry safely, not a failure); 200 with a new `source.revision` when content changed | 422; 413 over the ingest size limit; 503 if the database commit fails after the files are written, resolved by retrying |
| `GET /v1/sources` | `sources:read` | List sources newest first, filterable by `provider` and by `from`, `to` (inclusive dates the source was first ingested), paged with `cursor` and `limit` | 200, page of `{id, provider, external_source_id, source_type, origin, current_revision, created_at}` | 422 for a bad filter or cursor; 503 `metadata_unavailable`, never an empty page |
| `GET /v1/sources/{id}` | `sources:read` | The source manifest | 200 | 404; 410 if tombstoned |
| `GET /v1/sources/{id}/revisions/{n}/artifacts/{name}` | `sources:read` | Stream one artifact, with its recorded MIME type | 200 | 404 |
| `GET /v1/sources/{id}/projection` | `sources:read` | The generated Markdown page for the latest revision | 200 `text/markdown` | 404 |
| `PUT`, `PATCH`, `DELETE` on any `/v1/sources/**` path | | Always refused; source integrity is a design invariant, not a permission you can be granted | | 405 `method_not_allowed` |

Refused ingests are persisted as individual records under
`/data/state/rejections/` before their database mirror is updated. Reconciliation
restores missing rejection rows without duplicating them. Recording is best
effort when the state filesystem itself is unavailable; the original refusal
is still returned. Dashboard reads never write into notes.

## Artifacts

An artifact is the second first-class kind beside the note: a static file or a
link that was handed in or produced, stored byte for byte. It is never a note,
and no route turns one into the other. Every submission declares `kind:
artifact`; a submission with no kind, or any other kind, is refused with the
reason. The bytes live immutably in the archive under the artifact identity
(`/data/artifacts/<id>/rNNNN/<filename>`), a browsable copy lands under
`Artifacts/{yyyy}/{yyyy-mm}/<filename>` in the notes filesystem keyed on the
received date, and the extracted text and provenance live in a record under
`/data/state/artifacts/<id>.json`, mirrored into PostgreSQL and the search
index. Nothing generated sits beside the file in Obsidian. A note cites an
artifact in its `artifacts` frontmatter list; filing a note never moves an
artifact, and deleting a note leaves the artifact uncited.

| Method and path | Scope | What it does | Success | Failure |
|---|---|---|---|---|
| `POST /v1/artifacts` | `artifacts:write` | Store a file or a link. `multipart/form-data` with a `file` part plus text fields, or JSON `{kind, url}` or `{kind, filename, content_base64}`. Fields: `kind` (required, `artifact`), `title` (defaults to the filename stem or the URL), `date` (received, `YYYY-MM-DD`, defaults to today), `tags`, `origin`, `note_id` (a note that cites it: the citation is written into its frontmatter and a link into its body), `artifact_id` (store the upload as a new revision of that artifact; earlier revisions stay), `mime_type`. Bounded at `limits.artifact_max_bytes` (10 MiB by default), read from the store, measured on the decoded file bytes (base64 and multipart framing do not count) and enforced while the body streams in, so an oversize upload is stopped before it is buffered or spooled, with or without `Content-Length`; a larger file is refused with 413 `payload_too_large` and one plain message, the same for multipart and JSON and whichever check caught it: "This file is larger than the 10 MiB limit. Files over 10 MiB go through the staged upload path: reserve with POST /v1/staged, PUT the bytes to the receipt, then finalize it." (`limit_bytes` carries the number). Identical bytes under the same filename, or the same URL, replay | 201, `{id, kind, revision, created, path, title, note_id}`; 200 `created: false` on a replay | 422 `validation_error` (no or wrong kind, bad URL, a filename that is a path, an unknown `note_id` or `artifact_id`); 413 `payload_too_large`; 503 |
| `GET /v1/artifacts` | `artifacts:read` | List artifacts newest received first, filtered by `tag`, `origin`, citing `note_id`, and `from`, `to` on the received date; paged by `cursor` and `limit` | 200, page of summaries, each with `kind: artifact`, `title`, `origin`, `received_at`, `filename`, `mime_type`, `sha256`, `size_bytes`, `url`, `tags`, `path`, `revision`, `citing_note_ids`, `citing_notes` (each `{id, title, path}`, so a person or an agent can name the note), `text_status`, `state` | 422; 503 `metadata_unavailable` |
| `GET /v1/artifacts/{id}` | `artifacts:read` | The metadata record: everything the summary carries plus every revision and the full extracted `text`. This is the only way to read the record; it is never a page in the notes filesystem | 200 | 404 |
| `GET /v1/artifacts/{id}/bytes` | `artifacts:read` | The archived bytes of the current revision, or of `?revision=n`, with the recorded media type when it is a plain token, `Content-Disposition: attachment`, `Content-Length` and `X-Coppermind-SHA256`. The archive file is verified against its recorded digest and size, then streamed a megabyte at a time through the store and the API, so a 1 GiB recording is never held in memory | 200 | 404; 422 for a link, which has no bytes |
| `DELETE /v1/artifacts/{id}` | `artifacts:delete` | Remove an artifact the way the Admin page does, for an agent acting for the owner: the browsable copy, the record, the mirror row and the search entry go at once; and so does the archive folder (`removed through the API`). Citing notes keep their citation | 204 | 404 for an unknown or already removed artifact; 403 without the scope |
| `PUT`, `PATCH` on `/v1/artifacts/**` | | Always refused: the archive is immutable; a changed file is a new revision through `POST` with `artifact_id` | | 405 `method_not_allowed` |

### Staged uploads

`POST /v1/artifacts` holds its whole body in memory, so it stops at
`limits.artifact_max_bytes`. A bigger file goes through three requests instead, so
that no single request has to be buffered whole: reserve, stream the bytes,
finalize. The bytes are hashed and written to disk a chunk at a time from the API
through the store, and finalize copies the staged file into the archive in chunks,
so memory use does not grow with the file. Reading it back, hashing a browsable copy
and verifying an archive on rebuild are chunked the same way, so a file at the staged
limit costs a megabyte or two of memory in any process, not its size. Finalize stores the artifact through the
same write path an inline upload takes, so the archive, immutability, revisions,
citations and replay behaviour match. The staged copy lives under `/data/state/staged/` beside the other control
state, outside the browsable notes filesystem, and goes once the artifact is
stored; the receipt stays as the durable answer. Bytes that disagree with the
declaration fail that receipt rather than becoming a second revision. A receipt is
swept, with its staged copy, once 30 days have passed since it was reserved
(an upload never finalized) or last changed (`stored` or `failed`); the same sweep
removes temporary files a crash left behind. It runs on the next reservation.

| Method and path | Scope | What it does | Success | Failure |
|---|---|---|---|---|
| `POST /v1/staged` | `artifacts:write` | Reserve one file. The JSON body declares `filename`, `size_bytes` and lowercase `sha256` of the file's own bytes, and a `fields` object holding the same fields the inline route accepts (`title`, `date`, `tags`, `origin`, `note_id`, `artifact_id`, `mime_type`); a staged upload carries a file, so `fields.url` is refused | 201, the receipt: `{id, state, filename, size_bytes, sha256, upload_bytes, limits, failure, artifact, reserved_at, updated_at}`; an identical declaration replays the same receipt until its artifact is removed or a newer revision lands, after which the same file gets a new receipt and is stored afresh | 422 `validation_error` naming each field at fault, and for a declared size over `limits.staged_max_bytes` (1 GiB by default); 413 `payload_too_large` for a declaration body over 64 KiB; 503 |
| `PUT /v1/staged/{receipt_id}` | `artifacts:write` | The file's bytes as the whole body, streamed to staging. `Content-Length` must agree with the declared size; the count and digest are verified from the staged file | 200, the receipt with `state: "uploading"` and `upload_bytes` filled in; an identical retry answers the same count, and so does one to a receipt that is already `stored` | 404 for an unknown receipt; 422 when the bytes or the length disagree with the declaration, which marks the receipt `failed` with the reason in `failure` (a `stored` receipt is left as it is and the request is refused); 413 over the staged maximum; 503 |
| `POST /v1/staged/{receipt_id}/finalize` | `artifacts:write` | Verify the staged bytes and store the artifact, then drop the staged copy | 200, the receipt with `state: "stored"` and `artifact` holding what an inline upload would have returned; finalizing twice answers the same stored artifact | 404; 422 when no bytes are staged, the receipt is `failed`, or the digest or count disagrees; 503 |
| `GET /v1/staged/{receipt_id}` | `artifacts:read` | One receipt's state, for a caller deciding whether to retry | 200, the receipt | 404 for an unknown receipt; 503 `staged_filesystem_unavailable` when the state tree cannot be read |

Obsidian and the API an agent uses are the everyday interfaces; Admin is for
oversight and repair. Deleting an artifact's file in Obsidian removes the
artifact: once the Git helper commits that deletion, the next reconciler pass
removes the record, the search entry and the archive (`deleted in
Obsidian`), the same as a removal from Admin or the API. A copy that is merely absent, because a
device has not synced yet or at a rebuild from disk, is reported `missing`
under Problems and nothing is lost: the archive stays until the copy comes back
or the deletion is committed. Moving or renaming the file in Obsidian is not a
delete: the reconciler finds the stored bytes at the new path, puts the file back at
its filed `Artifacts/{yyyy}/{yyyy-mm}/` location, logs why, and never retires the
artifact. A deletion only counts when it was committed after the artifact was
stored, and the Git lookup treats the path literally, so a name with `[`, `*` or `?`
cannot match another file's deletion. Editing the file in Obsidian never changes the
stored original; the edit is reported `modified`.

`text_status` says what extraction produced: `extracted`, `no_extractable_text`
(a readable type with nothing in it, such as an image-only PDF), `unsupported`
(no parser for the type; images, video and audio), `failed` (the parser failed
or exceeded its budget, listed under Problems) or `link`. PDF, PPTX, DOCX and
text types are extracted, in a subprocess with a memory and CPU budget; OCR is
out of scope. A record carries the extractor version and is regenerated by the
reconciler when that version changes. `state` is `ok`, or `modified` when the
browsable copy no longer hashes to the archived bytes, which Problems reports
and nothing rewrites.

The Dropbox folder routes calendar exports to the calendar and supported document,
image, audio and video formats to artifacts. A `.kind` sidecar may still provide
artifact metadata. Direct `POST /v1/dropbox` uploads must declare `kind=artifact`
and have `artifacts:write`. Identical artifact bytes under the same filename replay
as for the artifact API. PDF, PPTX and DOCX text is indexed by the existing extractor
when extraction succeeds; unsupported or failed extraction leaves the file archived
and searchable by its title and metadata.

## Recordings (audio on its own)

A recording can be handed in without a transcript or a summary. Coppermind sends it to
a transcription service, files the speaker-labelled text as the note's source, and
lands the note in Review like any other intake. This needs transcription turned on in
Admin's Coppermind page (the AI card), with an AI service whose test showed it can write up
recordings (see
[Transcription service](data-and-settings.md#transcription-service)); a recording
handed in while transcription is off is refused with a plain message, and nothing is
queued to run later. Audio that was already stored, or that any note links to, is never
queued by itself and never deleted by the recording clean-up. One thing can queue stored
audio, and only on its owner's press: a recording added from Admin while transcription was
off is kept as a file and listed under Recordings as not written up, and once
transcription is on its line has "Write it up now", which queues that same stored file.

It takes two steps, so the recording never has to be held whole in a request:

1. Store the file as an artifact. A recording is hundreds of MiB, so use the
   [staged upload path](#staged-uploads): `POST /v1/staged`, `PUT` the bytes,
   `POST .../finalize`. Send the real audio media type in `fields.mime_type`
   (`audio/mp4`, `audio/mpeg`, `audio/wav`). The limit is `limits.staged_max_bytes`
   (1 GiB by default, changed under Settings), stated in every reservation receipt.
2. `POST /v1/recordings` with the artifact's id. It returns at once; the work happens in
   the background on a worker of its own, one recording at a time, so a long recording
   never holds a request open or delays calendar and enrichment jobs.

| Method and path | Scope | What it does | Success | Failure |
|---|---|---|---|---|
| `POST /v1/recordings` | `sources:write`, `notes:write` and `artifacts:read`, because the recording's bytes are sent to the transcription service | Queue a stored recording. Body: `artifact_id`, `provider`, `external_source_id` (together the idempotency key, as for `/v1/ingest`), `title`, optional offset-qualified `captured_at`, `origin`, `metadata` (kept on the source) and `frontmatter` (the note's fields, checked against the schema when the note is filed) | 202 with the status below while it is queued or running; 200 with the same status once it has succeeded or failed. The same `provider` and `external_source_id` with the same artifact returns the same intake | 422 `validation_error` with one plain message when no transcription service is set up, the artifact does not exist, it is not audio, or the id already belongs to a different recording; 401, 403 |
| `GET /v1/recordings/waiting` | `notes:read`, `sources:read` | Current unreviewed recording notes, failed recordings, and recordings still on their way to a note (`processing`: `id`, `title`, `state` of `queued` or `running`, a plain `message` with the latest known state, and `since`). Each failed row has one plain `message`; for a recording whose summary failed, `detail` holds the specific reason the companion shows as a hover title, and `detail` is empty for any other failure. `missing_summaries` lists notes written from a recording whose summary could not be written and that are still waiting for review (`id` of the note, `title`, `path`, `date`, a plain `message` saying why and what to do, and `can_retry`, which is false while suggestions are off or the AI service is not answering); a note leaves the list when its summary is written again or it is reviewed. Meetings and failed recordings each with a plain next step, whether Retry (`can_retry`) and Dismiss (`can_dismiss`) are offered, and, for a rejected note, `field_problems` as `[{field, reason}]` (field names and reasons only, never values or validation messages) | 200, `{meetings, failed, processing, missing_summaries, recordings}` | 401, 403 |
| `POST /v1/recordings/{id}/retry` | `sources:write`, `notes:write` and `artifacts:read`, because a retry sends the stored recording to the transcription service again | Queue a failed recording again using the existing recording retry behavior | 200; 422 if it cannot be retried; 401, 403 |
| `POST /v1/recordings/{id}/dismiss` | `sources:write` | Take a failed recording off the waiting list. Nothing is deleted; a later retry puts it back if it fails again | 200; 422 if it is not failed or the app will still retry it by itself; 401, 403 |
| `POST /v1/notes/{id}/summary-again` | `notes:write`, `notes:read` and `sources:read`, like the other review writes | Write the summary again for a note that came from a recording and is still waiting for review. The same action as Write the summary again in Admin: it summarizes the transcript already written with the current directions, does not send the recording to transcription again, and keeps the earlier proposal until the note is reviewed. No body. The answer returns at once while the summary is written in the background; poll `GET /v1/notes/{id}/review` for it | 200, `{title, already}`; `already` is true when a summary is already being written and nothing new was started | 404 for an unknown note; 422 with one plain message when the note is already reviewed, was not written from a recording, or the suggestions service is off, paused or not answering; 401, 403 |
| `GET /v1/review/notes` | `notes:read`, `sources:read` | Every note in the Review folder, newest first, for the companion's Review screen: `id`, `title`, `path`, `date`, `from_recording`, whether `can_resummarize` is offered, whether `takes_model` (true only for a recording written up in one step; the model choice is shown only then, because the older summary path ignores `model`), and where the note's `writeup` stands, as `{state, reason, when}`. `state` is `written`, `missing`, `failed` (`reason` says why in plain words), `working` or `none` (not from a recording). `when` is when it started or finished. A waiting note whose suggestions could not be written for its size, or were written from only part of a long note, also has `fill_in: {text, problem}`: one plain sentence saying which, and what the owner can raise in Admin, with `problem` true when nothing could be written. A waiting note from a recording also has `edited` (the owner changed the body Coppermind wrote) and `meeting: {selected, candidates}`: the event the note names and that day's events, nearest the recording first, each `{event_id, title, start, end}`. To a key that can read people (`entities:read`) a waiting note from a recording also lists `voices`, one per voice heard, `{id, label, seconds, said, said_at, person, you}` (`label` is "Voice 2" while unnamed; `person` is `{id, name}` or null; `you` marks the owner), and `invitees`, the people on the invitation of the meeting the note names, `{name, email, person_id}` (`person_id` is the person in People that address already is, or empty). A reviewed note that could not be filed adds `filing: {problem}`, one plain sentence saying why; a note that is only waiting for its file to settle has none. Also `total` (every note in Review), `writeup_on`, and `choices`: the property names a card writes (`keys`) and the types, accounts and tags it offers, and for a key that can read people `people` (everyone in People, `{id, name}`) and `you` (the owner's person id, empty until the owner has said which voice is theirs). Optional `limit` (1 to 200, default 100) and `cursor`: send `next_cursor` back as `cursor` until it is null, so no note is left out | 200, `{notes, total, next_cursor, writeup_on, choices}` | 422 for a bad `cursor`; 401, 403 |
| `POST /v1/notes/{id}/resummarize` | `notes:write`, `notes:read` and `sources:read` | Write a note that came from a recording up again from the transcript already saved. The recording is not transcribed again. Properties are filled again only where the owner has not put their own value, and review status is not changed. Optional body `{model, overwrite}`. `model` is used for this one run and nothing else changes; blank uses the configured model. A note written up in one step has its write-up as its body: the new write-up replaces it and the version replaced is kept. If the owner edited the body it is replaced only when `overwrite` is true, which the companion sends after one short confirm; otherwise the rewrite fails with a line saying the note was left as it is. A note reviewed or moved out of Review while its rewrite was being made is left as it is, and the list says so. A failed rewrite leaves the note untouched and the list shows why. Older recording notes go through the same action as `POST /v1/notes/{id}/summary-again`. The answer returns at once while the write-up is made in the background; poll `GET /v1/review/notes` | 200, `{started, already}` | 404 for an unknown note; 422 with one plain message when the note did not come from a recording, is reviewed, write-ups are not set up, or the model is not usable; 401, 403 |
| `POST /v1/notes/{id}/file-again` | `notes:write` and `notes:read` | File a reviewed note straight away, the same attempt Coppermind makes by itself every pass. No body. The companion's Try again on a Review card calls it | 200, `{filed, problem}`: `filed` is true when the note moved to its folder; otherwise `problem` is the sentence the row now shows | 404 for an unknown note; 422 for an id that is not one; 401, 403 |
| `GET /v1/review/models` | `notes:read`, `sources:read` | The models the write-up connection offers, as that connection reports them (an OpenAI-compatible server and Anthropic alike), for the model choice beside Resummarize | 200, `{default, models, problem}`: `default` is the configured model, always in `models`; `problem` is one plain sentence when the server did not list its models, and then `models` holds only `default` | 401, 403 |
| `POST /v1/notes/{id}/meeting` | `notes:write`, `notes:read` and `sources:read` | Name another meeting from the note's day for a note waiting in Review, or send an empty `event_id` for no meeting: the note's meeting property (or the older `calendar_event` it still carries) is removed and stays removed. Body `{event_id}`. A named meeting is set on the note's meeting property, the attendees follow the meeting's invitation where the owner has not put their own, and the title follows the meeting unless the owner changed it | 200, `{meeting}` | 404 for an unknown note; 422 when the note is not waiting for review or the event is not on that day's calendar; 401, 403 |
| `POST /v1/notes/{id}/voices` | `notes:write`, `notes:read`, `sources:read`, `sources:write`, `entities:read` and `entities:write` | Say who a voice on a note waiting in Review is. Body `{voice, ...}` where `voice` is a voice's `id` from the list and exactly one of: `you` (true; the owner), `person` (an id from People), `invitee` (`{name, email}` of someone on the note's meeting invitation; the person already in People with that address is used, else one with exactly that name and no address, else a new person with the address), or `new_name` (a name; someone already called that is that person, two people with that name is refused). `me` (true) with `new_name` or any other choice also makes that person the owner, once. The voice is attached to that person as combining it with them in People does, so other notes that used it and recordings to come follow, and the person joins the note's `attendees` as a link to their page; a voice that was someone else is moved off them. The body of the note is only touched where a generated line still says the old label | 200, `{voices, you}` | 404 for an unknown note; 422 with one plain message when the voice is no longer on the recording, no one can be chosen by that, the invitee is not on the invitation, or the name is shared; 401, 403 |
| `POST /v1/notes/{id}/reopen` | `notes:write`, `notes:read` and `notes:move` | Undo Reviewed: the note is marked not reviewed and moved back to the Review folder, even after it was filed. No body. The companion's Undo on a Filed card calls it | 200, `{reopened, path}` | 404 for an unknown note; 422 when there is no Review folder; 401, 403 |
| `GET /v1/recordings/{id}` | `sources:read` | The status of one intake, for polling with bounded backoff | 200, the status | 422 for an unknown id |
| `GET /v1/recordings` | `sources:read` | Find a recording again, newest first. Optional `state` (`queued`, `running`, `succeeded`, `failed`), `provider`, `external_source_id`, `limit` (1 to 200, default 50) and `cursor` | 200, `{items, next_cursor}`; each item is the status above; send `next_cursor` back as `cursor` for the next page, `null` on the last | 422 for an unknown `state` or a cursor this service did not give |
| `GET /v1/jobs/{id}` | `notes:read` | What became of a suggestion job id: `{id, note_id, kind, state, attempts, attempt_limit, created_at, finished_at, error, error_rule, retry_after, replaced_by}`. `state` is `pending`, `running`, or how it ended: `succeeded` (suggestions were written), `failed` (it used its attempts; `error` says why), `superseded` (a newer request or a change to the note replaced it; `replaced_by` names the newer job) or `skipped` (not needed, for example the note was already reviewed). Every job reaches one of these, and the store logs each as `outcome=` | 200 | 422 for an unknown id |

The status is `{id, state, artifact_id, attempts, attempt_limit, error, error_rule,
retry_after, created_at, succeeded_at, note_id, note_path, source_id, provider,
external_source_id, title, summary_state, summary_error, summary_error_rule,
summary_attempts, summary_finished_at}`. `summary_state` says whether the summary was
written, apart from the transcript: `pending`, `running`, `succeeded`, `failed` (it used
its attempts; `summary_error` says why in plain words and `summary_error_rule` is a
stable name) or `skipped` (not needed). A new recording is written up before its note is
filed, so a failed write-up shows as `state` `failed` and `summary_state` `failed` together;
an older recording, whose summary was written afterwards, reports the state of that job.
Polling one id is enough to know both the transcript and the summary finished, or which
one failed and why. `state` is
`queued`, `running`, `succeeded` (the note exists and `note_id`, `note_path` and
`source_id` are set) or `failed` (`error` says why in plain words and `error_rule` is a
stable name). A `running` intake can carry a short `error` with `error_rule`
`transcription-recovering` while the service is lost or unreachable and the recording is
being sent again; it is a progress note, not a failure, and it clears once the service
answers. A failure that is worth another try, such as a service that stayed silent
or answered 5xx, is retried by itself after a wait that starts at 30 minutes and doubles
each time, because every attempt sends the whole recording again (`retry_after` says
when), until the attempt limit is reached; a refusal the same request
would only repeat (a wrong address or model, a recording the service cannot read, a reply
that cannot be used or has no speakers, a recording that ran past the four-hour ceiling) waits for a person to fix it and press Try again on Admin's Recordings and imports page. Every
failure is also listed under Problems as "Recording transcription" with the reason.

A service that answers "busy" (HTTP 429, or the reason `busy`) is working for someone
else, so that is a wait and not a failure. The intake stays `queued` with `error_rule`
`transcription-busy`, no attempt is used, and the app asks again after the service's
`Retry-After`, but never sooner than 60 seconds or later than 15 minutes, or, without
one, after two to three minutes. After 24 hours
of continuous busy answers it becomes a failed intake (`transcription-busy-limit`) in
Problems, with Retry and no automatic try. A store restart in the middle of a
transcription is not a failed attempt either: on the jobs path the saved job is polled
again, and if the service has lost it the recording is sent again under the same
`Idempotency-Key`; if the service is busy the intake waits as above. Split recordings
start their sequence again after a restart, using a stable idempotency key for each part.

Coppermind probes the audio and cuts recordings longer than `assignments.transcription.job_limit_s`
(default 14,400 seconds) into parts at fixed boundaries, with one second of headroom. It copies the audio stream
into its original container when possible and otherwise encodes the part as FLAC.
Each part is transcribed in order, and the results form one transcript and note with
timestamps offset to the original recording. Speaker labels are distinct per part; voice
recognition can subsequently identify known speakers and link the same unknown voice across
parts (see [dossiers](dossiers.md#voice-recognition)). A part with no speech adds nothing and
the recording succeeds if any part has speech; if none does it fails as a silent recording
does. Any other failed part names its number.
If the audio cannot be probed, the service handles it as before unless its supplied
duration already shows that splitting is needed.

A recording whose length is given as over two hours is posted to the jobs path. When the
length is not given, or is wrong, and the service refuses the direct call as too long (its
`too_long` reason or HTTP 413), the app sends it again to the jobs path; that is a
fallback, not a known limit. On the jobs path the app polls until the
service says `done`. It waits at most 1.5 times the audio length (`metadata.duration_seconds`,
when given; the service runs at about 0.4 times), never less than one hour, and eight
hours when the length is not known. A service that answers busy before it accepts the job
uses none of that time: the intake waits as described above. Other trouble while sending
the recording (a 5xx, a refused or dropped connection) is waited out inside the same
limit. A job the service loses (a pod restart, or an id that answers 404) or fails for a
reason that can pass is sent again under the same `Idempotency-Key`, at most three times,
and each accepted job gets a fresh time. After a store restart a saved job is always
polled at least once before the app gives up on it. A service that is still `queued` or
`running` after that, that answers five times in a row with no status, or that loses or
fails the job a fourth time, ends the intake as failed with `transcription-unfinished`.
That is waiting for a person to press Retry, and the worker moves on to the next recording.

The service is called as OpenAI-compatible `POST {base URL}/audio/transcriptions`, a
multipart upload of the file with `model`, `response_format` (`diarized_json` or
`verbose_json`) and, for `diarized_json`, `chunking_strategy=auto`. When the request's
`metadata.num_speakers` is a whole number of 1 or more it is passed along as `num_speakers`,
a hint for separating voices. Without it, a calendar event linked to the note (or the one
same-day event with the note's title) sends its attendee count as `max_speakers`; no
single match, or no attendees, sends neither. When voice recognition is enabled, requests set
`include_speaker_embeddings=true`; the reply's `speakers` list (each with a `label`,
`speech_seconds` and `embeddings` of `model`, `version` and `vector`) is held privately for
voice recognition (see [dossiers](dossiers.md#voice-recognition)) and is never part of the
transcript. For an unsplit recording labels start as the service's own (`Speaker 2`); split parts receive distinct prefixes. The reply must carry
`segments`, each with `text` and a `speaker`. The assignment's wait limit
(`wait_s`, one hour by default, up to four hours) is how long the connection may stay
quiet. Most services send nothing until the transcript is finished, so it has to cover the
whole job; an hour of audio can take 10 to 20 minutes on a CPU service. If the service
sends bytes while it works, each one restarts that clock. The app stops after four hours
for any one recording, and a recording that runs into that ceiling is not tried again by
itself.

On success the note contains a finished Markdown write-up, and its source holds
`transcript.txt` and `transcript.json` with stable speaker labels and timings.
A unique strong match to an already named voice uses that person's name; other voices
keep their stable Unknown voice N label. Voices without signatures are marked
recording-local. No model guess names a voice.

Write-up generation runs before ingest, independently of Suggestions. Its saved receipt
makes saving retries and crash replay idempotent. New recording source identities are
namespaced by the recording job and artifact revision, so an uploaded recording cannot
overwrite a Plaud write-up using the same caller-supplied id. A failed generation creates
no placeholder note. `stage` on recording status and waiting-list records says
Transcribing, Writing up, Saving note or Note ready; `error` gives the reason. Retry keeps
the transcript and any already accepted write-up. The waiting endpoint includes a
`recordings` list with stage and retry status, alongside `meetings`, `failed` and `processing`.

A recording whose text is more than the write-up service reads at once (Admin: How
recordings are written up, "Most the model reads at once") is written up in parts: each
consecutive part is summarized in its own request, and the notes are combined into the one
note. Parts already written are kept, so a retry does not write them again. A note that
the service answers in a form that cannot be used is asked for once more with what was
wrong; only a note that fails twice is refused, and `error` then says what was wrong.

### Telling the owner when something fails

Nothing needs opening Admin to find out. A recording that failed, a recording that has
been waiting too long and a note whose summary could not be written appear in three places
that all read the same records, and each item leaves them when it is resolved:

- the companion's **Review** screen (a row for each failed recording with Try again, and a
  card for each waiting note, where a note without a summary is written up again);
- `recordings_failed` and `notes_without_summary` in `GET /v1/status`;
- an optional outbound webhook.

The webhook is off until an address is saved in Admin, Recordings and imports, "Tell
another system when a recording fails". Coppermind then sends one `POST` with a JSON body
for each of these, and nothing for what failed before the address was saved:

| `event` | When | Extra fields |
|---|---|---|
| `recording.failed` | A recording failed for good: it used its attempts, or failed in a way a retry does not change. Not for one the owner dismissed or deleted | `error`, `error_rule`, `failed_at` |
| `summary.failed` | A note written from a recording has no summary because its summary failed for good | `note` (`id`, `path`), `error`, `error_rule`, `failed_at` |
| `recording.stuck` | A recording has been queued or transcribing for longer than the threshold (6 hours unless changed in the same place, 1 to 168) | `since`, `stuck_hours` |

Every body also has `id` (stable for that event), `at` and `recording`:
`{id, provider, external_source_id, title, stage}`, the same provider and external id the
recording was submitted with, so an automation that submitted it can alert on its own
channel. A recording that fails again after a retry is a new failure and sends a new event;
the same failure is never sent twice. An answer other than 2xx is tried again up to five
times, a few minutes apart, and then given up on. Redirects are not followed. The address is kept
in the store's state and Admin shows only its host, never the path or query, so a secret
placed there stays out of the page.

Recording status also exposes `boundaries`: an array with `start_seconds`, `end_seconds`,
`kind` (`unrelated_tail` or `possible_second_meeting`), `evidence`, and `confidence`
(`low`, `medium`, `high`). These ranges come from a validated, delimited model-response
block, retained on the durable recording job and stripped from the note body. They are
reported evidence, not a command to split or trim audio; uncertain boundaries stay uncertain.

Frontmatter review never appends summary prose for new recordings. Legacy jobs retain
their original summary proposal flow. See [Recording summaries](note-workflow.md#recording-summaries)
and [write-up limits](calendar-enrichment.md).
Once the transcript is nonempty and the note is reviewed
and filed, Coppermind removes the recording audio and replaces its link with a receipt
containing its hash, size and duration. Supply `metadata.archive_url` to include the
location of an external archive in the receipt. Cleanup failures appear in Problems
and are retried. Audio is kept if transcription fails or review and filing are incomplete.
The manifest stays as the receipt; this is the one removal that keeps part of the archive. A
transcript is saved before the note is filed, so a note that is refused (for example a
schema problem in `frontmatter`) is retried without sending the recording again. The
note's `frontmatter` and `title` are fixed when the recording is accepted, and posting
the same `provider` and `external_source_id` again returns the same failed intake, so
such a retry succeeds only after the schema is changed. Otherwise upload the recording
again under a new `external_source_id`, which transcribes it again.

## Search and status

| Method and path | Scope | What it does | Success | Failure |
|---|---|---|---|---|
| `GET /v1/search` | `notes:read`; artifact hits only with `artifacts:read` (without it they are left out and the search still succeeds) | Full-text search over reviewed, successfully filed note bodies and titles, their approved generated source pages under the sources folder, and the extracted text of every stored artifact (indexed when stored, with no review gate, because nothing about an artifact is a person's unreviewed draft). `q` (1 to 500 characters) is read the way a search box is: words, `"quoted phrases"`, `or`, and `-word` to exclude. English stemming applies, so `runs` also finds `running`, and an excluded word is excluded in every form: `budget -runs` finds no note that says `running`. Takes every listing filter (`folder, reviewed, type, context, account, from, to, tag, state`) with listing's meaning (`account` matches any entry of a note's list, `from` and `to` take the day from `date`; a frontmatter filter matches notes only, while `tag` matches notes and artifacts), plus `kind` (`note`, `source` or `artifact`) and `citing_note` (only artifacts that note cites), and pages the same way, by `cursor` and `limit`. `mode` is `hybrid` (the default) or `keyword`: with search by meaning turned on under Admin's Settings, Search and its AI service answering, `hybrid` also finds passages by meaning (so "the call about the licensing change" finds a transcript that never says "licensing") and fuses the two rankings, and `keyword` never calls the model. With no embeddings model, or one that is not answering, either mode answers from full-text search alone and the search still succeeds; it never waits long on the model. A cursor belongs to the ranking that produced its page, so if the ranking changes between pages (the model stopped answering, or started again) the next page answers 422 and the client searches again from the first page; a cursor from before meaning search existed pages as `keyword`. A hybrid answer covers the best 500 keyword matches and the 100 nearest passages by meaning, so use `mode=keyword` to page through every keyword match | 200, page of `{id, kind, title, path, folder, excerpt, rank, state, match}`, best match first. `match` is `keyword`, `meaning` or `both`, how the hit was found. A hit found only by meaning has an excerpt taken from its closest passage, with no `**` markers. `kind` is `note`, `source` for a generated source page (whose `id` is the source identifier), or `artifact` (whose `id` is the artifact identifier and whose `excerpt` comes from the extracted text, so an agent can use the hit without fetching the file). `excerpt` is a short passage with every matched word between `**` markers. `rank` orders one answer and means nothing across answers | 422 `validation_error` for an empty `q`, a bad filter, a cursor from a different `q`, or a cursor whose ranking has changed since its page; 503 `metadata_unavailable`, never an empty page |
| `GET /v1/notices` | `notes:read`; a notice about an artifact only with `artifacts:read` (without it, those are left out) | Current notices, newest first: what Coppermind moved back after a move or rename by hand in the vault. Each is `{note_id, title, from_path, path, reason, at, kind}`: `kind` is `note`, `folder` or `artifact`, `note_id` is the note's or the artifact's identifier, `from_path` is where the file was found and `path` where it went back. An artifact's reason says it is filed by the month it arrived, a move or rename in Obsidian is not kept, and nothing needs doing. Admin no longer lists these; only the note that Coppermind updated the companion is shown there. A notice about a note or artifact that no longer exists is dropped | 200, list | 503 `metadata_unavailable` |
| `POST /v1/notices/{note_id}/dismiss` | `notes:write`; an artifact's notice also needs `artifacts:write` | Hide a notice. Nothing moves: the file stays where Coppermind put it. Dismissing a notice that is already gone succeeds | 204 | 403 `forbidden`; 503 |
| `GET /v1/status` | any key | Version, capabilities, note and job counters, and per-helper `{last_success_at, age_s, ok}`. The counters are `{notes_awaiting_review, notes_by_state, sources, artifacts, artifacts_returned, rejected_ingests, name_collisions, unparseable_files, excluded_count, notes_folder, notes_to_refile, notes_returned, folders_kept, filing_failures, filing_queue_depth, filing_ready_depth, filing_estimated_drain_s, filing_last_progress_at, filing_stalled, calendar_import_failures, known_unreadable, active_problems, recordings_failed, notes_without_summary}`, computed from the metadata mirror, recorded rejections and import receipts; `active_problems` counts every Problems row except intentional exclusions and returned-note notices, including calendar, Dropbox, damaged source copies and artifact problems; `notes_awaiting_review` counts notes directly in the configured `notes.review_folder` with `reviewed: false`; `notes_folder` is the fallback reviewed-notes root, `notes_to_refile` counts reviewed notes still awaiting the move into their `{type}/{yyyy}/{yyyy-mm}/` layout, and `notes_returned` and `folders_kept` count the current `returned_note` and `folder_kept` notices; `recordings_failed` counts failed recordings still listed as needing attention (the `failed` list of `GET /v1/recordings/waiting`, so one the owner dismissed is not counted) and `notes_without_summary` counts the `missing_summaries` of the same route, so monitoring can alert while either is above zero; both are `null` when the recording records cannot be read | 200 | 503 `metadata_unavailable` or `store_unavailable` |
| `GET /healthz`, `GET /readyz`, `GET /metrics`, `GET /openapi.json` | none | Process liveness, real readiness (checks PostgreSQL and the notes filesystem), Prometheus metrics, the generated API contract | 200 | 503 on `/readyz` when a real dependency is down |

## Companion pairing

| Method and path | Scope | What it does | Success | Failure |
|---|---|---|---|---|
| `POST /v1/pair` | none (the one `/v1` route that takes no API key: the companion has none yet) | Trade the six-digit pairing code shown in Admin (the Coppermind page, Companion, or Advanced, Connected apps, Pair) for the Obsidian companion's own key, from `{code, device}`; `device` (optional, up to 120 characters) names the key "Obsidian companion on <device>". The code works once, for ten minutes. A client that guesses wrong ten times is refused for that code, a hundred wrong guesses from anywhere spend it, and each client is answered no faster than once a second | 200, `{credential, name}`: the key, shown this once, and its name | 403 `pairing_refused` for a wrong, spent or expired code; 422 `validation_error` |

## Admin: pages and their endpoints

Admin is server-rendered. Every page is behind the signed session cookie, and
every form carries a CSRF token. Admin has no JSON API of its own: each page
reads and acts through one internal store route, `POST
/internal/v1/admin/{action}` with a JSON body, protected by the internal token
(the action table is `_handlers` in
`services/store/coppermind_store/admin_service.py`). A refusal a person can act
on comes back as `{"refused": {...}}` with status 200, so the page can say why
on the page it was asked from; other failures use the usual error shape.
Settings, keys and the schema are control state files Admin writes itself,
under their revision check, and Obsidian Sync goes to the sync helper's control
endpoint. Every product setting a person needs has a control here, with a
working default already in place, per the standing rule that nothing ships
requiring hand-populated configuration. Admin has two pages in its menu: Coppermind, where
Obsidian Sync, the AI server and the calendar are each connected once and each has one plain
line saying whether it is working; and Advanced, one list that opens every other page. Admin
has no list of problems: what needs a person is said where the person already is, in the
companion, and Admin says only whether the connections work.

| Page | Endpoints | What it is for |
|---|---|---|
| Welcome (first run) | `GET/POST /admin/welcome` | Opened from the setup link bootstrap prints, `{COPPERMIND_ADMIN_URL}/admin/welcome?code=XXXX-XXXX-XXXX` (the code is also in `/data/state/internal/claim-code`). The code, prefilled, and a password typed twice; saving signs the owner in and opens the Coppermind page. With a new setup link (bootstrap started with `COPPERMIND_ADMIN_NEW_SETUP_LINK=1`) the same page chooses a new password once and signs every other browser out |
| Sign in, sign out | `GET/POST /admin/signin`, `POST /admin/signout` | Password-backed session |
| Coppermind (`/admin`) | `overview`, `transcription`, `writeup-settings`, `notice-dismiss` | One card for each connection and one plain line in it. Obsidian: whether sync is running and when it last changed, and the companion (which devices have it, an update that is ready, and a one-line note when Coppermind updated it, each device needing Obsidian reloaded, with a button that only puts the note away). AI: whether the server answers, what transcribes and what summarizes. Calendar: the newest state of the calendar files and Add a calendar file (`POST /admin/calendar/add`). When something is not working the line says what in one sentence, with the one button that helps. If the calendar takes longer than 8 seconds to read, the page is shown without it and the calendar line reads "Not read just now" |
| AI server (`/admin/ai`) | `services`, `transcription`, `transcription-save`, `writeup-save`, `transcription-pause` | Choose what transcribes recordings and what writes the summary from the models the tested servers offer, in one form. A server outside the network is never chosen for you. Saving sets transcription and the write-up together, turns the write-up on, and turns suggestions on with the same model when they have no service yet (`suggestions-save`). `POST /admin/ai/pause` and `POST /admin/ai/resume` hold and restart transcription; Pause is a row on Advanced and Resume is on the AI line |
| Advanced (`/admin/advanced`) | `POST /admin/sync/companion-auto` | One list that opens the password, time zone, folders, files left alone, note properties, how summaries are written, AI servers, search, what Obsidian Sync carries, suggestions, pausing transcription, people and voices, recordings and imports, calendar files, connected apps, space used, limits and timing, and details for support. The switch that updates the companion in the vault by itself when Coppermind starts on a new version (`sync.companion_auto_update`, on by default) is here |
| Companion (`/admin/setup/companion`) | `overview`, `companion-install`, `pairing-start`, `pairing-state` | Put the companion in the notes filesystem and pair it with a code; Obsidian Sync carries it to the owner's devices only while "Your own Obsidian settings" is ticked under What syncs, and the page says so when it is not. Admin also asks the store at each start, `companion-autoupdate`, to replace an out-of-date companion already in the vault, unless `sync.companion_auto_update` is off |
| Notes (`/admin/notes`, `/admin/notes/{id}`, `/admin/notes/leave-alone`) | `notes-waiting`, `notes-alone`, `notes-find`, `note`, `note-check`, `note-gone`, `note-copy`, `note-restore`, `note-summary`, `note-summary-again` | Tabs Need you, Waiting for review and Left alone on purpose, and a find box. A note's own page says what is wrong and offers the remedy; notes are reviewed in Obsidian, and the old `/admin/notes/{id}/review` address redirects to the note's page. On a legacy recording note that is still waiting for review, the note's page offers Write the summary again, which makes a fresh summary from the same transcript with the current directions; the earlier proposal is kept until the note is reviewed, and the recording is not transcribed again. Leave alone edits the folders and patterns adoption skips |
| Recordings and imports (`/admin/incoming`) | `incoming`, `incoming-item`, `incoming-retry`, `incoming-remove`, `incoming-accept`, `incoming-write-up`, `recording-delete`, `folders`, `folders-save`, `alerts`, `alerts-save` | Recordings, calendar files and documents handed in, and files that could not be taken in, each with its state; retry, remove, or delete a recording's audio; and where to send word that a recording or summary failed for good or a recording is stuck (the address, optional and off by default, and how many hours count as stuck). A recording added while transcription is off is kept as a file and not written up; it is never queued to run later |
| Calendar files (`/admin/calendar`) | `calendar`, `calendar-choose`, `calendar-max` (plus `POST /internal/v1/admin/calendar-file?filename=`, the calendar file as the raw request body) | Files imported so far, two files that disagree about a meeting, and how many meetings are kept |
| People and voices (`/admin/people`) | `people`, `person`, `person-remove`, `fact-correct`, `fact-add`, `fact-remove`, `voice-*` | Dossiers and voice recognition (see [dossiers](dossiers.md)) |
| Obsidian Sync (`/admin/sync`, `/admin/sync/what`) | the sync helper's `/status`, `/login`, `/vault`, `/forget-login`, `/connect`, `/signin`, `/configure`, `/pause`, `/resume`, `/disconnect` | Connect step by step: sign in to Obsidian (email, password, sign-in code if asked), pick a vault from the account's list (a locked vault asks for its password) or make a new one, name this server, connect. Sign in again with only the password when Obsidian signs the server out; pause, resume, disconnect; what is synced |
| AI services (`/admin/services`) | `services`, `service`, `service-add`, `service-test`, `service-save`, `service-remove` | A server or account entered once. Coppermind tests what it can do (text, embeddings, recordings) with a made-up meeting and a made-up 10-second recording, and the features choose only among services whose test showed they can do the job |
| Suggestions (`/admin/suggestions`, `/descr`, `/summary`) | `suggestions`, `suggestions-save`, `suggestions-pause`, `suggestions-wait`, `suggestions-descr`, `suggestions-older`, `suggestions-response-limit`, `summary-directions`, `summary-directions-save` | Turn suggestions on with a tested service; turning them on also creates the attendees, invitees and calendar_event properties and points suggestions at them, and nobody is asked what to fill. Also whether the model reads calendar descriptions, older notes, and the maximum response tokens for suggestions and meeting summaries (`POST /admin/suggestions/response-limit`, 256 to 65536, for models that think before they answer). The old summary editor redirects to `/admin/transcription/writeup`, one Markdown prompt with Save, Reset to default, read-only locked rules and independent model/limit settings (`writeup-settings`, `writeup-save`) |
| Transcription limits (`POST /admin/ai/wait`, `/admin/ai/tries`) | `transcription-wait`, `transcription-tries` | The longest wait for one recording and how many tries each gets, on Advanced, Limits and timing |
| Connected apps (`/admin/apps`, `/new`, `/pair`, `/{id}`) | `apps`, `pairing-start`, `pairing-state` | Add a key by saying what is being connected (an AI assistant or agent, an automation, or something else with its permissions ticked); the key is shown once with this server's address. Pair the Obsidian companion with a six-digit code (see `POST /v1/pair`). Change what an app may do, replace its key, or remove it |
| Storage (`/admin/storage`, `/files`) | `storage`, `files`, `file-remove` | Space used and the files beside notes |
| Settings pages (`/admin/settings/timezone`, `/signin`, `/folders`, `/properties`, `/tags`, `/search`, `/advanced`), each opened from Advanced | `folders`, `folders-save`, `search`, `search-on`, `search-off`, `search-try`, `search-rebuild`, `support` | Time zone; password and how long a sign-in lasts; folders; note properties and tags (the frontmatter schema); search, with search by meaning and Rebuild search; advanced timing and details for support |

## The internal contract behind the public one

The API never touches a file directly. It calls a narrow, typed internal
contract that the store alone implements, over `Authorization: Bearer
<internal token>` on port 8081, prefix `/internal/v1`. The same contract has
two implementations behind one interface, an in-process one and an HTTP
client, so the shape cannot silently drift between how the store checks its
own behavior and how everything else calls it.

The calls it exposes, grouped by what they touch:

- **Notes:** create, get, read raw content, list with filters, replace
  (conditional on `If-Match`), patch frontmatter, move, rename, delete
  (to trash), list folders.
- **Sources:** ingest (idempotent), get one, list, open one artifact,
  list the sources a note cites.
- **Artifacts:** store one (file or link, declared kind), get its record, open
  its bytes for a revision, list with filters, read the inline upload limit,
  remove it (`DELETE /internal/v1/artifacts/{id}?removal=admin|api`;
  the archive goes too).
- **Notices:** list what the reconciler moved back after a move or rename by
  hand (`GET /internal/v1/reconciler_notices`) and dismiss one
  (`POST /internal/v1/reconciler_notices/{id}/dismiss`).
- **Schema and tags:** read the frontmatter schema the store enforces, with
  its file revision (`GET /internal/v1/schema`), and count notes per tag in
  the mirror, a note counting once per tag (`GET /internal/v1/tags`).
- **Control state:** get and put a named state file (`settings`, `schema`,
  `rules`, `keys`, `admin`), each guarded by the revision the caller last
  read.
- **Search:** search with listing's filters and a `mode` of `hybrid` or
  `keyword` (`GET /internal/v1/search`), the index's counts and times (`GET
  /internal/v1/search/index`), and starting a rebuild of the index from the
  notes filesystem (`POST /internal/v1/jobs/rebuild_search_index`, 202 with
  `started: false` when one is already running).
- **Jobs and status:** start a job by kind, check a job's progress, read
  overall store status, list the problems Admin shows.

Typed failures a caller has to handle regardless of which implementation it
is talking to: not found, a version conflict carrying the current ETag, a
revision conflict on a control-state write, an attempt to mutate an
immutable source, a path collision, a validation failure, a payload over the
limit, and metadata unavailable when PostgreSQL cannot answer.

The write protocol every mutation follows, in order: validate and compute
the target path; write to a temporary file in the target directory, make it
durable, then rename it into place; hash the final bytes; in one PostgreSQL
transaction, update the metadata mirror and record an outbox event; commit.
A crash at or after the file write leaves the filesystem as the truth, and
the next reconciliation pass brings PostgreSQL back in step, never a client
retry that could create a duplicate.

## Edge cases worth knowing before integrating against this

- **Duplicate identifiers.** Duplicating a note in Obsidian copies its ID
  too. The file at the path the database last recorded keeps that ID and no
  other file is rewritten; the collision is listed under Problems with every
  path. A copy left in the review folder after its note was filed is removed
  when it holds nothing the filed note lacks; if it differs, it stays and
  `GET /v1/notes/{id}/review` carries both paths in `review_problem`.
- **A note's identifier changes or disappears from a known path.** The file
  is always the truth, so the old note reads as deleted and a new one
  appears; nothing is silently "repaired", and both are surfaced together in
  Admin so the pair can be reconciled by a person.
- **Unparseable files are never rewritten.** Malformed frontmatter, a file
  that is not valid Markdown, or content that will not decode gets recorded
  as `unparsed` with a reason. Search keeps finding it by the text it was
  last indexed with, at the path it is now found at, and reports it with
  `state: "unparsed"` until the file parses again.
- **A move never breaks a link; a rename can.** Obsidian resolves
  `[[wikilinks]]` by filename, so the curator only ever moves a note
  between folders and never renames one. The rename endpoint exists for a
  person to use deliberately, and it documents that link rewriting is not
  part of it.

Search catch-up remembers a failed read with its reason, content hash or source
revision, path, and filesystem observation, but only when the failure is
durable: a missing file or projection, or content that cannot be parsed. A
transient filesystem error (EIO, EACCES, EMFILE, ESTALE and the like) is
logged and left unmarked, so the next pass retries it. Unchanged marked
failures do not consume future catch-up batches. A revision, path, manifest, or
projection file change makes an entry eligible for another read; Rebuild index
also clears the marks and retries. Each new failed observation logs `search
entry unreadable` with its identity, path, and reason. Catch-up summaries
distinguish `unreadable` (failures this pass) from `skipped_known_unreadable`,
and the `search index caught up` line is logged only when a pass indexed,
removed or failed something. Both search index status and store status expose
`known_unreadable`; the Problems list has the entries and their reasons. These
marks do not remove source archives or notes.

## Calendar exports and Dropbox receipts

Coppermind has one calendar. Export sources are provenance on each event, not
separate calendars. Calendar UID binding and identity claiming are removed.

| Route | Scope | Result |
|---|---|---|
| `POST /v1/dropbox?filename=export.zip` | `sources:write`; `kind=artifact` also needs `artifacts:write` | Binary calendar export (ICS or ZIP), or a supported document with `kind=artifact`; 202 after durable intake; 413 above 200,000,000 bytes, or above `limits.artifact_max_bytes` when `kind=artifact` |
| `GET /v1/dropbox` | `sources:read` | `{folder, items}`; each receipt has `id`, `filename`, `state`, `error`, `event_count`, `first_imported_at`, `completed_at` (seconds since the epoch, once finished), `intake` (`recording` when the file was handed on for transcription) and `parts`; the same redaction applies to the `POST /v1/dropbox` receipt; an artifact part carries `artifact_id` and `path` only when the key also holds `artifacts:read`, otherwise it is `{artifact: "stored"}`; files still being copied have state `stabilizing` and an empty `id` until accepted |
| `POST /v1/dropbox/{id}/dismiss` | `sources:write` | Dismiss a completed, failed or unsupported receipt; 422 for pending/importing or unknown receipts |
| `GET /v1/calendars?offset=0` | `sources:read` | Compatible `{calendar, events, contacts, offset, next_offset, totals}` response; calendar now also has `id: calendar`, `name: My calendar` |
| `POST /v1/calendars/calendar/imports/{id}/dismiss` | `sources:write` | Dismiss a failed import receipt, whether it arrived by Dropbox, direct upload or the upgrade migration; the receipt stays in import history marked dismissed and leaves Problems; 422 for unknown or non-failed receipts |
| `POST /v1/calendars/calendar/imports?filename=export.ics` | `sources:write` | Compatibility binary upload, 202 durable import receipt; other calendar IDs return 422 |

Dropbox states are `pending`, `importing`, `succeeded`, `already_imported`,
`failed`, and `unsupported`. Completed receipts expire after seven days; failed receipts remain until dismissed.
Dismissal never deletes original exports or calendar import history. An identical
re-drop of an imported export is `already_imported` and does not create another import;
a re-drop of a failed one runs the import again. A filesystem
drop that cannot be handled moves to `Dropbox/Failed` with a reason sidecar,
whether or not its receipt is dismissed. Correct it and move it back to Dropbox
to retry. Completed drops leave
Dropbox after storage succeeds and their bytes are checked again.

Events retain their existing fields and add `provenance`, a list of
`{source_id, filename, entry, imported_at, legacy_calendar}` witnesses. The last
field records a previous calendar on upgrade, otherwise an empty string.
Timestamps use ISO 8601 with an offset. Multiple witnesses are expected, even
when the event revision is unchanged or older. Pagination remains 100 records per
section, following `next_offset`. No source filter is supported. Expanded ZIP
limits remain 40 MiB and 100 entries; an invalid export fails atomically and
appears under Admin's Recordings and imports, while a same-revision disagreement is reported per
event on a successful receipt that keeps the stored copy. Without authentication these routes return 401;
without the named scope they return 403.

