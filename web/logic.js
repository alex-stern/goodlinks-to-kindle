/* The page's rules for choosing articles, without any interface code, so tests can compare them with
   export.py: matches() mirrors select_links(), fill() mirrors load_bundle()'s --budget.

   A filter is {search, include: [tags], exclude: [tags], starred, showRead, showExported, since, until}, and
   optionally `only`: "exported" or "read". The page's tabs set those three through SCOPES.
   since and until are times in milliseconds or null. UNTAGGED stands for "has no tags" in include/exclude. */
"use strict";

const UNTAGGED = "";

const SCOPES = {
  todo: { showRead: false, showExported: false }, // what the command line bundles
  exported: { showRead: true, showExported: true, only: "exported" },
  read: { showRead: true, showExported: true, only: "read" },
  all: { showRead: true, showExported: true },
};

function tagsOf(article) {
  return article.tags.length ? article.tags : [UNTAGGED];
}

function matches(article, filter) {
  const tags = tagsOf(article);
  if (filter.include.length && !tags.some((t) => filter.include.includes(t))) return false;
  if (tags.some((t) => filter.exclude.includes(t))) return false;
  if (filter.starred && !article.starred) return false;
  if (article.read && !filter.showRead) return false;
  if (article.exported && !filter.showExported) return false;
  if (filter.only && !article[filter.only]) return false;
  if (filter.since !== null || filter.until !== null) {
    const added = Date.parse(article.addedAt);
    if (Number.isNaN(added)) return false;
    if (filter.since !== null && added < filter.since) return false;
    if (filter.until !== null && added >= filter.until) return false;
  }
  const text = `${article.title} ${article.site} ${article.author}`.toLowerCase();
  return filter.search.toLowerCase().split(/\s+/).every((word) => text.includes(word));
}

/* How many articles each tag would show, given every filter except the tags themselves. */
function tagCounts(articles, filter) {
  const counts = new Map();
  const others = { ...filter, include: [], exclude: [] };
  for (const article of articles) {
    const shown = matches(article, others) ? 1 : 0;
    for (const tag of tagsOf(article)) counts.set(tag, (counts.get(tag) || 0) + shown);
  }
  return counts;
}

/* The articles with these ids, in the order of the ids; ids without an article are left out. */
function inOrder(ids, articles) {
  const byId = new Map(articles.map((a) => [a.id, a]));
  return [...ids].map((id) => byId.get(id)).filter(Boolean);
}

/* The ids with one of them moved up (step -1) or down (1); at the end of the list it stays where it is. */
function moved(ids, id, step) {
  const order = [...ids], from = order.indexOf(id), to = from + step;
  if (from >= 0 && to >= 0 && to < order.length) [order[from], order[to]] = [order[to], order[from]];
  return order;
}

/* Adds articles to the ticked ones, newest first, skipping any that don't fit in `budget` minutes, so a
   shorter, older one can fill the gap. Returns the ids to add and how many were left out and why. */
function fill(shown, tickedArticles, budget) {
  const ticked = new Set(tickedArticles.map((a) => a.id));
  const pages = new Set(tickedArticles.map((a) => a.page).filter((p) => p !== null));
  let used = tickedArticles.reduce((sum, a) => sum + (a.minutes || 0), 0);
  const result = { add: [], over: 0, unknown: 0, duplicates: 0 };
  for (const article of shown) {
    if (ticked.has(article.id)) continue;
    if (article.page !== null && pages.has(article.page)) {
      result.duplicates += 1;
      continue;
    }
    if (article.page !== null) pages.add(article.page);
    if (article.minutes === null) {
      result.unknown += 1;
    } else if (used + article.minutes > budget) {
      result.over += 1;
    } else {
      result.add.push(article.id);
      used += article.minutes;
    }
  }
  return result;
}

/* Midnight, local time, of a YYYY-MM-DD day plus some days; null for an empty or partial date. */
function localDay(value, plusDays = 0) {
  const m = /^(\d{4})-(\d\d)-(\d\d)$/.exec(value);
  return m ? new Date(Number(m[1]), Number(m[2]) - 1, Number(m[3]) + plusDays).getTime() : null;
}

function formatMinutes(minutes) {
  const m = Math.round(minutes);
  return m >= 60 ? `${Math.floor(m / 60)} h ${String(m % 60).padStart(2, "0")} min` : `${m} min`;
}

if (typeof module !== "undefined") {
  module.exports = { UNTAGGED, SCOPES, matches, tagCounts, inOrder, moved, fill, localDay, formatMinutes }; // for tests/test_app.py
}
