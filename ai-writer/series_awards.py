"""Awards of a web series / TV show from its Wikipedia article. Used by series.py.

- The article must be about this series: it links to the same IMDb title. An article without any IMDb link is used only
  when its name is the same and its infobox shows a series that started in the same year.
- Only rows of award tables (category + result) are used: no AI, no memory, no text around the tables.
- Strapi keeps awards per season. A row that names its season goes there; any other row goes to the newest season
  released before the ceremony, and the editor is told to check it.
"""
from __future__ import annotations

import re
from datetime import date, datetime
from typing import Any, Awaitable, Callable
from urllib.parse import quote, unquote

from bs4 import BeautifulSoup

import celebrity as cel
import movie_awards as ma

MAX_PAGES = 4                # articles opened per lookup to find the right one
MAX_PER_SEASON = 100         # Game of Thrones has over 700 rows
SEASON = re.compile(r"\bseasons?\s*(\d{1,2})\b(?!\s*(?:,|&|and|[-–])\s*\d)", re.I)
SEASON_NOTE = re.compile(r"\s*(?:[-–—:,]\s*|\(\s*)?\bseasons?\s*\d{1,2}(?:\s*(?:,|&|and|[-–])\s*\d{1,2})*\s*\)?", re.I)
OTHER_WORK = re.compile(r"\b(film|soundtrack|album|song|novel|book|video game|play|comics?|season \d+|episode|district|city)\b", re.I)
Wiki = Callable[..., Awaitable[dict]]


def page_url(page: str) -> str:
    return "https://en.wikipedia.org/wiki/" + quote(page.replace(" ", "_"), safe="/:(),'!")


def candidates(hits: list[dict], title: str) -> list[str]:
    """Search hits that can be this series, best first."""
    want, ranked = ma._norm(title), []
    for hit in hits:
        page = str(hit.get("title") or "")
        base, paren = re.fullmatch(r"(.*?)\s*(?:\(([^()]*)\))?", page).groups()
        have = ma._norm(base)
        if not have or not want or page.startswith("List of ") or OTHER_WORK.search(paren or ""):
            continue
        if have == want:
            ranked.append((0 if paren else 1, page))
        elif want.startswith(have + " ") or have.startswith(want + " "):     # "Scam 1992" / "Scam 1992: The Harshad Mehta Story"
            ranked.append((2, page))
    return [page for _, page in sorted(ranked, key=lambda x: x[0])]


def is_this_series(html: str, page: str, f: dict) -> bool:
    ids = set(ma.IMDB_ID.findall(html))
    if ids and f.get("imdb_id"):
        return f["imdb_id"] in ids
    box = BeautifulSoup(html, "html.parser").select_one("table.infobox")
    text = box.get_text(" ", strip=True) if box else ""
    year = str(f.get("releaseDate") or "")[:4]
    return (ma._norm(re.sub(r"\s*\([^()]*\)$", "", page)) == ma._norm(f["title"]) and bool(year) and year in text
            and bool(re.search(r"No\. of (seasons|episodes|series)", text)))


async def find_article(wiki: Wiki, f: dict) -> tuple[str, str] | None:
    """The usual article names first (one light request); Wikipedia's search, which is often busy, only when they fail."""
    names = list(dict.fromkeys([f["title"], f["title"].split(":")[0].strip()]))
    usual = [n + end for n in names for end in (" (TV series)", " (Indian TV series)", " (web series)", "")]
    seen: set[str] = set()
    for query in ({"titles": "|".join(usual), "redirects": 1}, {"list": "search", "srsearch": f"{f['title']} series", "srlimit": 20},
                  {"list": "search", "srsearch": f["title"], "srlimit": 20}):
        found = (await wiki(action="query", **query)).get("query") or {}
        hits = found.get("search") or [p for p in found.get("pages") or [] if not p.get("missing") and not p.get("invalid")]
        for page in [p for p in candidates(hits, f["title"]) if p not in seen][:MAX_PAGES]:
            seen.add(page)
            html = await article(wiki, page)
            if html and is_this_series(html, page, f):
                return page, html
    return None


async def article(wiki: Wiki, page: str) -> str:
    return ((await wiki(action="parse", page=page, prop="text", redirects=1)).get("parse") or {}).get("text") or ""


def list_page(html: str, page: str, title: str) -> str | None:
    """Big series have their awards in a separate article, linked from the main one."""
    names = {ma._norm(title), ma._norm(re.sub(r"\s*\([^()]*\)$", "", page))}
    for a in BeautifulSoup(html, "html.parser").select('a[href^="/wiki/List_of_"]'):
        name = unquote(a["href"][6:]).split("#")[0].replace("_", " ")
        m = re.fullmatch(r"List of (?:awards and nominations|accolades|awards) received by (.+?)(?:\s*\([^()]*\))?", name)
        if m and ma._norm(m.group(1)) in names:
            return name
    return None


def _day(value: Any) -> str | None:
    """'19 December 2020' / 'December 19, 2020' -> '2020-12-19'."""
    for rx, form in ((r"\d{1,2} [A-Z][a-z]+ \d{4}", "%d %B %Y"), (r"[A-Z][a-z]+ \d{1,2}, \d{4}", "%B %d, %Y")):
        m = re.search(rx, str(value or ""))
        if m:
            try:
                return datetime.strptime(m.group(0), form).date().isoformat()
            except ValueError:
                pass
    return None


def winner(value: Any, title: str) -> str:
    """'The Family Man – Season 1' -> the title; 'A & B and C' -> 'A, B, C'."""
    text = re.sub(r'"\s*([^"]*?)\s*"', r'"\1"', cel._clean(value, 400))
    text = SEASON_NOTE.sub("", text)
    text = re.sub(rf"\s*\(\s*{re.escape(title)}\s*\)", "", text, flags=re.I).strip(" ,–—-")
    if not text or ma._norm(text) == ma._norm(title):
        return title
    parts = text.split('"')                     # an episode name in quotes keeps its "and"
    parts[::2] = [re.sub(r"\s*(?:;|\s&\s|\band\b)\s*", ", ", p) for p in parts[::2]]
    return re.sub(r"\s*,\s*(,\s*)*", ", ", '"'.join(parts)).strip(" ,")


def clean_rows(rows: list[dict], f: dict, today: date) -> tuple[list[dict], int]:
    """Table rows -> awards with a season number. Second value: rows left out because they cannot belong to this series."""
    start = str(f.get("releaseDate") or "")[:4]
    seasons = [(s["season_number"], s.get("season_releaseDate") or "") for s in f["seasons"]]
    numbers = {n for n, _ in seasons}
    out, seen, dropped = [], set(), 0
    for r in rows:
        org, category = cel._clean(r["ceremony"], 200), cel._clean(r["category"], 200)
        year = ma._year_int(r["year"]) or ma._year_int(org)
        name = winner(r["recipient"], f["title"])
        if (not org or not category or ma.credited_elsewhere(name) or ma.SPECULATIVE.search(f"{org} {category}")
                or (year and (year > today.year or (start and year < int(start))))):
            dropped += 1
            continue
        key = (ma._norm(org), ma._norm(category), ma._norm(name), year)
        if key in seen:
            continue
        seen.add(key)
        named = SEASON.search(f"{r['recipient']} | {category}") or re.fullmatch(r"\s*(?:season\s*)?(\d{1,2})\s*", r.get("season") or "", re.I)
        season = int(named.group(1)) if named and int(named.group(1)) in numbers else None
        sure = season is not None or len(seasons) == 1
        if season is None:
            day = _day(r["year"]) or (f"{year}-12-31" if year else "9999")
            season = max((n for n, d in seasons if d and d <= day), default=min(numbers))
        out.append({"season": season, "sure": sure, "award_organization": org, "award_category": category, "award_winnerName": name,
                    "award_year": str(year) if year else None, "won": r["result"] == "Won"})
    return out, dropped


async def add_awards(wiki: Wiki, f: dict, notes: list[str]) -> str | None:
    """Puts an "awards" list on the seasons of f. Returns the address of the article used."""
    if not f["seasons"]:
        notes.append("MISSING awards: Strapi keeps awards per season and no season was found")
        return None
    found = await find_article(wiki, f)
    if not found:
        notes.append("MISSING awards: no Wikipedia article that is surely about this series was found")
        return None
    page, html = found
    url = page_url(page)
    rows = ma.parse_award_tables(html, url)
    more = list_page(html, page, f["title"])
    if more:
        listed = ma.parse_award_tables(await article(wiki, more), page_url(more))
        if len(listed) > len(rows):
            rows, url = listed, page_url(more)
    awards, dropped = clean_rows(rows, f, date.today())
    if not awards:
        notes.append(f"MISSING awards: the Wikipedia article has no awards table that could be read ({url})")
        return None
    cut = 0
    for s in f["seasons"]:
        mine = sorted((a for a in awards if a["season"] == s["season_number"]), key=lambda a: (not a["won"], a["award_year"] or ""))
        cut += len(mine[MAX_PER_SEASON:])
        s["awards"] = [{k: v for k, v in a.items() if k not in ("season", "sure")} for a in mine[:MAX_PER_SEASON]]
    won = sum(a["won"] for a in awards)
    notes.append(f"Awards from Wikipedia: {won} won, {len(awards) - won} nominated ({url})")
    guessed = sum(not a["sure"] for a in awards)
    if guessed:
        notes.append(f"CHECK Wikipedia does not say the season of {guessed} awards: they were put on the newest season released before the ceremony")
    if dropped:
        notes.append(f"CHECK {dropped} award rows were left out: another title, or a year that does not fit this series")
    if cut:
        notes.append(f"CHECK {cut} awards were not saved (limit {MAX_PER_SEASON} per season, wins first)")
    return url
