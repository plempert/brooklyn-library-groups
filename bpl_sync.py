#!/usr/bin/env python3
"""Copy BPL's locations and events into SQLite, one branch at a time.

  python3 bpl_sync.py                      every branch, next 6 weeks (an hour or more)
  python3 bpl_sync.py --list               show each branch's ID
  python3 bpl_sync.py --branches 10130     just Sheepshead Bay
  python3 bpl_sync.py --weeks 0            every future date, not just 6 weeks
  python3 bpl_sync.py --stale-hours 20     skip branches synced in the last 20 hours

A branch's first sync also collects the last 45 days, which grouping needs to spot
monthly series. After that only current dates are fetched.

robots.txt asks for 30 seconds between requests, so requests are never sent
faster than that and never in parallel. Each finished branch is usable straight
away, and an interrupted run can be resumed with --stale-hours.
Python 3.9+, standard library only.
"""
import argparse, html, json, re, sqlite3, time, urllib.parse, urllib.request
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

SITE = "https://www.bklynlibrary.org"
DB = Path(__file__).with_name("bpl.db")
NY = ZoneInfo("America/New_York")
DELAY = 30

SCHEMA = """
CREATE TABLE IF NOT EXISTS locations (
  tid INTEGER PRIMARY KEY, uuid TEXT UNIQUE, name TEXT, parent_uuid TEXT,
  branch_tid INTEGER, address TEXT, synced_at TEXT);
CREATE TABLE IF NOT EXISTS events (
  uid TEXT PRIMARY KEY, title TEXT, created TEXT, changed TEXT, start TEXT, end TEXT,
  url TEXT, body TEXT, image TEXT, location_tid INTEGER, offsite TEXT, age TEXT, tags TEXT,
  status TEXT, removed INTEGER DEFAULT 0, seen_at TEXT, series_id TEXT);
CREATE INDEX IF NOT EXISTS events_location ON events(location_tid);
CREATE INDEX IF NOT EXISTS events_series ON events(series_id);
"""

def connect(path=DB):
    db = sqlite3.connect(path, timeout=30)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA journal_mode=WAL")
    db.executescript(SCHEMA)
    return db

class Client:
    def __init__(self, contact=None, delay=DELAY, tries=4, timeout=60):
        self.delay, self.tries, self.timeout = delay, tries, timeout
        self.agent = "bpl-series/0.2 " + (f"({contact})" if contact else "(personal prototype)")
        self.last = None

    def get(self, url):
        for attempt in range(self.tries):
            if self.last is not None:
                time.sleep(max(0, self.delay - (time.monotonic() - self.last)))
            try:
                req = urllib.request.Request(url, headers={"User-Agent": self.agent})
                with urllib.request.urlopen(req, timeout=self.timeout) as r:
                    return json.load(r)
            except OSError as e:
                code = getattr(e, "code", None)
                if attempt == self.tries - 1 or (code and code < 500 and code != 429):
                    raise
                print(f"  retrying after {e}", flush=True)
                time.sleep(DELAY * 2 ** attempt)
            finally:
                self.last = time.monotonic()

    def pages(self, path, query):
        url = f"{SITE}/jsonapi/{path}?{urllib.parse.urlencode(query)}"
        while url:
            doc = self.get(url)
            yield doc
            url = doc.get("links", {}).get("next", {}).get("href")

# ---------- locations ----------
def sync_locations(db, client):
    rows = []
    for doc in client.pages("taxonomy_term/location", [
            ("page[limit]", 50), ("sort", "drupal_internal__tid"),
            ("fields[taxonomy_term--location]", "drupal_internal__tid,name,parent")]):
        for d in doc["data"]:
            parents = d["relationships"]["parent"]["data"]
            parent = parents[0]["id"] if parents else "virtual"
            rows.append((d["attributes"]["drupal_internal__tid"], d["id"],
                         d["attributes"]["name"].strip(), None if parent == "virtual" else parent))
    store_locations(db, rows)
    store_addresses(db, client.get(SITE + "/api/locations/v1/map"))

def store_addresses(db, places):
    """The events API has no street addresses, so match BPL's branch map by name."""
    key = lambda n: re.sub(r"[^a-z]", "", n.casefold().replace("library", ""))
    known = {key(p["title"]): p for p in places}
    known["greenpoint"] = known.get("greenpointandenvironmentaleducationcenter") or known.get("greenpoint")
    with db:
        for b in db.execute("SELECT tid, name FROM locations WHERE tid=branch_tid").fetchall():
            p = known.get(key(b["name"]))
            if p:
                db.execute("UPDATE locations SET address=? WHERE tid=?",
                           (re.sub(r"\s+", " ", html.unescape(p["address"])).strip(), b["tid"]))

def store_locations(db, rows):
    """A room's branch is its topmost ancestor. Rooms can be nested several deep."""
    by_uuid = {r[1]: r for r in rows}
    def top(r):
        seen = set()
        while r[3] in by_uuid and r[1] not in seen:
            seen.add(r[1]); r = by_uuid[r[3]]
        return r[0]
    with db:
        db.executemany("""INSERT INTO locations(tid, uuid, name, parent_uuid, branch_tid) VALUES (?,?,?,?,?)
            ON CONFLICT(tid) DO UPDATE SET uuid=excluded.uuid, name=excluded.name,
            parent_uuid=excluded.parent_uuid, branch_tid=excluded.branch_tid""",
            [r + (top(r),) for r in rows])

# ---------- events ----------
FIELDS = ("title,created,changed,field_date,path,body,metatag,field_location,field_age,"
          "field_tags,field_status,field_event_offsite_address")

def listed(rel):
    data = (rel or {}).get("data")
    return data if isinstance(data, list) else [data] if data else []

def offsite(v):
    if isinstance(v, dict):
        if not v.get("address_line1"):
            return None                       # staff left the form's default state, "NY"
        v = ", ".join(v[k] for k in ("organization", "address_line1", "address_line2", "locality",
                                     "administrative_area", "postal_code", "value") if v.get(k))
    return html.unescape(re.sub(r"<[^>]+>", " ", v)).strip() if v else None

def parse(doc):
    names = {i["id"]: i["attributes"]["name"].strip() for i in doc.get("included", [])}
    out = []
    for d in doc["data"]:
        a, r = d["attributes"], d.get("relationships", {})
        if not a.get("field_date"):
            continue
        meta = {m["attributes"].get("property"): m["attributes"].get("content")
                for m in a.get("metatag") or [] if m.get("tag") == "meta"}
        loc = listed(r.get("field_location"))
        out.append({
            "uid": d["id"], "title": html.unescape(a["title"]).strip(),
            "created": a["created"], "changed": a["changed"],
            # Brooklyn wall-clock time mislabelled +00:00: drop the false offset.
            "start": a["field_date"]["value"][:19], "end": a["field_date"]["end_value"][:19],
            "url": SITE + ((a.get("path") or {}).get("alias") or ""),
            "body": (a.get("body") or {}).get("processed"), "image": meta.get("og:image"),
            "location_tid": loc[0]["meta"]["drupal_internal__target_id"] if loc else None,
            "offsite": offsite(a.get("field_event_offsite_address")),
            "age": json.dumps([names[x["id"]] for x in listed(r.get("field_age")) if x["id"] in names]),
            "tags": json.dumps([names[x["id"]] for x in listed(r.get("field_tags")) if x["id"] in names]),
            "status": json.dumps(a.get("field_status"))})
    return out

def store_events(db, events, seen_at):
    if not events:
        return
    cols = list(events[0])
    with db:
        db.executemany(f"""INSERT INTO events({','.join(cols)}, removed, seen_at)
            VALUES ({','.join(':' + c for c in cols)}, 0, :seen_at)
            ON CONFLICT(uid) DO UPDATE SET {','.join(f'{c}=excluded.{c}' for c in cols if c != 'uid')},
            removed=0, seen_at=excluded.seen_at""", [{**e, "seen_at": seen_at} for e in events])

def event_query(tids, since, until=None, title=None):
    """Events at these locations, soonest first. BPL compares dates as Brooklyn wall-clock."""
    q = []
    def where(key, path, op, *values):
        q.append((f"filter[{key}][condition][path]", path))
        q.append((f"filter[{key}][condition][operator]", op))
        q.extend((f"filter[{key}][condition][value]" + ("[]" if op == "IN" else ""), v) for v in values)
    where("place", "field_location.meta.drupal_internal__target_id", "IN", *tids)
    where("from", "field_date.value", ">=", since)
    if until: where("to", "field_date.value", "<", until)
    if title: where("title", "title", "CONTAINS", title)
    return q + [("sort", "field_date.value,drupal_internal__nid"), ("page[limit]", 50),
                ("include", "field_age,field_tags"), ("fields[node--event]", FIELDS),
                ("fields[taxonomy_term--tags]", "name"), ("fields[taxonomy_term--target_audience_age]", "name")]

def branch_tids(db, branch):
    return [r[0] for r in db.execute("SELECT tid FROM locations WHERE branch_tid=?", (branch,))]

def mark_removed(db, tids, started, until=None, title=""):
    """Only call after a finished pass, and only for the dates and titles it covered.
    Past events stay as history."""
    db.execute(f"""UPDATE events SET removed=1 WHERE start>=? AND start<? AND seen_at<?
        AND instr(lower(title), lower(?)) AND location_tid IN ({','.join('?' * len(tids))})""",
        [started, until or "9999", started, title, *tids])

def sync_branch(db, client, branch, since, until=None):
    started = datetime.now(NY).replace(tzinfo=None).isoformat(timespec="seconds")
    tids, n = branch_tids(db, branch), 0
    for doc in client.pages("node/event", event_query(tids, since, until)):
        events = parse(doc)
        store_events(db, events, started)
        n += len(events)
    with db:
        mark_removed(db, tids, started, until)
        db.execute("UPDATE locations SET synced_at=? WHERE tid=?", (started, branch))
    return n

def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--branches", help="comma-separated branch IDs to sync, in order")
    p.add_argument("--list", action="store_true", help="show branch IDs and stop")
    p.add_argument("--since", help="earliest event date (default: today, or 45 days ago on a branch's first sync)")
    p.add_argument("--weeks", type=int, default=6, help="how far ahead to fetch, 0 for no limit (default: 6)")
    p.add_argument("--stale-hours", type=float, default=0)
    p.add_argument("--contact", help="email to include in the User-Agent, so BPL can reach you")
    a = p.parse_args()
    now = datetime.now(NY).replace(tzinfo=None)
    until = (now + timedelta(weeks=a.weeks)).date().isoformat() + "T00:00:00" if a.weeks else None
    db, client = connect(), Client(a.contact)
    if not db.execute("SELECT 1 FROM locations").fetchone() or not (a.branches or a.list):
        print("Fetching the list of branches, about 3 minutes", flush=True)
        sync_locations(db, client)
    branches = db.execute("SELECT * FROM locations WHERE tid=branch_tid ORDER BY name").fetchall()
    if a.list:
        for b in branches:
            print(b["tid"], b["name"])
        return
    if a.branches:
        want = [int(x) for x in a.branches.split(",")]
        branches = sorted((b for b in branches if b["tid"] in want), key=lambda b: want.index(b["tid"]))
    cutoff = (now - timedelta(hours=a.stale_hours)).isoformat()
    for i, b in enumerate(branches, 1):
        if a.stale_hours and (b["synced_at"] or "") > cutoff:
            continue
        since = (a.since or (now - timedelta(days=0 if b["synced_at"] else 45)).date().isoformat()) + "T00:00:00"
        print(f"[{i}/{len(branches)}] {b['name']}: {sync_branch(db, client, b['tid'], since, until)} events", flush=True)

if __name__ == "__main__":
    main()
