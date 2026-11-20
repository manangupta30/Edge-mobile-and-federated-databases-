"""RQ3 experiment: sync correctness and delay between two SQLite clients (CRDT layer).

    python benchmark.py            (about 3-4 minutes; writes results/*.csv and results/*.png)

E1 Correctness  random offline edits + lossy link; do replicas converge to the right state?
E2 Delay/size   sync time and bytes vs number of rows per replica
E3 Clock skew   causally-later edit lost? plain wall-clock LWW vs HLC
E4 Flaky link   anti-entropy rounds needed to converge vs message-loss rate
"""
import csv
import os
import random
import shutil
import statistics
import tempfile
import time
import uuid
from datetime import datetime, timedelta, timezone

from crdt import fingerprint, hlc_now, sync_peers
from db import STUDENTS, TIMESTAMP_FORMAT, connect, init_db, save_record

SEED = 15
OUT = "results"
STUDENT_IDS = [s[0] for s in STUDENTS]
T0 = datetime(2026, 11, 20, 10, 0, tzinfo=timezone.utc)


def stamp(dt):
    return dt.strftime(TIMESTAMP_FORMAT)


def fresh_pair(tmp):
    paths = os.path.join(tmp, "A.db"), os.path.join(tmp, "B.db")
    for p in paths:
        if os.path.exists(p):
            os.remove(p)
        init_db(p)
    return paths


def edit(db, client, sid, day, status, wall):
    """Local offline edit stamped with the HLC (wall = this device's clock reading)."""
    conn = connect(db)
    try:
        with conn:
            save_record(conn, {"student_id": sid, "att_date": day, "status": status,
                               "client_id": client, "update_id": str(uuid.uuid4()),
                               "modified_at": hlc_now(conn, stamp(wall))}, synced=0)
    finally:
        conn.close()


def converge(a, b, loss, rng, max_rounds=200):
    """Anti-entropy rounds over a link that drops each message with probability loss."""
    for rounds in range(1, max_rounds + 1):
        sync_peers(a, b, rng.random() >= loss, rng.random() >= loss)
        if fingerprint(a) == fingerprint(b):
            return rounds
    return None


def oracle(*dbs):
    """Expected merged state: per key, the max (modified_at, client_id, update_id) version."""
    best = {}
    for db in dbs:
        for r in fingerprint(db):
            key = (r["student_id"], r["att_date"])
            if key not in best or (r["modified_at"], r["client_id"], r["update_id"]) > \
                    (best[key]["modified_at"], best[key]["client_id"], best[key]["update_id"]):
                best[key] = r
    return sorted(best.values(), key=lambda r: (r["att_date"], r["student_id"]))


def e1_correctness(tmp, rng, trials=200):
    ok = 0
    for _ in range(trials):
        a, b = fresh_pair(tmp)
        for db, client in ((a, "A"), (b, "B")):
            for _ in range(rng.randint(1, 30)):
                # few keys and coarse clocks -> many conflicts and exact timestamp ties
                edit(db, client, rng.choice(STUDENT_IDS), f"2026-11-{rng.randint(18, 20)}",
                     rng.choice(["Present", "Absent"]), T0 + timedelta(seconds=rng.randint(0, 5)))
        expected = oracle(a, b)
        rounds = converge(a, b, loss=rng.choice([0, 0.3, 0.6]), rng=rng)
        ok += rounds is not None and fingerprint(a) == fingerprint(b) == expected
    return [{"trials": trials, "converged_and_correct": ok, "pct": 100 * ok / trials}]


def e2_delay(tmp, rng, sizes=(10, 100, 1000, 5000), reps=5):
    rows = []
    for n in sizes:
        a, b = fresh_pair(tmp)
        for db, client in ((a, "A"), (b, "B")):
            conn = connect(db)
            with conn:
                for i in range(n):
                    # B's keys are shifted by n/2, so half the rows overlap (conflicts)
                    k = i + (n // 2 if client == "B" else 0)
                    save_record(conn, {"student_id": STUDENT_IDS[k % 5],
                                       "att_date": stamp(T0 + timedelta(days=k // 5))[:10],
                                       "status": rng.choice(["Present", "Absent"]),
                                       "client_id": client, "update_id": str(uuid.uuid4()),
                                       "modified_at": stamp(T0 + timedelta(microseconds=rng.randint(0, 10**9)))},
                                synced=0)
            conn.close()
        first, again, nbytes = [], [], 0
        for _ in range(reps):
            ca, cb = a + ".run", b + ".run"
            shutil.copy(a, ca)
            shutil.copy(b, cb)
            t = time.perf_counter()
            nbytes = sync_peers(ca, cb)["bytes"]
            first.append((time.perf_counter() - t) * 1000)
            t = time.perf_counter()
            sync_peers(ca, cb)  # nothing new: measures the cost of an idle round
            again.append((time.perf_counter() - t) * 1000)
            assert fingerprint(ca) == fingerprint(cb) == oracle(a, b)
        rows.append({"rows_per_replica": n, "first_sync_ms": round(statistics.median(first), 2),
                     "idle_sync_ms": round(statistics.median(again), 2), "bytes": nbytes})
    return rows


def e3_skew(tmp, rng, skews=(0, 1, 5, 60, 600), trials=50):
    rows = []
    for skew in skews:
        lost = {"wall_clock_lww": 0, "hlc": 0}
        for _ in range(trials):
            gap = rng.uniform(0.01, 5)  # B edits this many real seconds after seeing A's edit
            for mode in lost:
                a, b = fresh_pair(tmp)
                edit(a, "A", 101, "2026-11-20", "Present", T0)
                sync_peers(a, b)
                b_wall = T0 + timedelta(seconds=gap - skew)  # B's clock runs skew s behind
                if mode == "hlc":
                    edit(b, "B", 101, "2026-11-20", "Absent", b_wall)
                else:
                    conn = connect(b)
                    with conn:
                        save_record(conn, {"student_id": 101, "att_date": "2026-11-20",
                                           "status": "Absent", "client_id": "B",
                                           "update_id": str(uuid.uuid4()),
                                           "modified_at": stamp(b_wall)}, synced=0)
                    conn.close()
                sync_peers(a, b)
                lost[mode] += fingerprint(a)[0]["status"] != "Absent"
        rows.append({"skew_s": skew, "trials": trials,
                     "lost_pct_wall_clock_lww": 100 * lost["wall_clock_lww"] / trials,
                     "lost_pct_hlc": 100 * lost["hlc"] / trials})
    return rows


def e4_flaky(tmp, rng, losses=(0, 0.25, 0.5, 0.75, 0.9), trials=50):
    rows = []
    for loss in losses:
        rounds = []
        for _ in range(trials):
            a, b = fresh_pair(tmp)
            for db, client in ((a, "A"), (b, "B")):
                for _ in range(10):
                    edit(db, client, rng.choice(STUDENT_IDS), "2026-11-20",
                         rng.choice(["Present", "Absent"]), T0 + timedelta(seconds=rng.random()))
            rounds.append(converge(a, b, loss, rng))
        rows.append({"loss_rate": loss, "mean_rounds": round(statistics.mean(rounds), 2),
                     "p95_rounds": sorted(rounds)[int(0.95 * len(rounds)) - 1],
                     "max_rounds": max(rounds)})
    return rows


def save(name, rows):
    with open(os.path.join(OUT, f"{name}.csv"), "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=rows[0].keys())
        w.writeheader()
        w.writerows(rows)
    print(f"\n== {name} ==")
    for r in rows:
        print("  " + ", ".join(f"{k}={v}" for k, v in r.items()))


def plot(e2, e3, e4):
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
    except ImportError:
        print("matplotlib not installed: skipping graphs")
        return
    fig, ax = plt.subplots(figsize=(4.5, 3.2))
    ax.loglog([r["rows_per_replica"] for r in e2], [r["first_sync_ms"] for r in e2], "o-", label="first sync")
    ax.loglog([r["rows_per_replica"] for r in e2], [r["idle_sync_ms"] for r in e2], "s--", label="idle round")
    ax.set(xlabel="Rows per replica", ylabel="Sync time (ms)", title="Sync delay vs replica size")
    ax.legend(); fig.tight_layout(); fig.savefig(os.path.join(OUT, "e2_delay.png"), dpi=200)

    fig, ax = plt.subplots(figsize=(4.5, 3.2))
    x = range(len(e3))
    ax.bar([i - 0.2 for i in x], [r["lost_pct_wall_clock_lww"] for r in e3], 0.4, label="wall-clock LWW")
    ax.bar([i + 0.2 for i in x], [r["lost_pct_hlc"] for r in e3], 0.4, label="HLC (ours)")
    ax.set_xticks(list(x), [str(r["skew_s"]) for r in e3])
    ax.set(xlabel="Clock skew of client B (s)", ylabel="Causally-later edit lost (%)", title="Effect of clock skew")
    ax.legend(); fig.tight_layout(); fig.savefig(os.path.join(OUT, "e3_skew.png"), dpi=200)

    fig, ax = plt.subplots(figsize=(4.5, 3.2))
    ax.plot([r["loss_rate"] for r in e4], [r["mean_rounds"] for r in e4], "o-", label="mean")
    ax.plot([r["loss_rate"] for r in e4], [r["p95_rounds"] for r in e4], "s--", label="95th pct")
    ax.set(xlabel="Message loss rate", ylabel="Rounds to converge", title="Convergence on a flaky link")
    ax.legend(); fig.tight_layout(); fig.savefig(os.path.join(OUT, "e4_flaky.png"), dpi=200)


if __name__ == "__main__":
    os.makedirs(OUT, exist_ok=True)
    rng = random.Random(SEED)
    with tempfile.TemporaryDirectory() as tmp:
        e1 = e1_correctness(tmp, rng)
        e2 = e2_delay(tmp, rng)
        e3 = e3_skew(tmp, rng)
        e4 = e4_flaky(tmp, rng)
    for name, rows in (("e1_correctness", e1), ("e2_delay", e2), ("e3_skew", e3), ("e4_flaky", e4)):
        save(name, rows)
    plot(e2, e3, e4)
