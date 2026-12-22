# BPL Events API: Design

Status: working prototype on one computer, with a fixed demo on GitHub Pages. Last updated December 22, 2026.

## 1. Goal

Brooklyn Public Library (BPL) publishes thousands of events but offers no way to follow a single recurring one. This project will:

1. Pull BPL's event data on a schedule.
2. Work out which events belong to the same recurring series.
3. Offer an API and a calendar feed for each series, so a person can subscribe to just the ones they attend.

### Why this and not the library's own site

BPL's site is the official source and will always be fresher, so this project does not compete on up-to-date details. Its value is narrower: following one regular event without scrolling past the rest. BPL lists each date separately, and its data does not say which dates belong together.

Browsing groups is only part of that. **The calendar subscription is what would make the project useful**, because people would not have to come back and check. Whether enough people want it is untested (see section 11).

We have not reviewed every feature of BPL's site. Check that it has no way to follow a series before saying so publicly.

### What counts as a series

- A series belongs to **one branch**, always.
- Each regular slot is **its own series**. Three conversation groups a week at one branch are three series.
- Titles may vary within a series. A book club's title changes with every book.
- Dates may vary too. A monthly event can fall on a different weekday or week.

## 2. Data source

BPL's website runs on Drupal and exposes a public JSON API. No key is needed and no HTML scraping is required. It appears to be undocumented, so it could change or close without notice.

Endpoint: `https://www.bklynlibrary.org/jsonapi/node/event`

| Field | Use |
|---|---|
| `id` | Permanent event UUID |
| `title` | Event title. Can contain stray spaces. |
| `created` | When staff entered it. Repeats entered together share the same value. |
| `changed` | Last edit. Filterable with a Unix timestamp, across all branches at once. Cancelling an event updates it. |
| `field_date.value`, `field_date.end_value` | Start and end. See the time zone warning below. |
| `path.alias` | Public page address |
| `body` | Description, as HTML |
| `field_location` | Branch or room |
| `field_age`, `field_tags` | Audience and topics |
| `field_event_offsite_address` | Actual address when held elsewhere |
| `field_status` | Holds `1` when cancelled. Confirmed against an event page on December 22. |
| `field_event_repeat` | Yes/no repeat flag. Does not say which series. |

The API supports filtering, sorting, choosing fields, and including related records. Follow `links.next` for more pages. We used 50 events per page.

### Things to watch for

- **Times carry a false offset.** An 11:00 AM event is returned as `11:00:00+00:00`, but it means 11:00 in Brooklyn. Drop the offset and apply `America/New_York`. Otherwise times are wrong by five hours in winter and four in summer.
- **BPL has no usable series link.** `date_repeat_entity_master_uuid` looks like one, but it was empty on every upcoming event we checked.
- **Rooms are separate locations.** They point to a parent, sometimes through more than one level. Sheepshead Bay has 2 locations. Central has at least 32.
- **Street addresses are elsewhere.** They come from `https://www.bklynlibrary.org/api/locations/v1/map` and are matched by branch name.
- **Off-site addresses default to "NY".** Ignore any without a street line.
- **Crawl rules.** `robots.txt` asks for 30 seconds between requests and blocks Scrapy by name. Use a plain HTTP client with an honest user agent and a contact email.
- **Volume.** BPL's search page showed 6,116 events on December 21. See the sync times in section 3.
- **No calls from other sites' pages.** The API sends no `Access-Control-Allow-Origin` header, so a browser cannot call it from our site. Only a server can.
- **Answers can be cached for 3 hours.** Responses carry `max-age=10800`, so even a live check can be slightly old.
- **Cancellations are often entered late.** See section 6.

## 3. Architecture

```
BPL JSON API
    -> Fetch       polite paging, 6 weeks ahead, plus a live check per group
    -> Normalize   fix times, map rooms to branches, clean text
    -> Store       events and series (overrides planned)
    -> Group       assign each event to a series
    -> Serve       JSON API and one .ics feed per series
```

### Sync

Built:

- **Regular pass (`bpl_sync.py`):** the next 6 weeks at every branch, run by hand for now. Results are sorted by date. `--weeks 0` removes the limit.
- **First sync of a branch:** also collects the last 45 days, so monthly series have something to compare with. Later passes start from today. `--since` goes further back.
- **On opening a group:** saved dates show at once, then the app asks BPL for that group's dates from today to any distance ahead. BPL has no series ID, so it searches by branch and group name, saves the results, and lets the grouping rules pick out the group. Each group is checked at most once an hour. If BPL cannot be reached, the saved dates stay up.
- **Deletions:** these do not appear as changes. A future event is marked removed only when it is missing from a *completed* pass that covered its date.
- **History:** past events are kept. They help recognize monthly series and keep IDs stable.

Why 6 weeks: monthly groups can be up to 5 weeks apart, so a 4-week window hides some of them. Book clubs often plan further ahead, and the live check covers those dates.

Limits:

- A group whose next date is over 6 weeks away stays off the list until a sync reaches it. An occasional `--weeks 0` pass fixes that.
- The live check misses a date whose title does not contain the group's name. The regular pass finds it later.
- The browse page never contacts BPL, so it is only as current as the last sync.
- Live checks skip the 30-second gap because a person is clicking. That is reasonable for personal use. Agree it with BPL before going public.

Planned:

- **Nightly:** the 6-week pass. **Weekly:** `--weeks 0`.
- **Daytime updates (optional, later):** every few hours, request only events whose `changed` value is newer than the last run. Usually 1 to 3 requests. It cannot see deletions, so it does not replace the nightly pass.

Estimated times, at 30 seconds between requests. These are rough:

| Pass | Time |
|---|---|
| First full sync, all future dates plus 45 days back | 2.5 to 4.5 hours |
| Regular 6-week pass | 1 to 2 hours |
| All future dates, no history | 1.5 to 2.5 hours |

### Storage

`bpl.db` (SQLite). Series membership is `events.series_id`. SQLite is enough to start. Move to Postgres if this becomes a public service.

| Table | Holds |
|---|---|
| `events` | One row per BPL event, keyed by UUID |
| `locations` | Rooms and branches, with each room's parent branch |
| `series` | Permanent ID, branch, display name, rhythm |
| `grouped`, `checked` | When each branch was last grouped, and each group last checked with BPL |
| `overrides` (planned) | Manual merges and splits, applied after every grouping run |

## 4. Grouping

### Working now in the prototype

1. **Limit to one branch.** Never compare events across branches. Rooms are mapped to branches automatically from each location's `parent`.
2. **Find the core title.** Split titles on dashes and colons and look for a part shared by several titles. "Book Discussion Group - Ragtime" becomes "book discussion group". Two titles are enough if the shared part names a program (group, club, class and so on). Otherwise three are required.
3. **Separate virtual from in-person.**
4. **Join similar core titles.** At 0.88 similarity or higher they join. From 0.60 to 0.88 they stay apart and go on the review list.
5. **Split into slots.**

| Pattern | Result |
|---|---|
| One entry batch covers four or more weekdays | One daily series |
| Never more than one slot in the same week | One series, even if the day moves |
| More than one slot in a week | One series per weekday and start time |
| Same weekday, new time within 90 minutes, no overlap | Continues the same series |

6. **Label the rhythm:** daily, weekly, every two weeks, monthly, irregular, or one-off so far.
7. **Flag doubtful cases** for review, such as a lone date outside the usual slots. Only the `bpl_series.py group` command prints these. The website does not show them.

### Planned

- Use descriptions, tags, age group and room as extra evidence.
- Ask a language model about borderline pairs, and send anything still unclear to a person.
- Let subscribers confirm a possible match: "This might be part of your series. Add it?"
- Tune the thresholds on about 200 hand-labeled event pairs.

### When unsure, split

A wrong merge fills someone's calendar with events they did not ask for. A wrong split can be repaired with a suggestion.

### Permanent IDs

A series ID is random and stored. It is never built from the title, day or time, because a small change would then break every subscription. After each grouping run, a series keeps the ID that most of its known events already had.

**Known gap:** if two existing series are later merged, one ID disappears. The service must redirect the old feed to the new one.

## 5. API and feeds

Working now in `app.py`, on this computer only:

| Endpoint | Returns |
|---|---|
| `GET /api/branches` | Branches with upcoming groups |
| `GET /api/series?branch=&q=` | Groups to browse or search |
| `GET /api/series/{id}` | One group: upcoming events in `dates`, earlier ones in `past`. Saved data only. |
| `GET /api/series/{id}/live` | The same, after checking BPL. Adds `checked`, the time BPL was last asked. |
| `GET /series/{id}.ics` | Calendar file for that group |

Times are Brooklyn wall-clock with no offset. Cancelled dates stay in `dates` with `"cancelled": true`, but `next` and `upcoming` leave them out.

Still planned: filtered single events (`GET /events`, `GET /events/{id}`).

BPL's own API cannot return one series. Filtering by title and room mixes separate weekly slots, misses changing titles, and `created` does not help because staff add new batches over time.

**Download versus subscribe.** The site offers the calendar file as a one-time download. A true subscription, which keeps itself up to date, needs a public address, so it depends on hosting (section 8).

Feed rules:

- List each date as its own calendar entry. Do not generate a repeat rule, because skipped weeks would make it wrong.
- Build each entry's `UID` from BPL's event UUID, so edits update it instead of duplicating it.
- Mark cancelled dates `STATUS:CANCELLED` instead of dropping them.
- Name series clearly, such as "English Conversation Group, Brighton Beach, Mondays 4:30 PM".
- Offer "follow all conversation groups at this branch" as a shortcut that selects several separate series.

Calendar apps refresh on their own schedule, and Google can take a day or so. Email or push alerts for changes and cancellations could come later. Accounts are not planned here.

### Following in the browser

A Follow button on each group keeps it at the top of the home page, saved in `localStorage` with its name and branch. There is no account, and follows do not carry over to other devices. We first advised against this for a single regular event, then added it once the full sync brought in 893 groups. Following uses the permanent series ID, so it survives title and time changes, but a merged series would lose its follow until redirects exist.

Cards also show a cancelled date that falls before the next one going ahead (`cancelled_next`). On December 22, 36 entries had one. The home page is still only as fresh as the last sync; opening a group checks BPL.

## 6. Results so far

### Sheepshead Bay

First run, before the database existed. Data: 219 events, made up of nearly all events from December 1 onward plus book discussion and JASA history back to March. Some late-December book sale dates were not loaded.

- Grouped into **25 series and 8 one-offs**. These have not yet been confirmed by someone who knows the branch.
- Book Discussion Group matched across 11 different titles, 3 to 5 weeks apart.
- Events were replayed in the order staff entered them. After the fix below, no event switched series.
- **Bug found and fixed:** two different book clubs read *Strangers in Time*, and the first version briefly grouped by book title. This is why step 2 favors words that name a program.

Second run, from the live sync: 292 events from November 7 onward gave **27 series and 11 one-offs**. 24 of those series had upcoming dates. Still not confirmed by someone who knows the branch.

### Cancellations

57 cancelled events had been saved from 13 branches. This is when each was last edited, so some may have been cancelled earlier:

| Last edited | Events |
|---|---|
| More than 24 hours before the start | 28 |
| 3 to 24 hours before | 4 |
| Less than 3 hours before | 9 |
| After the start | 16 |

A nightly pass catches the first row. Daytime updates would clearly help with only about 4 to 13 of the 57. No method can show a cancellation BPL has not entered yet, so the site should tell people to check BPL's page or call the branch before travelling.

### Other branches

The first full sync finished on December 22 at 2:15 PM: 69 branches and 11,453 events. Six branches had no events, so 63 have something coming up: 893 recurring groups and 222 one-time entries.

Central's names and schedules were read through, and the 22 groups with the most different titles were spot-checked across branches. Book, film and craft groups with changing titles stayed together. Known flaws: three pairs of same-named groups are split with "Dates vary" (Leonard's Grab & Go Craft Kit, Marcy's Story Play, Central's Virtual Stop the Bleed), and broad titles such as Central's "Events for Youth & Families" gather unrelated events. The other groups have not been checked one by one.

New Lots, Red Hook and Red Hook Interim did not match the address feed, so they have no street address.

## 7. Current files

| File | Purpose |
|---|---|
| `bpl_series.py` | The grouping rules, permanent IDs and `.ics` files. Its `fetch` command is superseded by `bpl_sync.py`. |
| `bpl_sync.py` | Copies locations, branch addresses and events into `bpl.db`, 30 seconds between requests |
| `app.py`, `web/` | The website: a list of groups, and a page per group with its dates and places |
| `export_demo.py`, `docs/` | Writes the fixed demo, and the demo itself |
| `README.md` | How to run the full version |
| `test_bpl.py` | Offline tests: `python3 -m unittest` |
| `DESIGN.md` | This document |

Needs Python 3.9 or later, with no extra packages. To run it: `python3 bpl_sync.py`, then `python3 app.py`, then open http://localhost:8000. `--stale-hours 20` resumes an interrupted sync.

Not built: hosting, scheduled syncs, daytime updates, calendar subscriptions and overrides.

## 8. Hosting

### Now: a fixed demo

`export_demo.py` writes a copy of the site as plain files to `docs/`, which GitHub Pages can serve. People who want current events run the full version themselves, following `README.md`. Published December 22, 2026 at https://plempert.github.io/brooklyn-library-groups/ from the `docs` folder of https://github.com/plempert/brooklyn-library-groups. To change it, run the export again and push.

- **Never updates.** A banner on every page gives the date the events were saved, and "upcoming" means upcoming on that date. Otherwise the demo would empty out as dates passed.
- **Every branch with something coming up,** exported with `--branches all`. It is about 6.5 MB of files, but a visitor downloads only about 63 KB for the whole list, then one small file per group. The first version had four branches.
- **No calendar downloads,** so nobody adds out-of-date events to a real calendar.
- **Hidden from search engines** with a `noindex` tag.
- **Same web files as the full site.** `web/app.js` switches to saved files when `window.DEMO` is set, and uses `?group=ID` addresses so links work from any folder.

It is good for showing the idea to people, including BPL. It does not test whether anyone wants calendar subscriptions. It still shows BPL's descriptions and images publicly, so tell BPL about it.

### Later: a site that updates (not decided)

GitHub Pages can host everything a visitor sees, but it only serves plain files, so `app.py` cannot run there. The sync would run elsewhere, export the groups as files, and publish them.

| Option | Likely cost | Freshness |
|---|---|---|
| GitHub Pages, nightly sync | Free | Up to a day old |
| GitHub Pages, nightly plus daytime updates | Free | A few hours old |
| GitHub Pages plus a small online helper for live checks | Often free at low traffic | Fresh when a group is opened |
| Hosting the whole Python app | Roughly $5 to $10 a month | Fresh when a group is opened |

The last two costs are from general knowledge and need checking.

**Suggested if it goes public:** GitHub Pages with a nightly sync run by GitHub Actions, adding daytime updates later if needed.

- **Gained:** each calendar feed gets a public address, so subscriptions become possible.
- **Lost:** the live check on opening a group.
- **Needs building:** the nightly job. The demo's export already covers most of the rest. The database must be saved between runs, or series IDs would change and break subscriptions.
- **Test first:** BPL's site is behind Cloudflare, which might block GitHub's servers. The fallback is a scheduled job on a Mac, which must be awake.
- **Repository:** public, because Pages needs a paid plan on private ones and scheduled jobs have limited free minutes there.
- **Show on the site:** when the data was last updated.

For personal use, the version on this computer is enough. Bookmark a group's page, and it checks for changes when opened.

## 9. Known hard cases

- **One class that meets twice a week.** A Tuesday/Thursday course with the same students should be one series, but the slot rule makes two. Look for wording like "Tuesdays and Thursdays" and send it to review.
- **Temporary moves.** If a group moves while its branch is closed, the branch rule starts a new series. Link the two by hand.
- **Too little history.** One event with a new title cannot be recognized as a series until more dates appear.

## 10. Later: an app that combines sources

A separate app may let someone add groups from Meetup, Strava and sites like this one, and see them all in one place. **This app stays as it is for now.** It would be the library source for that app, which would own accounts, chosen groups and any Meetup or Strava code.

Changes to make here when that starts:

1. Add an ID to each date in the group API. It is missing now, so a moved event looks like a new one.
2. Include the time zone in times.
3. Redirect the old ID when two series merge.
4. Use general fields: source, group link, status, structured address with coordinates, and last updated.
5. Put a version in the address, such as `/v1/groups/{id}`.
6. Host it and schedule the sync.

Calendar feeds may be the simplest format to share between sources. Check Meetup's and Strava's current API access and display rules before designing that app.

## 11. Open questions

1. Are Sheepshead Bay's two book discussions separate groups? The prototype assumes yes.
2. Should a virtual session join its in-person series? The prototype keeps them apart.
3. Is this for personal use or the public? If public or commercial, contact BPL first about a supported feed, request pace, and permission to republish descriptions and images.
4. Would people subscribe to a group's calendar? It is likely to help most with monthly or irregular groups, groups that skip weeks, and people who follow several.
5. Is BPL planning something similar?

## 12. Next steps

Before building more:

1. ~~Let the first full sync finish.~~ Done December 22.
2. Use it personally for one or two groups.
3. Ask a few regulars or a librarian whether they would subscribe, and contact BPL.
4. Fix the split and overly broad groups listed in section 6.
5. Tell BPL about the published demo.

If people want it:

6. Build the nightly job, and test whether GitHub's servers can reach BPL.
7. Publish an updating site with calendar subscriptions.
8. Add manual overrides and redirects for merged series.
9. Add daytime updates if late changes prove to be a problem.

If they do not, keep it for personal use and as the library source for the combined app.
