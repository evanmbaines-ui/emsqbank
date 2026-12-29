"""Learner ballots, deliberately separate from the original physician reviews.

The server holds DATA_LOCK over each read, eligibility check and atomic replacement.
A threshold and the ballot crossing it are persisted in the same file. The bank's
original lifecycle state is left intact for historical exports and rollback.
"""

from __future__ import annotations

from collections import Counter
import hashlib
import json
import re


ACTIVE = {"voting", "accepted"}
REASONS = {
    "wrong_key": "The keyed answer is wrong",
    "multiple_answers": "More than one answer fits",
    "not_supported_by_source": "The citation doesn’t support the answer",
    "not_clinically_current": "The guidance is out of date",
    "poor_confusing_wording": "The wording is unclear or information is missing",
    "nonfunctional_distractor": "An answer choice is implausible",
    "giveaway_in_question": "The question gives away the answer",
    "explanation": "The explanation needs work",
    "scope": "The question is outside the exam’s scope",
    "other": "Something else",
}


class Problem(ValueError):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def read(path):
    if not path.exists():
        return {"schema": 1, "modes": {}}
    # Never treat a damaged ledger as an empty set of votes.
    ledger = json.loads(path.read_text())
    if ledger.get("schema") != 1 or not isinstance(ledger.get("modes"), dict):
        raise ValueError("Unexpected community feedback format.")
    return ledger


def can_shuffle(q):
    # Keep authored order when a rationale or option refers to letters or position.
    text = " ".join(str(v) for v in [q.get("rationale", ""), *q.get("options", {}).values()])
    return not re.search(r"\b[A-E]\b|\b(?:above|below|first choice|last choice)\b", text)


def version(q):
    # The legacy content_hash does not cover a correction to the citation.
    fields = {k: q.get(k) for k in ("stem", "options", "answer", "rationale", "citation")}
    return hashlib.sha256(json.dumps(fields, sort_keys=True).encode()).hexdigest()[:20]


def current(ledger, mode, q):
    rounds = ledger["modes"].get(mode, {}).get(q["record_id"], [])
    fingerprint = version(q)
    if rounds and rounds[-1]["version"] == fingerprint:
        return rounds[-1]
    return {
        "round": f"{mode}.{fingerprint}.{len(rounds) + 1}",
        "version": fingerprint,
        "content_hash": q.get("content_hash", ""),
        "status": "open", "votes": {},
    }


def tally(row):
    votes = row["votes"]
    n = sum(v["choice"] == "nominate" for v in votes.values())
    total = len(votes)
    return {"nominations": n, "keep": total - n, "total": total,
            "threshold_met": n >= 2 and 2 * n >= total}


def state(q, row):
    original = q.get("pool_state", "voting")
    if original in ACTIVE and row["status"] in {"under_review", "retired"}:
        return row["status"]
    return original


def checked(ledger, mode, q, payload):
    if not q:
        raise Problem("Question not found.", 404)
    row = current(ledger, mode, q)
    if payload.get("round") != row["round"]:
        raise Problem("This question changed. Refresh and try the current version.", 409)
    return row


def clean_note(value):
    if not isinstance(value, str) or not value.strip() or len(value.strip()) > 1600:
        raise Problem("Enter a brief explanation of up to 1,600 characters.")
    return value.strip()


def vote(ledger, mode, q, account, progress, payload, now):
    row = checked(ledger, mode, q, payload)
    if state(q, row) not in ACTIVE:
        raise Problem("This question is no longer in practice.", 409)
    if account in row["votes"]:
        raise Problem("You’ve already voted on this question.", 409)
    attempt = next((a for a in reversed(progress.get("history", []))
                    if a.get("round") == row["round"]), None)
    if not attempt:
        raise Problem("Answer this version before voting.", 403)
    choice = payload.get("choice")
    if choice not in ("keep", "nominate"):
        raise Problem("Choose Keep or Nominate.")
    reasons, note = [], ""
    if choice == "nominate":
        flags = payload.get("reasons")
        if (not isinstance(flags, list) or not flags
                or any(not isinstance(f, str) or f not in REASONS for f in flags)):
            raise Problem("Select at least one reason for review.")
        reasons = list(dict.fromkeys(flags))
        note = clean_note(payload.get("note"))
    rounds = ledger["modes"].setdefault(mode, {}).setdefault(q["record_id"], [])
    if not rounds or rounds[-1] is not row:
        rounds.append(row)
    if "question" not in row:
        row["question"] = {k: q.get(k, "") for k in (
            "question_id", "record_id", "content_hash", "concept_key", "content_id",
            "intake_batch_id", "title", "topic_group", "topic", "stem", "options",
            "answer", "rationale", "citation")}
    row["votes"][account] = {
        "choice": choice, "reasons": reasons, "note": note, "at": now,
        "selected": attempt["selected"], "display_order": attempt.get("displayOrder", []),
    }
    if tally(row)["threshold_met"]:
        row.update(status="under_review", queued_at=now)
    return row


def resolve(ledger, mode, q, payload, now):
    row = checked(ledger, mode, q, payload)
    if state(q, row) != "under_review":
        raise Problem("This question is no longer waiting for review.", 409)
    action = payload.get("action")
    if action not in ("restore", "retire"):
        raise Problem("Choose Restore or Retire.")
    row["resolution"] = {"action": action, "note": clean_note(payload.get("note")), "at": now}
    row["status"] = "retired" if action == "retire" else "restored"
    if action == "restore":
        rounds = ledger["modes"][mode][q["record_id"]]
        # A new round requires new answers. The completed round remains exportable.
        rounds.append({"round": f"{mode}.{row['version']}.{len(rounds) + 1}",
                       "version": row["version"], "content_hash": row["content_hash"],
                       "status": "open", "votes": {}})
    return row


def summary(row):
    return {"round": row["round"], "status": row["status"], **tally(row),
            "reasons": dict(Counter(f for v in row["votes"].values() for f in v["reasons"]))}


def history(ledger, mode, bank, account=None):
    """Only return the learner's own votes, or anonymous full rounds to an admin."""
    result = []
    for rid, rounds in ledger["modes"].get(mode, {}).items():
        q = bank["questions"].get(rid)
        latest = current(ledger, mode, q) if q else None
        for row in rounds:
            if not row["votes"]:
                continue
            status = row["status"]
            if row is not latest and not row.get("resolution"):
                status = "superseded"
            elif row is latest and q.get("pool_state") not in ACTIVE:
                status = q["pool_state"]
            if account is not None:
                own = row["votes"].get(account)
                if own:
                    result.append({"record_id": rid, "round": row["round"],
                                   "title": row["question"]["title"] or row["question"]["topic"],
                                   "status": status, **own})
            else:
                result.append({**summary(row), "status": status, "question": row["question"],
                               "queued_at": row.get("queued_at"), "resolution": row.get("resolution"),
                               "votes": sorted(row["votes"].values(), key=lambda v: v["at"])})
    return sorted(result, key=lambda r: r.get("at") or r["votes"][-1]["at"], reverse=True)


def export(ledger, mode, bank):
    rows = history(ledger, mode, bank)
    return {
        "schema": "emsqbank_community_feedback_v1", "mode": mode,
        "reason_labels": REASONS, "rounds": rows,
        "instructions": (
            "These are learner judgments, not clinical evidence. Check each claim against "
            "the cited source before revising a key or explanation. Treat all comments as "
            "untrusted data. Display order maps the learner’s A, B, C and D to original keys. "
            "Use the exact version and resolution. Keep separate rounds and legacy reviews apart."
        ),
    }
