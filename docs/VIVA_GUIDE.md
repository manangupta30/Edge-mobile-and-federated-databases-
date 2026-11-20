# Viva Guide: Offline Attendance Sync

Every answer here matches the actual code. File and function names are given so you can open the code and point to them.

---

## Part A: 2-minute project explanation (say this first)

"Our project is an offline-first attendance system. There are two clients, A and B. Each has its own SQLite database, so a teacher can mark attendance with no internet. Every change is stored locally as *pending* (`synced = 0`). When the Flask server is reachable, the client sends its pending changes to `POST /sync`. If two clients changed the same student's attendance for the same day, the server uses **Last-Write-Wins**: the change with the later UTC timestamp is kept. The server then sends back the final records, and the client saves them and marks them synced. We demonstrate three scenarios: no conflict, a conflict where 10:05 beats 10:00, and an older update arriving late, which must not overwrite the newer one."

---

## Part B: How the code works (technical explanation)

**Why three SQLite databases?**
Each client must work independently and offline, so each needs its own local storage (`client_A.db`, `client_B.db`). The server keeps the official ("canonical") copy in `server.db`. All three use the same schema from `db.py`, which keeps the code simple.

**Why Flask?**
The project only needs a small HTTP JSON API (`/health`, `/sync`). Flask does that in one short file (`server.py`) with no extra setup.

**How does offline attendance work?**
`client.mark_attendance()` only opens the local SQLite file. It never touches the network. It writes the row with a new `update_id` (UUID), the current UTC time in `modified_at`, and `synced = 0`.

**How are local updates stored?**
In the same `attendance` table. `synced = 0` means pending and `synced = 1` means the server has acknowledged it. `client.get_pending()` is simply `SELECT ... WHERE synced = 0`.

**How does HTTP synchronization work?**
`client.sync()`:
1. Reads the pending rows.
2. Sends `{"client_id": "A", "updates": [...]}` with `requests.post(..., timeout=5)`.
3. If the reply is `ok`, saves every record from `records` with `synced = 1`, in one transaction.

**How are conflicts detected?**
In `sync_logic.apply_update()`, the server looks up the stored row with the same `(student_id, att_date)`. If such a row exists and it is a different version (a different `update_id`), the two updates conflict.

**How does LWW pick the winner?**
`sync_logic.decide_winner(existing, incoming)`:
- No stored row → `"incoming"` (accept it).
- Same `update_id` → `"duplicate"` (already have it).
- Otherwise it compares `(modified_at, client_id, update_id)`. The larger tuple wins: first the later time; on an exact tie, client `B` beats `A`; then `update_id`.

**How does the server update its database?**
If the result is `"incoming"`, `db.save_record()` runs `INSERT OR REPLACE`. The primary key `(student_id, att_date)` makes this *replace* the old row instead of adding a second one. The whole batch runs inside `with conn:`, which is one transaction.

**How do clients receive the final records?**
The `/sync` reply contains `records`, which is every row in `server.db`. The client overwrites its local rows with them. So a client also receives changes made by the *other* client.

**How are duplicate updates prevented?**
In two ways:
1. The primary key `(student_id, att_date)` means there can only ever be one row per student per day.
2. `update_id` is `UNIQUE`, and `decide_winner` returns `"duplicate"` when the same update arrives again, so nothing changes.

**What happens when synchronization fails?**
- If the server is down or times out, `requests` raises an exception. `sync()` catches it and returns "server unavailable … kept as pending". Local data is untouched.
- If the server replies 400/500, local data is also untouched. Pending rows are only marked synced *after* a successful reply.
- On the server, invalid data is rejected before any write, and a database error rolls back the transaction.

**Limitation of client clocks**
LWW believes each client's clock. If B's clock is 10 minutes fast, B's changes win even when they were made earlier. Using UTC removes time-zone confusion but not clock drift. In real systems you would sync clocks (NTP) or use server/logical timestamps. This was left out to keep the project simple, as the assignment asked.

---

## Part C: Viva questions and answers

**Basic**

1. **What is an offline-first application?**
   An app that saves data locally first and works without a network. It syncs with a server later, when one is available.

2. **What is Last-Write-Wins?**
   A conflict rule: when two versions of the same record exist, keep the one with the latest timestamp and discard the other.

3. **Why SQLite instead of MySQL on the clients?**
   SQLite is a single file with no server process. It is perfect for a local, offline device and still supports transactions and constraints.

4. **What does the primary key of the attendance table consist of, and why?**
   `(student_id, att_date)`. A student has exactly one attendance status per day, and the key makes a second row for the same day impossible.

5. **What is `update_id`?**
   A UUID generated for each change in `mark_attendance()`. It identifies one specific version, so the server can recognize the same update sent twice.

6. **What does `synced = 0` mean?**
   The change is pending: it hasn't been acknowledged by the server yet. It becomes 1 only after a successful sync.

7. **Which endpoints does the server have?**
   `GET /health` (is the server up?) and `POST /sync` (send updates, get back results and canonical records).

8. **Why POST and not GET for `/sync`?**
   It sends data in the request body and can change the server's database. GET is meant for reading only.

9. **How do you run the project?**
   Three terminals: `python server.py`, `python client.py A`, `python client.py B`. The automated demo is `python demo_scenarios.py`, and the tests are `python -m unittest discover -v tests`.

10. **Why are timestamps stored in UTC?**
    So every client uses the same reference time zone. 10:00 in India and 10:00 in London would otherwise be different moments.

**Understanding the sync logic**

11. **Walk me through Scenario 2.**
    A marks 101 Present at 10:00 and B marks 101 Absent at 10:05, both offline.
    - A syncs: no stored row, so it is accepted.
    - B syncs: a stored row exists with a different `update_id`, so there is a conflict. `decide_winner` compares 10:05 with 10:00, and B wins. The row is replaced.
    - A syncs again and receives Absent.

    Final: Absent everywhere.

12. **In Scenario 3 the newer update arrives first. Why doesn't the older one overwrite it?**
    The server compares timestamps, not arrival order. When A's 11:00 update arrives, the stored row is 11:30, so `decide_winner` returns `"existing"` and nothing is written.

13. **What if both timestamps are exactly equal?**
    The tie is broken by `client_id`, then `update_id`: the larger string wins. So `B` beats `A` every time, whatever the arrival order. The test `test_equal_timestamp_tie_break_is_deterministic` checks this.

14. **Why is a deterministic tie-break important?**
    Without it, the winner could depend on which request happened to arrive first. Different runs could then give different final data.

15. **How can you compare timestamps as strings?**
    They all use the same fixed-width format, `YYYY-MM-DDTHH:MM:SS.ffffffZ`, so alphabetical order equals time order. The server still parses each timestamp with `strptime` to reject badly formatted ones.

16. **What happens if a client syncs the same data twice?**
    After a successful sync nothing is pending, so it sends 0 updates and just receives the records. If the same update is re-sent anyway (say a reply was lost), its `update_id` matches, the outcome is `"duplicate"`, and nothing changes.

17. **The server crashes or is off during sync. Can data be lost?**
    No. `sync()` catches the connection error, and pending rows are only marked synced after a successful reply. They are sent again on the next sync.

18. **What if the server receives one invalid update in a batch of five?**
    The server validates the whole batch before writing anything. It returns 400 and saves none of the five, so the server is never left half-updated. The client keeps all five as pending.

19. **What is a transaction and where do you use one?**
    A group of database operations that either all succeed or all roll back. We use one (`with conn:`) on the server for applying a sync batch, and on the client for saving the returned records.

20. **The losing client already sent its update. Why is it marked synced if it lost?**
    The server *did* process it: it compared it and rejected it as older. The client then overwrites its local row with the winning version from the server, so it now holds the correct data and nothing is left to send.

21. **How does Client A learn about Client B's changes?**
    Every successful `/sync` reply contains all canonical records from `server.db`, and the client saves them. A sync with zero pending updates therefore still pulls the other client's changes.

22. **What is the biggest weakness of LWW here?**
    It trusts client clocks. A device whose clock is ahead will always win. Also, the losing edit is discarded, not merged or kept in a history.

23. **How would you improve the clock problem without making it complex?**
    Keep device clocks synced with NTP. Or have the server assign the timestamp when it receives an update (this changes the meaning to "last to *arrive*"). Or record a server-side history so a teacher can review conflicts.

24. **What does `INSERT OR REPLACE` do, and why is it safe here?**
    If a row with the same primary key exists, SQLite deletes it and inserts the new one. We only call it after LWW has decided the incoming update wins. We also reject an `update_id` that is already used for a different record, so it can never delete an unrelated row.

25. **How did you test the project?**
    16 `unittest` tests run against a real Flask server on a background thread with temporary databases. They cover offline marking, conflicts, ties, out-of-order delivery, repeats, duplicates, server down and invalid data. `demo_scenarios.py` checks the three scenarios by reading the real databases. We also replaced LWW with "always overwrite" to confirm that the tests fail.

---

## Part D: Things to have open during the viva
- `sync_logic.py` → `decide_winner()` (the entire LWW rule in about 10 lines)
- `db.py` → the `SCHEMA` string (primary key, `UNIQUE update_id`, `CHECK status`)
- `client.py` → `sync()` (where pending rows are kept on failure)
- `demo_output.txt` (proof of all three scenarios)
