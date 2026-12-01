# Calendar intake and enrichment

Calendar intake and optional enrichment operate independently of note sync.
Enrichment never writes the note body. Review completion applies the speaker names
the owner picks and marks the note reviewed. See [Note workflow](note-workflow.md)
for the shared Dropbox, Obsidian companion and lifecycle setup.

## One calendar, automatic intake

Coppermind is a single-owner knowledge base with one calendar. Drop `.ics` files
or ZIP archives containing ICS files into the vault's drop folder (called Dropbox on an existing install and
**To Coppermind** on a new one).
No calendar UID, binding, identification or claim is needed. Every export merges
by event UID and recurrence instance. Calendar names and export filenames are
provenance, never separate calendar identities. No per-source views are provided.

Files must remain unchanged for 30 seconds. Originals and import history are
preserved under `/data/state/calendars`. Once the original is durable and the
import has succeeded, the dropped file leaves Dropbox; a file that cannot be
handled moves to `Failed` inside that folder (`Dropbox/Failed` on an older
install) with a reason sidecar. Intake
never calls a model. Limits are 200,000,000 bytes per upload, 100 ZIP entries and
50,000 event records per export. The expanded size of an export is bounded by
`limits.calendar_import_memory_mib` (see the sizing table below), never above a
40 MiB zip-bomb guard. Encrypted archives,
symlinks, nested archives, unsafe paths and unsupported components are refused.
Parsing and recurrence lookup have memory and CPU limits. An invalid export leaves the previous calendar intact and appears in Problems.
A single event that disagrees at the same revision is reported as a conflict:
the import still succeeds, the stored copy of that event is kept, and every
other event of the export is imported.

Send binary bytes to `POST /v1/dropbox?filename=export.zip` with `sources:write`.
A 202 means the original and pending receipt are durable. Read receipts through
`GET /v1/dropbox` with `sources:read`. Failed and completed receipts can be
dismissed in Admin or with `POST /v1/dropbox/{id}/dismiss` (`sources:write`).
Completed receipts clear after seven days; failed receipts stay until
dismissed.
Import history and originals remain after dismissal or expiry. Dismissing a failed
receipt also clears its Problems entry; re-dropping the same failing bytes shows
it again. Dropping the same bytes again always re-runs a failed import with the
current code, whatever the failure was and whether or not it was dismissed, so an
export that failed under an older version is processed afresh; the old error text and
conflicts are cleared first. A failure that comes from the contents still fails again
until the export is corrected in its source calendar. Any failed import can be dismissed from Calendar import history in
Admin or with `POST /v1/calendars/calendar/imports/{id}/dismiss`
(`sources:write`), including failures from direct uploads and receipts carried
over by the upgrade. A dismissed failure is marked as such and cannot be
silently reopened by retrying there. Re-dropping bytes that already imported
creates an **Already imported** receipt without another import, showing the
event count and original import time. Files waiting for the 30-second stability
check appear as waiting receipts.

A conflict names the event in plain words (title, description, location, time
and so on), says the stored version was kept, and appears once per event in
Calendar import history and Problems. Nothing needs doing unless that event
matters; if it does, correct the event in its source calendar and drop the
export again, or use **Dismiss failure** in Calendar import history for a failed
export. Legacy calendar conflicts
can also be acknowledged on that page without removing the current event or
originals. Acknowledging a conflict keeps it quiet until the event is revised
past it. Problems includes unsupported and oversized Dropbox files.

Two exports of one unchanged meeting are the same meeting, however differently
the provider wrote them, and never raise a conflict. Only what a person can see
counts: title, start, end, location, description, status, organizer, attendees
and their names, and the repeating pattern. Attendee responses (`PARTSTAT`),
response bookkeeping flags (`RSVP`, `CUTYPE`), scheduling parameters, provider
stamps and properties (`DTSTAMP`, `LAST-MODIFIED`, `X-*`) and timezone
definitions do not. When a difference does show, the Calendar page names it and
shows both values, so a conflict is never raised without something to point at.
Both files stay as witnesses of the meeting either way. When two copies differ
only in attendee responses, a meeting link, URL, category or free/busy flag,
they are never asked about, and the copy from the file added later is the one in
use, so the newest file wins and those stay current. The upgrade closes,
once, every open choice from before this rule whose two copies show nothing
different; the stored copy, and every choice you already made, stay as they are.

`GET /v1/calendars` retains its paginated response shape and describes the single
calendar (`id: calendar`). Event details include provenance: export source ID,
original filename, archive entry and import timestamp. Several exports can witness
one event, including older revisions. There are no source-specific calendar views.
The compatibility upload route is `POST /v1/calendars/calendar/imports`.

On first startup after upgrade, the store snapshots legacy state and merges
existing calendars automatically. Previous calendar names remain on event
provenance. Conflicting legacy versions are retained and reported in Problems.
Old per-calendar folders become ordinary vault folders; new calendar exports
belong in Dropbox. Pending identity requests resume automatically. The migration
is idempotent and needs no clicks. Preserve the complete calendars and context
trees for recovery; the pre-upgrade snapshots alone are not an ongoing backup.
Catalog schema version 2 requires this version or newer. To roll back, stop the
store and restore the matching pre-upgrade state, including context configuration,
Dropbox state, catalog and import receipts. Migration retains compatible snapshots
as `context/before-one-calendar.json`, `calendars/before-one-calendar.json` and
`calendars/before-one-calendar-imports.json`. Originals are never rewritten.

## Updates and contacts

Event UID and recurrence identity determine event identity;
export filenames do not. Sequence and last-modified time order updates. Equal
revision numbers with different content are a visible conflict, not a
last-writer-wins update. Missing events in a partial export are retained.
Explicit cancellations suppress event occurrences. Recurrence lookup uses a
three-day window around an explicit note date and refuses more than 200
occurrences in that window rather than silently truncating the candidates.
It handles recurrence exceptions, local time zones and daylight-saving changes.

Organizers and invitees supply contacts and source evidence. Exact email
identities match, preserving the local part's case and normalizing the domain.
Names alone never merge people. Accepted invitations do not prove attendance.
Cancellation messages without attendees do not erase previously learned
contacts. Admin can record corrected names and explicitly link aliases to
another contact ID, or clear that correction. These decisions survive imports
and database reconstruction. People/company facts now use the broader
[dossier ledger](dossiers.md).

## AI services and feature assignment

Under **Admin > AI services**, add a service once: your own server (an
OpenAI-compatible base URL, usually ending in `/v1`, with an optional key), an
OpenAI account or an Anthropic account (fixed official endpoints and a key).
Coppermind gives it its stable internal ID and tests it at once, and again
whenever it is edited or **Test now** is pressed: it tries the service's models
(up to eight on your own server, two on an outside account, which charges for
each try) with a made-up meeting, asks for embeddings, and sends a made-up
10-second recording, then records what worked: text, embeddings, recordings.
Suggestions, Transcription and search by meaning each choose only among services
whose test showed they can do that job, so nobody types a model name or a reply
format. Health is observed from every call: a service that stops answering is
shown as not answering since the first call that got no answer. A compatible
server must support Chat Completions and bounded output. Suggestions ask for the
reply as a JSON schema where the service accepts it, then as any JSON object, then by
the prompt alone; Coppermind remembers the plainest format each service and model
needed. Redirects are refused, HTTPS verification is enabled, and remote error
bodies are never shown.

Supported connections:

- Anthropic uses its fixed official endpoint and an API key.
- OpenAI uses its fixed official endpoint and an API key.
- OpenAI-compatible uses an HTTP or HTTPS base URL and an optional API key.
  Include the API prefix, usually `/v1`, in that URL.

Suggestions (**Admin > Suggestions**) choose their service and model from that
list and cannot be turned on with a service that is not answering.

Nobody chooses what suggestions fill in. Turning suggestions on (or changing their
service or model) creates Coppermind's own `attendees`, `invitees` and
`calendar_event` properties when they are missing and points suggestions at them:
attendee and invitee lists contain email addresses, contact references contain contact
IDs, and the event reference is a string ID. Dossier-backed attendee/contact
suggestions can also use exact People/wikilinks in these list fields, with attendance
quotations still required. System fields, including note ID, source associations, and
reviewed state, cannot be enriched. The only other choice on the page is whether the
model may also read meeting descriptions from the calendar.

Enablement records the existing note population. Those notes require a
separate explicit backlog selection, up to 50 at a time. New valid unreviewed
notes become eligible automatically. Any reviewed note contributes dossier facts
through this worker, whether it was created before or after enablement and whether
or not it was sent from the backlog, without a separate acceptance action. The
backlog lists unreviewed notes only; notes that were already reviewed when enabled
are sent without it. Calls run serially, with configurable
input/output limits, wait limit, and one to three attempts. Replies are streamed. The
wait limit (120 seconds by default, 5 to 1800) is a silence limit: how long the
provider may send nothing, before the first byte and between pieces of the reply.
A slow but steady local model is therefore not cut off, though no single call
runs past one hour. A provider that cannot stream sends the reply whole, so the
wait limit must then cover all of it; Admin warns when the measured speed
(taken from the model test) says it will not. A saved wait limit of 45 seconds,
the former default, reads as 120. A call that times out is not retried at once:
while attempts remain, the job waits 5 minutes, doubling per attempt up to 30 minutes,
and Admin shows the time of the next try. Each job records its
attempt limit before processing. Interrupted requests consume an attempt, even
when their outcome is unknown; restarting the worker never resets the budget.
Unexpected provider-response errors also consume the recorded attempt. An explicit
retry may repeat a previously billed request.
The response limit (**Longest answer the model may write** on Admin's Suggestions page, 2,048 by default,
256 to 65,536) covers a thinking model's reasoning as well as its answer. Calls ask the model
for low reasoning effort where the provider accepts it. A reply cut off by that limit is not
retried automatically, because the same limit would cut it off again; raise the limit and ask
for fresh suggestions.
A reply is read tolerantly: a code fence or prose around the JSON object is ignored, an
optional part left out or empty counts as empty, and a lone string where a list belongs
becomes a list of one. The job records each such repair. Anything else that cannot be used
is refused as `answer-shape`. When the job has an attempt left, the first refusal earns one
more call that sends the model its earlier answer and what was wrong with it, rather than
the same request; that call uses an attempt.
Pause stops new calls;
an already-running call can finish. Disablement does not affect calendar intake
or ordinary note work. Usage is shown only when the provider supplies numeric
usage fields; currency budgets and billing estimates are not provided.

For field and speaker enrichment, only the selected note, short passages from explicitly associated text sources
(maximum five), nearby calendar events, relevant contact corrections, matching
active dossiers and selected field/tag guidance are sent. In that stage, transcripts
are excerpted: at most 12,000 characters are chosen around known attendees,
accounts and dossier names, and the job records how many characters were
omitted. Dossier selection is bounded and includes
only direct relationship targets, never the whole corpus. The maximum input
defaults to 60,000 characters and can be raised to 200,000 in Coppermind's saved
configuration (`max_input_chars`); existing configured limits stay in force. A note is
never refused for being long. When the request is over the limit it is cut in a fixed
order, the parts the model can most do without first: meetings far from the note's time
(the five nearest, and any tied to the note, are kept), pages about people the note does
not name, what the tags mean, the recording's excerpts, then what is left of those, and
the note's own text last, as its start, its headings and the paragraphs that carry names,
dates and decisions. The request says what was left out, the job records how large each
part was (numbers only, never text) and the log line says the same. The owner reads that
the note was read in part on its card in Review and in its history. Only when the
properties of the note and the fields to fill are themselves larger than the limit is the
job refused; it says so in the same places, with the numbers and what the owner can do
(shorten the note, or have the limit raised). The job that adds the people and companies of
a reviewed note to their pages is not cut this way: it only halves its transcript excerpts,
can still be refused for size, and the note's history says so. A job refused for size by an earlier release
is tried again by itself after the upgrade. A recording over `summary_max_input_chars`
still fails its job and is tried again when that limit is changed; the card says so in
plain words. The model has
no tools, URL fetches, or write access. It returns structured suggestions;
Coppermind checks supplied identities, exact evidence quotes, and schema rules.
Ambiguous matches can remain unresolved. Calendar invitees cannot become
attendee proposals without a supporting quote in the note or transcript.

New recording intake writes a complete Markdown document before calling ordinary ingest.
It resolves stable speaker labels, uses a confidently matched calendar title (otherwise
the supplied title and local date), and saves the accepted document before filing it.
Without a match, a leading date the supplied title already carries (`YYYY-MM-DD`, `MM-DD`,
`MM/DD`, `M-D`) and a bare `Meeting:` prefix are dropped, so the date is not doubled. The
reference block (below) says whether a calendar event was matched and, when none was,
why (no capture time, lookup failed, nothing overlapped the start, one did but the recording
does not name it, or several did and none stood out).
The note arrives in Review with `reviewed: false`. Suggestions can be off; frontmatter
review runs separately and never accepts or appends the generated body.

Under **Transcription > How recordings are written up** (`/admin/transcription/writeup`)
the owner edits one document prompt, saves it or resets it to the default. Locked evidence
and output rules are shown read-only. `/admin/suggestions/summary` redirects here.
The `writeup` assignment has its own enabled state, connection, model, input character
limit, wait limit and output token budget, initially copied from the summary settings.
Legacy `summary_directions` remain saved for old jobs. Prompt changes affect new
generations and failed write-up retries, never existing notes.

The default directions write the note as the owner's own, from the vendor-side solution
architect's point of view, with a different emphasis for a customer meeting (what was
learned about their environment, plans and timelines, what they value and how they decide
with verbatim timestamped quotes, what the owner told and promised, what they promised,
open questions and risks), an internal meeting (decisions, what is asked of the owner,
what the owner committed to, anything about a named account) and a personal recording (a
plain summary with decisions, instructions and follow-ups, no account framing). The kind
comes from the note's own account, context and type when set, and otherwise from the
conversation, marked as inferred. Rules the owner cannot edit away apply to every
write-up: a one or two sentence top line, a commitment is only what someone said they will
do (ideas and offers go under Possible follow-ups, and no duration, deadline or owner is
invented), relative dates resolve against the recording date, and inferences are marked.
Product names and acronyms are corrected against the **Names and terms to get right**
glossary on the same Admin page, one `heard = correct` per line, and each correction is
noted. A clearly unrelated tail is excluded from the main write-up and flagged by
timestamp. A second meeting gets a separate account in the same note.

The application, not the model, lays the note out, so the order holds for any directions:
the top line, a **Recording boundaries**
notice only when something was trimmed or a second meeting was found, the summary sections,
and one **References** block at the very bottom (source transcript link, recording link,
calendar match status). There is no title heading in the body: the file name and `title`
carry it, and renaming the note leaves nothing stale. Notes already filed, and notes a
person has edited, are never rewritten.

An existing install picks up the new default without anyone doing anything, unless the
directions were edited: saved directions that are exactly a default this product shipped
earlier, or empty, use the current default; any other text is the owner's and is kept as it
is (Reset to default adopts the new one). Saving the Admin page with the directions
untouched keeps following the default. The glossary is saved on the same `writeup`
assignment (`writeup_glossary`, up to 8,000 characters).

The same answer carries the note's properties, and the note is made with them (see
[Notes arrive filled in](note-workflow.md#notes-arrive-filled-in)): `account` (the company
as it was heard, in an existing company's own spelling when the name or an alias matches),
`type` (`work` or `personal`; an account makes the type `work` when none is given), `tags`
(a listed tag by its own spelling, a new tag as a plain tag, unless tags are closed) and,
where the schema has the property, `attendees` (the people recognised by voice and the people
on the matched invitation; names that were only mentioned are not attendees) and the
matched meeting. A low-confidence answer is left out. Each goes only where the owner has put
nothing of their own, on arrival and again on Resummarize. A block that cannot be read costs
the note nothing: the note is filed, the problem is logged and kept as `suggestion_error`
with the saved write-up.
Offering facts to the account's dossier is not part of this: dossiers take evidenced claims
directly and have no suggested state.

The model also returns a delimited JSON boundary block after the Markdown.
Intake validates its timestamp ranges, kind, evidence and confidence, saves it on the
recording job and exposes it in recording status, then strips the block before filing.
Intake does not split a recording into multiple notes or act on these boundaries.

Recordings and imports and `GET /v1/recordings/waiting` expose Transcribing, Writing up,
Saving note and Note ready stages. A failed write-up retains audio and transcript with
no note. Retry resumes the last durable stage; a saving retry uses the exact saved
Markdown. Empty, invalid and cut-short outputs fail visibly rather than filing partial text.

A transcript whose request would be over the input character limit ("Most the model reads
at once" in Admin) is written up in parts. Consecutive pieces that each fit are summarized
in their own requests, the part notes are condensed together if they do not yet fit (up to
three rounds), and one final request writes the note from them. Finished parts are kept
under `recording-writeup-parts/<recording id>.json` until the note is written, so a Retry
does not write them again. Only when the part notes cannot be made to fit does the job
fail, with `writeup-input-limit`. Set the limit to what the model can take in one request.

A model that follows the format loosely is not failed for it. Before the note is checked,
a code fence or a sentence round it, a different or missing title line, em-dashes, divider
lines, a speaker label written without its `(recording-local)` qualifier, an action item
owner written as `**Name**` or `Name (owner)`, and a missing, fenced, trailing-text or
partly invalid boundary block are mended, and each mend is logged. Nothing is invented: a
speaker who was not supplied, HTML, YAML, a code block or an empty note are still refused.
A note that is refused is asked for once more, with what was wrong; if the second answer
fails too, `error` on the recording says what was wrong in plain words, without repeating
the model's text, and the start of the answer is kept on the job for support. A reply
that is not a note is refused in the same way: one with no `##` section, bullet or
timestamp, or a short one that declines, apologises or says there was nothing to write.
It is never saved as the note and the recording shows Try again.

Once a note is accepted, its numbers, amounts, dates and proper names are checked against the
transcript in code, never by asking a model again. Each one that cannot be found is followed
by "(not in the recording)" and the note is otherwise left as written, so the owner sees it
at review and keeps or deletes it. A figure counts as found in any form it was said ("$250k",
"250,000" and "two hundred fifty thousand" are one amount), a date that follows from a
relative one ("by Friday") counts as found, and a name counts as found when any word of it
is heard, or comes from the speakers, the matched invite's title and attendees, or the
glossary. What was marked is kept as `unsupported` on the saved write-up.

Jobs accepted before this change keep `generation_mode: legacy`. Their three-section
summary proposals still run through enrichment and complete through the existing review
receipt. Existing notes and proposals are not migrated or rewritten.

A job the checks reject fails with a plain sentence on its Admin row and on
Inspect that names the rule, the suggestion it concerned and what to do next
(for example an unknown record, a quote not in the note, an unmapped field, a model
that is no longer discovered for its connection, or a
value that does not fit the note schema). The rule's stable name is stored on the
job as `error_rule`, and the store logs each failure at warning level with that
rule. Neither the stored message nor the log holds model output beyond a short,
sanitized field name. The job itself keeps the first 4,000 characters of the
model's reply when its answer was refused or failed a check, and Inspect shows
it; the next attempt clears it. An `answer-shape` refusal also stores `problems`, each
wrong part's path and reason in words that never repeat what the model wrote, and Admin's
note history shows them with the model's answer behind a reveal. Admin's Jobs list
also counts jobs that got an answer, failed or went stale, and shows the time of the last answer.

## Human review and recovery

The Admin Jobs table shows one row per note, its newest job; earlier jobs for the
note are listed under Earlier jobs on Inspect. A failed row has a Retry button
when it can be retried, or the reason it cannot. Retry all failed appears when at
least one failed row can be retried, and queues every failed note's newest job,
reporting how many were queued and how many could not be. A retry always creates
a new job with current settings and evidence. Without any click, an unreviewed
note whose newest job failed or went stale gets a new job when the note changes
(after it has been unedited for 60 seconds), when the note is moved or renamed,
when the schema or provider configuration changes, when calendar lifecycle is
enabled and the note's calendar evidence changes, or when a model reported as
unavailable becomes discovered. Reviewed notes' failed dossier jobs
are requeued automatically when the configuration or schema changes; otherwise
they are retried by hand.

In the configured review folder (`Review/` by default), validated suggestions fill the
blank properties of the waiting note, at any confidence. They never replace a value the owner
put in, and they never change body bytes, filenames or reviewed notes. A value that is still
the default every note starts with, such as the `type`, counts as blank. Review the visible
properties in Obsidian, then mark the note reviewed; that also accepts its evidenced
contributions to dossiers. A suggestion for a voice stays a choice: it is offered while the
note is as it was when the suggestion was made.

Attendee and invitee answers add identities to the mapped list, preserving human-authored
entries and their order. Repeated identities are not appended again. A suggested new title
is not made: the title follows the meeting.
An explicit note review remains separate. Reviewed notes are never eligible
for automatic field enrichment (they only contribute dossier facts), and human values are not overwritten automatically.

The job binds the note version and path, calendar/contact and dossier evidence, schema,
provider configuration, and source revisions. Changed evidence makes the job stale: its
speaker choices and legacy summary are no longer offered, and a new job is made as described
above. Suggestions are filled into the note when the job finishes, never over a divergent edit.

Back up the complete `/data/state/calendars` and `/data/state/context` trees.
They contain originals, catalog, receipts, contact corrections, suggestions,
rejections, and approvals. PostgreSQL is not their only surviving copy. Model
keys are in mode-0600 `context/credentials.json`, outside the vault and Git;
include them only in protected backups and never in a support export.
Disabling enrichment is the immediate rollback control. Older versions do not
read these new files; preserve them when reverting an image. Do not erase the
new state tree or run two store writers against it.

## Acceptance boundary

Local fixtures exercise the three provider protocols and a synthetic compatible
endpoint. Real Anthropic/OpenAI account access and a real local model require
configured credentials and endpoint capability checks. A real Obsidian phone
round trip and an off-device restore drill remain deployment acceptance work.
No production notes are sent or changed by installing the feature alone.

The GUI notes assistant, body rewriting, note merging, fuzzy automatic contact
merging, live calendar subscriptions, calendar-provider writes, invitations,
generated contact note pages, general backup tooling and unrelated document
intake are outside this batch.

Provider contract references:
[OpenAI model discovery](https://developers.openai.com/api/reference/resources/models/methods/list),
[OpenAI Chat Completions](https://developers.openai.com/api/reference/resources/chat/subresources/completions/methods/create),
[Anthropic models](https://platform.claude.com/docs/en/api/models/list), and
[Anthropic Messages](https://platform.claude.com/docs/en/api/messages/create).

## Memory and deployment sizing

PostgreSQL holds the queryable calendar mirror. The store reads 100 event rows
per snapshot page, retains at most 100 evidence records per contact preview, and
streams recurrence evidence through a temporary file in series order. A series
with more than 1,000 master/override records is refused during lookup. Follow-up
records contain a fingerprint and message; candidates are queried only when that
note's review opens. The context snapshot never embeds the calendar in follow-ups.

`/data/state/calendars/catalog.json` remains an atomic filesystem snapshot,
written incrementally from the mirror. It is streamed only when rebuilding a
missing or stale mirror, including the first start after upgrading an existing
catalog. A normal restart queries the existing rows. Preserve this directory and
its import originals in backups. A crash after filesystem promotion and before
mirror commit is repaired from the catalog before the next query. Standalone
archive consumers without a PostgreSQL URL use a local, rebuildable SQLite mirror;
the deployed store always uses PostgreSQL.

Size the store for the **1024 MiB import parser budget** (the default) with a
**2 GiB store limit**. The parser runs in a subprocess under that address-space
cap; reserve at least another 512 MiB for the store, bounded request pages, JSON
handoff buffers and allocator overhead. PostgreSQL has its own memory allocation
outside the store container. Raising `limits.calendar_import_memory_mib` requires
raising the store limit as well.

Measured parser memory peaks near 30 bytes per expanded export byte. The import
preflight estimates **40 bytes per expanded export byte, plus 5.3 KiB per
event**, a third above the measured peak, so it refuses what the parser's memory
cap would refuse, before parsing starts. The refusal names the
setting, the budget the export needs and the expanded size the current budget
fits. Event count alone is not an import sizing formula: descriptions,
attendees, timezone components and recurrence overrides change parsing cost.
Exports exceeding the memory or event budget fail visibly without replacing the
accepted calendar.

| Expanded export | Events | Required `calendar_import_memory_mib` |
| ---: | ---: | ---: |
| 5 MiB | 1,000 | 210 |
| 14 MiB (owner-scale, 4,499 events) | 4,499 | 590 |
| 24 MiB | 7,000 | 1,000 |
| 40 MiB | 15,000 | 1,680 (about 1.65 GiB) |

Round up when setting it; the maximum is 2048. Raise the store container limit
with it: a 1,680 MiB parser budget needs a store limit above 2.2 GiB.

### Measured calendar workload

Measured on Linux/Python 3.12 with Docker Compose and a **1 GiB store cap, no
swap**: a synthetic Google Calendar export with 4,500 weekly recurring events,
22 attendees and an organizer per event, and descriptions padded to exactly
14,400,000 bytes. It was uploaded as a 90,349-byte ZIP to exercise the expanded
calendar path. The original implementation wrote a 55,459,322-byte catalog.
These measurements use an empty notes filesystem; other store workloads need
additional headroom. MiB below means 1,048,576 bytes.

| Operation | Original store RSS | Queryable mirror RSS | Container peak with mirror |
| --- | ---: | ---: | ---: |
| Empty calendar (0 events) | 88 MiB | 100 MiB | 145 MiB |
| After fresh 4,500-event import | 197 MiB | 121 MiB | 407 MiB |
| Read existing catalog after upgrade | 499 MiB after sequential snapshots | 100 MiB after streamed rebuild | 185 MiB |
| Four concurrent snapshots | OOM kill, exit 137 at 1 GiB | 102 MiB | 185 MiB |
| Restart, then four concurrent snapshots | OOM kill again | 95 MiB | 139 MiB |

The one-time rebuild of this existing catalog took about 56 seconds; health
requests continued to answer while it ran. The first context request may exceed
a caller's timeout until that rebuild completes. Subsequent restarts reuse the
mirror. The normal resident cost is bounded by request pages rather than a
resident copy of every event; these are measured points, not a linear estimate
for arbitrarily large descriptions or recurrence series.

The fresh import and restart both completed without a kill at 1 GiB. With
`calendar_max_events=4500`, an additional new event failed with the named ceiling
in its receipt. With `calendar_import_memory_mib=128`, a new event with a 9 MiB
description failed the memory preflight. Both failures appeared in Problems;
the accepted 4,500 events remained queryable, and defaults were restored.
