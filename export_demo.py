#!/usr/bin/env python3
"""Save a fixed demo of the site as plain files, ready for GitHub Pages.

  python3 export_demo.py                             four example branches, into docs/
  python3 export_demo.py --branches 10130,10064      choose the branches
  python3 export_demo.py --branches all              every branch
  python3 export_demo.py --code-url https://...      link the banner to the source code

The demo never updates: "upcoming" means upcoming on the day the events were saved.
It has no calendar downloads, so nobody adds out-of-date events to a real calendar.
"""
import argparse, json, shutil
from datetime import datetime
from html import escape
from pathlib import Path

import app
from bpl_sync import connect

EXAMPLES = "10130,10056,10051,10057"          # Sheepshead Bay, Brighton Beach, Bay Ridge, Brooklyn Heights

def export(db, branches, out, code_url=None):
    if branches == "all":
        branches = [r[0] for r in db.execute("SELECT tid FROM locations WHERE tid=branch_tid")]
    marks = ",".join("?" * len(branches))
    chosen = [dict(r) for r in db.execute(f"""SELECT tid AS id, name, synced_at FROM locations
        WHERE tid=branch_tid AND tid IN ({marks}) ORDER BY name""", branches)]
    missing = set(branches) - {b["id"] for b in chosen if b["synced_at"]}
    if missing:
        raise SystemExit(f"Not synced yet: {', '.join(map(str, sorted(missing)))}. Run bpl_sync.py --branches first.")
    db.executescript(app.SCHEMA)
    app.regroup(db)
    saved = min(b["synced_at"] for b in chosen)
    groups = [g for g in app.load(db, f"WHERE s.branch_tid IN ({marks})", branches).values()
              if app.summary(g, saved)["upcoming"]]

    listed = {g[0]["branch_id"] for g in groups}     # leave branches with nothing coming up out of the filter

    out = Path(out)
    data = out / "data"
    if data.exists():
        shutil.rmtree(data)                   # only ever holds files written below
    (data / "series").mkdir(parents=True)
    def write(name, value):
        (data / name).write_text(json.dumps(value, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    write("branches.json", [{"id": b["id"], "name": b["name"]} for b in chosen if b["id"] in listed])
    write("series.json", sorted((app.summary(g, saved) for g in groups), key=lambda s: (s["next"], s["name"])))
    for g in groups:
        write(f"series/{g[0]['id']}.json", app.detail(g, saved))

    day = datetime.fromisoformat(saved).strftime("%B %-d, %Y")
    link = f' <a href="{escape(code_url)}">Get the code</a> to run it with current events.' if code_url else ""
    page = (app.WEB / "index.html").read_text(encoding="utf-8")
    for old, new in [
            *((f'="{path}"', f'="{path[1:]}"') for path in app.STATIC if f'="{path}"' in page), ('href="/"', 'href="./"'),
            ("<title>", '<meta name="robots" content="noindex">\n<title>'),
            ("<body>", f'<body>\n<p class="demo"><span><strong>Demo with events saved {day}.</strong> It doesn\'t update. '
                       f'See the <a href="https://www.bklynlibrary.org/calendar">library\'s site</a> for current dates.{link}</span></p>'),
            ('<script src=', f"<script>window.DEMO = {json.dumps({'saved': day})};</script>\n<script src=")]:
        assert page.count(old) == 1, old
        page = page.replace(old, new)
    (out / "index.html").write_text(page, encoding="utf-8")
    for path in app.STATIC:
        shutil.copyfile(app.WEB / path[1:], out / path[1:])
    (out / ".nojekyll").touch()               # tells GitHub Pages to serve the files as they are
    return len(groups), day

if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--branches", default=EXAMPLES, help="comma-separated branch IDs (see bpl_sync.py --list), or all")
    p.add_argument("--out", default=str(Path(__file__).with_name("docs")))
    p.add_argument("--code-url")
    a = p.parse_args()
    n, day = export(connect(), "all" if a.branches == "all" else [int(x) for x in a.branches.split(",")], a.out, a.code_url)
    print(f"{n} groups and one-time events, saved {day}, written to {a.out}")
