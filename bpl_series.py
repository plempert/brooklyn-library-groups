#!/usr/bin/env python3
"""Group Brooklyn Public Library events into subscribable series (one branch at a time).

  python3 bpl_series.py fetch --locations 10130,16172 --since 2026-12-01 --out events.json
  python3 bpl_series.py group --events events.json --state state.json --ics-dir feeds

--locations are BPL location term IDs: the branch plus its rooms
(10130 = Sheepshead Bay Library, 16172 = its Meeting Room).
Python 3.9+, standard library only.
"""
import argparse, json, re, time, uuid, urllib.parse, urllib.request
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from difflib import SequenceMatcher
from pathlib import Path
from statistics import median
from zoneinfo import ZoneInfo

NY = ZoneInfo("America/New_York")
API = "https://www.bklynlibrary.org/jsonapi/node/event"
DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
SAME, MAYBE = 0.88, 0.60          # title similarity: merge / ask a human

# ---------- fetch ----------
def local(s):
    """BPL labels Brooklyn wall-clock time as +00:00. Drop the false offset."""
    return datetime.fromisoformat(s[:19])

def fetch(locations, since, contact, delay=30):
    q = [("filter[l][condition][path]", "field_location.meta.drupal_internal__target_id"),
         ("filter[l][condition][operator]", "IN")]
    q += [("filter[l][condition][value][]", t) for t in locations]
    q += [("filter[d][condition][path]", "field_date.value"),
          ("filter[d][condition][operator]", ">="),
          ("filter[d][condition][value]", since + "T00:00:00"),
          ("sort", "created,field_date.value"), ("page[limit]", "50"),
          ("fields[node--event]", "title,created,field_date,path")]
    url, out = API + "?" + urllib.parse.urlencode(q), []
    while url:
        req = urllib.request.Request(url, headers={"User-Agent": f"bpl-series/0.1 ({contact})"})
        with urllib.request.urlopen(req, timeout=60) as r:
            doc = json.load(r)
        out += parse(doc)
        url = doc.get("links", {}).get("next", {}).get("href")
        if url:
            time.sleep(delay)     # robots.txt asks for 30 seconds
    return out

def parse(doc):
    return [{"uid": d["id"], "title": d["attributes"]["title"],
             "created": d["attributes"]["created"],
             "start": d["attributes"]["field_date"]["value"][:19],
             "end": d["attributes"]["field_date"]["end_value"][:19],
             "url": "https://www.bklynlibrary.org" + ((d["attributes"].get("path") or {}).get("alias") or "")}
            for d in doc["data"]]

# ---------- titles ----------
def norm(t):
    return re.sub(r"\s+", " ", re.sub(r"[^\w$&@ ]", " ", t.casefold())).strip()

def split_format(title):
    m = re.match(r"\s*(virtual|online)\s*[-:]\s*", title, re.I)
    return ("virtual", title[m.end():]) if m else ("in person", title)

def segments(title):
    return [s for s in (norm(x) for x in re.split(r"\s+[-–]\s+|:\s+", title)) if s]

PROGRAM = re.compile(r"\b(group|club|discussion|class|classes|workshops?|series|storytime|"
                     r"movies?|films?|hour|help|prep|lab|circle|meetup|games?|concerts?|talks?)\b")

def find_cores(titles):
    """'Book Discussion Group - Ragtime' -> 'book discussion group', but only
    when that segment is shared. Two titles are enough if it names a program;
    otherwise three, since two different clubs can read the same book."""
    seen = defaultdict(set)
    for t in titles:
        for s in segments(t):
            seen[s].add(norm(t))
    core = {}
    for t in titles:
        shared = [s for s in segments(t) if len(s.split()) > 1
                  and len(seen[s]) >= (2 if PROGRAM.search(s) else 3)]
        core[t] = max(shared, key=lambda s: (bool(PROGRAM.search(s)), len(seen[s]))) if shared else norm(t)
    return core

def sim(a, b):
    return SequenceMatcher(None, a, b).ratio()

# ---------- grouping ----------
def slot(e):
    s = local(e["start"])
    return s.weekday(), s.strftime("%H:%M")

def week(e):
    return local(e["start"]).isocalendar()[:2]

def split_slots(events):
    """Return a list of event lists. One list = one series."""
    batches = defaultdict(set)
    for e in events:
        batches[e["created"]].add(slot(e)[0])
    if any(len(days) >= 4 for days in batches.values()):
        return [events]                       # daily drop-in entered as one thing
    weeks = defaultdict(set)
    for e in events:
        weeks[week(e)].add(slot(e))
    if all(len(s) == 1 for s in weeks.values()):
        return [events]                       # never twice a week: day may wander
    by = defaultdict(list)
    for e in events:
        by[slot(e)].append(e)
    groups = sorted(by.values(), key=lambda g: min(x["start"] for x in g))
    merged = []                               # same weekday, small time change, no overlap
    for g in groups:
        d, t = slot(g[0])
        for m in merged:
            md, mt = slot(m[-1])
            gap = abs((datetime.strptime(t, "%H:%M") - datetime.strptime(mt, "%H:%M")).total_seconds())
            if md == d and gap <= 5400 and max(x["start"] for x in m) < min(x["start"] for x in g):
                m.extend(g); break
        else:
            merged.append(list(g))
    return merged

def rhythm(events):
    ds = sorted({local(e["start"]).date() for e in events})
    if len(ds) < 2: return "one-off so far"
    if len({d.weekday() for d in ds}) >= 4 and median((b-a).days for a, b in zip(ds, ds[1:])) <= 2:
        return "daily"
    g = [(b - a).days for a, b in zip(ds, ds[1:])]
    m = median(g)
    if m == 7: return "weekly"
    if m == 14: return "every 2 weeks"
    if 25 <= m <= 38 and max(g) <= 45: return "monthly"
    return "irregular"

def group(events):
    cores = find_cores({split_format(e["title"])[1] for e in events})
    buckets = {}
    for e in sorted(events, key=lambda e: (e["created"], e["start"])):
        fmt, t = split_format(e["title"])
        c = cores[t]
        key = next((k for k in buckets if k[0] == fmt and sim(k[1], c) >= SAME), (fmt, c))
        buckets.setdefault(key, []).append(e)
    series, review = [], []
    for (fmt, core), evs in buckets.items():
        parts = split_slots(evs)
        for p in parts:
            p.sort(key=lambda e: e["start"])
            series.append({"format": fmt, "core": core, "events": p, "rhythm": rhythm(p)})
            if len(parts) > 1 and len(p) == 1:
                review.append(f"Lone date outside the usual slots: {p[0]['title']} {p[0]['start']}")
    keys = list(buckets)
    for i, a in enumerate(keys):
        for b in keys[i+1:]:
            r = sim(a[1], b[1])
            if r >= MAYBE:
                review.append(f"Kept apart, similar ({r:.2f}): {a[1]} [{a[0]}] / {b[1]} [{b[0]}]")
    return series, review

def name(s):
    last = s["events"][-1]
    days = Counter(slot(e) for e in s["events"])
    title = last["title"].strip()
    if len({norm(e["title"]) for e in s["events"]}) > 1:
        title = next((x.strip() for x in re.split(r"\s+[-–]\s+|:\s+", title) if norm(x) == s["core"]), title)
    if s["rhythm"] in ("weekly", "every 2 weeks") :
        (d, _), t = days.most_common(1)[0][0], slot(last)[1]
        return f"{title}, {DAYS[d]} {datetime.strptime(t, '%H:%M').strftime('%-I:%M %p')}"
    return title

# ---------- permanent IDs ----------
def assign_ids(series, state):
    """state maps event uid -> series id. A series keeps the ID most of its known
    events already have, so renames and time changes do not break feeds."""
    votes = []
    for i, s in enumerate(series):
        for sid, n in Counter(state[e["uid"]] for e in s["events"] if e["uid"] in state).items():
            votes.append((n, sid, i))
    used, got = set(), {}
    for n, sid, i in sorted(votes, key=lambda v: (-v[0], v[1])):
        if sid not in used and i not in got:
            got[i] = sid; used.add(sid)
    for i, s in enumerate(series):
        s["id"] = got.get(i) or uuid.uuid4().hex[:10]
        for e in s["events"]:
            state[e["uid"]] = s["id"]
    return series

# ---------- calendar feeds ----------
def esc(t):
    return t.replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,").replace("\n", "\\n")

def fold(line):
    out, cur = [], ""
    for ch in line:
        if len((cur + ch).encode()) > 73:
            out.append(cur); cur = " "
        cur += ch
    return "\r\n".join(out + [cur])

def ics(s, branch):
    utc = lambda x: local(x).replace(tzinfo=NY).astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    now = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    L = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//bpl-series//EN", "METHOD:PUBLISH",
         "X-WR-CALNAME:" + esc(f"{name(s)} ({branch})")]
    for e in s["events"]:
        L += ["BEGIN:VEVENT", f"UID:{e['uid']}@bpl-series", f"DTSTAMP:{now}",
              f"DTSTART:{utc(e['start'])}", f"DTEND:{utc(e['end'])}",
              "SUMMARY:" + esc(e["title"].strip()), "LOCATION:" + esc(e.get("where") or branch)]
        if e.get("cancelled"): L.append("STATUS:CANCELLED")
        if e.get("url"): L.append("URL:" + e["url"])
        L.append("END:VEVENT")
    return "\r\n".join(fold(x) for x in L + ["END:VCALENDAR"]) + "\r\n"

def main():
    p = argparse.ArgumentParser(); sub = p.add_subparsers(dest="cmd", required=True)
    f = sub.add_parser("fetch"); f.add_argument("--locations", required=True); f.add_argument("--since", required=True)
    f.add_argument("--contact", required=True, help="your email, sent in the User-Agent"); f.add_argument("--out", default="events.json")
    g = sub.add_parser("group"); g.add_argument("--events", default="events.json"); g.add_argument("--state", default="state.json")
    g.add_argument("--branch", default="Brooklyn Public Library"); g.add_argument("--ics-dir")
    a = p.parse_args()
    if a.cmd == "fetch":
        ev = fetch(a.locations.split(","), a.since, a.contact)
        Path(a.out).write_text(json.dumps(ev, ensure_ascii=False, indent=1)); print(len(ev), "events"); return
    ev = json.loads(Path(a.events).read_text())
    st = json.loads(Path(a.state).read_text()) if Path(a.state).exists() else {}
    series, review = group(ev); assign_ids(series, st)
    Path(a.state).write_text(json.dumps(st))
    for s in sorted(series, key=lambda s: (s["rhythm"] == "one-off so far", name(s))):
        print(f"{s['id']}  {len(s['events']):3}  {s['rhythm']:15} {name(s)}")
    print("\nREVIEW"); print("\n".join(" - " + r for r in review) or " none")
    if a.ics_dir:
        d = Path(a.ics_dir); d.mkdir(parents=True, exist_ok=True)
        for s in series: (d / f"{s['id']}.ics").write_bytes(ics(s, a.branch).encode())

if __name__ == "__main__":
    main()
