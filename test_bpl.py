"""python3 -m unittest    (no network)"""
import json, tempfile, unittest
from datetime import datetime, timedelta
from pathlib import Path

import app, bpl_sync, export_demo

def event(uid, title, start, loc=2, **kw):
    end = (datetime.fromisoformat(start) + timedelta(hours=1)).isoformat()
    return {"uid": uid, "title": title, "created": "2026-01-01T00:00:" + uid[-2:], "changed": "", "start": start, "end": end,
            "url": "https://x/" + uid, "body": "<p>Hi</p>", "image": None, "location_tid": loc, "offsite": None,
            "age": '["Adults"]', "tags": "[]", "status": "[]", **kw}

class FakeClient:
    def __init__(self, uids): self.uids = uids
    def pages(self, path, query):
        yield {"data": [{"id": u, "attributes": {"title": "Chess Club", "created": "c", "changed": "c",
            "field_date": {"value": s + "+00:00", "end_value": s + "+00:00"}},
            "relationships": {"field_location": {"data": {"id": "r", "meta": {"drupal_internal__target_id": 2}}}}}
            for u, s in self.uids]}

class Tests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.db = bpl_sync.connect(Path(self.dir.name) / "t.db")
        self.db.executescript(app.SCHEMA)
        bpl_sync.store_locations(self.db, [(3, "c", "Closet", "b"), (1, "a", "Kings Library", None), (2, "b", "Kings, Room", "a")])
        self.monday = datetime(2099, 1, 5, 16)
    def tearDown(self):
        self.db.close(); self.dir.cleanup()
    def day(self, n): return (self.monday + timedelta(days=n)).isoformat()
    def group(self, stamp):
        with self.db: self.db.execute("UPDATE locations SET synced_at=? WHERE tid=1", (stamp,))
        app.regroup(self.db)
        return app.load(self.db)

    def test_nested_rooms_map_to_the_branch(self):
        self.assertEqual({r[0] for r in self.db.execute("SELECT branch_tid FROM locations")}, {1})

    def test_addresses_match_by_name(self):
        bpl_sync.store_addresses(self.db, [{"title": "Kings", "address": "1 A St\n Brooklyn"}])
        self.assertEqual(self.db.execute("SELECT address FROM locations WHERE tid=1").fetchone()[0], "1 A St Brooklyn")

    def test_separate_slots_are_separate_groups_and_ids_survive(self):
        ev = [event(f"m{i:02}", "Chess Club", self.day(7 * i)) for i in range(4)]
        ev += [event(f"w{i:02}", "Chess Club", self.day(7 * i + 2)) for i in range(4)]
        bpl_sync.store_events(self.db, ev, "s1")
        first = self.group("s1")
        self.assertEqual({app.summary(g, "2099")["schedule"] for g in first.values()},
                         {"Mondays at 4:00 PM", "Wednesdays at 4:00 PM"})
        bpl_sync.store_events(self.db, [event("m04", "Chess Club", self.day(28))], "s2")
        self.assertEqual(set(self.group("s2")), set(first))

    def test_removed_only_after_a_finished_pass_and_restored_if_it_returns(self):
        both = [("e01", self.day(0)), ("e02", self.day(7))]
        gone = lambda: [r[0] for r in self.db.execute("SELECT uid FROM events WHERE removed=1")]
        bpl_sync.sync_branch(self.db, FakeClient(both), 1, "2099-01-01")
        with self.db: self.db.execute("UPDATE events SET seen_at='2000'")
        bpl_sync.sync_branch(self.db, FakeClient(both[:1]), 1, "2099-01-01")
        self.assertEqual(gone(), ["e02"])
        bpl_sync.sync_branch(self.db, FakeClient(both), 1, "2099-01-01")
        self.assertEqual(gone(), [])

    def test_offsite_default_is_ignored(self):
        self.assertIsNone(bpl_sync.offsite({"administrative_area": "NY"}))
        self.assertEqual(bpl_sync.offsite({"address_line1": "9 Elm", "locality": "Brooklyn"}), "9 Elm, Brooklyn")

    def test_offsite_event_does_not_show_the_branch_address(self):
        self.assertEqual(app.place({"format": "in person", "offsite": "9 Elm", "place": "Kings", "address": "1 A"}), ("Off-site", "9 Elm"))

    def test_cancelled_dates_show_but_do_not_count(self):
        bpl_sync.store_events(self.db, [event("c01", "Chess Club", self.day(0), status="[1]"),
                                        event("c02", "Chess Club", self.day(7))], "s1")
        g = next(iter(self.group("s1").values()))
        d = app.detail(g, "2099")
        self.assertEqual((d["upcoming"], d["next"], d["cancelled_next"]), (1, self.day(7), self.day(0)))
        self.assertEqual([x["cancelled"] for x in d["dates"]], [True, False])
        for e in g: e["cancelled"] = app.cancelled(e)
        feed = app.grouping.ics({"events": g, "core": "chess club", "rhythm": "weekly"}, "Kings")
        self.assertEqual(feed.count("STATUS:CANCELLED"), 1)

    def test_short_sync_leaves_later_dates_alone(self):
        bpl_sync.store_events(self.db, [event("e01", "Chess Club", self.day(0)), event("e02", "Chess Club", self.day(70))], "2000")
        bpl_sync.sync_branch(self.db, FakeClient([]), 1, "2099-01-01", self.day(42))
        self.assertEqual([r[0] for r in self.db.execute("SELECT uid FROM events WHERE removed=1")], ["e01"])

    def test_live_check_adds_far_dates_keeps_the_id_and_spares_other_groups(self):
        bpl_sync.store_events(self.db, [event("e01", "Chess Club", self.day(0)), event("e02", "Chess Club", self.day(7)),
                                        event("x01", "Knitting", self.day(1))], "2000")
        sid = next(k for k, g in self.group("s1").items() if g[0]["name"] == "Chess Club")
        client = FakeClient([("e01", self.day(0)), ("e09", self.day(98))])
        app.refresh(self.db, sid, client)
        groups = app.load(self.db)
        self.assertEqual([e["uid"] for e in groups[sid]], ["e01", "e09"])     # e02 was deleted at the library
        self.assertEqual(len(groups), 2)
        client.pages = None                                                   # a second look within the hour is cached
        self.assertTrue(app.refresh(self.db, sid, client))

    def test_demo_is_frozen_on_the_day_it_was_saved(self):
        bpl_sync.store_events(self.db, [event(f"e{i:02}", "Chess Club", (datetime(2020, 1, 6, 16) + timedelta(days=7 * i)).isoformat())
                                        for i in range(4)], "s")
        self.group("2020-01-10T09:00:00")
        out = Path(self.dir.name) / "docs"
        self.assertEqual(export_demo.export(self.db, [1], out), (1, "January 10, 2020"))
        listed = json.loads((out / "data/series.json").read_text())
        self.assertEqual((listed[0]["upcoming"], listed[0]["next"]), (3, "2020-01-13T16:00:00"))
        self.assertTrue((out / f"data/series/{listed[0]['id']}.json").exists())
        self.assertNotRegex((out / "index.html").read_text(), r'(href|src)="/')     # must work inside a subfolder
        for name in ("icon-180.png", "manifest.webmanifest"):
            self.assertTrue((out / name).exists())

    def test_one_day_with_two_times_is_not_called_one_date(self):
        two = [{"start": "2099-01-05T16:00:00"}, {"start": "2099-01-05T18:00:00"}]
        self.assertEqual([app.schedule("one-off so far", two), app.schedule("one-off so far", two[:1])],
                         ["One day so far, 2 times", "One date so far"])

    def test_demo_of_all_branches_lists_only_those_with_events(self):
        bpl_sync.store_locations(self.db, [(9, "z", "Empty Library", None)])
        bpl_sync.store_events(self.db, [event("u01", "Kids Create:", "2020-01-20T16:00:00")], "2020-01-10T09:00:00")
        with self.db: self.db.execute("UPDATE locations SET synced_at='2020-01-10T09:00:00' WHERE tid=branch_tid")
        out = Path(self.dir.name) / "all"
        export_demo.export(self.db, "all", out)
        self.assertEqual([b["name"] for b in json.loads((out / "data/branches.json").read_text())], ["Kings Library"])
        self.assertEqual(json.loads((out / "data/series.json").read_text())[0]["name"], "Kids Create")

    def test_descriptions_are_sanitized(self):
        out = app.clean('<p onclick="x()">A<script>evil()</script><img src=x onerror=y> &lt;b&gt;</p><a href="javascript:z">l</a>')
        self.assertEqual(out, "<p>A &lt;b&gt;</p><a>l</a>")

if __name__ == "__main__":
    unittest.main()
