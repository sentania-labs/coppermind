# People and company dossiers

Each person has a page in `People/` and each company a page in `Companies/`. Ordinary
reviewed notes continue to file under `{type}/{yyyy}/{yyyy-mm}/`. Names and
aliases are searchable through the entity API. Two people can have the same
name; exact email addresses and what you do to their pages distinguish them.
A reviewed note's explicit `account` creates or matches a company, and so does the email domain
its people write from: see [companies from email domains](#companies-from-email-domains).
Email-only people get readable provisional names and retain their addresses as
aliases. A fuller evidenced name can replace the provisional name.

## What a page is

A page has two parts, and it is plain which is whose.

- **Your part** is everything above the hidden marker: the properties, the title and your own
  notes under Scott's Notes. Coppermind never edits, reorders or removes what you write there.
  It only keeps the properties that recognise the person or company in step with what it knows:
  `name`, `aliases` and `email` on a person's page, with `company` in plain words;
  `name`, `aliases` and `domains` on a company's.
- **Facts found in meetings** comes after the marker. Coppermind keeps this list from your
  reviewed notes: one short line per fact, with the date the note gives and a link to the note,
  newest first. It lists facts only. The notes that mention someone are not listed, because
  Obsidian's backlinks already show them.

A page with nothing found yet has no second part at all. A fact you copy or reword in your own
notes is yours and is left alone. To say a fact is wrong, delete its line: it is recorded as
withdrawn, it stays gone, and the same note does not write it back. Rewrite a line in place and
your wording replaces it. Anything you type after the list is kept as yours too, and so is
anything you type in among the facts: it is handed back to you word for word, after the list.

A company's page is the same shape, and it is where you keep what you know about a customer. If
you already wrote a page for a company in `Companies/`, named for the company or one of its
aliases, that page becomes the company's page. Coppermind adds the properties and the hidden
marker and touches nothing else on it, your own heading and file name included. A `name` you had
already written in its properties is the company's name from then on. If two companies could own
the page, neither takes it. Every company Coppermind already knew gets its page on the first pass
after an upgrade.

## Correcting people and companies by hand

Fix a person or a company where you read about them, in Obsidian. There is no screen for it.

- **Rename.** Rename the page in Obsidian, or change `name` in its properties. Renaming the page
  changes the name and the title, and Obsidian points the links at the new file name. Changing
  `name` in the properties changes the name and the title and leaves the file name as it is. Either
  way the old name is kept as an alias so older notes still find them.
- **Add how they are recognised.** Add an address to `email` or a name to `aliases` (for a
  company, a domain to `domains`). From then on a note that names that address or name lands on
  this page. Take one off and it stops. Delete the whole property, or leave it empty, and
  everything it listed stops: the property stays off the page, and the page then says nothing
  either way about what the person or company is given later some other way.
- **Merge duplicates.** Keep one page, put the other pages' addresses or names on it, and delete
  the other pages, in either order. Leave the addresses on the pages you delete: taking one off
  a page says it was never theirs. The deleted ones fold into the page you kept: what was
  known about them, the notes that linked to them and a person's saved voice all follow, and a
  later note that names any of their addresses or names lands on the kept page. Two cases need
  nothing added. A deleted page that had no address of its own folds into the one page you kept
  that has its exact name. A deleted company folds into the one company you kept that shares an
  email domain with it.
- **Remove someone who should not be there.** Delete the page. A deleted page stays deleted:
  a later note with the same address or the same exact name does not make it again. Put the
  page back, from Obsidian's file recovery or your trash, and they are back.

What Coppermind will not guess. An address you add that is still on another page is left
with both people, exactly as they are, and nothing is written on either page. When a
deleted page could belong to more than one page you kept, it is simply removed, and an address
two kept pages both list goes to neither until you take it off one. Two people with the same
name and their own addresses are never merged for the name alone.

A deleted page is acted on about a quarter of an hour after it goes, not at once, and only on a
pass that read the whole notes filesystem and found a note it already knew still there. That is
the same rule a deleted note gets. An unmounted, emptied or half-delivered notes filesystem
looks exactly like every page being deleted, so until that rule is met nobody is removed or
merged and no page is written back. The same holds when every page in `People/`, or every page in
`Companies/`, is missing at once while your other notes are there: that is a folder that did
not arrive. What you change on a page is likewise taken in only on such a complete pass, and
until then nothing writes over it. Do the two halves of a merge, the edit and the deletions,
within that quarter hour and a saved voice follows; a page deleted longer ago than that has had
its voice removed with it, and the rest still folds when you add its address or name later.

Merging by hand changes nothing in your part of the page you kept but its properties; the facts
list below it gains what was found about the pages that went. What you wrote on a page you
deleted is gone with the page. Every merge is recorded with the facts and addresses that came
across, and a split through the [agent API](#agent-api) takes those back out into a person of
their own. A split does not move a saved voice back or change note links again.

Keep the hidden marker when possible; a page that lost it is recovered at its own path. A
person's page moved without its marker is found only inside `People/`, by an exact email, and
only when one page matches. Notes elsewhere are never claimed, even when they share an email or
name. Malformed or unrelated files are preserved and reported under Problems. Generated pages
never overwrite an unrelated occupied path. Legacy frontmatter IDs migrate into the marker.
Legacy email-named pages migrate to readable filenames with journaled link updates for known
references; collisions retain an identifier suffix. Git and Obsidian Sync may observe an
intermediate state while a file is renamed and its links are updated.

Reviewed metadata contributes exact attendee emails, explicit account companies,
attendee-to-company associations and explicit dossier wikilinks in list fields.
Each attendee gets an "attended a meeting for" relationship to the company and the company a
"met with" relationship to the attendee, both kept in the ledger and read through the entity API,
not listed on either page. Attending never sets a person's `company`.

## Companies from email domains

A person's company comes from their email domain. A company's page lists the domains that are
its own in `domains`, and everyone who writes from one of them belongs to that company in every
note, whether or not the note names the company: their page says so in `company`, and the meeting
counts as one with that company.

Coppermind works a company's domain out from who was at a meeting, once it knows which domains
are yours. Set those under Admin, Advanced, as your work and personal domains. Until you do,
nothing below happens, because every meeting would look like two companies.

- **A note names a company whose domain is not known yet**, and everyone there who is not on your
  own domains writes from one domain no company has: that domain becomes the company's. It goes
  in `domains`, and the page says so under Facts found in meetings as something Coppermind worked
  out, with the note it came from. Delete that line, or take the domain out of `domains`, and it
  is not worked out again.
- **A domain turns up with no company named**: a company is made, named from the domain
  (`quill-harbor.test` becomes Quill Harbor), until you rename its page. If you delete the page,
  the domain does not make it again.
- **A domain matches the name of the company the note names** (`xcelenergy.com` or
  `xcel-energy.com` for Xcel Energy): it is the company's.

What it will not guess. Personal mail (gmail.com, outlook.com, hotmail.com, yahoo.com, icloud.com,
proton.me and the like, a list kept in the store) never becomes a company and is never attached
to one. Your own domains are never a customer's. When the people from outside write from several
domains, or the one domain they write from already belongs to another company, the new company's
`domains` is left empty and its page says why in one line, which you can delete and which goes
away once you fill `domains` in yourself.

What you set by hand always wins: a `company` you write on a person's page, and a domain you add
to or take off a company's page, are never overwritten. Take a domain off a company's page and
the meetings that only its people's addresses had brought to that company stop counting as
meetings with it; put the domain back and they count again. An explicit evidenced `organization`
fact also gives a person their company.
Existing reviewed notes contribute on refresh. The API also accepts evidenced prose claims from a
reviewed note. All such claims count immediately; there is no proposed state.
Each records the note ID, current hash, date, quotation and extraction version.
Editing, unreviewing or deleting the supporting note withdraws its old-version
contribution. Independent corrections survive.
If that same reviewed note version returns, evidence-driven withdrawals are
restored; explicit withdrawals, corrections and splits remain in effect.
Contradictory recorded facts remain visible together with evidence.

The optional enrichment worker extracts explicit people, companies, relationships,
roles and interests from reviewed note frontmatter and prose. The existing
Enrichment connection, model, enable/pause and attempt limits also govern this
work. Marking the note reviewed is acceptance; there is no separate claim step.
When enrichment is enabled, previously reviewed notes are eligible for extraction
without another review; pausing or disabling enrichment stops these model calls.
Each bounded extraction validates exact quotations and identity references before
committing to the same claim ledger. Names alone never merge identities. New
people need a full name or exact email, and companies need an explicit name.
Failures stay in Admin and do not block review, filing or search. Extraction
receipts prevent replay from duplicating facts or restoring corrected claims.
The worker sends the note and bounded passages retrieved around known attendees,
accounts and matching dossier names, rather than the whole transcript. The job
records omitted transcript characters and validates quotations against stored source
text; changes to source revisions withdraw claims supported by those sources.

For an unreviewed note in the configured review folder (`Review/` by default),
enrichment considers every configured blank
field using selected field and tag guidance, note/source text, and relevant
active dossier facts. It sends at most 20 matching dossiers, including direct
relationship targets, with at most 40 active facts each. The existing total input
limit still applies before transmission; a note over it is cut to fit as described in
[calendar enrichment](calendar-enrichment.md). All supplied content is untrusted data;
there are no tools or external retrieval. Unique full-name matches select context,
not identity merges; ambiguous names remain unresolved.

Schema-valid suggestions fill blank frontmatter fields at any confidence, including exact
dossier wikilinks in configured list fields. Confidence is model-reported, not a calibrated
probability. A suggestion that cannot be filled is skipped. No automatic fill replaces a
person-set value or changes reviewed notes, body bytes or filenames. Read the visible values
in Obsidian and mark the note reviewed when satisfied. The worker persists input versions,
provider/config fingerprint, model and reported model version (or `not supplied`),
confidence, evidence and decisions.
Changes to the note, sources, guidance or relevant dossiers invalidate a pending
write; interrupted automatic writes resume only against their recorded bytes.

## Agent API

Grant `entities:read`, `notes:read` and, for corrections, `entities:write` in
Admin's key settings. Existing and default keys gain neither scope automatically.

| Request | Purpose |
| --- | --- |
| `GET /v1/entities` | Find by `kind=person/company`, `q`, exact `alias`, `relationship` and `target`; `limit` and `cursor` page the results |
| `GET /v1/entities/{id}` | Facts, evidence, aliases, version and page path; withdrawn history is explicitly marked |
| `POST /v1/entities` | Create with `kind`, `name`, optional `aliases` and exact `emails` |
| `POST /v1/entities/{id}` | Apply a versioned correction or identity decision |

Every change supplies the current integer `version` and an `action`:

- `rename`: `name`. `aliases`: the supplied `aliases` and/or `emails` replace
  those lists. Omitted lists are preserved.
- `claim`: `predicate`, `value`, optional entity `target`, `note_id`, and an
  exact `quote` from the current reviewed note body. Source artifacts are not
  read by this endpoint. Use predicate `interest` for interests, `organization`
  with a company target for employment, and `role` for a role.
- `correct`: `fact_id`, replacement `predicate`, `value` and optional `target`.
  The old fact stays withdrawn and the new fact records what it superseded.
- `withdraw`: `fact_id`. `retire` hides the subject from active queries.
  `restore` restores a retired subject, including a deleted page.
- `merge-preview`: `target`. `split-preview`: a new `name`, selected `fact_ids`,
  optionally the original subject's `emails` to transfer for future mentions.
  The response lists affected facts and notes and a `preview` token. Submit the
  same arguments with `merge` or `split` and that token to apply. A changed
  catalog requires another preview. Merged IDs remain redirects; a later split
  separates mistakenly combined facts under a new identity.

Version conflicts return 409. Invalid evidence or an expired identity preview
returns 422. Entity access does not grant `sources:read`. Dossiers quote reviewed
notes, so every entity route also requires `notes:read`. A fact that cites a
transcript or other source returns its value and `source_versions`, with an empty
`quote` and `quote_withheld: true`, unless the key also holds `sources:read`. The
dossier page in the owner's vault keeps the quote. Public `/v1/search`
requires `notes:read`; entity hits additionally require `entities:read`.
Filtering happens before ranking and paging.
Entity snippets include only active facts, not withdrawn evidence.

Admin's Dossiers view shows People, Companies, facts, relationships, interests
and evidence for setup and repair. Daily reading and corrections work in Obsidian, on the
pages, or through the agent API.

## Voice recognition

Voice recognition keeps signatures, not audio clips, for diarized speakers. An unmatched
speaker is given a persistent unknown voice label that can recur in later recordings.
In a recording split into parts, the same unmatched voice in different parts shares one
label; two speakers within one part are never merged.
If the transcription service supplies no usable signature because there is too little
speech, the speaker remains local to that recording and cannot be recognised later.
No voice identity or signature is saved for that speaker; a name chosen in Review
applies only to that recording.
The single switch under Admin, Advanced, People and voices stops collecting new signatures;
existing data remains available for deletion. Recordings reviewed before this change have no
signatures and cannot be recovered or backfilled.

New recording write-ups use a person's name on a unique strong match to an already named voice.
Ambiguous matches keep stable Unknown voice N identities (shown on the card as "Voice N"); model
guesses never name voices. The thresholds are 0.60 and 0.45; Admin no longer offers a choice of
how sure to be, and only the settings request below changes them. For legacy recordings, a
single strong match may start selected but is applied only when the owner completes review.
Ambiguous and conflicting matches remain for the owner to choose.

The everyday way to name an unknown voice is the dropdown for that voice on the note's card in
Review (see [Who spoke](note-workflow.md#who-spoke)). Choosing a person attaches the voice to
them, the same as combining it with that person: the voice's appearances are relabelled in
recording transcripts, and generated summary lines that still say the old label follow unless the
owner changed them. Owner-edited lines are left alone. The person is added to the note's attendees
at once, and anyone already listed stays. Choosing someone else for a voice that was already
named separates it from the first person for that recording, then attaches it to the second. A
person's saved voice data can be deleted under Admin, Advanced, People and voices, after
confirmation, so future recordings cannot be recognised from those signatures. Deleting a note or
person also removes the corresponding data. A person folded into another by hand is not deleted
in that sense: their saved voice moves to the person you kept.

Admin's People and voices page offers the recognition switch, each person's saved voice and
person signature deletion. Signatures and their vectors stay private and are never returned in
API responses.

| Request | Scopes | Purpose |
| --- | --- | --- |
| `GET /v1/entities/{id}/voice` | `entities:read`, `notes:read` | Person's signature summaries and appearances |
| `DELETE /v1/entities/{id}/voice` | adds `entities:write` | Delete the person's signatures |
| `GET`/`PUT /v1/entities/voice/recognition` | read / adds `entities:write` | Global recognition switch |
| `GET /v1/entities/voice/unknowns` | `entities:read`, `notes:read` | Unknown voices and their appearances |
| `GET /v1/entities/voice/people` | `entities:read`, `notes:read` | People with saved voice signatures |
| `DELETE /v1/entities/voice/unknowns/{id}` | adds `entities:write` | Delete an unknown voice's signatures |
| `POST /v1/entities/voice/unknowns/{id}/combine` | adds `entities:write`, `notes:write`, `sources:write` | Combine with a voice or person |
| `POST /v1/entities/voice/voices/{id}/split` | adds `entities:write`, `notes:write`, `sources:write` | Separate one appearance |
| `GET`/`PUT /v1/entities/voice/settings` | read / adds `entities:write` | Matching thresholds |

## Deletion and recovery

Deleting a person's or a company's page in Obsidian removes them, or folds them into the page you
kept, as described under [correcting by hand](#correcting-people-and-companies-by-hand). That
happens on a complete reconciliation pass once the page has been gone for a quarter of an hour,
never on an index rebuild or an API change. Someone removed stays out of active queries and
enrichment and is not made again by a later note. Putting the page back, or an explicit restore
through the API, brings them back. A retired dossier stays retired; nothing cleans it up later.
Deleting a supporting note removes its quoted claims and context records at once. An
automatic subject with no remaining support, independent correction or personal writing
goes with its last supporting note. Minimal identity hashes suppress
unwanted re-creation. Git history is never rewritten.

Back up the complete notes filesystem and `/data/state/entities/`, alongside
the existing sources and control state. `entities/catalog.json` schema version
1 is authoritative for identities, corrections, evidence and operation receipts.
Back up `/data/state/context/` too: it contains extraction and automatic-fill
receipts. Versions preceding this slice cannot read the new dossier job purpose;
rollback requires the complete pre-upgrade snapshot, including context state.
PostgreSQL `entities` and entity search rows are mirrors, rebuilt during metadata
rebuild or entity reconciliation without a model. Notes alone cannot restore
independent corrections. Keep the previous complete-data snapshot for rollback
to a version without dossier support; disable new workers before rolling back.
The migration leaves the previous email dossier and contact-correction files
in place and records stable mapping receipts in the entity catalog.

This is notes-native knowledge only. There is no Recall synchronization or
cross-source ingestion. A real Obsidian phone round trip remains a device check;
local projection and API tests do not claim that evidence.
