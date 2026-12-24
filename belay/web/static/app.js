import { h, inline, link, markdown } from "./md.js";

const $ = (id) => document.getElementById(id);
const main = $("main");
let world = null, detail = null, offline = false, shown = "", timer = 0;

// --- talking to the engine
async function call(path, body) {
  const r = await fetch("/api/" + path, body === undefined ? {} : { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
  if (r.status === 401) { location.href = "/login"; throw new Error("Sign in again."); }
  const a = await r.json();
  offline = Boolean(a.offline);
  if (!a.ok) throw new Error(a.error);
  return a;
}

let toastTimer = 0;
function toast(text) {
  $("toast").textContent = text;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { $("toast").textContent = ""; }, 6000);
}

async function act(button, path, body, done) {
  button.disabled = true;
  try {
    const r = await call(path, body);
    if (done) toast(done);
    await refresh();
    return r;
  } catch (e) { toast(e.message); return null; } finally { button.disabled = false; }
}

// --- words
const date = (t) => new Date(t);
const midnight = (d) => new Date(d.getFullYear(), d.getMonth(), d.getDate());
const daysTo = (d) => Math.round((midnight(d) - midnight(date(world.now))) / 864e5);
const clock = (d) => d.toLocaleTimeString("en-GB", { hour: "2-digit", minute: "2-digit" });
const dayName = (d) => {
  const n = daysTo(d);
  if (n === 0) return "Today";
  if (n === 1) return "Tomorrow";
  if (n === -1) return "Yesterday";
  if (n > 1 && n < 7) return d.toLocaleDateString("en-GB", { weekday: "long" });
  return d.toLocaleDateString("en-GB", { day: "numeric", month: "long", ...(d.getFullYear() !== date(world.now).getFullYear() && { year: "numeric" }) });
};
const at = (t) => dayName(date(t)) + " at " + clock(date(t));
const lower = (s) => s.replace(/^(Today|Tomorrow|Yesterday)/, (x) => x.toLowerCase());
const onDay = (t) => { const s = lower(dayName(date(t))); return /^\d|day$/.test(s) && !/^(today|yesterday)$/.test(s) ? "on " + s : s; };
const ago = (t) => {
  const m = Math.round((date(world.now) - date(t)) / 6e4);
  return m < 1 ? "just now" : m < 60 ? m + (m === 1 ? " minute ago" : " minutes ago") : m < 1440 ? Math.round(m / 60) + (m < 90 ? " hour ago" : " hours ago") : lower(at(t));
};
const lasted = (a, b) => { const s = Math.max(1, Math.round((date(b) - date(a)) / 1000)); return s < 90 ? s + " s" : Math.round(s / 60) + " min"; };
const many = (n, one, more) => (n === 1 ? one : more).replace("#", ["No", "One", "Two", "Three", "Four", "Five", "Six", "Seven", "Eight", "Nine", "Ten"][n] || n);
const num = (s) => (s.next.rebuild ? s.version + ", rebuilt" : s.next.number);
const names = (list) => (list.length < 2 ? list.join("") : list.slice(0, -1).join(", ") + " and " + list.at(-1));

function why(s) {
  const n = s.next;
  if (s.status === "held") return s.held.why;
  if (s.status === "waits") return { manual: "This one is only updated when you press the button.", review: "The release notes ask for something that Belay does not do by itself. Read them, then decide." }[n.blocked] || "A new major version. Read what changes, then decide.";
  if (s.status === "new") return s.error || "Belay does not look after it yet.";
  return "";
}

// --- pieces
const button = (text, onclick, kind = "") => h("button", { class: "button " + kind, type: "button", onclick }, text);

function ask({ title, text, yes, bad, tick, go }) {
  const d = $("dialog");
  const confirm = h("button", { class: "button " + (bad ? "button-bad" : "button-main"), type: "button", disabled: Boolean(tick), onclick: async (e) => { if (await go(e.currentTarget)) d.close(); } }, yes);
  d.className = "dialog" + (bad ? " dialog-bad" : "");
  d.replaceChildren(h("h2", { id: "dialog-title" }, title), ...text.map((t) => h("p", null, t)),
    tick ? h("label", null, h("input", { type: "checkbox", onchange: (e) => { confirm.disabled = !e.currentTarget.checked; } }), h("span", null, tick)) : "",
    h("div", { class: "row" }, confirm, button("Cancel", () => d.close(), "button-plain")));
  d.setAttribute("aria-labelledby", "dialog-title");
  d.showModal();
}

const askUpdate = (s) => ask({
  title: "Update " + s.title + " to " + num(s) + " now?",
  text: ["Belay tries it on a copy first. Then " + s.title + " stops for a short while, is backed up and updated.",
    "If a check fails, " + s.version + " and its data come back."],
  yes: "Update now",
  go: async (b) => act(b, "update", { service: s.id, version: s.next.version }, "Update started"),
});

const askBack = (s, back) => ask({
  title: "Go back to " + s.title + " " + back.version + "?", bad: true, yes: "Go back",
  text: back.data
    ? ["This puts back the version and the data from " + lower(at(back.at)) + ".", "What is there now is backed up first. Belay will then skip " + back.from + "."]
    : [s.title + " stores no data, so only the version changes. Belay will then skip " + back.from + "."],
  tick: back.data ? "I know that everything written to " + s.title + " since then disappears from it." : null,
  go: async (b) => act(b, "rollback", { service: s.id, run: back.run }, "Going back"),
});

const askAdopt = (s) => ask({
  title: "Let Belay look after " + s.title + "?",
  text: ["First a fire drill on a copy: an update that goes wrong on purpose must bring back the old version and its data.",
    "If the drill passes, " + s.title + " restarts once, with the same version, under Belay's care."],
  yes: "Start the drill",
  go: async (b) => act(b, "adopt", { service: s.id }, "Drill started"),
});

function sign(s) {
  const n = s.next, open = s.status !== "planned";
  const when = s.status === "planned" ? h("span", { class: "sign-when" }, h("strong", null, dayName(date(n.slot))), h("span", null, clock(date(n.slot))))
    : h("span", { class: "sign-when" }, h("strong", null, s.status === "held" ? "On hold" : s.status === "paused" ? "Paused" : "Waits for you"));
  const inside = [h("span", null, h("span", { class: "sign-name" }, s.title, " ", h("b", null, num(s))),
    h("span", { class: "sign-sub" }, h("br"), s.status === "held" ? "stays on " + s.version + ". " + s.held.why.split(/[.:] /).slice(0, 1) : "now " + s.version + (n.major ? ", a major version" : "") + (n.then.length ? ", then " + n.then.join(", then ") : ""))), when];
  return h("li", { class: "arm" },
    h("a", { class: "sign" + (open ? " sign-open" : ""), href: "#/" + s.id }, open ? h("span", { class: "sign-in" }, inside) : inside),
    h("span", { class: "arm-tools" }, s.can.includes("update") && button(s.status === "held" ? "Try again" : "Update now", () => askUpdate(s))));
}

function walk(r) {
  const plan = { update: ["download", "copy", "backup", "update", "check"], rollback: ["backup", "update", "check"], adopt: ["drill", "backup", "update", "check"], drill: ["drill"], review: ["read"] }[r.kind] || [];
  const title = { download: "Download", copy: "Try it on a copy", backup: "Back up", update: r.kind === "rollback" ? "Put the old version back" : "Update", check: "Check", drill: "Fire drill on a copy", read: "Read the release notes" };
  const over = r.status !== "running" && r.status !== "queued", fell = over && r.status !== "ok";
  const been = r.stages.map((x, i) => {
    const last = i === r.stages.length - 1, wrong = (r.stages[i + 1] || {}).id === "back" || (fell && last && x.id !== "back");
    return h("li", { class: last && !over ? "now" : wrong ? "wrong" : "" }, h("span", null, (r.kind === "rollback" && title[x.id]) || x.title, x.note && h("span", { class: "quiet" }, " " + x.note)),
      h("time", null, x.end ? lasted(x.start, x.end) : "since " + clock(date(x.start))));
  });
  const reached = Math.max(-1, ...r.stages.map((x) => plan.indexOf(x.id)));
  const later = over || r.stages.some((x) => x.id === "back") ? [] : plan.slice(reached + 1).map((x) => h("li", { class: "later" }, h("span", null, title[x])));
  return h("ol", { class: "steps" }, been, later);
}

const runTitle = (r) => ({
  update: r.version_from === r.version_to ? "Installing the rebuilt " + r.title + " " + r.version_to : "Updating " + r.title + " to " + r.version_to,
  rollback: "Taking " + r.title + " back" + (r.version_to ? " to " + r.version_to : ""), adopt: "Fire drill for " + r.title, drill: "Fire drill for " + r.title, review: "Reading the release notes of " + r.title,
}[r.kind]);

function past(r, named = true) {
  const t = (world.services.find((s) => s.id === r.service) || { title: r.service }).title;
  const ok = r.status === "ok", name = named ? t : "It";
  const text = {
    update: ok ? (r.version_from === r.version_to ? (named ? t + " " : "") + r.version_to + " installed again, rebuilt by its publisher" : (named ? t + " " : "") + r.version_from + " to " + r.version_to)
      : r.status === "halted" ? [h("span", { class: "bad" }, name + " did not run well after " + r.version_to + ", and going back failed: "), r.error] : [name + " stayed on " + r.version_from + ". ", h("span", { class: "bad" }, r.version_to + " was not installed: "), r.error],
    rollback: ok ? name + " went back to " + r.version_to : [h("span", { class: "bad" }, name + " did not go back: "), r.error],
    adopt: ok ? name + " passed its fire drill. Belay looks after it now." : [h("span", { class: "bad" }, name + " was not taken over: "), r.error],
    drill: ok ? name + " passed a fire drill" : [h("span", { class: "bad" }, name + " did not pass its fire drill: "), r.error],
  }[r.kind];
  return h("li", { class: "past" }, h("time", { datetime: r.finished }, lower(dayName(date(r.finished))).replace(/^./, (c) => c.toUpperCase()) + ", " + clock(date(r.finished))),
    h("p", null, text), h("a", { href: "#/run/" + r.id, "aria-label": "Report of " + t + ", " + at(r.finished) }, "Report"));
}

// --- pages
function hero() {
  const s = world.services, by = (x) => s.filter((v) => v.status === x);
  const planned = by("planned"), you = [...by("waits"), ...by("held")], fresh = by("new");
  const first = planned.map((v) => v).sort((a, b) => a.next.slot.localeCompare(b.next.slot))[0];
  let title, text = [];
  if (world.halted) title = world.halted.title + " needs you.";
  else if (!s.length) title = "Nothing to look after yet.";
  else {
    const bits = [];
    if (planned.length) bits.push(many(planned.length, "# update is on its way.", "# updates are on their way."));
    if (you.length) bits.push(many(you.length, "# waits for you.", "# wait for you."));
    title = bits.join(" ") || (fresh.length ? many(fresh.length, "# service is not in Belay's care yet.", "# services are not in Belay's care yet.") : "Everything is up to date.");
  }
  if (first && !world.halted) text.push("Next is " + first.title + ", " + lower(at(first.next.slot)) + ".");
  if (world.paused) text = ["Everything is paused, so nothing updates by itself."];
  if (!s.length) text.push("Add a service to belay.yml and restart the engine.");
  text.push(world.checking ? "Looking for new versions now." : world.checked ? "Last looked " + ago(world.checked) + "." : "");
  return h("div", { class: "hero" }, h("h1", null, title), h("p", null, text.join(" ")));
}

function halted() {
  const x = world.halted;
  return x && h("div", { class: "notice notice-bad", role: "alert" }, h("h2", null, "Going back failed, so all updates are stopped"),
    h("p", null, x.title + ": " + x.why), h("p", null, "Repair it on the server; the backup is untouched. Then tell Belay."),
    h("div", { class: "row" }, button("It works again", (e) => act(e.currentTarget, "works_again", {}, "Good. Updates go on."), "button-bad"), h("a", { class: "button button-plain", href: "#/run/" + x.run }, "Read the report")));
}

function runNow() {
  const r = world.running;
  return r && h("div", { class: "walk" }, h("h2", null, runTitle(r)), walk(r), h("p", { class: "log" }, h("a", { href: "#/run/" + r.id }, "Follow it line by line")));
}

const note = (s) => (s.status === "unknown" || s.error ? h("span", { class: "bad" }, s.error || "") : s.status === "newer" ? s.next.number + " is out" + (s.why ? ". " + s.why : "") : s.status === "new" ? "Not in Belay's care yet"
  : s.paused ? "Paused" : s.why && s.mode === "watch" ? s.why : s.since ? "since " + lower(dayName(date(s.since))) : "");

function item(s) {
  return h("li", null, h("a", { class: "item", href: "#/" + s.id }, h("span", null, h("span", { class: "item-name" }, s.title), s.about && h("span", { class: "item-about" }, s.about)),
    h("span", null, s.version || "?"), h("span", { class: "item-note" }, note(s))));
}

function home() {
  const s = world.services, signs = s.filter((v) => ["planned", "waits", "held", "paused"].includes(v.status) && v.next);
  const order = { waits: 0, held: 1, planned: 2, paused: 3 };
  signs.sort((a, b) => order[a.status] - order[b.status] || (a.next.slot || "").localeCompare(b.next.slot || ""));
  const rest = s.filter((v) => !signs.includes(v) && v.status !== "running"), groups = new Map();
  for (const v of rest) { const g = v.mode === "watch" ? "Only watched" : v.group || ""; groups.set(g, [...(groups.get(g) || []), v]); }
  const quiet = [...groups].sort((a, b) => (a[0] === "Only watched") - (b[0] === "Only watched") || (a[0] !== "") - (b[0] !== ""));
  return [hero(), halted(), runNow(),
    signs.length ? h("ul", { class: "post", "aria-label": "Coming updates" }, signs.map(sign)) : "",
    rest.length ? h("section", null, h("h2", null, signs.length ? "The others" : "Services"), quiet.map(([g, list]) => [g && h("h3", { class: "group" }, g), h("ul", { class: "list" }, list.map(item))])) : "",
    world.history.length ? h("section", null, h("h2", null, "What happened"), h("ol", { class: "list" }, world.history.slice(0, 12).map((r) => past(r)))) : ""];
}

function service(d) {
  const s = world.services.find((x) => x.id === d.id), n = s.next;
  const buttons = [];
  if (s.can.includes("adopt")) buttons.push(button("Start the fire drill", () => askAdopt(s), "button-main"));
  if (s.can.includes("update")) buttons.push(button(s.status === "held" ? "Try again" : "Update now", () => askUpdate(s), "button-main"));
  if (s.can.includes("skip")) buttons.push(button("Skip this version", (e) => act(e.currentTarget, "skip", { service: s.id, version: n.version }, "Skipped until something newer is out")));
  if (s.can.includes("pause")) buttons.push(button("Pause", (e) => act(e.currentTarget, "pause", { service: s.id }, s.title + " is paused")));
  if (s.can.includes("resume")) buttons.push(button("Resume", (e) => act(e.currentTarget, "resume", { service: s.id }, s.title + " updates again")));
  if (s.can.includes("rollback") && d.back) buttons.push(button("Go back to " + d.back.version, () => askBack(s, d.back)));
  if (s.link) buttons.push(h("a", { class: "button button-plain", href: s.link, rel: "noreferrer" }, "Open " + s.title));
  const skipped = Object.keys(s.skipped).map((v) => v.split("@")[0]);
  const review = n && n.review, breaking = d.notes.filter((v) => v.breaking), f = d.safety;
  const when = !n ? "" : s.status === "planned" ? lower(at(n.slot)) : { held: "on hold", waits: "waits for you", paused: "paused" }[s.status] || "";
  return [h("a", { class: "back", href: "#/" }, "All services"),
    h("header", { class: "head" }, h("h1", null, s.title), h("p", null, [s.about, !n && s.version && s.status === "current" && "Up to date."].filter(Boolean).join(". "))),
    h("ol", { class: "route", "aria-label": "Versions" }, h("li", null, s.version || "unknown", h("small", null, "runs now")),
      n && h("li", null, h("span", { class: "to" }, num(s)), h("small", null, when)), n && n.then.map((v) => h("li", null, v, h("small", null, "after that")))),
    ["held", "waits", "new", "unknown"].includes(s.status) || (s.error && s.mode !== "watch") ? h("div", { class: "notice" + (s.status === "held" || s.error ? " notice-bad" : "") },
      h("h2", null, s.status === "held" ? num(s) + " is on hold" : s.status === "waits" ? num(s) + " waits for you" : s.error ? "Belay cannot look after it" : "Not in Belay's care yet"),
      h("p", null, s.status === "held" ? s.held.why : s.error || why(s)), s.status === "held" && h("p", null, s.version + " keeps running. A newer version ends the hold.")) : "",
    world.running && world.running.service === s.id ? runNow() : "",
    buttons.length ? h("div", { class: "row" }, buttons) : "",
    skipped.length ? h("p", { class: "quiet" }, h("br"), "Skipped: " + names(skipped) + ". ", s.can.includes("unskip") && button("Offer again", (e) => act(e.currentTarget, "unskip", { service: s.id }, "On offer again"), "button-plain")) : "",
    h("div", { class: "columns" }, h("div", null,
      review ? h("section", null, h("h2", null, "In short"), h("div", { class: "prose" }, h("p", null, review.summary), review.changes.length ? h("ul", null, review.changes.map((c) => h("li", null, c))) : "",
        h("p", { class: "quiet" }, "Written by an AI agent from the release notes."))) : "",
      n ? h("section", null, h("h2", null, "Migration"), d.steps.length ? h("div", { class: "prose" }, h("p", null, "Belay does this as part of the update, on the copy first:"), h("ul", null, d.steps.map((x) => h("li", null, x))))
        : h("p", { class: "prose" }, breaking.length ? "Nothing is planned beyond the update itself. The notes mention this:" : n.rebuild ? "None. The version stays the same." : "The release notes mention no migration steps."),
      breaking.map((v) => h("div", { class: "version" }, h("h3", { class: "item-name" }, v.version), markdown(v.breaking)))) : "",
      d.notes.length ? h("section", null, h("h2", null, "What changes"), d.notes.map((v, i) => h("details", { class: "version", open: i === 0 && !v.breaking && v.notes.length < 6000, "data-key": v.version }, h("summary", null, v.version, h("span", null, v.published ? "published " + onDay(v.published) : "")),
        v.notes ? markdown(v.notes) : h("p", { class: "quiet" }, "Its publisher wrote no notes."), v.url && h("p", null, h("br"), link(v.url, "Read it at the source"))))) : "",
      h("section", null, h("h2", null, "What happened"), d.history.length ? h("ol", { class: "list" }, d.history.map((r) => past(r, false))) : h("p", { class: "quiet" }, "Nothing yet."))),
    s.mode === "watch" ? h("aside", null, h("section", null, h("h2", null, "Only watched"), h("p", null, s.why || "Belay shows the versions but does not update it."))) :
      h("aside", null, h("section", null, h("h2", null, "How it is kept safe"), h("dl", { class: "facts" },
        h("dt", null, "Backed up before each update"), h("dd", null, f.data.length ? f.data.map((x) => h("div", null, x.replace(/^volume:/, "volume "))) : "It stores nothing"),
        h("dt", null, "Works when"), h("dd", null, (f.check || "").startsWith("http") ? f.check + " answers" : "its log stays clean", f.counts.length ? ", and " + names(f.counts) + " did not fall" : ""),
        h("dt", null, "Waits after a release"), h("dd", null, f.wait_days === 1 ? "1 day" : f.wait_days + " days"),
        h("dt", null, "Fire drill"), h("dd", null, s.drill ? "passed " + lower(at(s.drill)) : "not done yet"),
        h("dt", null, "Backups"), h("dd", null, f.backups ? f.backups + " here, the last " + f.keep + " are kept" : "none yet, the last " + f.keep + " are kept")))))];
}

function report(r) {
  const over = r.status !== "running" && r.status !== "queued";
  const end = { ok: "It went well.", failed: "It did not work out. " + (r.error || ""), refused: "Belay refused. " + (r.error || ""), halted: "Going back failed. " + (r.error || ""), queued: "It starts in a moment.", running: "" }[r.status];
  return [h("a", { class: "back", href: "#/" + r.service }, r.title), h("header", { class: "head" }, h("h1", null, over ? (r.kind === "update" ? r.title + " " + r.version_from + " to " + r.version_to : r.kind === "rollback" ? r.title + " back to " + r.version_to : "Fire drill for " + r.title) : runTitle(r)),
    h("p", null, r.started ? at(r.started) + (r.finished ? ", took " + lasted(r.started, r.finished) : "") + (r.asked_by === "you" ? ", started by you" : ", started by the plan") : "")),
  end && h("div", { class: "notice" + (["failed", "refused", "halted"].includes(r.status) ? " notice-bad" : "") }, h("p", null, ...inline(end)), r.review && r.status !== "ok" && h("p", null, r.review.summary)),
  h("div", { class: "walk" }, walk(r)), r.changes.length ? h("section", null, h("h2", null, "Changed on the way"), h("ul", null, r.changes.map((c) => h("li", null, c)))) : "",
  h("section", null, h("h2", null, "Line by line"), h("pre", { id: "log", tabindex: "0" }, r.log || "Nothing yet."))];
}

// --- keeping the page fresh
function tools() {
  const t = [button(world.checking ? "Looking…" : "Look now", (e) => act(e.currentTarget, "check", {}, "Looking for new versions"), "button-plain"),
    world.paused ? button("Resume all", (e) => act(e.currentTarget, "resume_all", {}, "Updates go on"), "button-plain") : button("Pause all", (e) => act(e.currentTarget, "pause_all", {}, "Nothing updates by itself now"), "button-plain"),
    h("form", { method: "post", action: "/logout" }, h("button", { class: "button button-plain" }, "Sign out"))];
  if (world.checking) t[0].disabled = true;
  $("tools").replaceChildren(...t);
  $("box").textContent = "on " + world.box;
  const n = world.services.filter((s) => ["waits", "held"].includes(s.status)).length + (world.halted ? 1 : 0);
  document.title = (n ? "(" + n + ") " : "") + "Belay";
}

function paint(nodes, key) {
  // unchanged content is left alone: open notes stay open, and a screen reader is not interrupted
  const fresh = h("div", null, nodes), same = key === shown;
  for (const d of fresh.querySelectorAll("details[data-key]")) { const old = same && main.querySelector('details[data-key="' + CSS.escape(d.dataset.key) + '"]'); if (old) d.open = old.open; }
  const text = fresh.innerHTML;
  if (same && main.dataset.text === text) return;
  const log = same && $("log"), stick = !log || log.scrollTop + log.clientHeight > log.scrollHeight - 30, top = log ? log.scrollTop : 0;
  const focus = same && main.contains(document.activeElement) ? [...main.querySelectorAll("a,button,summary")].indexOf(document.activeElement) : -1;
  main.replaceChildren(...fresh.childNodes);
  main.dataset.text = text;
  if ($("log")) $("log").scrollTop = stick ? 1e9 : top;
  if (focus >= 0) main.querySelectorAll("a,button,summary")[focus]?.focus({ preventScroll: true });
  if (!same) { if (shown) { scrollTo(0, 0); main.focus({ preventScroll: true }); } shown = key; }
}

async function refresh() {
  const where = location.hash.replace(/^#\/?/, "");
  try {
    world = await call("overview");
    tools();
    const m = where.match(/^run\/(\d+)$/);
    if (m) paint(report(await call("run?run=" + m[1])), where);
    else if (where && world.services.some((s) => s.id === where)) { detail = await call("detail?service=" + encodeURIComponent(where)); paint(service(detail), where); }
    else paint(home(), "home");
  } catch (e) {
    if (offline || e instanceof TypeError) paint([h("div", { class: "hero" }, h("h1", null, offline ? "The engine does not answer." : "No connection to Belay."),
      h("p", null, offline ? "Your services keep running; only updates stand still. On the server, look at the log of the engine." : "Trying again by itself."))], "offline");
    else paint([h("div", { class: "hero" }, h("h1", null, "That did not load."), h("p", null, e.message + " "), h("p", null, h("a", { href: "#/" }, "All services")))], "error");
  }
}

async function beat() {
  clearTimeout(timer);
  if (!document.hidden) await refresh();
  timer = setTimeout(beat, world && (world.running || world.checking || world.queue.length) ? 1500 : 10000);
}
addEventListener("hashchange", beat);
document.addEventListener("visibilitychange", () => { if (!document.hidden) beat(); });
beat();
