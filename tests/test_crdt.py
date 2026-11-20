"""CRDT layer tests: python -m unittest discover -v tests"""
import itertools
import os
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from client import mark_attendance  # noqa: E402
from crdt import fingerprint, hlc_now, merge, sync_peers  # noqa: E402
from db import connect, init_db  # noqa: E402

DAY = "2026-11-20"


def ts(hh_mm):
    return f"{DAY}T{hh_mm}:00.000000Z"


class CRDTTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.a, self.b = (os.path.join(self.tmp, n) for n in ("A.db", "B.db"))
        init_db(self.a)
        init_db(self.b)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_hlc_never_goes_back_even_if_wall_clock_does(self):
        mark_attendance(self.a, "A", 101, DAY, "Present", modified_at=ts("10:00"))
        conn = connect(self.a)
        self.assertEqual(hlc_now(conn, wall=ts("09:00")), f"{DAY}T10:00:00.000001Z")
        self.assertEqual(hlc_now(conn, wall=ts("11:00")), ts("11:00"))
        conn.close()

    def test_edit_after_seeing_peer_wins_despite_slow_clock(self):
        mark_attendance(self.a, "A", 101, DAY, "Present", modified_at=ts("10:00"))
        sync_peers(self.a, self.b)
        conn = connect(self.b)
        later = hlc_now(conn, wall=ts("09:55"))  # B's clock is 5 min behind
        conn.close()
        mark_attendance(self.b, "B", 101, DAY, "Absent", modified_at=later)
        sync_peers(self.a, self.b)
        self.assertEqual(fingerprint(self.a)[0]["status"], "Absent")
        self.assertEqual(fingerprint(self.a), fingerprint(self.b))

    def test_merge_is_commutative_idempotent_and_order_free(self):
        versions = []
        for i, (db, cid, t, st) in enumerate([(self.a, "A", "10:00", "Present"),
                                              (self.b, "B", "10:05", "Absent"),
                                              (self.a, "A", "10:05", "Present")]):  # tie with B
            init_db(db)
            versions.append(mark_attendance(db, cid, 101, DAY, st, modified_at=ts(t)))
        results = set()
        for order in itertools.permutations(versions):
            path = os.path.join(self.tmp, "r.db")
            if os.path.exists(path):
                os.remove(path)
            init_db(path)
            conn = connect(path)
            merge(conn, list(order) + list(order))  # every version delivered twice
            conn.close()
            results.add(str(fingerprint(path)))
        self.assertEqual(len(results), 1)
        self.assertIn("'client_id': 'B'", results.pop())  # tie at 10:05 -> larger client_id wins

    def test_dropped_message_converges_on_next_round(self):
        mark_attendance(self.a, "A", 101, DAY, "Present")
        mark_attendance(self.b, "B", 102, DAY, "Absent")
        sync_peers(self.a, self.b, deliver_a_to_b=False)
        self.assertNotEqual(fingerprint(self.a), fingerprint(self.b))
        sync_peers(self.a, self.b)
        self.assertEqual(len(fingerprint(self.a)), 2)
        self.assertEqual(fingerprint(self.a), fingerprint(self.b))


if __name__ == "__main__":
    unittest.main()
