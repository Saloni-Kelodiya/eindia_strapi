"""Movie awards writer: POST /movie-awards-writer

Strapi sends one Movie (title, release year, tmdb_id if any, its current award list).
We return the full award list for the Movie's `award` component (movie-elements.award):
  title = ceremony, category, name = recipient(s) "A, B", year, awardStatus Won | Nominated,
  iconType gold (won) | silver (nominated).

SIMPLE RULES (correct over complete):
  - Only two sources: the film's own Wikipedia awards tables, and the official IIFA winners pages.
  - Only this film: rows credited to any other film or person of another film are never written.
  - The fresh list replaces the old one ("Research again" removes wrong rows from older runs).
  - No news sites, no IMDb, no web searches (no search credits used).
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import time
from datetime import date
from typing import Any

import httpx
from bs4 import BeautifulSoup
from fastapi import APIRouter, Header, Request
from fastapi.responses import JSONResponse

import celebrity as cel  # shared helpers: search, read_page, keys, model choice

log = logging.getLogger("ai-writer.movie-awards")
router = APIRouter()

OMDB_KEY = os.getenv("OMDB_API_KEY", "").strip()
MAX_SEARCHES = 3            # Serper/SerpAPI searches per movie (rule: never more than 4)
PAGES_TO_READ = 4           # web pages besides Wikipedia and IMDb
WIKI_CHARS = 150000         # full accolades list (big films have 100+ rows)
IMDB_CHARS = 150000
PAGE_LIMIT = 40000
CHUNK_CHARS = 24000         # one AI call per chunk, so long lists are never cut off
MAX_CHUNKS = 12
MAX_AWARDS = 400
TOTAL_BUDGET_SECONDS = 420
WIKI_API = "https://en.wikipedia.org/w/api.php"
WIKI_HEADERS = {"User-Agent": "EntertainIndia-AIWriter/1.0 (entertainindia.in@gmail.com)"}

SPECULATIVE = re.compile(r"\b(expected|likely|tipped|frontrunner|predict\w*|rumou?r\w*|reportedly|may win|could win)\b", re.I)
OMDB_SUMMARY = re.compile(r"\b\d+\s+(wins?|nominations?)\b|\bwon\s+\d+\b|\bnominated for\s+\d+\b", re.I)

SYSTEM = (
    "You extract film award records for an entertainment news CMS. Correctness matters more than quantity. "
    "Use ONLY the source text given; never use memory. Never add an award, category, recipient, result or year "
    "that is not written in the sources. Only rows for the ONE film asked about: a winner or nominee of ANOTHER "
    "film must never be returned, even in the same ceremony or category. 'Won' only when the source clearly "
    "says this film's entry won; when unsure, skip the row. Skip predictions, shortlists and audience polls "
    "unless the source calls them an award. Reply with JSON only."
)

PROMPT = """Extract every award WON and every official NOMINATION for the film below.

FILM: {title} ({year}){extra}
TODAY: {today}

Return JSON: {{"awards": [{{"ceremony": "...", "category": "...", "recipient": "...", "year": "YYYY",
  "result": "Won" | "Nominated", "source_url": "..."}}], "notes": ["..."]}}

Rules:
- ceremony: the award event as the source names it, with edition if given (e.g. "69th National Film Awards",
  "Filmfare Awards", "IIFA Awards", "Screen Awards", "Zee Cine Awards", "Academy Awards", "Golden Globe Awards").
- category: e.g. "Best Film", "Best Actor", "Best Music Director". Required.
- recipient: ONLY who won / was nominated FOR THIS FILM in that category: the person(s), or "{title}" when
  the film itself is the recipient. Several people sharing it: separate with commas ("Name A, Name B").
  NEVER put the other nominees or other films of the category here.
- year: the ceremony year (4 digits) if the source gives it.
- result: "Won" only when the source says won/winner; otherwise "Nominated".
- List EVERY row in the text, including smaller award bodies (e.g. Chetak Screen Awards, Dadasaheb Phalke
  International Film Festival, Indian National Cine Academy, critics' and guild awards). Do not stop early.
- One row per category per recipient. Same award listed twice = one row.
- If the text covers several films, take only rows for this film. On award-body pages that list many films,
  a row belongs to this film only when the film's name is written with that winner.
- source_url: the URL of the source where you read the row (copy it exactly from the list below).
- If the sources list no awards for this film, return {{"awards": []}} and say so in notes.

OMDb summary (cross-check only, do not invent rows from it): {omdb}

SOURCES:
{sources}
"""


# ---- small helpers -------------------------------------------------------

def _norm(value: Any) -> str:
    return re.sub(r"[^a-z0-9]+", " ", str(value or "").lower()).strip()


def _ceremony(value: Any) -> str:
    """'69th Filmfare Awards' and 'Filmfare Awards 2024' -> 'filmfare' (year is compared separately)."""
    t = _norm(value)
    t = re.sub(r"\b\d+(st|nd|rd|th)\b|\b(19|20)\d\d\b|\bawards?\b|\bthe\b|\bceremony\b", " ", t)
    return re.sub(r"\s+", " ", t).strip()


CAT_STOP = {"best", "in", "a", "an", "the", "role", "of", "for", "award", "awards", "category", "film", "movie"}


def _cat_words(category: Any) -> frozenset:
    """'Best Actor in a Supporting Role (Male)' and 'Best Supporting Actor (Male)' -> same set."""
    return frozenset(w for w in _norm(category).split() if w not in CAT_STOP)


def _names(name: Any, title: str = "") -> set:
    t = _norm(title)
    return {_norm(n) for n in str(name or "").split(",") if _norm(n) and _norm(n) != t}


def same_award(a: dict, b: dict, title: str = "") -> bool:
    """Same ceremony + same category (wording may differ) + same person(s), year off by at most one."""
    if _ceremony(a.get("title")) != _ceremony(b.get("title")) or _cat_words(a.get("category")) != _cat_words(b.get("category")):
        return False
    ya, yb = _year_int(a.get("year")) or _year_int(a.get("title")), _year_int(b.get("year")) or _year_int(b.get("title"))
    if ya and yb and abs(ya - yb) > 1:
        return False
    na, nb = _names(a.get("name"), title), _names(b.get("name"), title)
    return not na or not nb or bool(na & nb)


def dedupe(rows: list[dict], title: str = "") -> tuple[list[dict], int]:
    """First row wins; a 'Won' elsewhere upgrades it; a missing year is filled in."""
    out: list[dict] = []
    dropped = 0
    for r in rows:
        twin = next((o for o in out if same_award(o, r, title)), None)
        if twin is None:
            out.append(r)
            continue
        dropped += 1
        if r.get("awardStatus") == "Won" and twin.get("awardStatus") != "Won":
            twin["awardStatus"], twin["iconType"] = "Won", "gold"
            if r.get("year"):                    # the confirmed win also carries the right ceremony year
                twin["year"] = r["year"]
        if not twin.get("year") and r.get("year"):
            twin["year"] = r["year"]
    return out, dropped


def _row_key(ceremony: Any, year: Any, category: Any, recipient: Any) -> tuple:
    return (_ceremony(ceremony), _year_int(year) or _year_int(ceremony) or 0, _norm(category), _norm(recipient))


def _year_int(value: Any) -> int | None:
    m = re.search(r"\b(19[2-9]\d|20\d\d)\b", str(value or ""))
    return int(m.group(1)) if m else None


def _strip_wikitext(text: str) -> str:
    text = re.sub(r"<ref[^>]*/>", "", text)
    text = re.sub(r"<ref[^>]*>.*?</ref>", "", text, flags=re.S)
    text = re.sub(r"<!--.*?-->", "", text, flags=re.S)
    text = re.sub(r"\{\{(?:cite|citation|sfn|efn|refn)[^{}]*\}\}", "", text, flags=re.I)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


# ---- TMDB: confirm the film ---------------------------------------------

async def tmdb_movie(client: httpx.AsyncClient, title: str, year: int | None, tmdb_id: str | None) -> dict | None:
    if not cel.TMDB_KEY:
        return None
    try:
        if tmdb_id and str(tmdb_id).strip().isdigit():
            m = await cel.tmdb_get(client, f"/movie/{str(tmdb_id).strip()}", append_to_response="external_ids")
        else:
            params = {"query": title}
            if year:
                params["year"] = year
            data = await cel.tmdb_get(client, "/search/movie", **params)
            hits = [r for r in (data or {}).get("results", [])
                    if _norm(r.get("title")) == _norm(title) or _norm(r.get("original_title")) == _norm(title)]
            if year:
                hits = [r for r in hits if _year_int(r.get("release_date")) in (year, year - 1, year + 1)]
            if not hits:
                return None
            best = max(hits, key=lambda r: r.get("popularity") or 0)
            m = await cel.tmdb_get(client, f"/movie/{best['id']}", append_to_response="external_ids")
        if not m:
            return None
        return {"id": m.get("id"), "title": cel._clean(m.get("title"), 200),
                "original_title": cel._clean(m.get("original_title"), 200),
                "year": _year_int(m.get("release_date")),
                "imdb_id": m.get("imdb_id") or (m.get("external_ids") or {}).get("imdb_id"),
                "url": f"https://www.themoviedb.org/movie/{m.get('id')}"}
    except Exception as e:  # noqa: BLE001
        log.warning("[movie-awards] TMDB failed: %s", str(e)[:120])
        return None


# ---- OMDb: award summary -------------------------------------------------

async def omdb_summary(client: httpx.AsyncClient, imdb_id: str | None) -> str | None:
    if not OMDB_KEY or not imdb_id or not str(imdb_id).startswith("tt"):
        return None
    try:
        r = await client.get("https://www.omdbapi.com/", params={"i": imdb_id, "apikey": OMDB_KEY}, timeout=15)
        awards = (r.json() or {}).get("Awards") if r.status_code == 200 else None
        return awards if awards and awards != "N/A" else None
    except Exception:  # noqa: BLE001
        return None


# ---- Wikipedia: accolades ------------------------------------------------

async def _wiki(client: httpx.AsyncClient, **params: Any) -> dict:
    r = await client.get(WIKI_API, params={"format": "json", "formatversion": 2, **params},
                         headers=WIKI_HEADERS, timeout=20)
    return r.json() if r.status_code == 200 else {}


async def _wikitext(client: httpx.AsyncClient, page: str, section: int | None = None) -> str:
    params: dict = {"action": "parse", "page": page, "prop": "wikitext", "redirects": 1}
    if section is not None:
        params["section"] = section
    data = await _wiki(client, **params)
    return ((data.get("parse") or {}).get("wikitext")) or ""


async def find_film_page(client: httpx.AsyncClient, title: str, year: int | None) -> str | None:
    data = await _wiki(client, action="query", list="search", srsearch=f"{title} {year or ''} film".strip(), srlimit=6)
    for hit in (data.get("query") or {}).get("search", []):
        t = hit.get("title", "")
        base = re.sub(r"\s*\(.*\)$", "", t)
        if _norm(base) != _norm(title):
            continue
        paren = re.search(r"\(([^)]*)\)$", t)
        if paren:
            label = paren.group(1).lower()
            if "film" not in label:          # e.g. "(soundtrack)", "(TV series)"
                continue
            py = _year_int(label)
            if year and py and abs(py - year) > 1:   # "(1990 film)" when we want 2023
                continue
        return t
    return None


# ---- Wikipedia tables -> award rows (no AI needed) ----------------------

COLS = {
    "ceremony": re.compile(r"award|ceremony|organi[sz]ation|association|festival|event|body", re.I),
    "date": re.compile(r"date|year", re.I),
    "category": re.compile(r"categor", re.I),
    "recipient": re.compile(r"recipient|nominee|winner|honoree|nominated work|\bwork\b|\bfilm\b", re.I),
    "result": re.compile(r"result|outcome|status", re.I),
    "season": re.compile(r"^seasons?$", re.I),
}


def _cell_text(cell) -> str:
    for sup in cell.find_all("sup"):          # footnotes [1], [a]
        sup.decompose()
    for br in cell.find_all("br"):
        br.replace_with(", ")
    for li in cell.find_all("li"):
        li.append(", ")
    text = re.sub(r"\[[^\]]{1,6}\]", "", cell.get_text(" ", strip=True))
    text = re.sub(r"\s+", " ", text)
    return re.sub(r"\s*,\s*(,\s*)*", ", ", text).strip(" ,")


def _grid(table) -> list[list[str]]:
    """Table rows as a full grid (rowspan / colspan filled in)."""
    grid: list[list[str]] = []
    carry: dict[int, tuple[int, str]] = {}      # column -> (rows left, text)
    for tr in table.find_all("tr"):
        row: list[str] = []
        cells = tr.find_all(["th", "td"], recursive=False)
        col = 0
        i = 0
        while i < len(cells) or col in carry:
            if col in carry:
                left, text = carry[col]
                row.append(text)
                carry[col] = (left - 1, text)
                if left - 1 <= 0:
                    del carry[col]
                col += 1
                continue
            cell = cells[i]
            i += 1
            text = _cell_text(cell)
            try:
                rs, cs = int(cell.get("rowspan", 1) or 1), int(cell.get("colspan", 1) or 1)
            except ValueError:
                rs, cs = 1, 1
            for _ in range(min(cs, 10)):
                row.append(text)
                if rs > 1:
                    carry[col] = (rs - 1, text)
                col += 1
        if row:
            grid.append(row)
    return grid


AWARDISH = re.compile(r"award|festival|academy|honou?r|filmfare|iifa|screen|zee|stardust|apsara|bfja|national|prize|"
                      r"guild|critics|choice|icon|trophy", re.I)
GENERIC_HEADING = re.compile(r"^(awards?( and nominations)?|nominations|film awards|other awards|indian awards|"
                             r"international( awards| honou?rs)?|honou?rs( and recognition)?|overview|contents|"
                             r"see also|references|notes|external links)$", re.I)


def _table_label(table) -> str:
    """Award name of a table with no award column: the award named in the paragraph just above it,
    else the section heading it sits under (e.g. '### Filmfare Awards')."""
    for el in table.find_all_previous(["h2", "h3", "h4", "p"], limit=10):
        if el.name == "p":
            for a in el.find_all("a"):
                t = a.get_text(" ", strip=True)
                if AWARDISH.search(t) and len(t) <= 80:
                    return t
            continue
        t = re.sub(r"\[\s*edit\s*\]", "", el.get_text(" ", strip=True)).strip()
        if t and not GENERIC_HEADING.match(t):
            return t
        return ""        # reached a generic heading: no award name for this table
    return ""


def parse_award_tables(html: str, url: str) -> list[dict]:
    """Every 'wikitable' with Category + Result columns -> rows in the AI's format."""
    soup = BeautifulSoup(html or "", "html.parser")
    rows: list[dict] = []
    for table in soup.select("table.wikitable"):
        grid = _grid(table)
        if len(grid) < 2:
            continue
        header = [h.lower() for h in grid[0]]
        idx: dict[str, int] = {}
        for key, rx in COLS.items():
            for n, h in enumerate(header):
                if rx.search(h) and n not in idx.values():
                    if key == "date" and "categor" in h:
                        continue
                    if key == "ceremony" and "award" not in h and COLS["date"].search(h):
                        continue               # "Date of ceremony" is a date, not the award's name
                    idx[key] = n
                    break
        if "category" not in idx or "result" not in idx:
            continue
        cap = table.find("caption")
        caption = (_cell_text(cap) if cap else "") or ("" if "ceremony" in idx else _table_label(table))
        for r in grid[1:]:
            if len(r) <= max(idx.values()) or r == grid[0]:
                continue
            res = r[idx["result"]].lower()
            result = "Won" if re.search(r"\bwon\b|\bwin|winner", res) else (
                "Nominated" if re.search(r"nominat", res) else None)
            if not result:
                continue                       # pending, shortlisted, header repeats
            ceremony = r[idx["ceremony"]] if "ceremony" in idx else caption
            rows.append({"ceremony": ceremony, "category": r[idx["category"]],
                         "recipient": r[idx["recipient"]] if "recipient" in idx else "",
                         "year": (r[idx["date"]] if "date" in idx else "") or ceremony,
                         "result": result, "source_url": url,
                         "season": r[idx["season"]] if "season" in idx else ""})
    return rows


async def _wiki_html(client: httpx.AsyncClient, page: str, section: int | None = None) -> str:
    params: dict = {"action": "parse", "page": page, "prop": "text", "redirects": 1}
    if section is not None:
        params["section"] = section
    data = await _wiki(client, **params)
    return ((data.get("parse") or {}).get("text")) or ""


async def wiki_accolades(client: httpx.AsyncClient, title: str, year: int | None) -> dict | None:
    """Returns {"url", "text", "rows"}: rows parsed from the award tables, text for the AI if no table."""
    try:
        page = await find_film_page(client, title, year)
        if not page:
            return None
        base = re.sub(r"\s*\(.*\)$", "", page)
        # 1) dedicated list page (big films have one)
        for cand in dict.fromkeys([f"List of accolades received by {page}", f"List of accolades received by {base}"]):
            html = await _wiki_html(client, cand)
            if html and "redirectMsg" not in html[:500]:
                url = "https://en.wikipedia.org/wiki/" + cand.replace(" ", "_")
                rows = parse_award_tables(html, url)
                text = _strip_wikitext(await _wikitext(client, cand)) if not rows else ""
                return {"url": url, "rows": rows, "text": text[:WIKI_CHARS]}
        # 2) Accolades / Awards section of the film page
        data = await _wiki(client, action="parse", page=page, prop="sections", redirects=1)
        secs = [s for s in (data.get("parse") or {}).get("sections", [])
                if re.search(r"accolade|award|recognition|honou?r", s.get("line", ""), re.I)]
        url = "https://en.wikipedia.org/wiki/" + page.replace(" ", "_")
        rows: list[dict] = []
        texts = []
        for s in secs[:4]:
            rows += parse_award_tables(await _wiki_html(client, page, int(s["index"])), url)
            if not rows:
                texts.append(await _wikitext(client, page, int(s["index"])))
        text = _strip_wikitext("\n\n".join(t for t in texts if t)) if not rows else ""
        if not rows and len(text) < 80:
            return None
        return {"url": url, "rows": rows, "text": text[:WIKI_CHARS]}
    except Exception as e:  # noqa: BLE001
        cel._problem(f"Wikipedia could not be read ({cel._err(e)})")
        return None


def queries_for(title: str, year: int | None) -> list[str]:
    y = f" {year}" if year else ""
    return [
        f"\"{title}\"{y} film awards and nominations list",
        f"{title}{y} IMDb awards",
        f"\"{title}\"{y} Filmfare IIFA Zee Cine Screen Awards winners",
    ][:MAX_SEARCHES]


def _chunks(text: str) -> list[str]:
    return [text[i:i + CHUNK_CHARS] for i in range(0, len(text), CHUNK_CHARS)] or [""]


# Official winner pages of award bodies, by ceremony year. A film released in year Y is awarded
# at the Y+1 ceremony (sometimes Y+2 for late releases). Add more bodies here when their pages are stable.
OFFICIAL_PAGES = [
    ("IIFA Awards", "https://www.iifa.com/archive/iifa-{year}/"),
]
OFFICIAL_CHARS = 60000


async def official_pages(client: httpx.AsyncClient, title: str, film_year: int | None, today: date) -> list[dict]:
    if not film_year:
        return []
    years = [y for y in (film_year + 1, film_year + 2, film_year) if y <= today.year]
    jobs = [(name, y, tpl.format(year=y)) for name, tpl in OFFICIAL_PAGES for y in years]
    texts = await asyncio.gather(*(cel.read_page(client, url, OFFICIAL_CHARS, browser=True) for _, _, url in jobs))
    out = []
    for (name, y, url), text in zip(jobs, texts):
        # only pages that actually name this film (saves AI calls)
        if text and len(text) > 500 and _norm(title) in _norm(text):
            out.append({"kind": "official", "ceremony": name, "year": y,
                        "title": f"Official {name} {y} winners page (lists WINNERS only; ceremony = \"{name} {y}\", "
                                 f"year {y}; every entry for this film is result Won)",
                        "url": url, "text": text})
    return out


IMDB_ID = re.compile(r"imdb\.com/title/(tt\d{6,10})")


# ---- AI ------------------------------------------------------------------

async def call_ai(client: httpx.AsyncClient, prompt: str) -> dict:
    # same cheapest-model choice as the celebrity writer (newest nano on the key)
    return await cel.openai_json(client, SYSTEM, prompt)


# ---- validation + merge --------------------------------------------------

RESULT = {"won": "Won", "winner": "Won", "win": "Won", "nominated": "Nominated", "nominee": "Nominated",
          "nomination": "Nominated"}


def clean_recipient(value: Any, title: str) -> str:
    """Comma-separated names; a nominee list of other films collapses to just this film."""
    text = cel._clean(value, 400)
    text = re.sub(r"\s*(?:;|\||/|\s&\s|\band\b|\n)\s*", ", ", text)
    text = re.sub(r"\s*,\s*(,\s*)*", ", ", text).strip(" ,")
    t = _norm(title)
    if t:
        esc = re.escape(title.strip())
        # "Aditya Dhar for Dhurandhar", "Shashwat Sachdev (Dhurandhar)", "X – Dhurandhar" -> the person only
        text = re.sub(rf"\s*[\(\[]\s*{esc}\s*[\)\]]", "", text, flags=re.I)
        text = re.sub(rf"\s+(?:for|in|from|[-–—:])\s+{esc}\b", "", text, flags=re.I)
        text = re.sub(r"\s*,\s*(,\s*)*", ", ", text).strip(" ,")
        # what is left still names the film next to other words = a list of nominated films -> the film itself
        if t in _norm(text) and _norm(text) != t:
            return title
        if not text:
            return title
    return text[:250]


CREDIT = re.compile(r"\s[-–—]\s+(?P<a>.+)$|\((?P<b>[^)]+)\)")
NOT_A_FILM = re.compile(r"^\s*(?:['\"‘“]|as\s|for\s|song|track|lyrics|music|role|posthumous|shared|tie|joint)", re.I)


def credited_elsewhere(name: Any) -> bool:
    """After clean_recipient removed this film's own credit, any '– Film' / '(Film)' left means the
    person was credited for ANOTHER film ('Aaman Devgan - Azaad'). Role or song notes are fine:
    'Ranveer Singh (as Hamza)', 'Shashwat Sachdev – "Ishq Jalakar"'."""
    for m in CREDIT.finditer(str(name or "")):
        note = m.group("a") or m.group("b") or ""
        if not NOT_A_FILM.search(note):
            return True
    return False


def clean_awards(rows: Any, film_year: int | None, source_urls: set[str], today: date,
                 title: str = "") -> tuple[list[dict], list[str]]:
    """AI rows -> movie-elements.award entries. Returns (entries, notes)."""
    out, dropped = [], {"no_source": 0, "bad": 0, "future": 0, "speculative": 0, "other_film": 0}
    for r in rows if isinstance(rows, list) else []:
        if not isinstance(r, dict):
            continue
        ceremony = cel._clean(r.get("ceremony"), 200)
        category = cel._clean(r.get("category"), 200)
        recipient = clean_recipient(r.get("recipient"), title) if title else cel._clean(r.get("recipient"), 250)
        result = RESULT.get(_norm(r.get("result")))
        if not ceremony or not category or not result:
            dropped["bad"] += 1
            continue
        if SPECULATIVE.search(" ".join([ceremony, category, recipient])):
            dropped["speculative"] += 1
            continue
        src = cel._clean(r.get("source_url"))
        if source_urls and src not in source_urls:
            dropped["no_source"] += 1
            continue
        year = _year_int(r.get("year")) or _year_int(ceremony)
        if year and (year > today.year or (film_year and year < film_year)):   # no award before release year
            dropped["future"] += 1
            continue
        if recipient and credited_elsewhere(recipient):
            dropped["other_film"] += 1
            continue
        out.append({"title": ceremony, "category": category, "name": recipient or None, "year": year,
                    "awardStatus": result, "iconType": "gold" if result == "Won" else "silver"})
        if len(out) >= MAX_AWARDS:
            break
    out, _ = dedupe(out, title)
    out.sort(key=lambda a: (-(a["year"] or 0), a["awardStatus"] != "Won", a["title"], a["category"]))
    notes = []
    if dropped["other_film"]:
        notes.append(f"CHECK {dropped['other_film']} rows dropped: the person is credited for another film")
    if dropped["no_source"]:
        notes.append(f"CHECK {dropped['no_source']} rows dropped: not found in the sources read")
    if dropped["future"]:
        notes.append(f"CHECK {dropped['future']} rows dropped: year outside the film's award period")
    if dropped["speculative"]:
        notes.append(f"CHECK {dropped['speculative']} speculative rows dropped")
    return out, notes


# ---- verification: every AI row must be backed by the source text ---------

def _name_rx(name: str) -> re.Pattern:
    words = re.findall(r"[A-Za-z0-9]+", name)
    return re.compile(r"\b" + r"\W+".join(map(re.escape, words)) + r"\b", re.I) if words else re.compile(r"(?!x)x")


def _probe(row: dict, title: str) -> str:
    first = (row.get("name") or "").split(", ")[0].strip()
    return row.get("category") or title if not first or _norm(first) == _norm(title) else first


def verify_official(row: dict, text: str, title: str) -> bool:
    """Award-body page listing many films ("Winner Name (Film)"): the first film named after this
    winner must be OUR film. Film-as-recipient rows are checked from the category instead."""
    probe = _probe(row, title)
    by_category = probe == (row.get("category") or title)
    rx = _name_rx(probe)
    t = _norm(title)
    if re.search(r"\(\s*" + re.escape(title.strip()) + r"\s*\)", text, re.I):
        for m in rx.finditer(text):
            # first "(Film)" from the start of the name (a name saved as "X The Other Film" holds it inside);
            # a category like "Sound Mixing (Re-recording mixer)" is skipped over
            start = m.end() if by_category else m.start()
            paren = re.search(r"\(([^()]{1,100})\)", text[start: m.end() + 300])
            if paren and _norm(paren.group(1)) == t:
                return True
        return False
    # page without "(Film)" markers: the film must follow within a few words
    for m in rx.finditer(text):
        if t in " ".join(_norm(text[m.end(): m.end() + 120]).split()[:8]):
            return True
    return False


MARKER = re.compile(r"\s*(?:\(|\s[-–—]\s|:\s|\sfor\s)\s*['\"‘“]?", re.I)


def verify_general(row: dict, text: str, title: str, film_page: bool) -> bool:
    """Other pages. On a page about this film only, the winner must be named. On a page that lists many
    films (news winner lists), the film credited right after the winner's name ('Name – Film',
    'Name (Film)') must be OUR film; with no such credit, the film must be named within 150 characters."""
    rx = _name_rx(_probe(row, title))
    if film_page:
        return bool(rx.search(text))
    t = _norm(title)
    near = False
    for m in rx.finditer(text):
        window = text[m.end(): m.end() + 250]
        mk = MARKER.search(window)
        # names listed with commas ("A, B, C – Film"): the credit comes after the last name
        if mk and not re.search(r"[.;|]", window[:mk.start()]):
            head = " ".join(_norm(window[mk.end(): mk.end() + 80]).split()[:len(t.split()) + 2])
            if (" " + head + " ").find(" " + t + " ") != -1 or head == t:
                return True
            continue                      # credited to another film here
        if t in _norm(text[max(0, m.start() - 150): m.end() + 150]):
            near = True
    return near


def merge_existing(existing: Any, found: list[dict], title: str = "") -> tuple[list[dict], int, int]:
    """Keep the editor's rows, add new ones, drop the old one-line OMDb summary, rows credited to
    another film and duplicates. Returns (final_list, added, removed)."""
    keep, removed = [], 0
    for e in existing if isinstance(existing, list) else []:
        if not isinstance(e, dict):
            continue
        row = {k: e.get(k) for k in ("title", "category", "year", "awardStatus", "iconType", "name")}
        if not row["category"] and not row["awardStatus"] and OMDB_SUMMARY.search(str(row["title"] or "")):
            removed += 1          # auto-created by the movie lifecycle from OMDb: replaced by real rows
            continue
        if isinstance(row["year"], str):
            row["year"] = _year_int(row["year"])
        if title and row["name"]:
            row["name"] = clean_recipient(row["name"], title)   # fixes nominee lists saved by older runs
            if credited_elsewhere(row["name"]):
                removed += 1                                     # "Aaman Devgan - Azaad": another film's row
                continue
        keep.append(row)
    keep, dup = dedupe(keep, title)
    removed += dup
    before = len(keep)
    merged, _ = dedupe(keep + [dict(a) for a in found], title)   # found rows only add what is new
    return merged, len(merged) - before, removed


# ---- pipeline ------------------------------------------------------------

async def find_awards(title: str, year: int | None, tmdb_id: str | None, existing: Any, instructions: str = "") -> dict:
    """SIMPLE RULES: only two sources, only this film.
    1. Wikipedia: the film's own "List of accolades" page or Accolades section, read from its tables (no AI).
    2. Official IIFA winners page(s): the AI lists rows, and a row is kept ONLY when the page shows
       "<winner> (<this film>)". Anything credited to another film is dropped.
    No news sites, no IMDb, no web search. The result REPLACES the movie's award list, so wrong rows
    from older runs disappear. If neither source has anything, the list is left as it is."""
    started = time.monotonic()
    today = date.today()
    report: dict = {"searches": 0, "sources": []}
    cel.PROBLEMS.clear()
    async with httpx.AsyncClient(follow_redirects=True) as client:
        tmdb = await tmdb_movie(client, title, year, tmdb_id)
        film_year = year or (tmdb or {}).get("year")
        wiki, official = await asyncio.gather(wiki_accolades(client, title, film_year),
                                              official_pages(client, title, film_year, today))
        if not wiki and tmdb and tmdb.get("original_title") and _norm(tmdb["original_title"]) != _norm(title):
            wiki = await wiki_accolades(client, tmdb["original_title"], film_year)

        wiki_rows = (wiki or {}).get("rows") or []
        sources = list(official)
        if wiki and not wiki_rows and wiki.get("text"):     # film page without a table: AI reads the text
            sources.append({"kind": "film", "title": "Wikipedia accolades", "url": wiki["url"], "text": wiki["text"]})
        report["wikipedia_rows"] = len(wiki_rows)
        report["official"] = [o["url"] for o in official]
        report["sources"] = ([wiki["url"]] if wiki else []) + [o["url"] for o in official]

        ai_rows: list = []
        if sources:
            extra = f" — TMDB: {tmdb['title']} ({tmdb['year']})" if tmdb else ""
            jobs = [PROMPT.format(title=title, year=film_year or "year unknown", extra=extra,
                                  today=today.isoformat(), omdb="none",
                                  sources=f"[{src['title']}] {src['url']}\n{part}")
                    for src in sources for part in _chunks(src["text"])][:MAX_CHUNKS]
            report["ai_calls"] = len(jobs)
            sem = asyncio.Semaphore(4)

            async def one(prompt: str) -> dict:
                async with sem:
                    try:
                        return await call_ai(client, prompt)
                    except Exception as e:  # noqa: BLE001
                        return {"awards": [], "error": str(e)[:200]}

            parts = await asyncio.wait_for(asyncio.gather(*(one(j) for j in jobs)), timeout=TOTAL_BUDGET_SECONDS)
            errors = [p["error"] for p in parts if p.get("error")]
            if errors and len(errors) == len(parts) and not wiki_rows:
                raise RuntimeError(errors[0])
            ai_rows = [a for p in parts for a in (p.get("awards") or []) if isinstance(a, dict)]

    # FACT-CHECK: an AI row is kept only when its page shows it for THIS film
    by_url = {s["url"]: s for s in sources}
    kept, dropped_other = [], 0
    for row in ai_rows:
        src = by_url.get(cel._clean(row.get("source_url")))
        if src is None:
            dropped_other += 1
            continue
        probe = {"name": clean_recipient(row.get("recipient"), title), "category": cel._clean(row.get("category"))}
        ok = (verify_official(probe, src["text"], title) if src.get("kind") == "official"
              else verify_general(probe, src["text"], title, True))
        if ok:
            kept.append(row)
        else:
            dropped_other += 1

    allowed = ({wiki["url"]} if wiki else set()) | set(by_url)
    found, notes = clean_awards(wiki_rows + kept, film_year, allowed, today, title)
    if dropped_other:
        notes.insert(0, f"Dropped {dropped_other} rows that the source does not show for {title}")
    notes.insert(0, f"Sources: Wikipedia ({len(wiki_rows)} table rows)" + (
        f" + IIFA ({len(official)} page{'s' if len(official) != 1 else ''})" if official else " + IIFA (no page names this film)"))
    notes += [f"CHECK {p}" for p in cel.PROBLEMS]

    old, _, removed_old = merge_existing(existing, [], title)      # old list, cleaned (for counting only)
    if found:
        final = found
        added = sum(1 for r in found if not any(same_award(r, o, title) for o in old))
        removed = sum(1 for o in old if not any(same_award(o, r, title) for r in found)) + removed_old
        if removed:
            notes.insert(1, f"Replaced the old list: {removed} rows not confirmed by Wikipedia/IIFA were removed")
    else:
        final, added, removed = old, 0, removed_old
        notes.insert(1, "MISSING Wikipedia and IIFA have no awards for this film: the list was not changed")

    return {"ok": True, "award": final, "added": added, "removed_summaries": removed,
            "changed": _changed(existing, final), "counts": _counts(final), "notes": notes,
            "report": {**report, "tmdb": (tmdb or {}).get("url"), "seconds": round(time.monotonic() - started, 1)}}


def _changed(existing: Any, final: list[dict]) -> bool:
    keys = ("title", "category", "year", "awardStatus", "iconType", "name")
    before = [{k: (_year_int(e.get(k)) if k == "year" else e.get(k)) for k in keys}
              for e in (existing if isinstance(existing, list) else []) if isinstance(e, dict)]
    return before != [{k: r.get(k) for k in keys} for r in final]


def _counts(rows: list[dict]) -> dict:
    return {"total": len(rows), "won": sum(1 for r in rows if r.get("awardStatus") == "Won"),
            "nominated": sum(1 for r in rows if r.get("awardStatus") == "Nominated")}


@router.post("/movie-awards-writer")
async def movie_awards_writer(request: Request, x_ai_writer_secret: str = Header(default="")):
    if not cel.AI_WRITER_SECRET or x_ai_writer_secret != cel.AI_WRITER_SECRET:
        return JSONResponse({"ok": False, "error": "forbidden"}, status_code=403)
    body = await request.json()
    title = cel._clean(body.get("title"), 200)
    if not title:
        return JSONResponse({"ok": False, "error": "title is required"}, status_code=400)
    try:
        result = await asyncio.wait_for(
            find_awards(title, _year_int(body.get("year")), body.get("tmdb_id"), body.get("existing") or [],
                        str(body.get("instructions") or "")),
            timeout=TOTAL_BUDGET_SECONDS + 60)
        return result
    except asyncio.TimeoutError:
        return JSONResponse({"ok": False, "error": "timed out"}, status_code=504)
    except Exception as e:  # noqa: BLE001
        log.exception("[movie-awards] failed")
        return JSONResponse({"ok": False, "error": str(e)[:300]}, status_code=502)
