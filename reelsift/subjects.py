"""Subjects: one short word for what a file is FOR, chosen from a list, so a library groups instead of scattering.

Why a list. Letting a vision model invent a subject per file was measured on a real library (in the tool this module
is ported from): 206 named clips came back with 112 different subjects. Almost half described the SHOT
(`talking-head`, `person-sitting-couch`) rather than what the footage was for, and many were fragments of each other
(`car` / `car-driving` / `car-parked`). With no two subjects agreeing there was nothing to group, so nothing filed.

So the model is offered the list in its prompt, and whatever it answers is SNAPPED onto the list here: a prompt is
a request, this is the rule. A close spelling or a shared distinctive word lands on the listed subject
("lawn mowing" -> lawn-care); anything else becomes "other", which is visible and easy to correct, instead of a
guess that files into the wrong place unnoticed.

Pure functions: no database, no settings. `[describe] subjects` in the settings replaces the standing list.
"""
from __future__ import annotations

import math
import re
from collections import Counter

# Words that describe what is ON SCREEN rather than what the footage is FOR (all seen in real AI answers).
SHOT_WORDS = {
    "talking", "head", "talkinghead", "person", "people", "man", "woman", "boy", "girl", "child", "young", "adult",
    "guy", "lady", "sitting", "standing", "walking", "holding", "wearing", "couch", "sofa", "chair", "indoor",
    "indoors", "outdoor", "outdoors", "closeup", "close", "wide", "shot", "angle", "footage", "clip", "video",
    "scene", "misc", "generic", "unknown", "untitled", "various", "random", "stuff", "thing", "things",
}

# Too generic to tell one shoot from another when they stand alone.
WEAK_ALONE = {"vlog", "b-roll", "broll", "clip", "video", "footage", "misc"}

# One word must be a prefix of the other (the shorter at least four letters) and the rest an ordinary inflection:
# enough for mow/mowing and curler/curlers, short of a stemmer that would match car/cargo or plan/plant.
INFLECTIONS = ("s", "es", "ing", "ed", "er", "ers", "ings", "d", "ly")

THRESHOLD = 0.7

# What a machine may choose from. Each names what the footage is FOR, never what is in frame; no two share a word
# or score above 0.5 on `similarity`, so a near miss has exactly one place to go. "other" is always there.
STANDING = (
    # life
    "family", "friends", "home", "holidays", "birthday", "wedding", "events", "church", "school",
    "travel", "camping", "driving", "nature", "animals", "food", "sports", "fitness", "health", "music",
    "gaming", "shopping", "crafts",
    # work and projects
    "lawn-care", "snow-clearing", "landscaping", "construction", "renovation", "cleaning", "mechanics",
    "farming", "business",
    # a picture of a screen or a page rather than of the world
    "screen-recording", "social-media", "documents",
    "other",
)


def tokens(text) -> list[str]:
    lowered = re.sub(r"[_\s]+", "-", str(text or "").lower())
    return [t for t in re.split(r"[^a-z0-9]+", lowered) if t]


def normalise(text) -> str:
    """The stored form: lower case, hyphenated, trimmed. The same as a name slug, so the two compare equal."""
    return "-".join(tokens(text))


def allowed(listed=None) -> list[str]:
    """The standing list, or your own from the settings. Blank entries are dropped; "other" is always included."""
    out = []
    for one in (normalise(x) for x in (listed or STANDING)):
        if one and one not in out:
            out.append(one)
    if not out:
        out = list(STANDING)
    if "other" not in out:
        out.append("other")
    return out


def same_word(a: str, b: str) -> bool:
    if a == b:
        return True
    short, long = (a, b) if len(a) <= len(b) else (b, a)
    if len(short) < 4 or not long.startswith(short):
        return False
    rest = long[len(short):]
    if len(rest) > 1 and rest[0] == short[-1]:   # a doubled consonant before the suffix: mop -> mopping
        rest = rest[1:]
    return rest in INFLECTIONS


def similarity(a, b) -> float:
    """0..1, by shared words (containment, weighted) rather than edit distance: `car-parked` and `car-driving-down`
    are far apart as strings and obviously one subject. A single generic word is never enough on its own."""
    A, B = set(tokens(a)), set(tokens(b))
    if not A or not B:
        return 0.0
    shared = sum(1 for w in A if any(same_word(w, x) for x in B))
    if not shared:
        return 0.0
    smaller = A if len(A) <= len(B) else B
    if shared == 1 and len(smaller) == 1 and all(w in WEAK_ALONE or w in SHOT_WORDS for w in smaller):
        return 0.0
    containment = shared / min(len(A), len(B))
    jaccard = shared / (len(A) + len(B) - shared)
    return containment * 0.7 + jaccard * 0.3


def snap(proposed, listed=None) -> str:
    """Put an answer onto the list, whatever it actually said."""
    names = allowed(listed)
    want = normalise(proposed)
    if not want:
        return "other"
    if want in names:
        return want
    near, best = "", 0.0
    for one in names:
        s = similarity(want, one)
        if s > best:
            near, best = one, s
    if best >= THRESHOLD:
        return near
    # One DISTINCTIVE word in common is enough ("lawn mowing" -> lawn-care). Shot words never carry a match: that
    # would launder "people-interaction" into whichever subject mentions people - wrong and invisible.
    mine = [w for w in tokens(want) if w not in SHOT_WORDS and w not in WEAK_ALONE and len(w) > 2]
    for one in names:
        if one != "other" and any(same_word(w, t) for w in mine for t in tokens(one)):
            return one
    return "other"


def classify(text) -> dict:
    """Does this name describe the SHOT rather than the JOB? Says which words are the problem."""
    words = tokens(text)
    if not words:
        return {"shot_like": False, "weak": False, "why": ""}
    hits = [w for w in words if w in SHOT_WORDS]
    shot_like = len(hits) >= math.ceil(len(words) / 2)
    weak = len(words) == 1 and words[0] in WEAK_ALONE
    why = ""
    if hits:
        why = f"{', '.join(hits)} describe{'s' if len(hits) == 1 else ''} what is on screen, not what it is for"
    elif weak:
        why = "too general to tell two shoots apart"
    return {"shot_like": shot_like, "weak": weak, "why": why}


def shoot_of(job: dict) -> tuple:
    """A shoot: the same capture day and the same source folder."""
    import os
    return (job.get("day") or "", os.path.dirname(str(job.get("path") or "")).lower())


def per_shoot(jobs: list[dict]) -> dict:
    """{shoot: subject}: the most common subject among a shoot's files, ignoring "other" unless nothing else was
    found. Ties go to the subject seen first. Files the model has not described yet do not vote."""
    votes: dict[tuple, Counter] = {}
    order: dict[tuple, list] = {}
    for j in jobs:
        s = normalise((j.get("info") or {}).get("subject"))
        if not s:
            continue
        k = shoot_of(j)
        votes.setdefault(k, Counter())[s] += 1
        order.setdefault(k, [])
        if s not in order[k]:
            order[k].append(s)
    out = {}
    for k, c in votes.items():
        real = {s: n for s, n in c.items() if s != "other"} or dict(c)
        top = max(real.values())
        out[k] = next(s for s in order[k] if real.get(s) == top)
    return out


def in_use(subjects) -> list[dict]:
    """Rows for `reelsift subjects`: each subject in use, how many files carry it, and whether it reads as a shot."""
    c = Counter(normalise(s) for s in subjects if normalise(s))
    return [dict(subject=s, files=n, **classify(s)) for s, n in c.most_common()]
