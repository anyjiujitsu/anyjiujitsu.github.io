"""Durable private PROD publication receipts, written only after a verified commit.

The public website is checked by the authenticated intake Worker. Receipts
record publisher decisions, never claim that a Git commit alone is live.
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from . import inspect_inbox as reader
from .publish_inbox import row_digest

IDENTITY_FIELDS = ("EVENT", "FOR", "WHERE", "CITY", "STATE", "DATE")
KEY = re.compile(r"approved/v2/([a-f0-9]{64})\.json")
REASON = re.compile(r"[a-z][a-z0-9_]{0,95}")


def receipt_key(delivery_id):
    if not reader.HASH.fullmatch(delivery_id):
        raise ValueError("Invalid PROD delivery ID")
    return f"status/v2/{delivery_id}.json"


def row_identity(row):
    return [row[f] for f in IDENTITY_FIELDS]


def build_receipt(key, record, report, committed, csv_rows, gyms):
    """Associate each delivery with its own candidates, not only global IDs."""
    match = KEY.fullmatch(key)
    if not match or report.get("mode") != "publish":
        raise ValueError("Not a PROD publication")
    if (report.get("csv_staged") or report.get("ledger_staged")) and not report.get("git_push_performed"):
        raise ValueError("Git commit not confirmed")
    delivery_id = match[1]
    decisions = {d["candidate_sha256"]: d for d in report["decisions"]}
    rows = {}
    for row in csv_rows:
        rows.setdefault(row_digest(row), row_identity(row))
    today = datetime.fromisoformat(report["as_of"]).date()
    candidates = {}
    for event in reader.validate_batch(record, key, "approved"):
        cid = reader.digest(event["candidate_id"])
        decision = decisions[cid]
        if decision["status"] == "held":
            reasons = decision["reasons"]
            if not reasons or any(not REASON.fullmatch(r) for r in reasons):
                raise ValueError("Invalid held reason")
            candidates[cid] = {"state": "held", "reasons": reasons}
            continue
        if decision["status"] not in {"ready_to_append", "duplicate", "previously_processed"}:
            raise ValueError("Unexpected decision")
        entry = committed["entries"][cid]
        # A corrected version can share a candidate ID with an older delivery.
        # Verify the occurrence of this particular delivery against its ledger
        # entry; a row for the corrected version is not evidence for the old one.
        own_row, _, _ = reader.normalize(event, gyms, today)
        occurrence, _ = reader.occurrence_metadata(event)
        if (own_row is None or row_digest(own_row) != entry["row_sha256"]
                or occurrence != entry["source_occurrence_sha256"]):
            candidates[cid] = {"state": "held", "reasons": ["delivery_version_differs_from_processed_event"]}
            continue
        identity = rows.get(entry["row_sha256"])
        if identity is None:
            # The ledger prevents resurrecting manually removed rows. Never
            # tell Muse that a row is live just because its old hash is known.
            candidates[cid] = {"state": "held", "reasons": ["processed_row_missing_from_csv"]}
            continue
        candidates[cid] = {
            "state": "committed" if decision["status"] == "ready_to_append" else "already_committed",
            "row": identity,
            "reasons": [],
        }
    return {"schema": 1, "environment": "prod", "delivery_id": delivery_id,
            "recorded_at": datetime.now(timezone.utc).isoformat(), "candidates": candidates}


def store_receipt(client, receipt):
    """Create once. Retry after archival failure must not downgrade outcomes."""
    from .retire_inbox import get_bytes, error_code
    key = receipt_key(receipt["delivery_id"])
    data = json.dumps(receipt, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    if len(data) > reader.MAX_OBJECT_BYTES:
        raise ValueError("Receipt too large")
    created = True
    try:
        client.put_object(Bucket=reader.BUCKET, Key=key, Body=data,
                          ContentType="application/json", IfNoneMatch="*")
    except Exception as exc:
        if error_code(exc) not in {"412", "PreconditionFailed", "ConditionalRequestConflict", "409"}:
            raise
        created = False
    existing = get_bytes(client, key)
    if created:
        if existing != data:
            raise ValueError("Receipt write failed verification")
    else:
        if existing is None:
            raise ValueError("Receipt missing after conditional conflict")
        previous = json.loads(existing)
        if (previous.get("schema") != 1 or previous.get("environment") != "prod"
                or previous.get("delivery_id") != receipt["delivery_id"]
                or set(previous.get("candidates", {})) != set(receipt["candidates"])):
            raise ValueError("Existing publication receipt does not match delivery")
        # Preserve valid past decisions. A changed delivery gets a new key.
        for item in previous["candidates"].values():
            if item.get("state") not in {"held", "committed", "already_committed"}:
                raise ValueError("Invalid existing receipt")
    return created
