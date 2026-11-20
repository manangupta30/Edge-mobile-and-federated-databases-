# Offline Attendance Sync (Group 15)

Two clients mark attendance **offline**, each in its own SQLite database. When the Flask server is reachable they **synchronize**, and the server resolves conflicts with **Last-Write-Wins (LWW)**. After syncing, the server, Client A and Client B all hold the same attendance data.

```
 Client A (client_A.db) ──┐                 ┌── Client B (client_B.db)
   works offline           │  HTTP POST /sync │   works offline
                           ▼                 ▼
                    Flask server (server.db)
                    LWW: newest modified_at wins
```

## Folder structure

```
offline-attendance-sync/
├── db.py                 SQLite schema, connection, timestamp helpers (shared by all 3 programs)
├── sync_logic.py         decide_winner() = LWW, validate_update(), apply_update()
├── server.py             Flask server: GET /health, POST /sync
├── client.py             CLI client (run as A or B) + sync() function
├── demo_scenarios.py     Runs and verifies the 3 required scenarios automatically
├── demo_output.txt       Real output of demo_scenarios.py (verified run)
├── crdt.py               CRDT layer: HLC timestamps + peer-to-peer state merge (no server)
├── benchmark.py          RQ3 experiment: correctness, delay, clock skew, flaky link
├── results/              CSVs, graphs (PNG) and the output of benchmark.py
├── tests/test_sync.py    16 server-sync tests (unittest)
├── tests/test_crdt.py    4 CRDT tests (HLC, order-free merge, dropped messages)
├── requirements.txt      flask, requests
└── docs/
    ├── PROJECT_REPORT.md
    └── VIVA_GUIDE.md
```

The `.db` files are created automatically on first run.

## Installation (Windows PowerShell)

Requires Python 3.10 or newer.

```powershell
cd offline-attendance-sync
python -m venv venv
.\venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
```

(On macOS/Linux, activate with `source venv/bin/activate`.)

## Running: three terminals

Open three terminals in the project folder (activate the venv in each).

| Terminal | Command | Database |
|---|---|---|
| 1 | `python server.py` | `server.db` |
| 2 | `python client.py A` | `client_A.db` |
| 3 | `python client.py B` | `client_B.db` |

Client menu:

```
1. View Students
2. Mark / Modify Attendance     (saved locally, marked PENDING)
3. View Attendance              (shows PENDING / synced for each row)
4. Synchronize with Server
5. Exit
```

Optional: `python server.py 5055` uses another port, and `python client.py A http://127.0.0.1:5055` points a client at it.

## Automated demo of the 3 scenarios

```powershell
python demo_scenarios.py
```

The demo uses fresh databases in `demo_data/`, starts the real Flask server in a background thread and syncs through real HTTP calls. It prints every database before and after, then **PASS/FAIL** checks that read the actual tables. Exit code 0 means all three passed. A verified run is saved in `demo_output.txt`.

## CRDT sync layer (assignment G15)

`crdt.py` lets the two SQLite clients sync **directly with each other**, with no server (client menu option 6).

- The attendance table is a state-based CRDT: a map from `(student_id, att_date)` to a **Last-Writer-Wins register**. `merge()` keeps the version with the largest `(modified_at, client_id, update_id)`. That order is total, so merge is commutative, associative and idempotent: replicas converge whatever the order, duplication or loss of messages.
- `modified_at` is a **Hybrid Logical Clock**: a new edit gets `max(wall clock, newest timestamp seen + 1 µs)`. An edit made after seeing a peer's edit therefore always wins, even if this device's clock is behind. The format is unchanged, so the Flask server still works.
- `sync_peers()` runs one anti-entropy round: each side sends its full state as JSON and merges what it receives.

### Running the experiment (RQ3)

```powershell
python benchmark.py
```

It takes about 3–4 minutes with fixed seed 15. It writes `results/*.csv`, `results/*.png` and prints a summary (a saved run is in `results/benchmark_output.txt`):

| Experiment | Result (Windows laptop, Python 3.14) |
|---|---|
| E1 correctness: 200 random trials, up to 30 offline edits per client, 0–60 % message loss | 200/200 converged to the expected state |
| E2 delay: one sync round with 10 / 100 / 1000 / 5000 rows per replica | 26 / 40 / 75 / 233 ms; 1.8 MB at 5000 rows (full state) |
| E3 clock skew: client B's clock 1 / 5 / 60 s behind | plain wall-clock LWW loses the newer edit in 12 / 100 / 100 % of trials; HLC 0 % |
| E4 flaky link: 25 / 50 / 75 / 90 % message loss | 1.5 / 2.7 / 5.2 / 13.7 mean rounds to converge |

Timings change from machine to machine; the correctness numbers do not.

## Tests

```powershell
python -m unittest discover -v tests
```

The 16 tests cover:

- offline marking and persistence
- non-conflicting updates
- conflicts
- equal-timestamp tie-break
- out-of-order arrival
- repeated sync
- duplicate updates
- server unavailable
- invalid data (all-or-nothing)
- server rejection keeping updates pending

## Manual demo with three terminals (for the viva)

Use the same date for every step, e.g. `2026-11-20`.

**Scenario 1: non-conflicting**
1. Keep the server **stopped**. In A, mark 101 **P**. In B, mark 102 **A**. Both rows show `PENDING`. This proves offline work.
2. In A choose 4 (sync). It shows **FAILED: server unavailable … kept as pending**.
3. Start the server in Terminal 1. Sync A, sync B, then sync A again. View attendance in A and B: both rows appear in both.

**Scenario 2: conflict**
1. In A, mark 103 **P**. A minute later, in B, mark 103 **A** (B's timestamp is later).
2. Sync A, then sync B. B prints `CONFLICT … is newer -> WINS`.
3. Sync A again. A now shows 103 **Absent by B**.

**Scenario 3: out-of-order and repeated**
1. In A, mark 104 **A**. A little later, in B, mark 104 **P** (newer).
2. Sync **B first**, then A. A prints `CONFLICT … LOST to Present by B`, and the server terminal prints `REJECTED (older)`.
3. Sync both clients several more times. Nothing changes and no extra rows appear.

The demo script uses fixed timestamps (10:00 vs 10:05) to match the assignment. The manual CLI uses the real clock.

## Design decisions and assumptions

| Decision | Reason |
|---|---|
| Same schema in all 3 databases | Simple to explain; the same row format travels over HTTP |
| Primary key `(student_id, att_date)` | One logical record per student per day, so duplicate rows are impossible |
| Pending = row with `synced = 0` | No extra queue table needed. A pending row is only marked synced after the server acknowledges it |
| `update_id` (UUID) per change | Detects the same update being sent twice ("duplicate") |
| Timestamps in UTC, fixed format `YYYY-MM-DDTHH:MM:SS.ffffffZ` | The time zone is always the same, and string order equals time order |
| LWW tie-break: `(modified_at, client_id, update_id)` | With equal timestamps the larger client_id wins (B > A), so the winner is always the same |
| Whole batch validated before any write, applied in one transaction | An invalid or failed sync changes nothing, so no half-applied state |
| Server returns all records after a sync | Simple pull of other clients' changes. Fine for a class-sized dataset (a "since" filter would scale better) |
| Students are pre-seeded (101–105) in every DB, not synced | The assignment is about attendance sync, not student management |
| Attendance date is chosen by the user (defaults to today) | The date is part of the record's identity |

## Limitations

- **Client clocks:** LWW trusts each client's clock. If a client's clock runs ahead, its updates win even when they were made earlier. UTC removes time-zone problems but not clock drift. The usual fix (NTP time sync, or server-assigned/logical clocks) is out of scope by design.
- **LWW discards the losing edit.** That's acceptable for attendance, where only the final status matters, but the loser is not kept in a history.
- No login or authentication, and the server listens on `127.0.0.1` only. This is a local demo.
- The server returns all records on every sync (fine for small data).
- Flask's built-in development server is used. It is not meant for production.
