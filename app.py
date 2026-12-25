#!/usr/bin/env python3
"""Browse BPL event series as groups.   python3 app.py   ->  http://127.0.0.1:8000

Reads bpl.db, which bpl_sync.py fills. A branch is regrouped whenever it has been
synced since it was last grouped. Opening a group also asks BPL for its latest
dates. Python 3.9+, standard library only.
"""
import argparse, json, re, threading
from collections import Counter
from datetime import datetime, timedelta
from html import escape
from html.parser import HTMLParser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import bpl_series as grouping
from bpl_sync import NY, Client, branch_tids, connect, event_query, mark_removed, parse, store_events

WEB = Path(__file__).with_name("web")
STATIC = {"/app.js": "text/javascript", "/style.css": "text/css", "/icon.svg": "image/svg+xml",
          "/icon-180.png": "image/png", "/icon-192.png": "image/png", "/icon-512.png": "image/png",
          "/manifest.webmanifest": "application/manifest+json"}
LOCK, LIVE = threading.Lock(), threading.Lock()
WEEKDAYS = ["Mondays", "Tuesdays", "Wednesdays", "Thursdays", "Fridays", "Saturdays", "Sundays"]

SCHEMA = """
CREATE TABLE IF NOT EXISTS series (
  id TEXT PRIMARY KEY, branch_tid INTEGER, title TEXT, format TEXT, rhythm TEXT);
CREATE TABLE IF NOT EXISTS grouped (branch_tid INTEGER PRIMARY KEY, synced_at TEXT);
CREATE TABLE IF NOT EXISTS checked (series_id TEXT PRIMARY KEY, at TEXT);
"""

def now():
    return datetime.now(NY).replace(tzinfo=None).isoformat(timespec="seconds")

# ---------- grouping ----------
def group_branch(db, tid):
    events = [dict(r) for r in db.execute("""SELECT e.uid, e.title, e.created, e.start, e.end, e.url, e.series_id
        FROM events e JOIN locations l ON l.tid=e.location_tid WHERE l.branch_tid=? AND e.removed=0""", (tid,))]
    series, _ = grouping.group(events)
    state = {e["uid"]: e["series_id"] for e in events if e["series_id"]}
    grouping.assign_ids(series, state)
    with db:
        db.execute("DELETE FROM series WHERE branch_tid=?", (tid,))
        db.executemany("INSERT INTO series VALUES (?,?,?,?,?)",
            [(s["id"], tid, grouping.name({**s, "rhythm": ""}), s["format"], s["rhythm"]) for s in series])
        db.executemany("UPDATE events SET series_id=? WHERE uid=?", [(v, k) for k, v in state.items()])

def regroup(db):
    """Regroup every branch that was synced since it was last grouped."""
    with LOCK:
        for tid, synced in db.execute("""SELECT l.tid, l.synced_at FROM locations l LEFT JOIN grouped g ON g.branch_tid=l.tid
                WHERE l.tid=l.branch_tid AND l.synced_at IS NOT NULL AND l.synced_at IS NOT g.synced_at""").fetchall():
            group_branch(db, tid)
            with db:
                db.execute("INSERT OR REPLACE INTO grouped VALUES (?,?)", (tid, synced))

def refresh(db, sid, client=None):
    """Ask BPL for one group's current and future dates, however far ahead. BPL has no series
    ID, so fetch events at this branch whose title contains the group's name, save them, and
    let the usual grouping pick out this group. Returns when BPL was last asked."""
    with LIVE:                                # one at a time, and at most hourly per group
        s = db.execute("""SELECT s.*, c.at FROM series s LEFT JOIN checked c ON c.series_id=s.id
            WHERE s.id=?""", (sid,)).fetchone()
        if not s:
            return None
        started = now()
        if s["at"] and datetime.fromisoformat(started) - datetime.fromisoformat(s["at"]) < timedelta(hours=1):
            return s["at"]
        client = client or Client(delay=0, tries=1, timeout=10)
        tids, events = branch_tids(db, s["branch_tid"]), []
        finished = False
        for n, doc in enumerate(client.pages("node/event", event_query(tids, started[:10] + "T00:00:00", title=s["title"])), 1):
            events += parse(doc)
            finished = "next" not in doc.get("links", {})
            if n == 4:                        # 200 dates is plenty for one click
                break
        store_events(db, events, started)
        with LOCK:
            with db:
                if finished:
                    mark_removed(db, tids, started, title=s["title"])
                db.execute("INSERT OR REPLACE INTO checked VALUES (?,?)", (sid, started))
            group_branch(db, s["branch_tid"])
        return started

# ---------- reading ----------
def clock(iso):
    return datetime.fromisoformat(iso).strftime("%-I:%M %p")

def schedule(rhythm, events):
    """Plain-words rhythm, from the slot most of the given dates use."""
    (day, start), _ = Counter((datetime.fromisoformat(e["start"]).weekday(), e["start"][11:]) for e in events).most_common(1)[0]
    at = clock("2000-01-01T" + start)
    return {"weekly": f"{WEEKDAYS[day]} at {at}",
            "every 2 weeks": f"Every other {WEEKDAYS[day][:-1]} at {at}",
            "daily": "Several days a week", "monthly": "About once a month",
            "irregular": "Dates vary"}.get(rhythm, "One date so far" if len(events) == 1 else f"One day so far, {len(events)} times")

def load(db, where="", args=()):
    rows = db.execute(f"""SELECT s.id, s.title AS name, s.format, s.rhythm, b.tid AS branch_id, b.name AS branch,
            b.address, e.uid, e.title, e.start, e.end, e.url, e.image, e.body, e.age, e.tags, e.offsite, e.status, l.name AS place
        FROM series s JOIN locations b ON b.tid=s.branch_tid
        JOIN events e ON e.series_id=s.id AND e.removed=0 JOIN locations l ON l.tid=e.location_tid
        {where} ORDER BY e.start""", args)
    groups = {}
    for r in rows:
        groups.setdefault(r["id"], []).append(dict(r))
    return groups

def cancelled(e):
    """BPL's event page says "This event has been cancelled" when field_status holds 1."""
    return 1 in (json.loads(e["status"] or "[]") or [])

def union(events, field):
    return sorted({x for e in events for x in json.loads(e[field] or "[]")})

def summary(events, today):
    ahead = [e for e in events if e["end"] >= today and not cancelled(e)]
    e = (ahead or events)[0]
    # A cancelled date before the next one that is going ahead, so a card can say so.
    off = next((x["start"] for x in events if x["end"] >= today and cancelled(x) and (not ahead or x["start"] < ahead[0]["start"])), None)
    return {"id": e["id"], "name": e["name"].rstrip(" :–-") or e["name"], "branch": e["branch"], "branch_id": e["branch_id"],
            "virtual": e["format"] == "virtual", "recurring": e["rhythm"] != "one-off so far",
            "schedule": schedule(e["rhythm"], ahead or events), "image": e["image"], "ages": union(ahead or events, "age"),
            "tags": union(ahead or events, "tags"), "upcoming": len(ahead), "next": ahead[0]["start"] if ahead else None, "cancelled_next": off,
            "days": sorted({datetime.fromisoformat(x["start"]).weekday() for x in ahead})}

def place(e):
    """(name, street address) for one date. An off-site event is not at the branch."""
    if e["format"] == "virtual":
        return "Online", None
    if e["offsite"]:
        return "Off-site", e["offsite"]
    return e["place"], e["address"]

def detail(events, today):
    ahead = [e for e in events if e["end"] >= today]
    e = (ahead or events)[0]
    def date(x):
        name, address = place(x)
        return {"title": x["title"], "start": x["start"], "end": x["end"], "url": x["url"], "place": name, "address": address,
                "cancelled": cancelled(x)}
    return {**summary(events, today), "about": clean(e["body"] or ""),
            "dates": [date(x) for x in ahead], "past": [date(x) for x in events if x["end"] < today][::-1]}

class Cleaner(HTMLParser):
    """Keep basic formatting from BPL's descriptions and drop everything else."""
    KEEP = {"p", "strong", "b", "em", "i", "ul", "ol", "li", "br", "a", "h2", "h3", "h4"}
    def __init__(self):
        super().__init__(); self.out, self.mute = [], 0
    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"): self.mute += 1
        elif tag == "a":
            href = (dict(attrs).get("href") or "").strip()
            if href.startswith("/") and not href.startswith("//"): href = "https://www.bklynlibrary.org" + href
            ok = re.match(r"(https?://|mailto:|tel:)", href, re.I)
            self.out.append(f'<a href="{escape(href)}" target="_blank" rel="noopener noreferrer">' if ok else "<a>")
        elif tag in self.KEEP: self.out.append(f"<{tag}>")
    def handle_endtag(self, tag):
        if tag in ("script", "style"): self.mute = max(0, self.mute - 1)
        elif tag in self.KEEP and tag != "br": self.out.append(f"</{tag}>")
    def handle_data(self, data):
        if not self.mute: self.out.append(escape(data))

def clean(body):
    c = Cleaner(); c.feed(body); c.close()
    return re.sub(r"<p>(\s|\xa0)*</p>", "", "".join(c.out))

# ---------- web ----------
class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        url = urlparse(self.path)
        db = connect()
        try:
            db.executescript(SCHEMA)
            regroup(db)
            self.route(db, url.path, {k: v[0] for k, v in parse_qs(url.query).items()})
        finally:
            db.close()

    def route(self, db, path, q):
        if path == "/api/branches":
            return self.json([dict(r) for r in db.execute("""SELECT b.tid AS id, b.name, b.address FROM locations b
                WHERE b.tid=b.branch_tid AND EXISTS (SELECT 1 FROM series s JOIN events e ON e.series_id=s.id
                WHERE s.branch_tid=b.tid AND e.removed=0 AND e.end>=?) ORDER BY b.name""", (now(),))])
        if path == "/api/series":
            today = now()
            where, args = ("WHERE s.branch_tid=?", (q["branch"],)) if q.get("branch") else ("", ())
            found = [summary(ev, today) for ev in load(db, where, args).values()]
            words = q.get("q", "").casefold().split()
            found = [s for s in found if s["upcoming"] and all(
                w in " ".join([s["name"], s["branch"], *s["tags"]]).casefold() for w in words)]
            return self.json(sorted(found, key=lambda s: (s["next"], s["name"])))
        m = re.fullmatch(r"(?:/api)?/series/([0-9a-f]+)(\.ics|/live)?", path)
        if m:
            checked = None
            if m[2] == "/live":
                try:
                    checked = refresh(db, m[1])
                except (OSError, ValueError) as e:
                    print("live check failed:", e, flush=True)
                    return self.json({"error": "Could not reach the library"}, 502)
            events = load(db, "WHERE s.id=?", (m[1],)).get(m[1])
            if not events:
                return self.json({"error": "No such group"}, 404)
            if m[2] != ".ics":
                return self.json({**detail(events, now()), **({"checked": checked} if checked else {})})
            for e in events:
                e["cancelled"] = cancelled(e)
                e["where"] = ", ".join(x for x in place(e) if x)
            series = {"events": events, "core": grouping.norm(events[0]["name"]), "rhythm": events[0]["rhythm"]}
            return self.send(grouping.ics(series, events[0]["branch"]).encode(), "text/calendar",
                             {"Content-Disposition": f'attachment; filename="{m[1]}.ics"'})
        if path in STATIC:
            return self.send((WEB / path[1:]).read_bytes(), STATIC[path])
        if path == "/" or path.startswith("/groups/"):
            return self.send((WEB / "index.html").read_bytes(), "text/html")
        self.json({"error": "Not found"}, 404)

    def json(self, data, status=200):
        self.send(json.dumps(data, ensure_ascii=False).encode(), "application/json", status=status)

    def send(self, body, kind, headers=None, status=200):
        self.send_response(status)
        for k, v in {"Content-Type": kind + "; charset=utf-8", "Content-Length": str(len(body)),
                     "Cache-Control": "no-cache", **(headers or {})}.items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

if __name__ == "__main__":
    p = argparse.ArgumentParser(); p.add_argument("--port", type=int, default=8000)
    port = p.parse_args().port
    print(f"http://127.0.0.1:{port}", flush=True)
    ThreadingHTTPServer(("127.0.0.1", port), Handler).serve_forever()
