const main = document.getElementById("main");
const DAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"];
const esc = s => String(s ?? "").replace(/[&<>"']/g, c => `&#${c.charCodeAt(0)};`);
const get = async url => { const r = await fetch(url); if (!r.ok) throw new Error(r.status); return r.json(); };
// Times are Brooklyn wall-clock. Treat them as UTC throughout so the viewer's own zone never shifts them.
const fmt = (iso, o) => new Intl.DateTimeFormat("en-US", { timeZone: "UTC", ...o }).format(new Date(iso + "Z"));
const day = iso => fmt(iso, { weekday: "short", month: "short", day: "numeric" });
const time = iso => fmt(iso, { hour: "numeric", minute: "2-digit" });
const plural = (n, word) => `${n} ${word}${n === 1 ? "" : "s"}`;
const pic = s => s.image ? `<img class="pic" src="${esc(s.image)}" alt="" loading="lazy">` : `<div class="pic"></div>`;
let latest = 0;

// export_demo.py sets window.DEMO on a fixed copy that has no server, so it reads saved files
// and keeps everything on one page: "?group=ID" works from any folder and survives a reload.
const DEMO = window.DEMO;
const HOME = DEMO ? "./" : "/";
const groupUrl = id => DEMO ? `./?group=${id}` : `/groups/${id}`;
const api = path => get(DEMO ? `data/${path}.json` : `/api/${path}`);
const openGroup = () => (DEMO ? new URLSearchParams(location.search).get("group") : location.pathname.match(/^\/groups\/([^/]+)$/)?.[1])?.match(/^[0-9a-f]+$/)?.[0];

// Followed groups: { id: { name, branch } }, kept in this browser only.
const KEY = "bpl-follows";
const follows = () => { try { return JSON.parse(localStorage.getItem(KEY)) ?? {}; } catch { return {}; } };
function follow(g, on) {
  const all = follows();
  if (on) all[g.id] = { name: g.name, branch: g.branch }; else delete all[g.id];
  try { localStorage.setItem(KEY, JSON.stringify(all)); return true; } catch { return false; }
}
function followButton(g) {
  const button = main.querySelector("#follow"), note = main.querySelector("#saved");
  const draw = () => {
    const on = !!follows()[g.id];
    button.textContent = on ? "Following – Unfollow" : "Follow";
    button.classList.toggle("on", on);
    note.textContent = on ? "It's at the top of your home page, in this browser only." : "Keeps this group at the top of your home page, in this browser only.";
  };
  button.addEventListener("click", () => { if (follow(g, !follows()[g.id])) draw(); else note.textContent = "Your browser is blocking saved data, so this can't be followed."; });
  draw();
}
// A followed group with nothing coming up isn't in the list, so use the name saved with it.
const quiet = ([id, f]) => `<li><a class="card" href="${groupUrl(id)}" data-link><div class="pic"></div><h2>${esc(f.name)}</h2><p>${esc(f.branch)}</p><p class="muted">No dates going ahead right now</p></a></li>`;

function card(s) {
  return `<li><a class="card" href="${groupUrl(s.id)}" data-link>${pic(s)}
    <h2>${esc(s.name)}</h2>
    <p class="when">${esc(s.schedule)}</p>
    <p>${s.virtual ? "Online, " : ""}${esc(s.branch)}</p>
    ${s.cancelled_next ? `<p class="off">${day(s.cancelled_next)} is cancelled</p>` : ""}
    <p class="muted">Next: ${day(s.next)}, ${time(s.next)}${s.upcoming > 1 && s.recurring ? ` · ${s.upcoming} dates` : ""}</p></a></li>`;
}

async function home(turn) {
  document.title = "Brooklyn library groups";
  const [branches, all] = await Promise.all([api("branches"), api("series")]);
  if (turn !== latest) return;
  const p = new URLSearchParams(location.search);
  const ages = [...new Set(all.flatMap(s => s.ages))].sort();
  const options = (list, chosen) => list.map(([v, t]) => `<option value="${esc(v)}"${String(v) === chosen ? " selected" : ""}>${esc(t)}</option>`).join("");
  const mine = follows(), known = all.filter(s => mine[s.id]), rest = Object.entries(mine).filter(([id]) => !known.some(s => s.id === id));
  main.innerHTML = `${known.length || rest.length ? `<h1>Your groups</h1><ul class="grid mine">${known.map(card).join("")}${rest.map(quiet).join("")}</ul><h2 class="find">Find more groups</h2>`
    : "<h1>Find a group at your library</h1>"}
    <form class="filters" role="search">
      <label>Search <input type="search" name="q" value="${esc(p.get("q"))}" placeholder="Book club, chess, English"></label>
      <label>Branch <select name="branch"><option value="">All branches</option>${options(branches.map(b => [b.id, b.name]), p.get("branch"))}</select></label>
      <label>Day <select name="day"><option value="">Any day</option>${options(DAYS.map((d, i) => [i, d]), p.get("day"))}</select></label>
      <label>Age <select name="age"><option value="">Any age</option>${options(ages.map(a => [a, a]), p.get("age"))}</select></label>
    </form>
    <div class="bar"><p class="muted" id="count" role="status"></p>
      <label><input type="checkbox" id="once"${p.get("once") ? " checked" : ""}> Include one-time events</label></div>
    <ul class="grid" id="grid"></ul><button class="btn more" id="more" hidden>Show more groups</button>`;
  const form = main.querySelector("form"), once = main.querySelector("#once"), more = main.querySelector("#more");
  let shown = 48;
  const draw = () => {
    const f = Object.fromEntries(new FormData(form));
    const words = f.q.toLowerCase().split(/\s+/).filter(Boolean);
    // Followed groups are already at the top, so they only appear here in a search.
    const filtered = words.length || f.branch || f.day || f.age;
    const hits = all.filter(s => (filtered || !mine[s.id]) && (once.checked || s.recurring) && (!f.branch || s.branch_id == f.branch)
      && (!f.day || s.days.includes(+f.day)) && (!f.age || s.ages.includes(f.age))
      && words.every(w => [s.name, s.branch, ...s.tags].join(" ").toLowerCase().includes(w)));
    main.querySelector("#count").textContent = !all.length ? "No events downloaded yet. Run bpl_sync.py, then reload."
      : hits.length ? plural(hits.length, once.checked ? "result" : "group") : "No groups match. Try fewer filters.";
    main.querySelector("#grid").innerHTML = hits.slice(0, shown).map(card).join("");
    more.hidden = hits.length <= shown;
    const q = new URLSearchParams(Object.entries({ ...f, once: once.checked ? "1" : "" }).filter(([, v]) => v));
    history.replaceState(null, "", q.size ? `${HOME}?${q}` : HOME);
  };
  const reset = () => { shown = 48; draw(); };
  form.addEventListener("input", reset);
  form.addEventListener("submit", e => e.preventDefault());
  once.addEventListener("change", reset);
  more.addEventListener("click", () => { shown += 48; draw(); });
  draw();
}

const dateRow = (d, g) => `<li${d.cancelled ? ` class="cancelled"` : ""}><div class="tile">${fmt(d.start, { month: "short" })}<b>${fmt(d.start, { day: "numeric" })}</b></div><div>
    <p class="t">${d.cancelled ? `<span class="off">Cancelled</span> ` : ""}${fmt(d.start, { weekday: "long" })}, ${time(d.start)} – ${time(d.end)}</p>
    ${d.title !== g.name ? `<p>${esc(d.title)}</p>` : ""}
    <p class="muted">${esc(d.place)} · <a href="${esc(d.url)}" target="_blank" rel="noopener">Library page</a></p></div></li>`;

async function group(id, turn) {
  let g, expanded = false;
  try { g = await api(`series/${id}`); }
  catch (e) {
    if (e.message !== "404") throw e;
    if (turn === latest) main.innerHTML = `<h1>Group not found</h1><p>It may have ended. <a href="${HOME}" data-link>See all groups</a></p>${follows()[id] ? `<button class="btn" id="follow"></button><p class="muted" id="saved"></p>` : ""}`;
    if (turn === latest && follows()[id]) followButton({ id, ...follows()[id] });
    return;
  }
  if (turn !== latest) return;
  const show = () => { drawGroup(g, expanded, () => { expanded = true; }); };
  const note = text => { main.querySelector("#fresh").textContent = text; };
  show();
  if (DEMO) return note(`As of ${DEMO.saved}`);
  note("Checking the library for changes…");
  // Saved dates appear at once. Then ask the library itself, which also knows dates past the regular sync.
  try {
    const { checked, ...live } = await api(`series/${id}/live`);
    if (turn !== latest) return;
    if (JSON.stringify(live) !== JSON.stringify(g)) {
      const past = main.querySelector("details")?.open;
      g = live; show();
      if (past && main.querySelector("details")) main.querySelector("details").open = true;
    }
    note(`Checked with the library ${day(checked)}, ${time(checked)}`);
  } catch { if (turn === latest) note("Couldn't check with the library just now. These are the last saved dates."); }
}

function drawGroup(g, expanded, onExpand) {
  document.title = `${g.name} · ${g.branch}`;
  const places = [...new Map((g.dates.length ? g.dates : g.past).map(d => [d.place + d.address, d])).values()];
  main.innerHTML = `<a class="back" href="${HOME}" data-link>All groups</a>
    <div class="hero"><div><h1>${esc(g.name)}</h1><p><strong>${esc(g.schedule)}</strong></p>
      <p>${g.virtual ? "Online, " : ""}${esc(g.branch)}</p>${g.ages.length ? `<p class="muted">${esc(g.ages.join(", "))}</p>` : ""}
      <p><button class="btn" id="follow"></button></p><p class="muted small" id="saved" role="status"></p></div>${pic(g)}</div>
    <div class="cols"><div><h2>${g.dates.length ? plural(g.upcoming, g.recurring ? "upcoming date" : "upcoming time") : "No upcoming dates"}</h2>
        <p class="muted" id="fresh" role="status"></p><ol class="dates" id="dates"></ol><button class="btn more" id="more" hidden>Show all dates</button>
        ${g.past.length ? `<details class="past"><summary>${plural(g.past.length, "recent past date")}</summary><ol class="dates">${g.past.map(d => dateRow(d, g)).join("")}</ol></details>` : ""}
        ${g.about ? `<section class="about"><h2>About</h2>${g.about}</section>` : ""}</div>
      <aside class="side"><section><h2>Where</h2>${places.map(d => `<p><strong>${esc(d.place)}</strong></p>
          ${d.address ? `<p>${esc(d.address)}<br><a href="https://www.google.com/maps/search/?api=1&query=${encodeURIComponent(d.address)}" target="_blank" rel="noopener">Open in Maps</a></p>` : ""}`).join("")}</section>
        ${g.dates.length && !DEMO ? `<section><h2>Keep the dates</h2><p class="muted">Adds every date listed here to your calendar.</p><a class="btn" href="/series/${g.id}.ics">Download calendar file</a></section>` : ""}</aside></div>`;
  followButton(g);
  const list = main.querySelector("#dates"), more = main.querySelector("#more");
  const draw = n => { list.innerHTML = g.dates.slice(0, n).map(d => dateRow(d, g)).join(""); more.hidden = g.dates.length <= n; };
  more.addEventListener("click", () => { onExpand(); draw(Infinity); });
  draw(expanded ? Infinity : 8);
}

async function route() {
  const turn = ++latest, id = openGroup();
  try { await (id ? group(id, turn) : home(turn)); }
  catch { if (turn === latest) main.innerHTML = `<h1>Couldn't load this page</h1><p>${DEMO ? "Reload to try again." : "Check that app.py is still running, then reload."}</p>`; }
}
document.addEventListener("click", e => {
  const a = e.target.closest("a[data-link]");
  if (!a || e.metaKey || e.ctrlKey || e.shiftKey || e.button) return;
  e.preventDefault();
  // Going back to the list keeps the filters the visitor had.
  if (a.classList.contains("back") && history.state?.fromList) return history.back();
  history.pushState({ fromList: !openGroup() }, "", a.href);
  scrollTo(0, 0); route();
});
// Some of BPL's image links are dead. Leave the plain placeholder instead of a broken icon.
document.addEventListener("error", e => { if (e.target.matches?.("img.pic")) e.target.removeAttribute("src"); }, true);
addEventListener("popstate", route);
route();
