"""Make what is sent to the model fit its limit by leaving out the least useful parts first.

What the model is given for the suggestions is cut in a fixed order, the parts it could most
do without first and the note itself last, and the owner is told in plain words what was left
out. Only when the note's properties and the fields to fill are themselves over the limit is
the job refused, and it says so in plain words. The facts taken from a reviewed note are not
cut this way: that request only halves its transcript excerpts and can still be refused.
"""

from __future__ import annotations

import inspect
import json
import re
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass
from typing import Any

# Raised when the way a note is cut changes, so a job that failed on size under an earlier way
# is asked again by itself after the upgrade.
FIT_VERSION = 1

# What a note shows for the part of it that was left out.
GAP = "\n[... {n:,} characters of the note left out ...]\n"
# The most a heading line keeps, and the most a paragraph keeps before there is room for more.
HEADING_KEPT = 160
PARAGRAPH_KEPT = 1200
# The start of a note is the best guide to what it is about.
START_KEPT = 3000
# What is read when nothing about a paragraph says it matters.
MIN_BODY = 400

DATES = re.compile(
    r"\b(?:\d{4}-\d{2}-\d{2}|\d{1,2}/\d{1,2}(?:/\d{2,4})?|"
    r"(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.? \d{1,2}\b|"
    r"(?:mon|tues|wednes|thurs|fri|satur|sun)day)",
    re.I,
)
DECISIONS = re.compile(
    r"\b(?:decid|agree|approv|action item|next step|follow[- ]?up|deadline|due|owner|"
    r"will |todo|commit|budget|risk|blocker)",
    re.I,
)


def size_of(value: Any) -> int:
    """What a request costs against the limit: its JSON text, as it is sent."""
    return len(json.dumps(value, ensure_ascii=False))


def parts_of(result: dict[str, Any]) -> dict[str, int]:
    """How much of a request each of its parts is. Numbers only, never any of the text."""
    note = result.get("note") or {}
    sizes = {
        "note": size_of(note.get("body", "")),
        "properties": size_of(note.get("frontmatter", {})),
        "meetings": size_of(result.get("events", [])),
        "people": size_of(result.get("dossiers", [])),
        "tags": size_of(result.get("tags", {})) + size_of(result.get("tag_aliases", {})),
        "recording": size_of(result.get("transcripts", []))
        + size_of(result.get("speaker_review") or {}),
    }
    sizes["other"] = max(0, size_of(result) - sum(sizes.values()))
    return sizes


def describe(parts: dict[str, int]) -> str:
    return ",".join(f"{name}:{size}" for name, size in parts.items())


def _blocks(body: str) -> list[tuple[int, int]]:
    """The spans of the paragraphs of a body, a heading line being a paragraph of its own."""
    spans: list[tuple[int, int]] = []
    start = None
    position = 0
    for line in body.splitlines(keepends=True):
        end = position + len(line)
        if not line.strip():
            if start is not None:
                spans.append((start, position))
                start = None
        elif line.lstrip().startswith("#"):
            if start is not None:
                spans.append((start, position))
            spans.append((position, end))
            start = None
        elif start is None:
            start = position
        position = end
    if start is not None:
        spans.append((start, position))
    return spans


def _pattern(terms: Iterable[str]) -> re.Pattern[str] | None:
    wanted = sorted(
        {t.strip() for t in terms if 2 <= len(t.strip()) <= 200}, key=lambda x: (-len(x), x)
    )
    if not wanted:
        return None
    return re.compile("(?<!\\w)(?:" + "|".join(re.escape(t) for t in wanted) + ")(?!\\w)", re.I)


def condense_body(body: str, room: int, terms: Iterable[str] = ()) -> tuple[str, int]:
    """The most useful parts of a note within `room` characters, and how many were left out.

    The start comes first, then every heading, then the paragraphs that carry the names,
    dates and decisions, in the order they were written. Where text was left out, one line
    says how much. A note that fits is returned as it is.
    """
    if len(body) <= room:
        return body, 0
    names = _pattern(terms)
    gap = len(GAP.format(n=len(body)))
    blocks = _blocks(body)
    chosen: list[tuple[int, int]] = []
    used = 0

    def take(start: int, end: int) -> int:
        nonlocal used
        # A piece is cut at a line end where there is one, never in the middle of a word.
        room_left = room - used - gap * (len(chosen) + 2)
        if room_left <= 0 or end <= start:
            return 0
        if end - start > room_left:
            end = start + room_left
            cut = body.rfind("\n", start, end)
            if cut > start + room_left // 2:
                end = cut + 1
            else:
                space = body.rfind(" ", start, end)
                end = space + 1 if space > start else end
        chosen.append((start, end))
        used += end - start
        return end - start

    take(0, min(START_KEPT, room // 4, len(body)))
    for start, end in blocks:
        # The outline may take a third of the room; the rest is for what the sections say.
        if used >= room // 3:
            break
        if body[start:end].lstrip().startswith("#"):
            take(start, min(end, start + HEADING_KEPT))
    scored = []
    for index, (start, end) in enumerate(blocks):
        text = body[start:end]
        if text.lstrip().startswith("#"):
            continue
        score = 3 * len(names.findall(text)) if names else 0
        score += 2 * len(DATES.findall(text)) + 2 * len(DECISIONS.findall(text))
        scored.append((-score, index, start, end))
    scored.sort()
    for _, _, start, end in scored:
        take(start, min(end, start + PARAGRAPH_KEPT))
    # Whatever room is left goes to the paragraphs that matter most, a longer piece each.
    for _, _, start, end in scored:
        if room - used - gap * (len(chosen) + 2) <= 0:
            break
        have = max((e for s, e in chosen if s <= start < e), default=start)
        if have < end:
            take(have, end)
    merged: list[list[int]] = []
    for start, end in sorted(chosen):
        # A stretch shorter than the line that would stand for it is kept.
        if merged and start <= merged[-1][1] + gap:
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([start, end])
    pieces: list[str] = []
    cursor = 0
    for start, end in merged:
        if start > cursor:
            pieces.append(GAP.format(n=start - cursor))
        pieces.append(body[start:end])
        cursor = end
    if cursor < len(body):
        pieces.append(GAP.format(n=len(body) - cursor))
    kept = sum(end - start for start, end in merged)
    return "".join(pieces), len(body) - kept


@dataclass
class Step:
    """One way to make a request smaller. `shrink` cuts and says whether it cut anything."""

    code: str
    shrink: Callable[[], bool | Awaitable[bool]]


async def _cut(step: Step) -> bool:
    outcome = step.shrink()
    return await outcome if inspect.isawaitable(outcome) else outcome


async def fit(result: dict[str, Any], limit: int, steps: list[Step]) -> list[str]:
    """Cut `result` through `steps` in order until it fits; the codes of what was cut.

    The codes are also kept in the request, under `left_out`, so the model is told too.
    """
    for step in steps:
        while size_of(result) > limit and await _cut(step):
            codes = result.setdefault("left_out", [])
            if step.code not in codes:
                codes.append(step.code)
        if size_of(result) <= limit:
            break
    return list(result.get("left_out", []))


# What each kind of cut leaves the owner to know, in the owner's words.
LEFT_OUT = {
    "meetings": "meetings further from the note's time",
    "people": "pages about people the note does not name",
    "tags": "the descriptions of your tags",
    "recording": "parts of the recording",
}


def keep_meetings(
    result: dict[str, Any], count: int, priority: Callable[[dict[str, Any]], Any]
) -> bool:
    """Keep the `count` meetings that matter most, in the order they came. A meeting that
    comes more than once (one per occurrence) counts once."""
    events = result.get("events", [])
    if len({event["event_id"] for event in events}) <= count:
        return False
    chosen: set[str] = set()
    best = []
    for i in sorted(range(len(events)), key=lambda i: (priority(events[i]), i)):
        if events[i]["event_id"] in chosen or len(chosen) < count:
            chosen.add(events[i]["event_id"])
            best.append(i)
    result["events"] = [events[i] for i in sorted(best)]
    people = {
        key
        for event in result["events"]
        for person in event["people"]
        for key in (person.get("contact_id"), person.get("source_contact_id"))
        if key
    }
    result["contact_corrections"] = {
        key: value for key, value in result.get("contact_corrections", {}).items() if key in people
    }
    return True


def keep_named_people(result: dict[str, Any], text: str, facts: int) -> bool:
    """Drop the pages about people the note does not name, and long fact lists on the rest."""
    pages = result.get("dossiers", [])
    kept = [
        {**page, "facts": page.get("facts", [])[:facts]} for page in pages if mentioned(page, text)
    ]
    if kept == pages:
        return False
    result["dossiers"] = kept
    return True


def drop_people(result: dict[str, Any]) -> bool:
    if not result.get("dossiers"):
        return False
    result["dossiers"] = []
    return True


def plain_tags(result: dict[str, Any]) -> bool:
    """Keep the tags and drop what each one means, and the spellings that stand for a tag."""
    meanings = {name: "" for name in result.get("tags", {})}
    if result.get("tags", {}) == meanings and not result.get("tag_aliases"):
        return False
    result["tags"], result["tag_aliases"] = meanings, {}
    return True


def drop_tags(result: dict[str, Any]) -> bool:
    if not result.get("tags") and not result.get("tag_aliases"):
        return False
    result["tags"], result["tag_aliases"] = {}, {}
    return True


def cut_body(result: dict[str, Any], full: str, limit: int, terms: Iterable[str]) -> bool:
    """Replace the note's text with its most useful parts, a little less on each call.

    Each call cuts by the overshoot, so the request ends just inside the limit. It gives up
    when less than MIN_BODY characters of the note would be left.
    """
    note = result["note"]
    overshoot = size_of(result) - limit
    if overshoot <= 0:
        return False
    room = len(note["body"]) - overshoot - overshoot // 8 - 1
    if room < MIN_BODY:
        # What is still more than the least worth reading is cut to that, once.
        if len(note["body"]) <= MIN_BODY:
            return False
        room = MIN_BODY
    text, left = condense_body(full, room, terms)
    if len(text) >= len(note["body"]):
        return False
    note["body"], note["body_left_out"] = text, left
    return True


def notice(left_out: list[str], size: int, limit: int) -> str:
    """Said to the owner when a note was read in part: what it came to and what they can do."""
    named = [LEFT_OUT[code] for code in left_out if code in LEFT_OUT]
    where = (
        "To have the whole note read, shorten it, or have whoever runs Coppermind raise the "
        "limit for this model (max_input_chars in Coppermind's saved configuration) if the "
        "model takes more, then ask for suggestions again."
    )
    if "note" in left_out:
        extra = f" Also left out: {', '.join(named)}." if named else ""
        return (
            f"This note and what goes with it come to {size:,} characters and the model reads "
            f"{limit:,} at once, so only the start of the note, its headings and the parts "
            f"that name people, dates and decisions were read.{extra} Suggestions may be "
            f"fewer than usual. {where}"
        )
    if not named:
        return ""
    return (
        f"This note and what goes with it come to {size:,} characters and the model reads "
        f"{limit:,} at once, so Coppermind left out {', '.join(named)}. The note itself was "
        f"read in full. {where}"
    )


def mentioned(dossier: dict[str, Any], text: str) -> bool:
    """Whether a note names the person or company a page is about."""
    folded = text.casefold()
    labels = [dossier.get("name", ""), *dossier.get("aliases", []), *dossier.get("emails", [])]
    stem = str(dossier.get("path", "")).removesuffix(".md")
    if stem and stem.casefold() in folded:
        return True
    return any(label and label.casefold() in folded for label in labels)
