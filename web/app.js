/* The page: talks to app.py and draws the Articles and My EPUBs screens. Text from articles only ever goes
   in through textContent, never as HTML. Looks are in style.css, after DESIGN.md. */
"use strict";

const $ = (id) => document.getElementById(id);
const DAY = 24 * 60 * 60 * 1000;

let articles = []; // newest saved first
let demo = false; // invented articles: their addresses lead nowhere, so they aren't links
let shown = []; // the ones in the list now
const ticked = new Set(); // article ids, in the order they were ticked: the order of the EPUB
let scope = "todo"; // which tab: a key of SCOPES
const tagChoice = new Map(); // tag -> "include" | "exclude"
let suggestedTitle = "";
let face = "contents"; // what the Kindle shows: "contents" or "cover"
let view = "build"; // or "epubs"
let epubs = []; // recorded EPUBs, newest first
let changes = []; // changes made to GoodLinks, newest first
const skipped = new Map(); // EPUB name -> ids of articles unticked there
const reordered = new Map(); // EPUB name -> ids of its articles in the order for the next rebuild
let marking = null; // name of the EPUB whose articles are being ticked as read
const covers = new Map(); // EPUB -> its cover as a data: address, "" if there is none (see coverKey)
const unfolded = new Set(); // names of the EPUBs and undo logs whose articles are shown

// ---------------------------------------------------------------- talking to the app

class AppError extends Error {
  constructor(message, kind) {
    super(message);
    this.kind = kind;
  }
}

async function call(path, body) {
  const options = { headers: { "X-App-Key": sessionStorage.getItem("key") || "" } };
  if (body !== undefined) {
    options.method = "POST";
    options.headers["Content-Type"] = "application/json";
    options.body = JSON.stringify(body);
  }
  let response, data;
  try {
    response = await fetch(path, options);
    data = await response.json();
  } catch {
    throw new AppError("The app isn't running. Start it again from its launcher.", "stopped");
  }
  if (!response.ok) throw new AppError(data.error, data.kind);
  return data;
}

/* Swaps the one-time code in the address for the session key, and takes the code out of the address. */
async function connect() {
  const code = new URLSearchParams(location.hash.slice(1)).get("code");
  if (!code) return;
  history.replaceState(null, "", "/");
  sessionStorage.setItem("key", (await call("/api/session", { code })).key);
}

function showError(error) {
  if (!(error instanceof AppError)) console.error(error);
  const text = error instanceof AppError ? error.message : "Something went wrong on this page.";
  $("message-text").textContent = error.kind === "session"
    ? `${text} Go to the app's Terminal window and press Enter to open a new tab.` : text;
  $("retry").hidden = error.kind === "session";
  $("message").hidden = false;
}

async function load() {
  $("refresh").disabled = true;
  try {
    const library = await call("/api/library");
    articles = library.articles;
    epubs = library.epubs;
    changes = library.history;
    const ids = new Set(articles.map((a) => a.id));
    for (const id of ticked) if (!ids.has(id)) ticked.delete(id);
    demo = library.demo;
    $("demo").hidden = !demo;
    $("message").hidden = true;
    $("tabs").hidden = false;
    showView(view);
  } catch (error) {
    showError(error);
  } finally {
    $("refresh").disabled = false;
  }
}

function showView(name) {
  view = name;
  $("build").hidden = view !== "build";
  $("epubs").hidden = view !== "epubs";
  for (const tab of $("tabs").children) {
    markCurrent(tab, tab.dataset.view === view);
  }
  if (view === "build") render();
  else drawEpubs();
}

$("tabs").addEventListener("click", (event) => {
  if (!event.target.dataset.view) return;
  say("");
  showView(event.target.dataset.view);
  scrollTo(0, 0);
});

// ---------------------------------------------------------------- drawing

function make(tag, className, text) {
  const el = document.createElement(tag);
  if (className) el.className = className;
  if (text !== undefined) el.textContent = text;
  return el;
}

function link(text, href, title) {
  const a = make("a", "", text);
  a.href = href;
  a.title = title;
  return a;
}

function markCurrent(tab, current) {
  if (current) tab.setAttribute("aria-current", "page");
  else tab.removeAttribute("aria-current");
}

const count = (n, one, many = `${one}s`) => `${n} ${n === 1 ? one : many}`;
const chosenArticles = () => inOrder(ticked, articles);
const SCOPE_NAMES = { todo: "To read", exported: "Exported", read: "Read", all: "All" };

/* "ai_tools" -> "AI tools", like export.py's tag_label. */
function tagLabel(tag) {
  const label = tag === UNTAGGED ? "untagged" : tag.replace(/[_-]/g, " ").replace(/\bai\b/gi, "AI");
  return label.charAt(0).toUpperCase() + label.slice(1);
}

function chosenTags(kind) {
  return [...tagChoice].filter(([, k]) => k === kind).map(([tag]) => tag);
}

function currentFilter() {
  const saved = $("saved").value;
  const custom = saved === "custom";
  return {
    ...SCOPES[scope],
    search: $("search").value.trim(),
    include: chosenTags("include"),
    exclude: chosenTags("exclude"),
    starred: $("starred").checked,
    since: custom ? localDay($("since").value) : saved ? Date.now() - Number(saved) * DAY : null,
    until: custom ? localDay($("until").value, 1) : null,
  };
}

function render() {
  const filter = currentFilter();
  shown = articles.filter((a) => matches(a, filter));
  drawFilters(filter);

  const minutes = shown.reduce((sum, a) => sum + (a.minutes || 0), 0);
  $("shown-count").textContent = `${count(shown.length, "article")}, ${formatMinutes(minutes)}`;
  const rows = [];
  let period = "";
  for (const article of shown) {
    if (savedPeriod(article.addedAt) !== period) {
      period = savedPeriod(article.addedAt);
      rows.push(make("h3", "", period));
    }
    rows.push(drawRow(article));
  }
  $("rows").replaceChildren(...rows);
  $("empty").hidden = shown.length > 0;
  $("empty").textContent = articles.length ? "No articles match these filters." : "GoodLinks has no articles.";
  drawTicks();
}

function drawFilters(filter) {
  const anything = { search: "", include: [], exclude: [], starred: false, since: null, until: null };
  $("scopes").replaceChildren(...Object.keys(SCOPES).map((name) => {
    const tab = make("button", "", SCOPE_NAMES[name]);
    tab.type = "button";
    tab.dataset.scope = name;
    tab.append(make("span", "count", String(articles.filter((a) => matches(a, { ...anything, ...SCOPES[name] })).length)));
    markCurrent(tab, name === scope);
    return tab;
  }));
  $("dates").hidden = $("saved").value !== "custom";
  $("reset").hidden = !(filter.search || tagChoice.size || filter.starred || $("saved").value);

  const names = (tags) => tags.map(tagLabel).join(", ");
  const { include, exclude } = filter;
  const words = make("strong", "", include.length ? names(include) : "any");
  $("tags").replaceChildren(include.length > 1 ? "Tags: any of " : "Tags: ", words);
  if (exclude.length) $("tags").append(" but not ", make("strong", "", names(exclude)));
  drawTagMenu(filter);
}

function drawTagMenu(filter) {
  const counts = tagCounts(articles, filter);
  const tags = [...counts.keys()].sort((a, b) => (a === UNTAGGED) - (b === UNTAGGED) || a.localeCompare(b));
  const { tag: focusedTag, kind: focusedKind } = document.activeElement?.dataset || {};
  $("tag-list").replaceChildren(...tags.map((tag) => {
    const choice = tagChoice.get(tag);
    const item = make("li", choice || "");
    const label = make("label");
    const box = make("input");
    box.type = "checkbox";
    box.checked = choice === "include";
    label.append(box, make("span", "name", tagLabel(tag)), make("span", "count", String(counts.get(tag))));
    const minus = make("button", "minus", "−");
    minus.type = "button";
    minus.title = "Leave out";
    minus.setAttribute("aria-label", `Leave out ${tagLabel(tag)}`);
    minus.setAttribute("aria-pressed", String(choice === "exclude"));
    for (const [el, kind] of [[box, "include"], [minus, "exclude"]]) Object.assign(el.dataset, { tag, kind });
    item.append(label, minus);
    return item;
  }));
  if (focusedKind) [...$("tag-list").querySelectorAll("[data-kind]")].find((el) => el.dataset.tag === focusedTag && el.dataset.kind === focusedKind)?.focus();
  $("tags-clear").disabled = !tagChoice.size;
}

/* An article in a list: title, summary, details; its length and date on the right. `change`: what was done to it,
   below. `tickable`: a box in front; the caller handles the clicks. */
function drawArticle(article, { element = "article", summary = true, exported = true, tickable = true, change = "" } = {}) {
  const item = make(element, `item${tickable ? " tickable" : ""}`);
  const main = make("div");
  const heading = make("div", "heading");
  heading.append(make("h4", "clamp", article.title));
  if (article.starred) heading.append(make("span", "star", "★"));
  main.append(heading);
  if (summary && article.summary) main.append(make("p", "summary clamp", article.summary));
  if (!article.gone) main.append(drawDetails(article, exported));
  if (change) {
    main.append(make("p", "change", change));
    item.classList.add("changed");
  }

  if (tickable) {
    const box = make("input");
    box.type = "checkbox";
    box.setAttribute("aria-label", `Tick ${article.title}`);
    item.append(box);
  }
  const side = make("div", "side");
  if (!article.gone) {
    side.append(make("span", "", article.minutes === null ? "? min" : formatMinutes(article.minutes)), make("span", "", shortDate(article.addedAt)));
  }
  item.append(main, side);
  return item;
}

function drawDetails(article, exported) {
  const details = make("p", "details");
  // Only web addresses become links: a saved "javascript:" address must never be clickable.
  const isWeb = /^https?:\/\//i.test(article.url);
  if (isWeb && demo) {
    details.append(make("span", "", article.site));
  } else if (isWeb) {
    const site = link(article.site || "website", article.url, "Open the web page");
    site.target = "_blank";
    site.rel = "noopener noreferrer";
    details.append(site);
  }
  details.append(make("span", "", article.tags.map(tagLabel).join(", ") || tagLabel(UNTAGGED)));
  if (article.read) details.append(make("span", "state", "read"));
  if (exported && article.exported) {
    const state = make("span", "state", "exported");
    state.title = `In: ${article.exportedIn.join(", ")}`;
    details.append(state);
  }
  if (isWeb && !demo) {
    details.append(link("Open in GoodLinks", `goodlinks://x-callback-url/open?url=${encodeURIComponent(article.url)}`, ""));
  }
  return details;
}

function drawRow(article) {
  const row = drawArticle(article);
  row.classList.add("row");
  row.dataset.id = article.id;
  return row;
}

function shortDate(value) {
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return "?";
  const thisYear = date.getFullYear() === new Date().getFullYear();
  return date.toLocaleDateString("en-US", { month: "short", day: "numeric", ...(thisYear ? {} : { year: "numeric" }) });
}

/* The heading an article comes under. */
function savedPeriod(value) {
  const days = (Date.now() - Date.parse(value)) / DAY;
  return days < 7 ? "Last 7 days" : days < 30 ? "Last 30 days" : days < 90 ? "Last 90 days" : "Older";
}

/* Everything that depends on the ticks: the rows' marks, the box above them and the EPUB being made.
   `added`: an article to bring into view in the EPUB's list. */
function drawTicks(added) {
  for (const row of $("rows").querySelectorAll(".row")) {
    const on = ticked.has(row.dataset.id);
    row.classList.toggle("on", on);
    row.querySelector("input").checked = on;
  }
  const shownTicked = shown.filter((a) => ticked.has(a.id)).length;
  $("tick-all").checked = shown.length > 0 && shownTicked === shown.length;
  $("tick-all").indeterminate = shownTicked > 0 && shownTicked < shown.length;
  $("tick-all").disabled = !shown.length;

  const chosen = chosenArticles();
  const unknown = chosen.filter((a) => a.minutes === null).length;
  const minutes = chosen.reduce((sum, a) => sum + (a.minutes || 0), 0);
  $("kindle-list").replaceChildren(...chosen.map((article) => {
    const item = make("li");
    item.dataset.id = article.id;
    const remove = make("button", "remove", "×");
    remove.type = "button";
    remove.title = "Remove";
    remove.setAttribute("aria-label", `Remove ${article.title}`);
    item.append(make("span", "clamp", article.title), make("span", "count", article.minutes === null ? "?" : formatMinutes(Math.max(1, article.minutes)).replace(/ (?=h|min)/g, "")));
    const tools = make("span", "tools");
    if (chosen.length > 1) tools.append(...moveButtons(article, chosen, moveTicked));
    tools.append(remove);
    item.append(tools);
    return item;
  }));
  if (!chosen.length) $("kindle-list").append(make("li", "", "Tick articles and they appear here, in the order you tick them."));
  showOnKindle([...$("kindle-list").children].find((li) => added && li.dataset.id === added));
  fadeKindle();
  $("kindle-sum").replaceChildren(make("span", "", count(chosen.length, "article")),
    make("span", "", formatMinutes(minutes) + (unknown ? ` + ${unknown} unknown` : "")));

  const again = chosen.filter((a) => a.exported);
  $("again").hidden = !again.length;
  const names = again.slice(0, 3).map((a) => `${a.title} (${a.exportedIn.join(", ")})`).join("; ");
  $("again-text").textContent = `Already in an earlier EPUB: ${names}${again.length > 3 ? `; and ${again.length - 3} more` : ""}.`;
  $("again-untick").textContent = again.length === 1 ? "Leave it out" : `Leave these ${again.length} out`;
  const pages = chosen.map((a) => a.page).filter((p) => p !== null);
  const copies = pages.length - new Set(pages).size;
  $("copies").hidden = !copies;
  $("copies").textContent = `${count(copies, "is a second copy", "are second copies")} of another ticked article and will be left out.`;
  $("build-button").disabled = $("clear").disabled = !chosen.length;
  $("build-button").textContent = chosen.length ? `Build EPUB with ${count(chosen.length, "article")}` : "Build EPUB";
  $("make-error").hidden = true;
  suggestTitle();
}

/* Buttons that move an article up or down in a list. At the ends they only look disabled, so that they keep the focus.
   A move can leave the mouse over another row. Until the mouse moves or scrolls, clicks are for the same article. */
let lastMove = null; // {id, step, x, y}
addEventListener("wheel", () => { lastMove = null; }, { passive: true });
function moveButtons(article, list, move) {
  return [[-1, "↑", "up", list[0]], [1, "↓", "down", list.at(-1)]].map(([step, sign, where, end]) => {
    const el = button(sign, "quiet", ({ detail, clientX: x, clientY: y }) => { // detail: 0 for a key press
      const again = detail && lastMove && lastMove.step === step && lastMove.x === x && lastMove.y === y
        && list.some((a) => a.id === lastMove.id);
      lastMove = { id: again ? lastMove.id : article.id, step, x, y };
      move(lastMove.id, step);
    });
    el.title = `Move ${where}`;
    el.dataset.step = step;
    el.setAttribute("aria-label", `Move ${article.title} ${where}`);
    el.setAttribute("aria-disabled", String(article.id === end.id));
    return el;
  });
}

/* Moves a row by redrawing its list. Then scrolls as far as it can to where the row was, and gives its button the focus
   again, so that the next click or Enter moves the same row once more. */
function moveRow(find, step, scroller, redraw) {
  const { top } = find().getBoundingClientRect();
  redraw();
  const row = find();
  scroller.scrollTop += row.getBoundingClientRect().top - top;
  row.querySelector(`[data-step="${step}"]`).focus({ preventScroll: true });
}

function moveTicked(id, step) {
  moveRow(() => $("kindle-list").querySelector(`[data-id="${CSS.escape(id)}"]`), step, $("kindle-list"), () => {
    const order = moved(ticked, id, step);
    ticked.clear();
    for (const each of order) ticked.add(each);
    note("");
    drawTicks();
  });
}

/* Scrolls the Kindle's list to an article, and only that list: scrollIntoView() would also move the column around it,
   away from the Build button. */
function showOnKindle(item) {
  if (!item) return;
  const list = $("kindle-list").getBoundingClientRect(), { top, bottom } = item.getBoundingClientRect();
  $("kindle-list").scrollTop += Math.min(0, top - list.top) + Math.max(0, bottom - list.bottom);
}

/* A fade at the bottom of the list while there is more to scroll to. */
function fadeKindle() {
  const list = $("kindle-list");
  $("kindle-more").classList.toggle("more", list.scrollHeight - list.scrollTop - list.clientHeight > 4);
}
$("kindle-list").addEventListener("scroll", fadeKindle);

function buildRequest() {
  const chosen = chosenArticles();
  let tags = chosenTags("include").filter((t) => t !== UNTAGGED);
  if (!tags.length && chosen.length > 1) { // no tag chosen: name the EPUB after what is in it, if that's short
    const first = [...new Set(chosen.map((a) => a.tags[0]))];
    if (first.length <= 2 && !first.includes(undefined)) tags = first;
  }
  return { ids: chosen.map((a) => a.id), tags };
}

/* Asks the app which title the EPUB would get. Waits a moment, so ticking quickly asks only once. */
function suggestTitle() {
  clearTimeout(suggestTitle.timer);
  if (!ticked.size) {
    suggestedTitle = "";
    drawTitle();
    return;
  }
  suggestTitle.timer = setTimeout(async () => {
    const request = buildRequest();
    if (!request.ids.length) return;
    try {
      const { title } = await call("/api/preview", request);
      if (request.ids.join() !== chosenArticles().map((a) => a.id).join()) return; // ticked more meanwhile
      suggestedTitle = title;
      drawTitle();
    } catch (error) {
      showError(error);
    }
  }, 150);
}

function drawTitle() {
  $("book-title").placeholder = suggestedTitle;
  $("kindle-title").textContent = $("book-title").value.trim() || suggestedTitle || "New EPUB";
  $("kindle-clock").textContent = new Date().toLocaleTimeString("en-US", { hour: "numeric", minute: "2-digit" });
  drawCover();
}
$("book-title").addEventListener("input", drawTitle);

/* The cover the EPUB would get. The app draws it, which takes a moment, so only the latest one asked for is
   shown, and the old one stays until then. */
function drawCover() {
  clearTimeout(drawCover.timer);
  for (const tab of $("faces").children) markCurrent(tab, tab.dataset.face === face);
  $("cover").hidden = face !== "cover";
  if (face !== "cover") return;
  if (!ticked.size) {
    drawCover.latest = "";
    showCover("", "Tick articles to see their cover.");
    return;
  }
  drawCover.timer = setTimeout(async () => {
    const request = JSON.stringify({ ...buildRequest(), title: $("book-title").value });
    if (request === drawCover.shown) return;
    drawCover.latest = request;
    if ($("cover-image").hidden) showCover("", "Drawing the cover…");
    try {
      const { image } = await call("/api/cover", JSON.parse(request));
      if (drawCover.latest !== request || !ticked.size) return;
      showCover(image, "");
      drawCover.shown = request;
    } catch (error) {
      if (drawCover.latest === request) showCover("", error.message);
    }
  }, 300);
}

function showCover(image, text) {
  drawCover.shown = "";
  $("cover-image").hidden = !image;
  if (image) $("cover-image").src = image;
  $("cover-image").alt = image ? `Cover of ${$("kindle-title").textContent}` : "";
  $("cover-note").textContent = text;
}

$("faces").addEventListener("click", (event) => {
  if (!event.target.dataset.face) return;
  face = event.target.dataset.face;
  drawCover();
  fadeKindle();
});

/* Titles and summaries end in "…" after two lines. Pointing at a cut one shows all of it (not on the Kindle). */
let tipTimer = 0;
function hideTip() {
  clearTimeout(tipTimer);
  if ($("tip").matches(":popover-open")) $("tip").hidePopover();
}
document.addEventListener("pointerover", (event) => {
  const text = event.target.closest(".clamp");
  hideTip();
  if (!text || text.closest(".kindle") || text.scrollHeight <= text.clientHeight + 1) return;
  tipTimer = setTimeout(() => {
    if (!text.isConnected) return;
    const { left, top, bottom } = text.getBoundingClientRect();
    $("tip").textContent = text.textContent;
    $("tip").showPopover();
    const { width, height } = $("tip").getBoundingClientRect();
    $("tip").style.left = `${Math.max(8, Math.min(left, innerWidth - width - 24))}px`;
    $("tip").style.top = `${bottom + 4 + height < innerHeight ? bottom + 4 : Math.max(8, top - height - 4)}px`;
  }, 300);
});
for (const type of ["scroll", "pointerdown", "keydown"]) addEventListener(type, hideTip, { capture: true, passive: true });

// ---------------------------------------------------------------- reacting

function note(text) {
  $("note").textContent = text;
}

function setTick(id, on) {
  if (on) ticked.add(id);
  else ticked.delete(id);
}

function changed() {
  note("");
  render();
}

for (const id of ["search", "since", "until"]) $(id).addEventListener("input", changed);
for (const id of ["saved", "starred"]) $(id).addEventListener("change", changed);

$("scopes").addEventListener("click", (event) => {
  const tab = event.target.closest("[data-scope]");
  if (!tab) return;
  scope = tab.dataset.scope;
  changed();
  $("scopes").querySelector("[aria-current]").focus();
});

$("tag-list").addEventListener("click", (event) => {
  const { tag, kind } = event.target.dataset;
  if (!kind) return; // a click on the label arrives again as a click on its box
  if (tagChoice.get(tag) === kind) tagChoice.delete(tag);
  else tagChoice.set(tag, kind);
  changed();
});

$("tags-clear").addEventListener("click", () => {
  tagChoice.clear();
  changed();
});

$("tag-menu").addEventListener("beforetoggle", (event) => {
  if (event.newState !== "open") return;
  const { left, bottom } = $("tags").getBoundingClientRect();
  $("tag-menu").style.left = `${left + scrollX}px`;
  $("tag-menu").style.top = `${bottom + scrollY + 4}px`;
});

$("reset").addEventListener("click", () => {
  for (const id of ["search", "saved", "since", "until"]) $(id).value = "";
  $("starred").checked = false;
  tagChoice.clear();
  changed();
});

document.addEventListener("keydown", (event) => {
  if (event.key !== "/" || view !== "build" || $("dialog").open || event.target.closest("input, select")) return;
  event.preventDefault();
  $("search").focus();
});

$("rows").addEventListener("click", (event) => {
  const row = event.target.closest(".row");
  if (!row || event.target.closest("a") || String(getSelection())) return; // a link, or selecting text
  const { id } = row.dataset;
  setTick(id, !ticked.has(id));
  note("");
  drawTicks(id);
});

$("kindle-list").addEventListener("click", (event) => {
  if (!event.target.closest(".remove")) return;
  ticked.delete(event.target.closest("li").dataset.id);
  note("");
  drawTicks();
  $("kindle-list").focus();
});

$("tick-all").addEventListener("change", () => {
  for (const article of shown) setTick(article.id, $("tick-all").checked);
  note("");
  drawTicks();
});

$("clear").addEventListener("click", () => {
  ticked.clear();
  $("book-title").value = "";
  note("");
  drawTicks();
});

$("again-untick").addEventListener("click", () => {
  for (const article of chosenArticles()) if (article.exported) ticked.delete(article.id);
  drawTicks();
});

function fillUp() {
  if (!$("hours").reportValidity() || !$("hours").value) return;
  const result = fill(shown, chosenArticles(), Number($("hours").value) * 60);
  for (const id of result.add) ticked.add(id);
  const left = [
    result.over && `${result.over} didn't fit`,
    result.duplicates && count(result.duplicates, "duplicate"),
    result.unknown && `${result.unknown} of unknown length`,
  ].filter(Boolean).join(", ");
  note((result.add.length ? `Added ${result.add.length}.` : "Nothing added.") + (left ? ` Left out: ${left}.` : ""));
  drawTicks();
}
$("fill").addEventListener("click", fillUp);
$("hours").addEventListener("keydown", (event) => {
  if (event.key !== "Enter") return; // Enter here means Fill, not Build
  event.preventDefault();
  fillUp();
});

function drawTheme() {
  $("theme").textContent = document.documentElement.dataset.theme === "dark" ? "Light" : "Dark";
  $("theme").title = `Switch to the ${$("theme").textContent.toLowerCase()} theme`;
}
$("theme").addEventListener("click", () => {
  const theme = document.documentElement.dataset.theme === "dark" ? "light" : "dark";
  document.documentElement.dataset.theme = theme;
  drawTheme();
  call("/api/theme", { theme }).catch(showError);
});
drawTheme();

$("refresh").addEventListener("click", () => {
  note("");
  load();
});
$("retry").addEventListener("click", load);

$("quit").addEventListener("click", async () => {
  try {
    await call("/api/quit", {});
  } catch (error) {
    if (error.kind !== "stopped") {
      showError(error);
      return;
    }
  }
  sessionStorage.removeItem("key");
  document.body.replaceChildren(make("p", "goodbye", "The app has stopped. You can close this tab and its Terminal window."));
});

// ---------------------------------------------------------------- building

/* The dialog asks before an action ("confirm") or shows a rebuild ("working", "result"). */
function showDialog(state, title) {
  for (const name of ["confirm", "working", "result"]) if ($("dialog").contains($(name))) $(name).hidden = name !== state;
  $("dialog").dataset.state = state;
  $("dialog-title").textContent = title;
  if (!$("dialog").open) $("dialog").showModal();
}

/* Progress and result appear where the job was started: a build under the Kindle, a rebuild in the dialog. */
function showJob(job, state, title) {
  const inPanel = job.kind === "build";
  for (const name of ["working", "result"]) (inPanel ? $("job") : $("dialog")).append($(name));
  $("make").hidden = inPanel;
  $("job").hidden = !inPanel;
  if (!inPanel) {
    showDialog(state, title);
    return;
  }
  $("job-title").textContent = title;
  $("working").hidden = state !== "working";
  $("result").hidden = state !== "result";
}

function hideJob() {
  if ($("dialog").open) $("dialog").close();
  $("job").hidden = $("working").hidden = $("result").hidden = true;
  $("make").hidden = false;
}

$("make").addEventListener("submit", async (event) => {
  event.preventDefault();
  if (!ticked.size) return;
  $("build-button").disabled = true;
  try {
    const job = await call("/api/build", { ...buildRequest(), title: $("book-title").value });
    follow(job).catch(showError);
  } catch (error) {
    $("make-error").textContent = error.message;
    $("make-error").hidden = false;
    $("build-button").disabled = false;
  }
});

/* Shows a build's progress until it's finished, then its result. */
async function follow(job) {
  while (job.state === "running") {
    showJob(job, "working", `${job.kind === "rebuild" ? "Rebuilding" : "Building"} “${job.title}”`);
    $("stage").textContent = job.total ? `${job.stage}: ${job.done} of ${job.total}` : `${job.stage}…`;
    $("item").textContent = job.item || "\u00a0";
    if (job.total) {
      $("progress").max = job.total;
      $("progress").value = job.done;
    } else {
      $("progress").removeAttribute("value"); // no known length: an animated bar
    }
    await new Promise((resolve) => setTimeout(resolve, 500));
    try {
      job = (await call("/api/job")).job;
    } catch (error) {
      job = { ...job, state: "failed", error: error.message, books: [], left_out: [], notes: [] };
    }
    if (!job) { // closed in another tab
      hideJob();
      return;
    }
  }
  showResult(job);
}

function showResult(job) {
  const failed = job.books.filter((b) => b.check === "failed");
  const rebuilt = job.kind === "rebuild";
  const title = job.state === "failed" ? `The ${job.kind} stopped` : failed.length ? "The EPUB failed its check"
    : rebuilt ? "The EPUB is rebuilt"
    : `Your EPUB${job.books.length > 1 ? "s are" : " is"} ready`;
  const lines = job.notes.reduce((sum, n) => sum + n.lines.length, 0);
  const parts = job.books.map((book) => drawBook(book, rebuilt));
  if (job.books.length > 1) parts.unshift(make("p", "", `Split into ${job.books.length} parts, because Send to Kindle has a size limit.`));
  if (job.left_out.length) parts.push(foldedList("Articles left out", [{ lines: job.left_out }], true));
  if (lines) parts.push(foldedList(`${count(lines, "note")} on what looks different in the EPUB`, job.notes, false));
  $("result-body").replaceChildren(...parts);
  $("result-error").hidden = !job.error;
  $("result-error").textContent = job.error;
  showJob(job, "result", title);
  // A good build used up the ticks, left-out copies included. Otherwise keep what still has to be built.
  if (rebuilt) return;
  if (job.state === "done" && !failed.length) {
    for (const id of job.ids) ticked.delete(id);
    $("book-title").value = "";
  } else for (const book of job.books) if (book.check !== "failed") for (const id of book.articles) ticked.delete(id);
  if (view === "build") render();
}

function drawBook(book, rebuilt) {
  const box = make("section", book.check === "failed" ? "book failed" : "book");
  box.append(make("h3", "", book.title));
  const checked = { passed: "passed EPUBCheck", failed: "failed EPUBCheck", "not installed": "not checked: EPUBCheck isn't installed" };
  box.append(make("p", "hint", [count(book.articles.length, "article"), count(book.images, "image"), book.mb ? `${book.mb} MB` : "under 0.1 MB",
    checked[book.check]].join(" · ")), make("p", "file", book.name));
  if (book.coverError) box.append(make("p", "warning-text", `It has no cover: ${book.coverError}`));
  if (book.check === "failed") {
    box.append(make("p", "", (rebuilt ? "The earlier file and its record are unchanged. "
      : "Send to Kindle may reject this file. It isn't recorded as exported, so its articles stay available. ")
      + `Ask your AI assistant to fix the problem, then ${rebuilt ? "rebuild" : "build"} it again.`),
    foldedList("What EPUBCheck reported", [{ lines: book.messages }], false));
  }
  const actions = make("div", "buttons");
  const reveal = make("button", "", "Show in Finder");
  reveal.type = "button";
  reveal.addEventListener("click", async () => {
    $("result-error").hidden = true;
    try {
      await call("/api/reveal", { name: book.name });
    } catch (error) {
      $("result-error").textContent = error.message;
      $("result-error").hidden = false;
    }
  });
  actions.append(reveal);
  if (book.check !== "failed") {
    const send = link("Open Send to Kindle", "https://www.amazon.com/sendtokindle", "Amazon's upload page");
    send.target = "_blank";
    send.rel = "noopener noreferrer";
    actions.append(send);
  }
  box.append(actions);
  if (book.check !== "failed") {
    box.append(make("p", "hint", "To send it, drag the file from Finder onto the Send to Kindle page."
      + (rebuilt ? " Delete the old copy on your Kindle if it shows up twice." : "")));
  }
  return box;
}

/* A section that folds away: groups of {title, lines}. */
function foldedList(summary, groups, open) {
  const details = make("details");
  details.open = open;
  details.append(make("summary", "", summary));
  for (const group of groups) {
    if (group.title) details.append(make("h4", "", group.title));
    const list = make("ul");
    list.append(...group.lines.map((line) => make("li", "", line)));
    details.append(list);
  }
  return details;
}

async function closeResult() {
  hideJob();
  note("");
  try {
    await call("/api/job/close", {});
  } catch (error) {
    showError(error);
    return;
  }
  load(); // the built articles now count as exported
}

$("result-done").addEventListener("click", closeResult);
$("dialog").addEventListener("cancel", (event) => { // Esc
  const state = $("dialog").dataset.state;
  if (!(state === "confirm" && !$("confirm-cancel").disabled)) event.preventDefault();
  if (state === "result") closeResult();
});

// ---------------------------------------------------------------- My EPUBs

function say(text, isError = false) {
  $("epubs-status").textContent = text;
  $("epubs-status").classList.toggle("error", isError);
  $("epubs-status").hidden = !text;
}

/* Asks before an action. `action` runs on OK; an error is shown and leaves only Cancel. */
function confirmAction(title, body, label, action) {
  $("confirm-body").replaceChildren(...body);
  $("confirm-error").hidden = true;
  $("confirm-ok").textContent = label;
  $("confirm-ok").hidden = false;
  $("confirm-ok").disabled = $("confirm-cancel").disabled = false;
  $("confirm-ok").onclick = async () => {
    $("confirm-ok").disabled = $("confirm-cancel").disabled = true;
    $("confirm-ok").textContent = "Working…";
    try {
      await action();
    } catch (error) {
      $("confirm-error").textContent = error.message;
      $("confirm-error").hidden = false;
      $("confirm-ok").hidden = true;
    } finally {
      $("confirm-cancel").disabled = false;
    }
  };
  showDialog("confirm", title);
  $("confirm-cancel").focus();
}

$("confirm-cancel").addEventListener("click", () => {
  $("dialog").close();
  if (!$("confirm-error").hidden) load(); // the lists may be out of date
});

function titleList(titles) {
  const list = make("ul", "titles");
  list.append(...titles.map((title) => make("li", "", title)));
  return list;
}

function button(text, className, action) {
  const el = make("button", className, text);
  el.type = "button";
  el.addEventListener("click", (event) => {
    say("");
    Promise.resolve(action(event)).catch((error) => say(error.message, true));
  });
  return el;
}

function drawEpubs() {
  const byId = new Map(articles.map((a) => [a.id, a]));
  $("epub-list").replaceChildren(...epubs.map((epub) => drawEpub(epub, byId)));
  $("no-epubs").hidden = epubs.length > 0;
  loadCovers();
  const newest = changes.find((c) => !c.undone);
  $("history").replaceChildren(...changes.map((change) => drawChange(change, change === newest, byId)));
  $("no-history").hidden = changes.length > 0;
}

const coverKey = (epub) => `${epub.name} ${epub.built}`; // a rebuilt EPUB gets a new cover

/* Fetches the covers not seen yet, one after the other, and puts them in place. */
async function loadCovers() {
  if (loadCovers.running) return;
  loadCovers.running = true;
  for (let epub; (epub = epubs.find((e) => !covers.has(coverKey(e))));) {
    const key = coverKey(epub);
    try {
      covers.set(key, (await call("/api/epub-cover", { name: epub.name })).image);
    } catch {
      covers.set(key, ""); // only a picture is missing: the empty frame stays
    }
    const frame = $("epub-list").querySelector(`[data-cover="${CSS.escape(key)}"]`);
    if (frame) showThumb(frame, covers.get(key));
  }
  loadCovers.running = false;
}

function showThumb(frame, image) {
  if (!image) return;
  const img = make("img");
  img.src = image;
  img.alt = "";
  frame.replaceChildren(img);
}

/* One entry of the catalogue: a title with facts, buttons, and its articles, which start folded away.
   `key` names it. `open`: show the articles whatever was chosen, without a button to fold them. `thumb`: a small cover. */
function drawEntry(title, facts, key, buttons, items, { open = false, thumb = null } = {}) {
  const shown = open || unfolded.has(key);
  if (!open && items.length) {
    const fold = button(shown ? "Hide articles" : `Show ${count(items.length, "article")}`, "", () => {
      if (!unfolded.delete(key)) unfolded.add(key);
      drawEpubs();
      $("epubs").querySelector(`[data-fold="${CSS.escape(key)}"]`).focus({ preventScroll: true });
    });
    fold.dataset.fold = key;
    fold.setAttribute("aria-expanded", String(shown));
    buttons.prepend(fold);
  }
  const entry = make("article", "entry");
  const about = make("div");
  about.append(title, ...facts);
  const left = make("div", "about");
  left.append(...(thumb ? [thumb] : []), about);
  const right = make("div");
  right.append(buttons);
  if (shown) {
    const list = make("ul");
    list.append(...items);
    right.append(list);
  }
  entry.append(left, right);
  return entry;
}

/* The order chosen for an EPUB's next rebuild; null if it's the recorded one, or its articles have changed since. */
function newOrder(epub) {
  const order = reordered.get(epub.name);
  if (!order || order.length !== epub.articles.length || !order.every((id) => epub.articles.includes(id))) return null;
  return order.join() === epub.articles.join() ? null : order;
}

function moveInEpub(epub, id, step) {
  const row = `[data-epub="${CSS.escape(epub.name)}"][data-id="${CSS.escape(id)}"]`;
  moveRow(() => $("epub-list").querySelector(row), step, document.scrollingElement, () => {
    reordered.set(epub.name, moved(newOrder(epub) || epub.articles, id, step));
    drawEpubs();
  });
}

function drawEpub(epub, byId) {
  const order = newOrder(epub);
  const own = (order || epub.articles).map((id) => byId.get(id) || { id, gone: true, title: "No longer in GoodLinks", minutes: null });
  if (!skipped.has(epub.name)) { // once marked read, what is still unread was left out on purpose
    skipped.set(epub.name, new Set(epub.markedRead ? own.filter((a) => !a.read).map((a) => a.id) : []));
  }
  const left = skipped.get(epub.name);
  const unread = own.filter((a) => !a.gone && !a.read);
  const ticking = marking === epub.name;
  const minutes = own.reduce((sum, a) => sum + (a.minutes || 0), 0);

  const facts = make("p", "facts", [shortDate(epub.built), count(own.length, "article"), formatMinutes(minutes),
    epub.mb === null ? "file moved or deleted" : epub.mb ? `${epub.mb} MB` : "under 0.1 MB"].join(" · "));
  facts.append(make("br"), ticking ? "Untick the ones you skipped."
    : epub.markedRead ? make("span", "done", `Marked read ${shortDate(epub.markedRead)}`) : "Not marked read yet");
  if (order) facts.append(make("br"), make("span", "done", "New order: rebuild to put it in the file"));

  const buttons = make("div", "buttons");
  if (ticking) {
    const mark = button("", "primary", () => askMarkRead(epub, left));
    const refresh = () => {
      const chosen = unread.filter((a) => !left.has(a.id)).length;
      mark.textContent = chosen ? `Mark ${chosen} read…` : "Mark read…";
      mark.disabled = !chosen;
    };
    refresh();
    buttons.addEventListener("ticked", refresh);
    buttons.append(mark, button("Cancel", "", () => setMarking(null)));
  } else {
    // With nothing left to tick, there is only the EPUB itself to record as read.
    if (unread.length) buttons.append(button("Mark read", "", () => setMarking(epub.name)));
    else if (!epub.markedRead) buttons.append(button("Record as read…", "", () => askMarkRead(epub, left)));
    if (epub.mb !== null) buttons.append(button("Show in Finder", "", () => call("/api/reveal", { name: epub.name })));
    if (order) {
      buttons.append(button("Rebuild in this order…", "primary", () => askRebuild(epub)), button("Reset order", "", () => {
        reordered.delete(epub.name);
        drawEpubs();
      }));
    } else buttons.append(button("Rebuild…", "", () => askRebuild(epub)));
    buttons.append(button("Forget…", "", () => askForget(epub)));
  }

  const movable = own.length > 1 && own.some((a) => !a.gone); // otherwise there is nothing to reorder or rebuild
  const items = own.map((article) => {
    const item = drawArticle(article, { element: "li", summary: false, exported: false, tickable: ticking });
    item.classList.toggle("dim", Boolean(article.gone || article.read));
    if (!ticking) {
      if (!movable) return item;
      Object.assign(item.dataset, { epub: epub.name, id: article.id });
      item.classList.add("movable");
      const moves = make("div", "moves");
      moves.append(...moveButtons(article, own, (id, step) => moveInEpub(epub, id, step)));
      item.append(moves);
      return item;
    }
    const box = item.querySelector("input");
    box.disabled = Boolean(article.gone || article.read);
    const redraw = () => {
      box.checked = !article.gone && (article.read || !left.has(article.id));
      item.classList.toggle("on", box.checked && !box.disabled);
    };
    redraw();
    item.addEventListener("click", (event) => {
      if (box.disabled || event.target.closest("a")) return;
      if (!left.delete(article.id)) left.add(article.id);
      setTimeout(redraw); // after the browser's own change to the box
      buttons.dispatchEvent(new Event("ticked"));
    });
    return item;
  });
  const thumb = make("div", "thumb");
  thumb.dataset.cover = coverKey(epub);
  showThumb(thumb, covers.get(coverKey(epub)));
  return drawEntry(make("h2", "", epub.title), [facts, make("p", "file hint", epub.name)], epub.name, buttons, items,
    { open: ticking, thumb });
}

function setMarking(name) {
  marking = name;
  drawEpubs();
  $("epub-list").querySelector("input:not(:disabled)")?.focus({ preventScroll: true });
}

async function askMarkRead(epub, left) {
  const request = { name: epub.name, except: [...left] };
  const preview = await call("/api/mark-read/preview", request);
  const body = [];
  if (preview.mark.length) {
    body.push(make("p", "", preview.mark.length === 1 ? "This article will be marked read in GoodLinks:"
      : `These ${preview.mark.length} articles will be marked read in GoodLinks:`), titleList(preview.mark.map((a) => a.title)));
  } else {
    body.push(make("p", "", "Nothing changes in GoodLinks. The EPUB is only recorded as read here."));
  }
  if (preview.unread.length) {
    body.push(make("p", "", `${count(preview.unread.length, "stays", "stay")} unread:`), titleList(preview.unread.map((a) => a.title)));
  }
  const rest = [preview.already.length && `${preview.already.length} already read`, preview.gone && `${preview.gone} no longer in GoodLinks`];
  if (rest.some(Boolean)) body.push(make("p", "hint", `Also in this EPUB: ${rest.filter(Boolean).join(", ")}.`));
  if (preview.mark.length) body.push(make("p", "hint", "You can undo this below, under Changes made to GoodLinks."));
  confirmAction(`Mark “${epub.title}” read?`, body, preview.mark.length ? `Mark ${preview.mark.length} read` : "Record as read", async () => {
    const { marked } = await call("/api/mark-read", { ...request, expect: preview.mark.map((a) => a.id) });
    skipped.delete(epub.name);
    marking = null;
    await finish(marked ? `${count(marked, "article")} marked read in GoodLinks.` : "Recorded as read.");
  });
}

/* After a confirmed action: close the dialog, reload the lists, say what happened. */
async function finish(text) {
  $("dialog").close();
  await load();
  say(text);
}

function askForget(epub) {
  const elsewhere = articles.filter((a) => epub.articles.includes(a.id) && a.exportedIn.length > 1).length;
  const body = [make("p", "", `${count(epub.articles.length, "article")} can go into a new EPUB again`
    + (elsewhere ? `, except ${elsewhere} that ${elsewhere === 1 ? "is" : "are"} also in another EPUB.` : ".")),
  make("p", "", "GoodLinks isn't changed, and the file isn't deleted.")];
  if (!epub.markedRead) {
    body.push(make("p", "", "If you have read it, mark it read first: afterwards the app no longer knows which articles were in it."));
  }
  confirmAction(`Forget “${epub.title}”?`, body, "Forget", async () => {
    await call("/api/forget", { name: epub.name });
    skipped.delete(epub.name);
    await finish(`Forgot ${epub.name}.`);
  });
}

function askRebuild(epub) {
  const gone = epub.articles.filter((id) => !articles.some((a) => a.id === id)).length;
  const kept = epub.articles.length - gone, order = newOrder(epub);
  if (!kept) return say(`${epub.name} can't be rebuilt: none of its articles are in GoodLinks any more.`, true);
  const body = [make("p", "", gone
    ? `Builds ${epub.name} again from ${kept} of its ${count(epub.articles.length, "article")}, as they are in GoodLinks now. `
      + `${count(gone, "article is", "articles are")} no longer in GoodLinks and will be left out.`
    : `Builds ${epub.name} again from the same ${count(kept, "article")}, as they are in GoodLinks now.`),
  ...(order ? [make("p", "", "The articles go in the new order you chose.")] : []),
  make("p", "", epub.mb === null ? "The file isn't in the out folder now; this brings it back."
    : "The new file replaces the old one only if it passes EPUBCheck.")];
  confirmAction(`Rebuild “${epub.title}”?`, body, "Rebuild", async () => {
    follow(await call("/api/rebuild", { name: epub.name, order }));
  });
}

function drawChange(change, canUndo, byId) {
  const read = change.changes.filter((c) => c.read).length;
  const tagged = change.changes.filter((c) => c.tags).length;
  const epub = epubs.find((e) => e.name === change.epub);
  const what = [tagged && `Changed the tags of ${count(tagged, "article")}`, read && `${tagged ? "marked" : "Marked"} ${count(read, "article")} read`];
  const title = what.filter(Boolean).join(", ") || "Changed nothing";
  const about = change.epub ? `EPUB: ${epub ? epub.title : change.epub}` : "Library cleanup";
  const time = new Date(change.applied).toLocaleTimeString("en-US", { hour: "numeric", minute: "2-digit" });
  const facts = make("p", "facts", about);
  facts.append(make("br"), `${shortDate(change.applied)}, ${time}`);
  if (change.undone) facts.append(make("br"), make("span", "done", `Undone ${shortDate(change.undone)}`));

  const items = change.changes.map((c) => {
    const article = byId.get(c.id) || { title: c.title, gone: true };
    const item = drawArticle(article, { element: "li", summary: false, exported: false, tickable: false, change: describeChange(c) });
    item.classList.toggle("dim", Boolean(change.undone));
    return item;
  });
  const buttons = make("div", "buttons");
  if (canUndo) buttons.append(button("Undo…", "", () => askUndo(change, title)));
  return drawEntry(make("h3", "", title), [facts], change.file, buttons, items);
}

const tagText = (tags) => tags.map(tagLabel).join(", ") || tagLabel(UNTAGGED);

/* What was done to an article: "Added tag Ideas. Removed tags Books, Travel. Marked read." */
function describeChange(change) {
  const { tags = [], tagsBefore = [] } = change;
  const added = tags.filter((t) => !tagsBefore.includes(t));
  const removed = tagsBefore.filter((t) => !tags.includes(t));
  const named = (verb, list) => list.length && `${verb} tag${list.length === 1 ? "" : "s"} ${tagText(list)}`;
  return [named("Added", added), named("Removed", removed), change.read && "Marked read"].filter(Boolean).map((text) => `${text}.`).join(" ");
}

/* What an article goes back to when a change is undone. */
function describeUndo(change) {
  const parts = [change.tags && `tags back to ${tagText(change.tagsBefore)}`, change.read && "back to unread"];
  return `${change.title}: ${parts.filter(Boolean).join("; ")}`;
}

function askUndo(change, what) {
  const body = [make("p", "", `${what} (${shortDate(change.applied)}).`),
    make("p", "", `${count(change.changes.length, "article changes", "articles change")} in GoodLinks:`),
    titleList(change.changes.map((c) => describeUndo(c)))];
  if (change.changes.some((c) => c.tags)) {
    body.push(make("p", "warning-text", "If you have changed the tags of these articles since, that is overwritten too."));
  }
  confirmAction("Undo this change?", body, `Undo ${count(change.changes.length, "article")}`, async () => {
    await call("/api/undo", { file: change.file });
    skipped.delete(change.epub);
    await finish("Undone.");
  });
}

// ---------------------------------------------------------------- start

async function start() {
  try {
    await connect();
  } catch (error) {
    showError(error);
    return;
  }
  await load();
  if (!$("message").hidden) return;
  const { job } = await call("/api/job"); // a build from before a reload, or from another tab
  if (job) follow(job);
}

start().catch(showError);
