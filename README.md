# Coppermind

A filesystem-first personal knowledge platform. Notes are Markdown files with
YAML frontmatter in a plain directory tree, the notes filesystem. Obsidian
Sync carries that tree to a phone and a laptop, Git keeps its history, and a
small set of services put things into it, file them and make them findable.
Nothing in Coppermind owns your notes in a way you could not walk away from:
the files are the product, and everything else is rebuildable from them.

The design contract is the decision records in
[docs/decisions](docs/decisions): what was chosen, what was rejected, and why.
The full architecture and plan behind this repository is
[docs/architecture.md](docs/architecture.md); current status against that
plan, what is merged, what is next, and what is deliberately deferred, is
[docs/roadmap.md](docs/roadmap.md); the plan for checking it against real
use is [docs/acceptance-plan.md](docs/acceptance-plan.md).

## Quickstart

Upgrading from v0.6.4, v0.7.0 or v0.8.0? Read the
[PostgreSQL image upgrade note](docs/data-and-settings.md#postgresql-image-upgrade) first.

```bash
docker compose up -d
```

That is the whole setup, on Docker Engine 26.0 or newer with Compose v2.26 or
newer. Admin is mounted with a volume subpath so it cannot reach the notes
filesystem, and older Compose rejects that key instead of starting the stack.

A one-shot bootstrap container creates the volumes, generates the internal
credentials and a default API key, and writes the settings, frontmatter
schema and API key hash with working defaults. Nothing has to be hand
populated before the stack runs.

On first start the bootstrap container prints a setup link, a one-time
setup code on the end of Admin's address:

```text
Open this link to set up Coppermind:

    http://127.0.0.1:8082/admin/welcome?code=XXXX-XXXX-XXXX
```

Read it again at any time with `docker compose logs bootstrap`; the same code
is also in the restricted bootstrap file:

```bash
docker compose run --rm --no-deps --entrypoint cat bootstrap \
  /data/state/internal/claim-code
```

The link opens "Welcome to Coppermind" with the code filled in. Type the
admin password you want to use twice; it has to be at least 12 characters.
Saving it uses up the code, signs you straight in and opens the Coppermind page
at `/admin`, where you connect Obsidian Sync (and the companion), the AI server and
the calendar, each once. The link starts with
`COPPERMIND_ADMIN_URL` (see `.env.example`).

Admin then requires a password-backed browser session, which lasts the
configured 12-hour default (Advanced, Password and signing in). The session
lives in the signed cookie itself, not in a database row: Sign out clears it
from that browser, and the same session cannot be cut off anywhere else by
signing out, so a token already copied out stays good until its 12 hours are
up. Changing the password, under Advanced, Password and signing in, is what
ends every other session at once. Admin's menu is two entries: Coppermind, one line for each connection that says
whether it is working, and Advanced, one list that opens everything else. Obsidian's
'Default location for new attachments' is a per-device setting that defaults
to the notes filesystem root; set it from Settings > Files & links > Default
location for attachments so new attachments land where your filing rules
expect them.

Forgot the admin password? Start the stack once asking for a new setup link:

```bash
COPPERMIND_ADMIN_NEW_SETUP_LINK=1 docker compose up -d
docker compose logs bootstrap
```

Bootstrap prints "Open this link to choose a new Admin password". The link
works once, and for one hour after it was issued; choosing a password with it signs you in and writes a new session
signing secret beside the new password hash, so every cookie issued under the
old password is refused immediately. Start again without the variable (or
with it at 0) afterwards, because every start with it at 1 issues a fresh
link. PostgreSQL is not involved. Nothing else is touched: the notes
filesystem, its database records, the API keys and the internal credentials
all stay as they are. Do not rebuild the `data` volume for this. That
destroys the notes filesystem to reset one password.

Admin is published on `127.0.0.1:8082` and nowhere else, with no setting to
move it. Its session cookie is always Secure, which a browser honours on that
loopback address and not on a plain HTTP one, and its sign-in has no attempt
limiting yet, so reaching Admin from another machine is a later increment and
not a value to change here. That cookie is a live credential for its 12 hours:
if one gets out of the browser holding it, change the password as described
above, because clicking Sign out will not reach it.

Read the default API key from its restricted bootstrap volume into the
current shell:

```bash
COPPERMIND_KEY="$(docker compose run --rm --no-deps --entrypoint cat bootstrap \
  /run/coppermind/api/default-api-key)"
```

Revoke that default once you have minted your own key. A revoked default is
never minted again, and it stops authenticating within about two seconds,
but the file above still holds the dead credential until the next
`docker compose up` replaces it with a sentence saying it was revoked.

Bootstrap mints the default once and never a second time. Lose the
`default-api-key` volume while the default is still live and that credential
is gone for good: the next start reports it unrecoverable, leaves the record
as it is rather than minting a replacement that would leave the first one
live, and puts a sentence in the file telling you to run the keys command
below.

Create a note:

```bash
curl -sS -X POST http://127.0.0.1:8080/v1/notes \
  -H "Authorization: Bearer $COPPERMIND_KEY" \
  -H 'Content-Type: application/json' \
  -d '{
        "title": "Acme Architecture Sync",
        "body": "## Key points\n- Target architecture agreed\n",
        "frontmatter": {"date": "2026-09-08", "type": "work",
                        "context": "external", "account": "Acme"}
      }'
```

The answer carries the note's permanent identifier and its path. That path is
a real file on the `data` volume:

```bash
docker compose exec store cat "/data/notes/Review/2026-09-08 Acme Architecture Sync.md"
```

Read it back as a document:

```bash
curl -sS -H "Authorization: Bearer $COPPERMIND_KEY" \
  http://127.0.0.1:8080/v1/notes/<id>
```

List notes and narrow them by folder, reviewed state, type, context, account,
date bounds or tag. Each summary comes from the latest scheduled filesystem
scan and carries its observed `state`: `ok`, `unparsed` or `missing`. Pass the
answer's `next_cursor` back to get the following page. Cursors use permanent
note identities, so a rename does not change where paging resumes:

```bash
curl -sS -G -H "Authorization: Bearer $COPPERMIND_KEY" \
  --data-urlencode 'folder=Review' \
  --data-urlencode 'reviewed=false' \
  --data-urlencode 'limit=25' \
  http://127.0.0.1:8080/v1/notes
```

A filter sent with an empty value answers 422 `validation_error` rather than an
empty page, so an unset field is never mistaken for a real result.

Edit that note: send the document back with `If-Match` carrying the `ETag` the
read returned. Without the header the answer is 428. If the file changed since
the read, on any device, the answer is 409 `version_conflict` naming the
current ETag and nothing is written. Send both `frontmatter` and `body`:
leaving either out answers 422 `validation_error` and the note is unchanged.

```bash
curl -sS -X PUT http://127.0.0.1:8080/v1/notes/<id> \
  -H "Authorization: Bearer $COPPERMIND_KEY" \
  -H 'Content-Type: application/json' \
  -H 'If-Match: "sha256:<the ETag the read returned>"' \
  -d '{
        "frontmatter": {"schema_version": 1, "date": "2026-09-08", "type": "work",
                        "context": "external", "account": "Acme", "reviewed": true,
                        "sources": [], "tags": []},
        "body": "# Acme Architecture Sync\n\n## Key points\n- Target architecture agreed\n- Corrected on review\n"
      }'
```

Bring something in from outside. An ingest posts a source and the note to
open for it, and creates both or neither. `examples/ingest/plaud-sample.json`
is a recorder's transcript, its summary and its device metadata:

```bash
curl -sS -X POST http://127.0.0.1:8080/v1/ingest \
  -H "Authorization: Bearer $COPPERMIND_KEY" \
  -H 'Content-Type: application/json' \
  --data-binary @examples/ingest/plaud-sample.json
```

The answer carries the new source identifier, the Review note that cites it,
and `projection_path`, the generated page that makes the source itself
readable. The artifacts are files beside the manifest, and the page is an
ordinary Markdown file in the notes filesystem, so Obsidian Sync carries it to
a phone and it reads with Coppermind stopped:

```bash
docker compose exec store ls -R "/data/sources/<source_id>"
docker compose exec store cat \
  "/data/notes/_Sources/_Pending/2026/2026-09/2026-09-08 Acme Architecture Sync.md"
```

That page is generated, not yours: a new source revision rewrites it in place,
so edit the Review note instead. The folder it lands in is the
`notes.sources_folder` setting, and Git excludes it, so transcripts stay out
of the notes history.

Ingest creates an unreviewed draft. Mark it reviewed in Obsidian or through the
frontmatter API. Reconciliation then files the note under `{type}/YYYY/YYYY-MM/`
(`{type}` is the note's own `type` value) and its source page under `_Sources/YYYY/YYYY-MM/`; search includes them only after filing
succeeds. PDFs and other non-text, non-audio source material are filed as
artifacts: the bytes join the artifact archive, a browsable copy lands under
`Artifacts/YYYY/YYYY-MM/`, the note cites it, and image embeds in the note
that name the file are rewritten to that copy. Immutable originals stay under
`/data/sources`, and audio remains archive-only (a recording transcribed here
is removed once its note is reviewed and filed). See
[the n8n contract](docs/n8n-intake.md) for retry rules and the current
upload-size limit.

Hand in a deck, a PDF or a link as an **artifact**, the second kind of thing
Coppermind holds beside notes. The kind is declared, never guessed:

```bash
curl -sS -X POST http://127.0.0.1:8080/v1/artifacts \
  -H "Authorization: Bearer $COPPERMIND_KEY" \
  -F kind=artifact -F 'title=VCDX design package' -F tags=reference \
  -F 'file=@design-package.pptx'
```

The file appears under `Artifacts/YYYY/YYYY-MM/` by its own name and nothing
else appears in Obsidian; its bytes are kept immutable in the archive, its
slide text is searchable at once with `kind: artifact` on the hit, and `GET
/v1/artifacts/<id>` returns the record with the full extracted text. A note
cites it with `artifacts: [<id>]` in its frontmatter. The key needs
`artifacts:write` to store and `artifacts:read` to read.

Read a source through the API as well, with a key holding `sources:read`. The
manifest comes back as JSON, an artifact that decodes as text comes back as
the response body as `text/plain`, and anything else is described by its size
and SHA-256 rather than served. Sources are read-only there: no route changes
one, so `PUT`, `PATCH` and `DELETE` answer 405 `method_not_allowed`.

```bash
curl -sS -H "Authorization: Bearer $COPPERMIND_KEY" \
  http://127.0.0.1:8080/v1/sources/<source_id>

curl -sS -H "Authorization: Bearer $COPPERMIND_KEY" \
  "http://127.0.0.1:8080/v1/sources/<source_id>/revisions/1/artifacts/transcript.txt"
```

Sending the same payload a second time answers 200 with `created: false` and
the original identifiers. Changing an artifact appends a numbered source
revision without rewriting the Review note. Changing only a field that
describes the source, such as `captured_at` or an artifact's `mime_type`,
while the artifacts stay the same is still a replay: keeping that correction
is not built yet, so the answer names the fields in `source.unstored_fields`
instead of discarding them quietly. A source remains keyed by its `provider`
and `external_source_id`. A body over `limits.ingest_max_bytes` answers 413
`payload_too_large`. The API measures the submitted body before forwarding
its parsed request, but only after FastAPI has buffered it, so the refusal
does not reduce memory use. The key needs both `sources:write` and
`notes:write`.

The generated OpenAPI document is at `http://127.0.0.1:8080/openapi.json`.

Use Admin's [Connected apps page](http://127.0.0.1:8082/admin/apps) (under Advanced) to list,
add and remove keys. Adding one starts from what is being connected (an AI
assistant or agent, an automation that sends things in, or something else
with its permissions ticked one by one); the key is shown exactly once, with
this server's address, so copy it before leaving the page. Each app's own
page changes what it may do, replaces its key or removes it. The Obsidian
companion needs no pasted key: it pairs with a six-digit code shown in Admin
(see `POST /v1/pair` in [the API reference](docs/api.md)). The API reads the
key records again when they are more than two seconds old, so a removed key
stops working within about two seconds and a new key works within about two seconds.

The [Advanced page](http://127.0.0.1:8082/admin/advanced) opens the time
zone, password and signing in, folders, note properties, tags, search and
limits and timing. A save is made against the settings file's current revision,
so a change made elsewhere in the meantime is not overwritten.

If Admin is unavailable, the Store command remains a recovery path. It prints
a new credential once and keeps only its hash:

```bash
docker compose exec store python3 -m coppermind_store.keys create \
  --name automation --scope notes:read --scope notes:write
docker compose exec store python3 -m coppermind_store.keys revoke <key_id>
```

Nobody has to touch Git for the notes filesystem to have a history. A few
minutes after a change settles, it is a commit:

```bash
docker compose exec git git -C /data/notes log --stat
```

Open [Obsidian Sync in Admin](http://127.0.0.1:8082/admin/sync) after signing
in. It connects in steps. Sign in to Obsidian with the account's email and
password, and the sign-in code if the account asks for one. Pick a vault from
the account's list (a vault locked with its own password asks for that
password) or make a new one for Coppermind, which starts empty. Name this
server, which is how it appears in Obsidian's list of devices, and connect.
Joining an existing remote vault merges its content with this notes
filesystem.

The helper installs official `obsidian-headless` 0.0.14. Connect sets the
chosen remote vault up on `/data/notes` and starts continuous sync. Pause,
resume and disconnect are on the same Admin page. A restart resumes a saved
connection unless it was paused. If Obsidian later signs this server out,
Admin asks to sign in again, and only the password is needed: the helper
remembers which account it connected with in
`/var/lib/obsidian-sync/coppermind-account` on its credential volume. Disconnect
unlinks the local client, logs out and forgets that account; it does not
delete the remote vault.

Submitted passwords and sign-in codes are not saved or rendered back; only the
account's email address is kept, in the file above. The resulting account
token and encryption key belong on `obsidian-sync-credentials`, mounted at
`/var/lib/obsidian-sync`, outside the data backup. The client also keeps its
configuration and sync database there. Restoring data without that volume
requires disconnecting the stale connection and connecting again.

Status includes `real_sync_supported: true`, remote vault and device names,
the configuration returned by `ob sync-status --json`, `needs_signin` (Obsidian
signed this server out and sync waits for a sign-in) and `account_known`
(signing in again asks only for the password). The devices that changed notes
most recently are published in `/data/state/sync/devices.json`. Version 0.0.14
does not report delivery time, so `last_sync_at` is null. `liveness` remains
`child_process_only`: a running child does not prove that a note reached a
phone. `simulated` identifies the stand-in used by `make sync-smoke`.

The Admin tests exercise HTTP requests against a fake helper. Node tests
cover a stubbed `ob`, and the Compose smoke script drives the simulated
lifecycle through Admin; neither ran in the FDY-0179 worker, which has no
Node or Docker. No real account is used in CI. The operator must connect the
phone to the same remote vault and verify delivery there.

The `sync.plan` setting resolves the configured file and total limits using the
[Obsidian plan limits](https://obsidian.md/help/sync/plans), with existing
explicit overrides preserved. It does not change the purchased subscription;
the remote service enforces the account's actual limits.

For internal diagnostics, `node /app/control.mjs status`, `pause`, `resume`
and `disconnect` run inside the helper container. `connect` takes the full
JSON request from stdin or a file path; never put credentials in its arguments.

## What is running

| Service | Does | State |
|---|---|---|
| `api` | the public contract on `:8080` | two-second key cache; no durable state |
| `admin` | server-rendered operator interface on `:8082` | password hash and session signing secret in `/data/state/admin.json`; session state in its signed cookie |
| `store` | the only process that writes the notes filesystem | `/data`, one replica always |
| `git` | records the history of the notes filesystem; no network, no credential | `/data/notes/.git`, one replica always |
| `obsidian-sync` | supervises the official sync client with guided Admin connection | `/data/state/sync`, one replica always |
| `postgres` | mirrored and derived state (with pgvector for search by meaning), rebuildable from `/data` | `pgdata` volume |
| `bootstrap`, `migrate` | one-shot, run on every `up` and exit | none |

Health is honest. `/healthz` says the process is up; `/readyz` says the
service can do its job. Stop PostgreSQL and `/readyz` answers 503 and says
why, note writes, reads and listings answer 503 `metadata_unavailable`, and
the notes filesystem itself carries on unaffected. Start it again and API
operations recover on their own, with no restart and nothing to clear by hand.
A note edited in place while PostgreSQL was down reads back as soon as it
returns, because a by-ID read parses the current file. The store scans the
notes filesystem in the background every 60 seconds by default. Known notes
edited, moved, renamed or deleted on a device converge in the next scan, while
the API continues answering. A note reads as `missing` only when the scan did
not find its file; one it can see but cannot parse or open reads as `unparsed`
instead. A note created on a device is left untouched while it is still being
written, and once its writes have been quiet for the configured period the
store gives it an identity, appends the frontmatter keys the schema requires
of it and mirrors it, so it lists and reads back without anything being done
to it by hand. That adoption takes on every Markdown file under the notes root
it can parse, including ones a plugin keeps, so do not point this at an
existing notes filesystem yet: [STATUS.md](STATUS.md) has the scope it writes
into and the scope it skips.

## Working on it

```bash
make setup            # uv workspace: shared package plus the services
make check            # lint, types, unit tests, compose validity, house rules, node tests
make check-local      # same checks minus Docker and Node; the target workers and minimal CI runners use
make db-up test-integration db-down   # the PostgreSQL backed tests
make scan             # dependency, secret and repository scans, as CI runs them
make image            # build the images locally
make smoke            # the compose storyline end to end
make failure          # helpers stopped and started with edits in between
make sync-smoke       # simulated sync connect, pause, resume and restart
```

[CONTRIBUTING.md](CONTRIBUTING.md) has the bar for a pull request.
[STATUS.md](STATUS.md) says what works today and what does not exist yet.

## Vocabulary

The tree of Markdown files is the **notes filesystem**. The word "vault"
appears only for Obsidian's own remote vault object, which is a thing on
Obsidian's servers, not a thing here.

Anything you want processed belongs in the vault's drop folder (**To Coppermind** on
a new install, **Dropbox** on an existing one), routed by type. ICS and ZIP calendar
exports merge automatically into your one calendar; event details show their export and file provenance. No calendar identification
is required. Supported documents, images, audio and video are stored as artifacts.
Markdown is not an artifact: it follows the normal note workflow. Once a file is
safely stored the folder empties itself; a file that cannot be handled moves to
`Failed` inside that folder (`Dropbox/Failed` on an older install) with a reason sidecar, and moving it back retries it. Admin's
Advanced, Recordings and imports page lists files that could not be taken in, each with
a Remove. Calendar files that were read stay under Advanced, Calendar files, past imports, which is
read-only.
Completed receipts clear after seven days; failures remain until dismissed. Uploads support
200,000,000 bytes with bounded ZIP expansion. See
[calendar intake and upgrade](docs/calendar-enrichment.md) and the
[API](docs/api.md#calendar-exports-and-dropbox-receipts).

Each person has a page in `People/` and each company a page in `Companies/`: your own notes,
then the facts Coppermind found in your reviewed notes. Correct people and companies by hand
on those pages (rename, add an address or alias, delete a duplicate and it folds into the page
you kept), or through the scoped entity API. Reviewed notes
contribute evidence; there is no separate claim-acceptance step. See
[dossiers and recovery](docs/dossiers.md) for the first slice and the remaining
enrichment integration.
