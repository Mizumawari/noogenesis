"""Offline controls for evidence-triggered revisits and retrospective matching."""
from __future__ import annotations

import hashlib
import json


def digest(data):
    return hashlib.sha256(json.dumps(data, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def revisit(records, questions, prior):
    """Only active questions supplied again can return. No invisible polling."""
    old = {} if prior is None else prior
    if not isinstance(old, dict) or len(old) > 512:
        raise ValueError("invalid checkpoint")
    state, eligible, signals = {}, [], {}
    for q in questions:
        # Renaming a source or record is not a new observation.
        key = digest([q.id, sorted(q.tags)])
        before = old.get(key, [])
        if not isinstance(before, list) or any(not isinstance(v, str) for v in before):
            raise ValueError("invalid evidence history")
        related = {digest(sorted(r.tags)): r.id for r in records if r.tags & q.tags}
        seen = set(before) | related.keys()
        if len(seen) > 1024:
            raise ValueError("review checkpoint capacity before continuing")
        state[key] = sorted(seen)
        delta = sorted(related[k] for k in related.keys() - set(before))
        if key not in old or delta:
            eligible.append(q)
            signals[q.id] = dict(reason="new_question" if key not in old else "new_evidence",
                                 records=delta[:8], count=len(delta))
    if sum(map(len, state.values())) > 6000:
        raise ValueError("checkpoint full; review the input cohort")
    return eligible, state, signals


def dream_matches(random_offers, pairs, questions, records, block, cap):
    """Same random draw, two possible uses. Do not feed the match back into sampling."""
    selected = {}
    blind = {}
    for key in sorted(random_offers):
        if len(selected) >= cap:
            break
        offer = random_offers[key]
        tags = set(pairs[key])
        # A third memory can bridge the pair to an otherwise unrelated question.
        bridges = [r for r in records if r.id not in offer["records"] and r.tags & tags]
        def link(q):
            direct = len(tags & q.tags)
            via = [r.id for r in bridges if (q.tags - tags) & r.tags]
            return (direct, bool(via)), via[:1]
        matches = [(link(q), q.id) for q in questions]
        (strength, via), best = max(matches, key=lambda m: (m[0][0], digest([key, m[1]])))
        if not any(strength):
            selected[key] = {"status": "unmatched"}
            continue
        if best == offer["question"]:
            selected[key] = {"status": "same_question"}
            continue
        ids = {}
        for mode, question in (("scheduled", offer["question"]), ("retrospective", best)):
            ident = digest([block, "application", key, question])
            ids[mode] = ident
            blind[ident] = dict(id=ident, tags=pairs[key], question=question)
        selected[key] = dict(status="paired", bridge=via, **ids)
    return selected, [blind[k] for k in sorted(blind)]


def compare_applications(trials, labels):
    counts = dict(unmatched=0, same_question=0, pending=0, both=0, neither=0,
                  retrospective_only=0, scheduled_only=0)
    for trial in trials.values():
        if trial["status"] != "paired":
            counts[trial["status"]] += 1
            continue
        a, b = (labels.get(trial[k]) for k in ("scheduled", "retrospective"))
        if a is None or b is None:
            counts["pending"] += 1
            continue
        if a["useful"] == b["useful"]:
            counts["both" if a["useful"] else "neither"] += 1
        else:
            counts["scheduled_only" if a["useful"] else "retrospective_only"] += 1
    return counts
