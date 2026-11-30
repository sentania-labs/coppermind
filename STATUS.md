# STATUS

What works against `main` today. Updated 2026-10-09. Every claim here was
checked against a running compose stack on that date, not against CI alone.

This is the first slice of the build. The shape is deliberately narrow: one
vertical path proved end to end, then widened.

## Dossier slice (November 7, 2026)

People and company identities, evidenced facts, interests, relationships,
versioned agent corrections, identity previews, Obsidian pages and deletion
integration are implemented. See [dossiers](docs/dossiers.md). The API, page
correction and search were exercised with isolated live services and PostgreSQL;
Admin was inspected at desktop and mobile widths. The second slice adds automatic
reviewed-note extraction and dossier-aware blank-field enrichment in the existing
optional worker, with no additional acceptance step. Phone synchronization
has not been exercised by this slice.

## Admin is two pages (November 26, 2026)

Admin's menu is Coppermind and Advanced. Coppermind (`/admin`) holds one card for each
thing to connect once (Obsidian Sync with the companion, the AI server, the calendar),
each with one plain line that says whether it is working and, when it is not, the one
button that helps. The AI card chooses what transcribes and what summarizes together
(`/admin/ai`). Advanced (`/admin/advanced`) opens every page that was kept, unchanged.
Home's list of findings, tiles and feed, the setup guide, the Transcription page,
the Settings index, Colours and the calendar's meeting list are gone.
The companion auto-update switch is on Advanced, and the note that Coppermind updated the
companion is part of the Companion line. The Notes pages stay registered but are not
linked from anywhere, until the work that replaces them lands. Advanced opens Suggestions and holds Pause
transcription, and saving the AI card turns suggestions on when they have no service yet.

## Admin redesign (November 12, 2026)

Admin was rebuilt from scratch to the approved redesign; the old pages and
their addresses are gone. First start prints a setup link
(`{COPPERMIND_ADMIN_URL}/admin/welcome?code=XXXX-XXXX-XXXX`); choosing the
password there signs the owner in and opens the Coppermind page. Sign in and sign out are `/admin/signin` and `/admin/signout`;
a forgotten password is replaced through a new setup link printed when the
stack starts once with `COPPERMIND_ADMIN_NEW_SETUP_LINK=1`. The menu then had thirteen entries; it is now two (see above). Where the old pages went: Problems and Note recovery
are the Notes tabs and Home's list of what needs you; API Keys is Connected
apps; Model connections and Transcription setup are AI services and
Transcription; Fields and tags is Settings, Properties and Tags; Search index
is Settings, Search; Artifacts is Storage, Files; Retention purge is gone, because a deletion
now answers once. Every page is server rendered behind the session cookie and a CSRF
form token, and reads and acts through one internal store route,
`POST /internal/v1/admin/{action}`.

An AI service is entered once and tested with a made-up meeting and a made-up
10-second recording; Suggestions, Transcription and search by meaning choose
only among services whose test showed they can do that job, so nobody types a
model name or a transcription reply format. A key is created by saying what
is being connected, and the Obsidian companion pairs with a six-digit code
through `POST /v1/pair` instead of a pasted key. Obsidian Sync connects in
steps (sign in, pick or make a vault, name this server). A recording is only
taken in while transcription is on; audio that was already stored, or that a note
already links to, is never queued or deleted by it.
Transcription has "How recordings are written up", one
document prompt around fixed rules, used from the next write-up on (the old
Suggestions summary editor redirects there); a legacy recording note that is
still waiting for review can have its summary written again from the same
transcript. Proved by the rendered page and action tests under
`services/admin/tests/`, `tests/integration/test_admin_service.py`,
`tests/integration/test_recording_writeup.py` and
`tests/integration/test_summary_directions.py`.
Each voice on a waiting note's card in Review has its talk time, one line it said and a dropdown
(the meeting's invitees with their email, then people known, then someone new); choosing attaches
the voice to that person as People's combine does, adds them to the attendees and never touches
what the owner wrote. The owner is learned once and offered as You. Proved by
`tests/integration/test_voices_on_card.py`, `services/api/tests/test_workflow.py` and
`services/admin/tests/obsidian-review.test.cjs`, and seen in real Obsidian against a real stack.

## Working

- **Artifacts (issue 77).** A second first-class kind beside notes. `POST
  /v1/artifacts` (`artifacts:write`) takes a file (multipart or base64 JSON)
  or a URL with a declared `kind: artifact`; a submission without a kind, or
  with any other kind, is refused with the reason, and a note declaring `kind:
  artifact` is refused on every write path and never adopted. The bytes are
  archived immutably under `/data/artifacts/<id>/rNNNN/`, a browsable copy
  lands under `Artifacts/{yyyy}/{yyyy-mm}/<original filename>` in the notes
  filesystem keyed on the received date, and the extracted text and
  provenance live in `/data/state/artifacts/<id>.json`, mirrored into
  PostgreSQL and the search index, never as a page Obsidian shows. PDF, PPTX,
  DOCX and text are extracted in a bounded subprocess; images, audio and
  video are stored and searchable by title and filename only. Search hits
  carry `kind: artifact` with the matching extracted text, and take `kind`,
  `tag` and `citing_note` filters. `GET /v1/artifacts/{id}` returns the
  record with the full text and `GET /v1/artifacts/{id}/bytes` the file. A
  note cites an artifact in its `artifacts` frontmatter; filing never moves an
  artifact. Re-upload with `artifact_id` is a new revision whose bytes replace
  the browsable copy at its stable path while earlier revisions stay in the
  archive. Deleting the file in Obsidian removes the artifact once the Git
  helper commits the deletion: the next reconciler pass removes the record,
  search entry and archive (`deleted in Obsidian`); a copy merely absent (not synced yet, or at a rebuild)
  is reported `missing` and the archive stays. Moving or renaming the file in
  Obsidian returns it to its filed place and leaves a notice (what moved, from
  where, where it went back, why, and that nothing needs doing) at
  `GET /v1/notices` for the companion
  plugin or an agent, dismissable without moving anything. One edited on a
  device is reported as a problem and never rewritten. `DELETE
  /v1/artifacts/{id}` (`artifacts:delete`) removes one for an agent; Admin's
  Storage, Files page (`/admin/storage/files`) lists stored files and removes
  one. A file over the 10 MiB limit is refused with the limit and what to do
  now, the same for multipart and JSON; the staged upload path (`POST
  /v1/staged`, then a streamed `PUT`, then finalize) takes files up to 1 GiB. A removed artifact's archive goes with
  it at once. `rebuild_metadata` recreates every record, row and search entry from
  `/data` alone. `_Attachments/` is retired:
  filing lands source material under `Artifacts/` as artifacts the note
  cites, and legacy attachment files are moved there by the reconciler with
  every link repointed. Dropbox routes supported document, image, audio
  and video formats to artifacts by type; a `<filename>.kind` sidecar supplies
  metadata, and the upload route needs `kind=artifact`. The schema gains `kind` (default `note`), `artifacts` and the
  listed `reference` tag; saved schema files gain them on the next start.
  Proven by `tests/integration/test_artifacts.py` against PostgreSQL and the
  unit suites under the store, API and Admin.
- A recording can be handed in on its own. Store it through the staged upload,
  then `POST /v1/recordings` (`sources:write`, `notes:write`, `artifacts:read`) names it; a worker
  loop of its own sends it, streamed from disk, to the transcription service
  chosen on Admin's Coppermind page (the AI card) from the AI services whose test showed they
  can write up recordings (OpenAI-compatible `/audio/transcriptions`, with
  `diarized_json` or `verbose_json` as the test found), waiting on
  silence rather than total time and backing off after a timeout. A busy
  service (429) is waited for without using an attempt, recordings over two hours
  go to the jobs path and are polled (a job the service loses or fails is sent again
  under the same `Idempotency-Key`), and `metadata.num_speakers` is passed as a
  hint (rules in `docs/api.md`). The speaker
  segments are kept as given and filed through the ordinary ingest as the
  note's source, so a draft lands in Review; the recording stays an artifact
  the note cites until the note is reviewed and filed, then its audio is removed
  and a receipt (hash, size, duration, optional `metadata.archive_url`) replaces
  the link. Each intake is listed with its state and a Retry under Recordings
  and imports, and a failure also appears under Problems with its reason. Naming
  the speakers is part of Review (see [note workflow](docs/note-workflow.md)).
  Recognising recurring speakers by voice keeps signatures for known and unknown voices,
  has a global off switch and lets the owner delete voice data (see
  [dossiers](docs/dossiers.md#voice-recognition)).
  Summary and search by meaning are later steps. No
  transcription service was reachable while this was built, so it is proven
  against a local stand-in that returns the documented shape slowly
  (`services/store/tests/test_transcription_call.py`,
  `tests/integration/test_recordings.py`); try it against the real service
  before relying on it.
- Admin is a separate service and image on loopback port 8082. A fresh install
  opens on a server-rendered Welcome page. Bootstrap creates the one-time setup
  code at `/data/state/internal/claim-code`, prints it as a setup link
  starting with `COPPERMIND_ADMIN_URL`, and keeps the same code across
  restarts. A successful setup accepts the code (dashes, spaces and letter case
  do not count), writes the Argon2 password hash, setup time and a random
  session signing secret to mode 0600 `admin.json`, removes the code, signs the
  owner in and opens the Coppermind page. Later setup attempts are sent to Sign in,
  and a sign-in on a system that is not set up returns to Welcome rather than
  reporting a bad password. Password sign-in creates an expiring HMAC-signed
  cookie with the shipped 12-hour default and no database session state. The
  protected Coppermind page opens with a line for each connection, or a plain notice when the
  store cannot answer. Sign out clears the cookie from that browser and the
  protected page redirects to Sign in again; because the session is the signed
  cookie and not a row, an issued token stays valid until its expiry no matter
  where Sign out is clicked. Changing the password (Settings, Password and
  signing in) or choosing a new one through a new setup link (start once with
  `COPPERMIND_ADMIN_NEW_SETUP_LINK=1`) replaces the signing secret, which
  immediately refuses every cookie issued under the old password. Every
  refusal returns to the page that names its own cause, including a control
  state file Admin cannot read, a setup code on the volume it cannot read, and
  a state directory that will not take the record, each named on screen along
  with what was rejected. The session cookie is always Secure, which browsers
  honour on the loopback address Admin is fixed to; there is no setting that
  publishes it anywhere else. Admin mounts only `/data/state`, so the notes
  filesystem is not reachable from it at all. `ci/smoke.sh` drives this
  unattended across the bootstrap and Admin containers.
- `docker compose up -d` on a clean checkout reaches a healthy stack with no
  manual setup and no hand populated setting. The one-shot `bootstrap`
  container creates `/data`, generates the internal bearer token and the
  PostgreSQL password as files on volumes (never environment values), creates
  a working default API key (every scope except the opt-in
  entity scopes) in a separate restricted volume, and writes `settings.yaml`, `schema.yaml` and the key's
  Argon2 hash at revision 1. Running it again keeps every existing secret, key and setting. Revoke
  that default and it stays revoked. The revocation takes effect for
  authentication within about two seconds; the reveal file is
  replaced by a sentence saying so at the next `docker compose up`, so until
  that restart it still holds the dead credential. Bootstrap mints the default
  once, on the install with no record of one, and decides that from the
  record's own mark in `keys.json` rather than its name. Lose the credential
  volume while the default is live and the next start reports it
  unrecoverable and leaves the record alone, rather than minting a second
  default key while the first stays usable.
- Every `/v1` route requires `Bearer cm_<key_id>_<secret>`. A missing or bad
  key answers 401 and a key without the route's scope answers 403. Note reads
  need `notes:read`; creates and replacements need `notes:write`; frontmatter
  patches need both `notes:read` and `notes:write`; source and artifact reads
  need `sources:read`; ingest needs both `sources:write` and `notes:write`, so
  a key holding one of the two answers 403. Successful verification and key
  hashes are kept, but the key records are read again once they are more than
  two seconds old, so a removed key stops working within about two seconds and
  a new key works within about two seconds.
  Health, readiness and OpenAPI remain open, and Compose remains bound to
  loopback by default.
  The content-typed journal scopes, `journal:read` and `journal:write`, are
  defined in the scope vocabulary but nothing enforces them in this
  increment: only route-level scopes are enforced, so a `notes:write` key can
  write a note whose type is `journal`.
- `POST /v1/notes` creates a note. It lands as a Markdown file in the notes
  filesystem, under the review folder, named by the portable naming rules
  (date prefix for dated types, Windows-reserved characters and device names
  handled, NFC normalised, capped at both 120 characters and 252 bytes of
  UTF-8 so a multi-byte title still fits the filename limit, case-insensitive
  collision with another note gets a numbered suffix). Frontmatter carries the shipped
  schema's keys: `schema_version`, `id`, `date`, `type`, `context`,
  `reviewed`, `sources` and `tags`, with defaults applied for anything the
  caller omitted, plus `account`, which the schema requires on a customer
  note.
- `GET /v1/notes/{id}` returns the note as a document, carrying
  `ETag: "sha256:<hash of the file bytes>"`.
- `GET /v1/sources` (`sources:read`) lists mirrored sources newest first,
  filtered by `provider` and by `from` and `to` on the date a source was first
  ingested, paged by an opaque cursor with the same limits as note listing.
  `GET /v1/notes/{id}/sources` (`notes:read` and `sources:read`) lists the
  sources a note cites with the projection path each manifest records, and
  answers 404 for an unknown note. `GET /v1/status` (any key) answers the
  counters: notes awaiting review (directly in the configured
  `notes.review_folder` with `reviewed: false`), notes by state, sources,
  rejected ingests, name collisions, unparseable files and known unreadable
  search entries. Only the counters
  are live; version, capabilities and helper ages are not yet in it.
- Problem records cover every refused ingest (over the size limit or failing
  the schema), every note identity two files carry, every unparseable file
  and every search entry known to be unreadable, with its reason. Admin's
  Notes, Need you tab shows the ones about a note (two files carrying one
  identity, unreadable or missing notes, filing failures), each linked to the
  note's own page. A copy card is checked against the files when shown, so a
  copy settled since the last pass is gone at once.
  Collisions are recomputed on every reconciliation pass; refused ingests are
  persisted under `/data/state/rejections/` and mirrored as rows, restored
  by reconciliation after database loss. Nothing is ever written into a note
  for any of them.
- `GET /v1/notes` requires `notes:read` and lists summaries for notes whose
  identifiers and paths are known to the metadata mirror. Filters cover folder,
  reviewed state, type, context, account, inclusive date bounds, tag and file
  state. `folder` is the exact path prefix, so `folder=Review` selects
  `Review/...` and a leading or trailing slash is not normalised away. A text
  filter (`folder`, `type`, `context`, `account` or `tag`) sent empty answers
  422 `validation_error`, because an unset form field arriving as `folder=`
  must not come back as an ordinary empty page. The opaque cursor pages in
  immutable identifier order, with a default limit of 50 and an allowed range
  of 1 through 200, so a rename between pages cannot move the cursor boundary.
  Summaries come from the latest reconciliation scan and carry the state it
  observed, `ok`, `unparsed` or `missing`, with `state_reason` naming what the
  scan saw when that state is not `ok`. With PostgreSQL unavailable,
  listing answers 503 `metadata_unavailable`, never an empty page.
- The store scans the notes filesystem on its own schedule, every 60 seconds
  by default. The filesystem walk runs outside the request loop, so requests
  continue while a scan is in progress. A known note edited, moved or renamed
  on a device is mirrored by the identity in its frontmatter. Only a file the
  scan did not find becomes `missing`: one it can see at a known note's path
  but cannot parse, open or identify is `unparsed` there, and two live copies
  of one identity leave the row as it was rather than guessing. An interval
  scan stats every note file and reads only the ones a stat says may have
  changed. A device-created file carrying no identity waits until its mtime
  has been quiet for the configured period, then the store assigns an identity
  and writes that identity into the file even if an edited schema marks its key
  optional, because the filesystem must remain the durable copy. It fills other
  absent frontmatter the schema requires of that note from the shipped defaults.
  Any other key the schema marks optional is left out even when it ships a
  default, because the minimum necessary bytes go into a file a person owns.
  Pointing the
  store at a notes filesystem that already holds notes rewrites each eligible
  note once; excluded files stay byte-for-byte unchanged. That happens gradually:
  a fixed 50 adoptions per pass, counted in
  files actually taken on rather than files tried, so an existing tree arrives
  over successive scans rather than as one burst through Obsidian Sync, and the
  remainder is simply picked up next pass. Adoption checks the observed hash
  again immediately before the atomic replacement, so another device write wins
  without losing bytes. The tested line endings, inline comments, key order,
  list style and body stay in place. One shape is the exception: a required
  property a person added and left blank, which is what Obsidian writes for an
  empty property, cannot be appended without writing the key twice, so those
  files take the ordinary targeted property change and have their properties
  block reassembled. Key order, comments and quoting survive that; the block's
  own line endings do not. Every other adoption only appends. A file the store
  refuses, because its frontmatter does not validate, because it carries a
  malformed identifier, because a value it carries is one the mirror cannot
  store at all, or because its frontmatter delimiter lines end in a bare
  carriage return that the shared parser reads as having no body, is left byte
  exact and counted rejected. The reason names the parser category, the schema
  keys at fault or the kind of fault, and never the person's own values,
  because logs are collected and shipped. When the key at fault was filled in
  from the schema's own default, the reason says so, and Problems offers both
  remedies, changing the default under Tags and advanced rules or adding it to
  the allowed choices in Note properties. Each refused file is listed on
  Problems as `adoption` until it changes or is adopted. A carriage return in
  the body is the person's own byte and never blocks adoption, and neither
  does a NUL inside a value: the file keeps that byte and the mirror, which is
  the rebuildable copy, drops it.
  Everything a file is judged on is decided before a database connection is
  asked for, so a note the schema refuses costs a read
  and a parse however often the scan rediscovers it. A file the store cannot
  write is counted unwritable with the same detail. Both keep their stat like
  any other
  rejected file, so cheap passes stop sweeping them and the daily thorough
  rehash is what tries them again; because neither names an identity the mirror
  knows, neither holds back a deletion report or the rehash itself. A file that
  already carries an identity this store knows is left alone, even when another
  file holds the same identity: nothing observable tells a copy apart from a
  move whose delete has not arrived yet, and the service will not guess. The
  pass counts that collision and names every path claiming the identity, beside
  the files it refused, so an operator sees both sides rather than an
  identifier alone, and logs each collision once, again only when its paths
  change. The one exception is a copy left in the review folder after its note
  was filed elsewhere: it is removed when its bytes equal the filed note's or a
  version filing recorded of it (hashes only, the newest 16 per note, kept in
  the filing receipt after it settles), and otherwise left alone and named,
  with the filed path, in `review_problem` on the note's review response and on
  Problems. The process remembers up to 10,000 rejected paths by stat, so an
  unchanged rejected tree costs one stat per file per pass rather than
  repeated reads and parses. Only a durable
  rejection is remembered; a file still inside the quiet period is read again
  on the next pass instead, so a whole notes filesystem arriving at once
  cannot fill that memory with paths that are about to settle. A file changed
  inside the quiet period waits for the next pass. Trusting a stat
  is safe because it is not the only
  pass: once a day, at the configured local time, the store rereads and
  rehashes every note file, which is what catches an edit that left the file's
  size and timestamp where they were. That pass stays due until one completes
  having deferred nothing, so a rehash that could not run, or that had to
  leave a file for later, is retried on the next interval rather than skipped
  for the day. Several scans in a row that cannot complete make `/readyz`
  report not ready rather than serving state nothing is refreshing, as does a
  long silence with no scan landing; the first scan after a start gets a grace
  of its own first, because it reads everything and there is no measured
  runtime yet to judge it by. The interval, the quiet period and the rehash
  time are product settings with working defaults, changed under Admin's
  Settings, Advanced.
- **What adoption will and will not write into.** Adoption skips `.git`,
  `.obsidian` and `.trash`, everything below the configured trash, sources,
  artifacts and legacy attachments folders (`_Trash`, `_Sources`, `Artifacts`
  and `_Attachments` by default), and
  any file whose frontmatter already carries source associations, because
  ingest wrote that and generated output is not a note a person made. Those
  files are still read, so a known note moved into one of those folders is
  followed there rather than reported gone; they are only never given an
  identity. Adoption exclusions are now built and remove the adoption
  prerequisite for migration. Admin's Advanced, Files left alone
  (`/admin/notes/leave-alone`) edits `reconcile.excluded_folders` and
  `reconcile.excluded_patterns` with ticks for the shipped ones and the
  existing revision check. Default folders are `Templates/` and `_Templates/`
  relative to the notes root, including their descendants. Trailing slashes
  are optional. Default patterns are `*.excalidraw.md`, `*.canvas` and
  `*.kanban.md`. Patterns are case-sensitive shell globs: those with `/` match
  the relative path, others the filename; `*` can span path separators.
  Files with a top-level `excalidraw-plugin` or `kanban-plugin` frontmatter
  key are always excluded, regardless of the marker's value. Body text is not
  a marker. A known identity is still followed in any excluded place, including
  a file with a plugin marker, so filing a note there never makes it missing.
  Canvas files are counted but never adopted, even if their pattern is removed;
  only Markdown files are adoption candidates. Settings changes take effect on
  the next pass without restart, including removal of a rule for an unchanged
  file. Excluded files are reread each pass to keep this true.
  The Notes page's Left alone on purpose tab (registered, not linked from
  Admin's menu) lists each skipped path with its first matching rule (folder,
  then pattern, then plugin marker).
  One atomic state snapshot records the last completed pass, survives a
  restart, and is rebuilt by reconciliation. Verification for this change uses
  rendered Admin tests and PostgreSQL reconciliation tests; Compose was not
  available in the worker.
- `POST /v1/ingest` takes a source and the note to open for it, and creates
  both or neither. A deterministic `.external-id-<sha256>.json` file claims
  each `provider` plus `external_source_id` before the bundle is written. The
  artifacts land under `/data/sources/<source_id>/r0001/`, then
  `manifest.json` last, so a bundle without a manifest is an unfinished one;
  the Review note is written in the same database transaction with the source
  identifier in its `sources` frontmatter key. Creating the pair answers 201;
  every answer that creates no note answers 200. A revision is identified by
  its artifact bytes alone, so resending an identical payload answers 200 with
  `created: false`, the existing source and note identifiers, and the current
  revision. Changed artifact content appends an immutable numbered revision
  and answers 200 without rewriting the Review note or changing its reviewed
  state. Before confirming a replay, the store reads every artifact in the
  current revision and verifies its recorded SHA-256 digest. A missing or
  damaged artifact answers 503 `sources_filesystem_unavailable` rather than
  reporting that the source is intact, and the database mirror is not rebuilt
  from the unverified manifest. The response carries real `created` values for
  both records and the source revision. A payload whose artifacts are
  unchanged while a field describing them differs (`captured_at`, `metadata`,
  `source_type`, `origin` or an artifact's `mime_type`) is still a replay:
  200, `created: false`, the same source and note identifiers, one note.
  Storing a correction to those fields is not built in this increment, so the
  answer names every one of them in `source.unstored_fields` rather than
  discarding it in silence. A caller that reads an empty `unstored_fields`
  knows the stored source matches what it sent. Keeping those corrections
  arrives with the remaining source capabilities under "Not built yet".
  `unstored_fields` describes the source and nothing else. An ingest that does
  not create the note ignores the request's whole `note` object, title, body
  and frontmatter alike, because the note belongs to the captain once it
  exists. A caller resending a changed note body with an existing external id
  gets 200, `note.created: false` and an empty `unstored_fields`, and its note
  payload was not used: the way to edit a note is `PUT /v1/notes/{id}`, or
  `PATCH /v1/notes/{id}/frontmatter` for named fields.
  An interrupted revision write can leave a numbered revision directory that
  `manifest.json` does not record. The next ingest of changed artifacts for
  that source answers 409 `incomplete_revision` naming the directory, rather
  than a 503 blaming a healthy volume. It removes nothing: the operator
  inspects `/data/sources/<source_id>/<rNNNN>/`, removes it, then retries.
  If replacing `manifest.json` begins but its durability acknowledgement
  fails, the revision directory is retained because the replacement may
  already be live. A retry verifies the revision's artifacts before it can
  report a replay.
  `uq_sources_provider_external_id` remains the database mirror's second
  guard, and it now answers in its own voice: an ingest that finds no claim
  file while the mirror still holds that `provider` plus `external_source_id`
  is refused with 409 `source_claim_missing`, not a 503 blaming PostgreSQL.
  Nothing is written, including the claim the refused attempt made. That state
  comes from restoring `/data/sources` from a snapshot without restoring the
  database, or from removing a claim file by hand; the operator action is to
  restore both from the same point in time, or delete the stale `sources` row,
  then retry. Nothing heals it automatically, because the filesystem is the
  truth and it no longer claims the identifier. A failure before the note is
  complete removes the bundle and then the claim, so a later legitimate retry
  can proceed. PostgreSQL failing at commit after the filesystem writes
  answers 503 `metadata_unavailable` and rolls the rows back, but retains the
  complete bundle, Review note and external-id claim.
  A retry resolves from the claim and completed files, repairs a missing
  mirror when needed, and cannot create a duplicate. That repair runs on the
  replay path, so a retry carrying a corrected capture time still rebuilds the
  rows and then reports the correction as unstored. Rebuilding the note link
  means reading every note, so it runs in a worker thread: a retry recovering
  from an outage does not stop the store answering readiness and other
  requests while it walks. A submitted body over `limits.ingest_max_bytes`
  (25 MiB by default, settable like every other setting) answers 413
  `payload_too_large` before filesystem or database writes. The API preserves
  the public body length across the Store contract, but checks it only after
  the whole body has been read and parsed: it refuses the request, it does not
  spare process memory.
- Ingesting a source writes one generated Markdown projection under the
  configured sources folder, by default
  `_Sources/<Provider>/<YYYY-MM-DD Title>.md`. Its frontmatter marks it
  managed and records the source identity, the revision and that revision's
  ingest time in `revision_ingested_at`, so rebuilding a projection from the
  same revision produces the same document rather than a new timestamp. Text
  artifacts are readable in the document; an artifact that is not text, or
  whose bytes do not decode as UTF-8 whatever its declared type, is listed with
  its MIME type, size and SHA-256, in the order the manifest records them. A
  changed source revision regenerates the same projection path from the
  immutable bundle, so a person's edit to a projection is not merged or
  preserved. The manifest's `projection_path` is the only record of where a
  projection lives: it is written in the same manifest write that lands the
  revision, and a source whose manifest does not name one has no projection.
  The generated page is written only after checking that the path holds this
  source's own page or nothing, and that check is the last thing before the
  write: the new bytes are staged and made durable first, so nothing slower
  than the check itself stands in front of it. So if a device delivers one of
  the captain's own notes onto the recorded path while a revision is landing,
  the ingest answers 409 `projection_not_placed`: the revision is stored, its
  readable page is not, and ingesting the same source again places the page at
  a free name and rebuilds the mirror rows the refused attempt rolled back.
  Until that happens the path the manifest records may not name the refused
  page: `projection_path` can name a file the store did not generate, or a
  page other than the one the refusal names. Every reader of it checks the
  file before trusting it, and a re-ingest is what corrects the record. A note
  delivered in the instant between that check and the write can still be
  overwritten. That window is accepted for now: closing it needs a filesystem
  primitive the platform does not currently provide. On a source's first ingest
  there is no revision yet, so a taken projection path answers 409
  `path_collision` and nothing is written: the claim, the bundle and the Review
  note are all removed and the ingest can simply be retried.
  Generation happens on ingest or on a new revision only: nothing backfills, so
  a source ingested before this landed has no projection until it is ingested
  again. An ingest answers with the path its projection occupies, and that is
  how a client learns where the file landed; nothing serves the projection back
  over the API, because being readable without the service is its whole point.
  A projection is never adopted as a note because it sits under the store-owned
  sources folder, and that folder is the whole mechanism: nothing about the
  file itself declines it, so a generated page anywhere else is an ordinary
  Markdown file to the reconciler and is adopted like one. The folder is still
  read, so a note the captain files into it himself is followed there like a
  note in any other folder.
  Obsidian Sync does not exclude the folder. Git excludes it, and the two agree
  on its name by construction: both the Store and the Git helper, which carries
  none of the shared package, use the configured name exactly as given, so
  settings validation refuses any `notes.sources_folder` the Store would have to
  rewrite (a leading dot, a trailing space, a character it strips) and refuses
  an empty one, which would scatter projections through the notes filesystem
  root, rather than let the projections enter Git history. That agreement
  covers the folder in force, not a folder that used to be in force, so do not
  rename `notes.sources_folder` once sources have been ingested: nothing moves
  the pages already generated, they stay under the old name, the Git helper
  stops excluding that name, and the next snapshot commits them. Deleting them
  afterwards takes them out of the working tree but not out of Git history.
  Adoption stops excluding the old name at the same moment, so the next
  reconciliation pass writes an id into every stranded page and mirrors it as a
  note that then appears in listing and search, while a later revision of that
  source still replaces the file where it stands.
- `GET /v1/sources/{id}` reads the filesystem manifest. Its artifact route
  returns an artifact that decodes as UTF-8 text as the response body, always
  as `text/plain` and never as the ingested type, and describes every other
  artifact as JSON with its size and SHA-256, after verifying the stored bytes.
  A source with no manifest, and an artifact the manifest does not record,
  answer 404; bytes the manifest records that the volume cannot deliver, whole
  and matching their digest, answer 503 rather than reporting the bundle gone.
  Both need `sources:read`. `PUT`, `PATCH` and `DELETE` on a source or an
  artifact return 405 `method_not_allowed`, because only reads are routed:
  neither the public nor the internal surface offers a way to change source
  data. With the Store down and the key cache cold the boundary answers 503
  first, since the keys live in the Store; a mutation reaches nothing that
  could change source data either way.
- `PUT /v1/notes/{id}` replaces a note's frontmatter and body on the condition
  that `If-Match` names the ETag the file has now. The body is the document
  shape a read returns, so a client reads, edits and sends it back; the
  identifier and the path are kept, and the frontmatter is validated against
  the schema. Both `frontmatter` and `body` are required, so a request
  missing either answers 422 `validation_error` rather than erasing it. A
  key sent back unchanged keeps the YAML type it has in the file, so a date
  stays a date. Without `If-Match` the answer is 428 `precondition_required`.
  With an ETag the file no longer hashes to, because another client wrote it
  or a person edited it on a device, the answer is 409 `version_conflict`
  carrying `current_version`, and the file is untouched. The compare and the
  write happen under a per-note lock in the store, so two writers holding
  the same ETag cannot both win.
- `PATCH /v1/notes/{id}/frontmatter` changes named frontmatter fields without
  replacing the note. The body is `set` (keys to write values for) and `unset`
  (keys to remove); a null value in `set` is refused, naming the field and
  directing the caller to `unset`, so there is one way to remove a key rather
  than two. The note's own body is read from the file and is never accepted
  from the caller, so an edit made in Obsidian while a phone marks the note
  reviewed survives. Untouched keys keep their position, their comments and
  their YAML types, and a date lands as a date the same way a create and a
  replace write one. The block is written back in the note's own list style,
  so a list a person wrote flush with its key stays flush and a block with no
  list keeps its mapping nesting. A targeted change preserves the note's
  content and its ordinary formatting, while some unusual formatting is
  normalised and syncs with it; what survives and what does not is recorded
  shape by shape in
  `coppermind/tests/test_frontmatter.py::test_a_patch_preserves_the_note_and_its_ordinary_formatting`.
  A patch whose result is byte identical to the file writes nothing and moves
  no mtime, so marking an already reviewed note reviewed is free. The
  identifier cannot be set or removed, a key the schema requires cannot be
  removed, the source-association field is owned by ingest and cannot be
  patched, and a key named in both `set` and `unset` is refused: each answers
  422 `validation_error` and leaves the file alone, as does frontmatter the
  schema rejects. A targeted change is validated against the whole resulting
  properties block, not only the keys it names, so a note an unrelated edit on
  a device made invalid cannot be marked reviewed until that edit is
  corrected. Without `If-Match` the answer is 428
  `precondition_required`; with an ETag the file no longer hashes to, 409
  `version_conflict` carrying `current_version`. The compare and the write
  happen under the same per-note lock a replace uses.
- The store is the only writer of the notes filesystem, reachable only over
  the internal contract on `:8081` with a bearer token. The API holds no
  state and calls it.
- Honest readiness. With PostgreSQL stopped: `/readyz` answers 503 and names
  the failing check, note creates, replaces and reads answer 503
  `metadata_unavailable`, a refused write leaves no file behind and touches no
  existing one, and the notes filesystem is untouched and still fully
  editable. Starting PostgreSQL brings API operations back with no
  intervention; what changed in the notes filesystem during the outage
  converges on the next scan that completes. Control state is checked the same
  way: a settings, schema or key file the models reject answers 503 and names
  the file, while key state that loads and happens to hold no usable key is an
  operator's choice and stays ready. Readiness names the source bundle
  filesystem as its own check beside the notes filesystem, so a `/data/sources`
  the store cannot create or write in holds it unready rather than failing at
  the first ingest.
- Control state files are revisioned. A write states the revision it replaces
  and is refused if the file moved on. The readiness check above is what
  catches a hand edit the models reject, naming the file and the failing
  field rather than reporting ready while every note operation fails.
- A note whose frontmatter was broken while editing on a device reads back as
  409 `note_unparseable`, naming the note and saying Coppermind did not modify
  the file.
- Git history of the notes filesystem, from the separate `git` helper image
  (added 2026-09-11). On first start it makes `/data/notes` a repository, or
  adopts one already there and keeps its history, branch and `.gitignore`.
  The only configuration of its own it writes is a marked block at the end of
  `.git/info/exclude`; rules already in that file are kept byte for byte.
  After that it records changes by itself: it scans every
  `git.poll_interval_s` (300 seconds) and commits a change once it has been
  quiet for `git.debounce_s` (60 seconds), as `Coppermind
  <coppermind@localhost>`, with a `Coppermind snapshot` subject and the
  changed files listed. A start scans at once, so edits made while it was
  stopped land about a minute later on top of the existing history.
  `.obsidian/`, `.trash/`, the trash and sources folders and the store's
  temporary files never enter history, even against a `!` rule in a person's
  own `.gitignore`; control state and credentials live under `/data/state`,
  outside the repository. It has no network, no credential and no remote, and
  keeps working with the store and PostgreSQL down. It reports through
  `/data/state/git/status.json`, whose age is its container health check.
  `ci/failure.sh` proves the catch-up, the history and the exclusions against
  the tested images.
- CI: lint, types, unit tests, compose validity and the no-em-dash rule;
  PostgreSQL backed integration tests, split into four parallel shards with a
  check that together they ran every test file exactly once; dependency, secret
  and repository scans; one image build per service as an OCI tarball with
  provenance and an SBOM, scanned; and a compose smoke run of the whole
  storyline above, plus the Git helper's failure storyline and the simulated
  Obsidian Sync lifecycle, against those exact images. Every action is pinned
  to a commit SHA, and a test enforces that.
- A version tag adds the publication gates on top of the same run: the tag has
  to be annotated and reachable from `main`. When `main` already has a
  completed passing run on that exact commit (`ci/release-mode.sh` looks it
  up), the tag skips the unit checks, scans and integration shards and runs
  only the image build and scan, the start-up check of the stack
  (`STARTUP=1 make smoke`) and publication; with no such run (cancelled, failed
  or missing) it runs everything, so untested code is never published. Either
  way, only then are the tested archives pushed to
  `ghcr.io/sentania-labs/coppermind`, signed with cosign, read back and smoke
  tested with no credentials at all, recorded as a GitHub release listing their
  digests, and named by `latest`, which only ever moves forward. Publication
  authority is held by tag-triggered jobs alone and
  `tests/ci/test_workflow_pins.py` enforces that. Proven live by v0.1.0 on
  2026-09-30: the tag run published all five images to
  `ghcr.io/sentania-labs/coppermind`, and they were created public because the
  repository is public, with no manual package-settings step (see
  [CONTRIBUTING.md](CONTRIBUTING.md)).
- **Search, added 2026-10-09 (tested against PostgreSQL 16, not yet seen on a
  compose stack).** `GET /v1/search?q=` (`notes:read`) answers full-text matches
  over note bodies and titles, best match first, each as `id`, `kind`, `title`,
  `path`, `folder`, a short `excerpt` with every matched word between `**`
  markers, `rank` and `state`. `q` is read the way a search box is (words,
  quoted phrases, `or`, `-word`) by PostgreSQL's English configuration, which
  stems, and by `simple`, which keeps every word as written so a name such as
  Will, which English drops as a stop word, still matches. A title match ranks
  above a body match. Every listing filter (`folder`, `reviewed`, `type`,
  `context`, `account`, `from`, `to`, `tag`, `state`) narrows a search with
  listing's meaning, empty text filters are refused the same way, and paging is
  listing's: an opaque cursor, 50 by default, 1 through 200. The cursor resumes
  after the last hit by rank, then kind and identifier, and is tied to its `q`,
  so one sent with a different `q` answers 422. An edit that changes a note's
  rank between two page requests can move it across the page boundary. Generated
  pages under the sources folder are searchable too and answer with
  `kind: "source"` and the source identifier as `id`; a frontmatter filter
  matches notes only, because a projection has no frontmatter fields of a note.
  An excluded `-word` is refused under both the English and the `simple`
  reading, so `budget -runs` finds no note that says `running`.
  With PostgreSQL down the answer is 503 `metadata_unavailable`, never an empty
  page.
  The index is a `search_documents` table in the same database, a stored
  tsvector column with a GIN index, created by migration 0006. It is derived,
  never authoritative. The store writes a note's entry in the same transaction
  as the mirror row for every create, replace, frontmatter patch, move, rename
  and adoption, and the reconciler does the same for an edit, move or rename
  made on a device; a note observed deleted leaves the index, and one whose file
  stops parsing stays findable by its last indexed text with `state: unparsed`.
  An ingest indexes its projection and opening note once it has committed. After
  every reconciliation pass a catch-up step indexes up to 200 notes and 200
  source pages the mirror describes and the index does not (sources only when a
  reviewed note approves their current revision), which also covers a
  crash between a file write and its commit; entries whose file durably cannot
  be read are remembered and not drawn again until they change (see
  `docs/api.md`). The first pass after the upgrade
  finds the index never built and builds it from the notes filesystem. A
  projection deleted by hand stays in the index until the next rebuild, because
  nothing mirrors projections. Bodies are indexed up to their first 250,000
  characters.
  Admin's Advanced, Search page (`/admin/settings/search`) says whether the
  index is up to date and how many notes and files can be searched, has a
  try-a-search box, and a Rebuild search button that also rebuilds the
  property index behind declared frontmatter filters. The rebuild runs in the store's
  background, one at a time: it deletes every entry except the last indexed
  text of a note the mirror holds as unparsed, which stays findable, and reads
  every note file and generated source page again, using the mirror only to know which
  identities are live notes, then catches up anything a write changed while it
  read. A rebuild that fails says so on the page. The shipped `indexer`
  settings (`enabled`, `language`, `reconcile_interval_s`) are not read yet: the
  index is always on, always English plus `simple`, and catches up on the
  reconciliation interval.
  Proved by `tests/test_search.py` (query building, every filter alone and
  combined, paging, cursors, the public route's scope and parameters),
  the Admin page tests under `services/admin/tests/`, and
  `tests/integration/test_search_index.py` against a real PostgreSQL 16 server
  (indexing through every API write, device edits, moves, deletes and
  adoption, sources, filters, paging, catch-up and rebuild). No compose stack
  ran in this worker, which has no Docker.
- **Obsidian Sync update, 2026-09-30 (unit-tested Admin, runtime proof pending).**
  `/admin/sync` provided guided create-or-join setup, plan and device controls,
  status, pause, resume and disconnect. Python tests drove these forms against
  an authenticated fake HTTP helper and checked that submitted credentials do
  not return in pages or state files. The image pins official
  `obsidian-headless` 0.0.14 on the existing Node 22 base. Its published
  `cli.js` was inspected: login and create have no JSON flag; listing, setup
  and status do. Login and creation use exit codes, then listing resolves the
  unique remote vault name. Setup uses `/data/notes` and the device setting.
  The dependency-free settings reader handles the block scalar emitted by
  Admin, plus JSON settings; complex hand-written YAML device scalars are
  refused rather than interpreted as a different device name.
  The helper supervises continuous sync, resumes a saved unpaused connection
  on boot, and unlinks and logs out on disconnect. Its connection file contains
  only remote vault name and ID, device name and paused state. Submitted email,
  password, MFA and encryption password are not persisted; the client's token,
  derived encryption key and operational state live on its separate credential
  volume under `/var/lib/obsidian-sync`.
  `real_sync_supported` is true. Status exposes remote vault and device names,
  client-reported configuration, and `last_sync_at: null`, because 0.0.14
  supplies no delivery timestamp. `liveness: child_process_only` remains
  deliberate. Client output is not forwarded to logs.
  Stubbed-client Node tests cover command order, failure secrecy, boot and
  disconnect. `ci/sync-smoke.sh` now drives the simulated connection and
  lifecycle through Admin. Neither Node tests nor Compose ran in this worker,
  which has no Node, npm or Docker; those runtime checks belong to branch CI.
  No real account was used, and phone delivery remains an operator proof.
- **v0.2.0 shipped (2026-10-03).** Move and rename API (#34), sources and status
  views with durable problem records (#36), and the Fields and tags Admin page
  (#37). The Fields page manages frontmatter field kinds, requiredness, allowed
  values, tag vocabularies, tag aliases, and open/closed tag mode.
  `GET /v1/notes/{id}/sources` lists the sources a note cites. Admin's Problems
  page lists every refused ingest, every note identity collision, and every
  unparseable file from durable records under `/data/state/problems/`.
  Overview counters in Admin count notes by state, sources, and rejections.
- **Sync cap, 2026-10-09.** The operator's account is Sync Plus (10 GB total,
  200 MB per file). The A3 attachment copy reads the cap from the
  `sync.max_file_bytes` and `sync.max_total_bytes` settings, defaulting to 200
  MB and 10 GB (not the 5 MiB / 1 GiB Standard limits). The count of 49
  oversized files from the addendum no longer applies.
- **Vocabulary gate, 2026-10-02.** Closed. Tags grow organically; the Fields
  page is the tool. No mapping pass is planned.

## Not built yet

Everything below is planned and has a place in the design. None of it exists
in the tree, so do not read the absence as a decision to leave it out.

- **The curator.** The curator (files a reviewed note into the right folder
  by rule) has no code or image in the tree yet (`docs/architecture.md`'s
  "moving parts" section says the same). A note marked `reviewed: true` is not
  filed anywhere by the system; it stays wherever it already is. The indexer
  and `GET /v1/search` are built and are under Working above; search by meaning
  is built too (see [data and settings](docs/data-and-settings.md#search-by-meaning)).
- **Remaining source capabilities.** Storing a correction to a field that
  describes a source (`captured_at`, `metadata`, `source_type`, `origin` or an
  artifact `mime_type`) when the artifacts are unchanged is not built; today
  those are reported back as unstored. A correction carried in alongside
  changed artifacts does land, because it rides the new revision. Keeping the
  rest means recording them per revision, which costs keys in `manifest.json`,
  a manifest `schema_version` bump and columns on `source_revisions`.
  Tombstoning a source is not built. It has no columns in the mirror
  and no keys in `manifest.json`, so adding them costs a migration of its own
  and a manifest `schema_version` bump.
- **A whole-file note body.** `PUT` takes the JSON document shape only; the
  `text/markdown` whole-file body does not exist yet. A replace also rewrites
  the frontmatter block from what was sent, so the keys land in the schema's
  order with any key the schema does not know after them, and neither a hand
  order, a comment a person left between the keys nor the block's own
  indentation survives it.
  `PATCH /v1/notes/{id}/frontmatter` is the minimal-difference path for a
  one-key change such as marking a note reviewed.
- **Line endings in the frontmatter block.** Both API write paths reassemble the
  block from the YAML dump, which emits line feeds, so a block written with
  carriage returns is rewritten whole and Obsidian Sync pushes every line of
  it. The body keeps its own line endings. The repair belongs in the shared
  compose, which is why it is deferred rather than done inside the patch.
  Separately, `split` ends the block on a line feed, so a file whose lines end
  in a bare carriage return is read as having no body at all: `GET` serves it
  empty and a note takes its filename as its title. Adoption refuses those
  files rather than mirroring one wrongly. The correction belongs in `split`
  and changes every reader of it, `parse`, `patch` and the whole document
  replace, which is why it is its own piece of work.
- **General history browsing.** Arbitrary revisions still require Git access.
  Deleted-note recovery is available through Admin and the API as described below.
- **Remaining Admin pages.** Filing rules, jobs and a general jobs page with
  history are not built; the one job with a button is the search rebuild on
  Advanced, Search. Connected apps (`/admin/apps`), the Advanced page
  (`/admin/advanced`) and Obsidian Sync (`/admin/sync`) exist: signed-in
  owners can add and remove keys, edit the settings a person needs with
  revision checks, and connect the sync client step by step. Note properties
  and tags are under Advanced (`/admin/settings/properties`,
  `/admin/settings/tags`). `python3 -m coppermind_store.keys` remains a recovery path when Admin
  is unavailable.
- **Helm packaging and lab deployment.** The Helm chart and the lab handoff
  are not built. Publishing the existing service images and a release from a
  version tag is in place and is under Working above; no automation pushes a
  tag or changes GHCR package visibility.

## Known gaps in what is here

- Bring-your-own PostgreSQL is wired in the settings (`COPPERMIND_DATABASE_URL`
  without a password, `COPPERMIND_DB_PASSWORD_FILE`, and the other
  `COPPERMIND_DB_*` values) but the compose file only ships the bundled
  instance. The plan puts a profile around it; a profile that has to be turned
  on in a `.env` file would break the "no manual setup" rule, so the bundled
  instance is simply the default and the external path arrives with the
  deployment work.
- Correcting only a field that describes a source (`captured_at`,
  `metadata`, `source_type`, `origin` or an artifact `mime_type`) is reported
  and not stored. The ingest succeeds as a replay and names the fields in
  `source.unstored_fields`, but the manifest and the mirror keep the values
  they already had, so an automation that means to correct one of them must
  wait for the storage chunk under "Remaining source capabilities". An
  automation that stamps a fresh capture time on every retry sees
  `unstored_fields: ["captured_at"]` on every retry and nothing else changes.
- Nothing repairs a note whose frontmatter a person broke. Reads of it answer
  409 `note_unparseable` and the file is left exactly as it is; putting it
  right means editing it on a device, because Admin has no page for it yet.
  When the broken file still carries one known identity, reconciliation
  associates the failure with that identity rather than with a stale path.
- The Git helper polls; there is no filesystem event watcher. With the
  shipped settings a change is recorded within about six minutes, and a note
  edited for a long stretch without a 60 second pause lands as one snapshot
  when the editing stops.
- An existing repository that already tracked `.obsidian/`, `.trash/` or the
  trash or sources folder stops tracking them in the helper's first snapshot.
  The files stay on disk and in the earlier commits.
- The store reads `settings.yaml` and `schema.yaml` on every call rather than
  caching them. Correct, and cheap at this size; it becomes a cache with an
  invalidation event when `settings.changed` exists.


## Note deletion and recovery (working branch, not yet released)

A complete reconciliation scan first follows IDs across paths. An absent note
is `missing` until it is removed, which happens without a card or a click. Git
containing a committed removal with the same identity and path, with that ID
absent from the current Git tree, removes it at once. The last-observed contents
need not match: a note deleted by hand after an edit Git had not yet recorded is
still deleted, unless filing is in flight for it. A note Git cannot speak for
(made and deleted between two snapshots, moved before it was deleted, kept out
of history, or any note while Git is absent or disabled) is removed once it has
stayed absent for 15 minutes on complete scans. Neither happens on an incomplete
or failed scan, nor unless a note the mirror already knew when this one went
absent is still on disk: without that witness the notes filesystem is treated
as unavailable, and nothing is removed whatever Git records. The only note the
mirror knows is the exception, when Git records its removal. Missing notes an
earlier release left behind go the same way after an upgrade. A missing note
leaves active search, review counts, filing, and path ownership; the listing API
can filter it explicitly. A returning identity recovers automatically at its
observed path, subject to the existing publication rules.

When a note is removed, the store removes what it kept about it in the same
pass: its mirror row, search entry, saved filing journal, what dossiers
and voices learned from it, and the recording sources only it opened, unless a
live note still cites them. A merged-away recording note is removed the same way.
There is no recovery copy, keep time, Deleted tab or clean-up step; Git history
is never written and is the only safety net, so a deleted note is recovered from
it by hand for now. Admin's own destructive file actions delete the file and keep
nothing. A removed artifact loses its archive at once. See
[data and settings](docs/data-and-settings.md#deleting-a-note), which also
describes the one-time upgrade pass (migration 0016) that removes what the
earlier release kept for deleted notes and artifacts and the `retention` settings.

A missing note whose filing journal holds a verified matching copy can be
restored from Admin ("Bring back the last version") or the API.
`GET /v1/notes/{id}/recovery` requires `notes:read` and returns the saved text,
path and preview token. `POST /v1/notes/{id}/restore` requires
`notes:read` and `notes:write`, with that token and the exact confirmation
`Restore <note ID>`. A stale preview is refused. Restore creates the original
path exclusively, preserves the ID and bytes, and refuses an occupied
destination or a returned identity. Confirmation is recorded under
`/data/state/note-restores/` before creating the file. After an interrupted
request, reconcile and inspect the note before retrying; an already returned
note is never overwritten.

A note that vanished while filing was moving it (its journal unfinished) keeps
`missing` with a `state_reason` naming the last known hash, and lasting absence
never removes it. It is the one missing note Admin lists for its owner, to
bring back when a verified copy is held or to say is gone on purpose; saying so
removes it on the next scan. A note whose filing finished is removed like any other.
Git lookups use bounded object batches and cache only requested absent
identities per HEAD and schema identity key, not one history process per note.
Traversal errors fail the scan instead of silently turning inaccessible
subtrees into deletions.

Production phone acceptance and the isolated full backup restore drill remain
deployment gates; this branch does not claim they have happened.

Rollback past migration 0016 does not bring back what it removed. Preserve
control state and Git history before rollout; do not downgrade the running
store against this mirror as a recovery shortcut.

## Calendar and enrichment working branch

The calendar/enrichment batch adds durable ICS/ZIP intake through a configured
Dropbox folder or authenticated upload, one merged calendar and contacts,
optional provider connections with model discovery, and metadata
suggestions filled into waiting notes. Enrichment preserves note bodies and keeps
review separate. Existing notes require an explicit backlog selection.
See [calendar and enrichment](docs/calendar-enrichment.md) for configuration,
limits, recovery, and deployment acceptance. This section describes unreleased
branch work, not production availability.

Calendar intake now merges every ICS/ZIP export into one calendar by event UID
and recurrence instance, with per-event export/file/time provenance. Upgrade
merges legacy calendars automatically and retains old calendar names as
provenance. There is no identity claim or per-calendar folder watcher. A
same-revision disagreement no longer rejects the export: the import succeeds,
each conflicting event is reported once in plain words and keeps its stored
copy, and every other event is imported. Dropbox receipts are dismissible, completed receipts expire
after seven days, and identical re-drops show Already imported.
The sources:read API exposes Dropbox receipts. The upload cap is 200,000,000
bytes; expanded ZIP and event-count safeguards remain.

Admin shows waiting files, event counts and original import times, and reports
for each import how many events were written and how many were kept as stored.
Calendar failures identify the conflicting event
and the property that disagrees, can be dismissed from import history, and stay
marked dismissed.
Home and Problems count the same active failures, including unsupported
Dropbox files. Upgrade discards conflicts superseded by a newer event revision.
Attendee response status and provider housekeeping properties are excluded from
the semantic comparison, so a pure `PARTSTAT` or `DTSTAMP` move is not a conflict.
