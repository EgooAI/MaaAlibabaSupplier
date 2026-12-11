"""Pure local-source matching, never a delivery confirmation or a send retry.

Persist baseline as a JSON object before the send action::

    {"origin": snapshot["origin"], "ids": [m["id"] for m in snapshot["messages"]],
     "checked_at": snapshot["checked_at"], "sent_at": time.time()}

Only a valid snapshot may become a baseline. sent_at is the immutable send-phase
start time; if absent, record.created_at is the conservative fallback. Never use
updated_at, which changes during verification/recovery. Source timestamps allow
five seconds of clock skew before baseline.checked_at, and at most 120 seconds
after send start. Late ingestion is allowed within that occurrence-time window.

Callers must pass all possible sends in the scope, including unknown tasks for
late reconciliation and observed tasks for claims (not a paginated UI listing).
Persist observed through the store's atomic transition/unique message claim.
Missing/invalid baselines remain unknown and must not be automatically retried.
GUI authorization belongs to the sending service.

Comparison uses the immutable content_format. Text uses the client's literal-text
storage representations; HTML must retain its original markup. Line endings and
boundary whitespace are normalized, but internal spacing, case and HTML tags stay
significant. Candidates and competing tasks use the same comparison. Evidence
retains the unmodified source text and message ID.
"""

from __future__ import annotations

import math
from collections.abc import Iterable

from backend.app.shared.crm.identities import canonical_ali_id, sender_matches
from backend.app.shared.message_content import content_matches


def _timestamp(value: object) -> bool:
    return type(value) in (int, float) and math.isfinite(value) and value >= 0


def baseline_for_record(record: dict) -> dict | None:
    baseline = record.get("baseline")
    if not isinstance(baseline, dict):
        return None
    origin, ids = baseline.get("origin"), baseline.get("ids")
    sent_at = baseline.get("sent_at", record.get("created_at"))
    if (not isinstance(origin, dict)
            or any(not isinstance(origin.get(key), str) or not origin[key]
                   for key in ("seller", "data_dir", "source_path"))
            or origin["seller"] != record.get("seller") or origin["data_dir"] != record.get("data_dir")
            or not isinstance(ids, list) or any(not isinstance(mid, str) or not mid for mid in ids)
            or not _timestamp(baseline.get("checked_at"))
            or not _timestamp(sent_at)):
        return None
    return {**baseline, "sent_at": sent_at}


def _cid_key(cid: str) -> str:
    """Canonical ``a-b`` conversation key, ignoring instance profile suffixes."""
    main = cid.split("#", 1)[0]
    return "-".join(canonical_ali_id(part) for part in main.split("-"))


def _text_key(value: object) -> str:
    """Applies the submission whitespace rule without changing stored evidence."""
    return value.strip() if isinstance(value, str) else ""


def content_evidence(record: dict, message: dict) -> bool:
    """Matches file metadata or exact decoded pixels, never dimensions alone."""
    if record.get("message_kind", "text") == "text":
        return message.get("type") == 0 and content_matches(record.get("content"), record.get("content_format", "text"), message.get("text"))
    expected, actual = record.get("image"), message.get("image")
    if message.get("type") != 7 or not isinstance(expected, dict) or not isinstance(actual, dict):
        return False
    if any(type(expected.get(key)) is not int or expected[key] <= 0 or actual.get(key) != expected[key] for key in ("width", "height")):
        return False
    return bool(
        expected.get("md5") and actual.get("md5") == expected["md5"] and actual.get("bytes") == expected.get("bytes")
        or expected.get("pixel_sha256") and actual.get("pixel_sha256") == expected["pixel_sha256"]
    )


def _same_image_pixels(first: dict, second: dict) -> bool:
    left, right = first.get("image"), second.get("image")
    return (first.get("message_kind") == second.get("message_kind") == "image"
            and isinstance(left, dict) and isinstance(right, dict) and bool(left.get("pixel_sha256"))
            and all(left.get(key) == right.get(key) for key in ("width", "height", "pixel_sha256")))


def candidate_messages(record: dict, baseline: dict, messages: list[dict], *, match_content=True) -> list[dict]:
    old_ids = set(baseline["ids"])
    seller, contact = record.get("seller"), record.get("contact_ali_id")
    cids = {
        f"{canonical_ali_id(seller)}-{canonical_ali_id(contact)}",
        f"{canonical_ali_id(contact)}-{canonical_ali_id(seller)}",
    }
    sent_at = baseline["sent_at"]
    return [message for message in messages if (
        isinstance(message, dict) and isinstance(message.get("id"), str) and message["id"]
        and message["id"] not in old_ids
        and sender_matches(message.get("sender_id"), seller)
        and type(message.get("type")) is int and message["type"] == (7 if record.get("message_kind") == "image" else 0)
        and (not match_content or content_evidence(record, message))
        and message.get("is_system") is False and message.get("is_auto_reply") is False
        and message.get("extension_valid") is True
        and isinstance(message.get("cid"), str) and _cid_key(message["cid"]) in cids
        and _timestamp(message.get("created_at"))
        and baseline["checked_at"] - 5 <= message["created_at"] <= sent_at + 120
    )]


def match_outbox(record: dict, snapshot: dict, other_records: Iterable[dict]) -> dict:
    """Return {status, reason, evidence, matched_message_id?} without side effects.

    Status is verifying, observed, or unknown. Stable origin, not process epoch,
    scopes local evidence after restart. An unknown task never becomes verifying.
    """
    result = {"status": "unknown", "reason": "baseline_invalid", "evidence": {}}
    baseline = baseline_for_record(record)
    if baseline is None:
        return result
    if (record.get("action") != "send" or record.get("may_have_sent") is not True
            or record.get("status") not in ("running", "verifying", "unknown")
            or not (isinstance(record.get("image"), dict) if record.get("message_kind") == "image" else _text_key(record.get("content")))
            or not isinstance(record.get("contact_ali_id"), str) or not record["contact_ali_id"]):
        result["reason"] = "task_not_verifiable"
        return result
    sent_at = baseline["sent_at"]
    checked_at = snapshot.get("checked_at")
    waiting = "unknown" if record["status"] == "unknown" else "verifying"
    if _timestamp(checked_at) and checked_at > sent_at + 120:
        waiting = "unknown"
    if snapshot.get("valid") is not True:
        result.update(status=waiting, reason="snapshot_invalid")
        return result
    if (snapshot.get("origin") != baseline["origin"] or not _timestamp(checked_at)
            or checked_at < baseline["checked_at"] or not isinstance(snapshot.get("messages"), list)):
        result["reason"] = "snapshot_scope_or_time_mismatch"
        return result
    candidates = candidate_messages(record, baseline, snapshot["messages"])
    result["evidence"] = {
        "kind": "local_source_message", "origin": dict(snapshot["origin"]),
        "source_revision": snapshot.get("source_revision"), "checked_at": checked_at,
        "baseline_checked_at": baseline["checked_at"], "sent_at": sent_at,
        "candidate_ids": [message["id"] for message in candidates],
    }
    if not candidates:
        result.update(status=waiting, reason="message_not_observed")
        return result
    if len(candidates) != 1:
        result["reason"] = "multiple_candidate_messages"
        return result
    candidate = candidates[0]
    for other in other_records:
        if (other.get("id") == record.get("id")
                or other.get("seller") != record["seller"] or other.get("data_dir") != record["data_dir"]):
            continue
        if other.get("matched_message_id") == candidate["id"]:
            result["reason"] = "message_already_claimed"
            return result
        if (other.get("action") != "send" or other.get("may_have_sent") is not True
                or not (content_evidence(other, candidate) or _same_image_pixels(other, record))
                or other.get("contact_ali_id") != record["contact_ali_id"]):
            continue
        other_baseline = baseline_for_record(other)
        # A possible send with missing evidence cannot be excluded as the cause.
        if other_baseline is None or (other_baseline["origin"] == baseline["origin"]
                                      and candidate_messages(other, other_baseline, [candidate], match_content=False)):
            result["reason"] = "ambiguous_send_attempts"
            return result
    result.update(status="observed", reason="local_message_observed", matched_message_id=candidate["id"])
    result["evidence"]["message"] = {key: value for key, value in candidate.items() if not key.startswith("_")}
    return result
