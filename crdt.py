"""CRDT sync layer: peer-to-peer merge of two SQLite replicas, no server needed.

The attendance table is a state-based CRDT (CvRDT): a map from
(student_id, att_date) to a Last-Writer-Wins register. merge() keeps, per key,
the version with the largest (modified_at, client_id, update_id). That order is
total, so merge is commutative, associative and idempotent, and any two replicas
that have seen the same versions hold the same table, whatever the order or
number of syncs.

modified_at is a Hybrid Logical Clock (HLC) encoded in the existing UTC format:
a new edit gets max(wall clock, newest timestamp this replica has seen + 1 us).
So an edit made after seeing another edit always sorts after it, even when this
device's wall clock is behind (plain wall-clock LWW gets this wrong).
"""
import json
from datetime import datetime, timedelta, timezone

from db import TIMESTAMP_FORMAT, connect, get_all_attendance, get_record, now_utc, save_record
from sync_logic import decide_winner

TICK = timedelta(microseconds=1)


def hlc_now(conn, wall=None):
    """Next HLC timestamp for a local edit. wall overrides the clock (skew tests)."""
    wall = wall or now_utc()
    newest = conn.execute("SELECT MAX(modified_at) FROM attendance").fetchone()[0]
    if newest is None or wall > newest:
        return wall
    nxt = datetime.strptime(newest, TIMESTAMP_FORMAT).replace(tzinfo=timezone.utc) + TICK
    return nxt.strftime(TIMESTAMP_FORMAT)


def merge(conn, rows):
    """Merge remote rows into this replica (one transaction). Returns rows changed."""
    changed = 0
    with conn:
        conn.execute("BEGIN")  # without it every read is its own tiny transaction (slow when nothing changes)
        for row in rows:
            if decide_winner(get_record(conn, row["student_id"], row["att_date"]), row) == "incoming":
                # synced=1: the replica that created this version still owns pushing it to a server
                save_record(conn, row, synced=1)
                changed += 1
    return changed


def export_state(db_path):
    """Full replica state as the JSON bytes a device would send over the network."""
    conn = connect(db_path)
    try:
        rows = get_all_attendance(conn)
    finally:
        conn.close()
    return json.dumps([{k: r[k] for k in r if k != "synced"} for r in rows]).encode()


def receive(db_path, payload):
    conn = connect(db_path)
    try:
        return merge(conn, json.loads(payload))
    finally:
        conn.close()


def sync_peers(db_a, db_b, deliver_a_to_b=True, deliver_b_to_a=True):
    """One anti-entropy round: each side sends its full state to the other.

    The deliver_* flags let callers simulate a dropped message on a flaky link.
    shortcut: sends full state every round; switch to deltas (rows newer than
    the peer's last-seen HLC) if replicas grow past a few thousand rows.
    """
    msg_a, msg_b = export_state(db_a), export_state(db_b)
    changed_b = receive(db_b, msg_a) if deliver_a_to_b else 0
    changed_a = receive(db_a, msg_b) if deliver_b_to_a else 0
    return {"bytes": len(msg_a) * deliver_a_to_b + len(msg_b) * deliver_b_to_a,
            "changed_a": changed_a, "changed_b": changed_b}


def fingerprint(db_path):
    """Replica contents without the local synced flag, for convergence checks."""
    return json.loads(export_state(db_path))
