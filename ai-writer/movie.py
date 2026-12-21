"""Movie automation: POST /movie-writer

Same approach as celebrity.py:
  1. TMDB first (free API): details, cast, crew, trailer, certification, OTT (India), poster, backdrop.
  2. If TMDB fails or does not know the film: Wikidata (release date, runtime, genres, languages, country,
     director/writer/producer/music/DoP/editor, cast, poster) + the film's Wikipedia article and poster.
  3. OMDb (optional, needs OMDB_API_KEY + IMDb ID): runtime / release date / genre / cast names, gaps only.
  4. At most 2 web searches (Serper/SerpAPI) for box office and OTT.
  5. AI (cheapest OpenAI nano) pass 1 fills ONLY gaps from those sources; pass 2 writes the description,
     meta description and FAQs from the collected facts. Nothing is taken from AI memory.
  6. Awards: movie_awards.find_awards (Wikipedia tables + official IIFA pages only).
  7. Hindi movie: cast, character, crew and award names written in Hindi (English kept for profile lookup).
  IMDb rating comes from OMDb (needs OMDB_API_KEY).

Returns data for the Movie schema; Strapi (src/api/movie/services/ai-movie.ts) saves it as a DRAFT.
"""
from __future__ import annotations

import asyncio
import logging
import re
import time
from datetime import date
from typing import Any

import httpx
from fastapi import APIRouter, Header, Request
from fastapi.responses import JSONResponse

import celebrity as cel
import movie_awards as ma

log = logging.getLogger("movie")
router = APIRouter()

MAX_SEARCHES = 2            # rule: at most 4; movies need 2 (box office, OTT/cast)
PAGES_TO_READ = 3
PAGE_CHARS = 6000
WIKI_ARTICLE_CHARS = 30000
MAX_CAST = 30
MAX_CREW = 20
TOTAL_BUDGET_SECONDS = 600
IMG = "https://image.tmdb.org/t/p/"

CREW_ROLES = ("Director", "Producer", "Writer", "Music Director", "Cinematographer", "Editor")
JOB_ROLE = {"director": "Director", "producer": "Producer", "writer": "Writer", "screenplay": "Writer",
            "story": "Writer", "dialogue": "Writer", "original music composer": "Music Director",
            "music": "Music Director", "music director": "Music Director", "composer": "Music Director",
            "director of photography": "Cinematographer", "cinematography": "Cinematographer",
            "editor": "Editor"}
PLATFORMS = ('Theaters', 'Netflix', 'Amazon Prime', 'JioHotstar', 'Zee5', 'SonyLiv', 'YouTube', 'Amazon Prime Video',
             'Disney+', 'Max', 'Hulu', 'Apple TV+', 'Paramount+', 'Peacock', 'MX Player', 'Crunchyroll', 'BBC iPlayer',
             'Tubi', 'Pluto TV', 'Discovery+', 'Viki', 'Rakuten TV', 'The Roku Channel', 'Freevee', 'ITVX', 'MUBI',
             'Aha', 'Hoichoi', 'Sun NXT', 'Lionsgate Play', 'ALTBalaji', 'Eros Now', 'ShemarooMe', 'ManoramaMAX',
             'Chaupal', 'Stage', 'Ullu')
PLATFORM_ALIAS = {"amazon prime video": "Amazon Prime Video", "amazon video": "Amazon Prime Video",
                  "prime video": "Amazon Prime Video", "amazon prime": "Amazon Prime Video",
                  "jiohotstar": "JioHotstar", "hotstar": "JioHotstar", "disney+ hotstar": "JioHotstar",
                  "jiocinema": "JioHotstar", "zee5": "Zee5", "sonyliv": "SonyLiv", "sony liv": "SonyLiv",
                  "netflix": "Netflix", "netflix basic with ads": "Netflix", "youtube": "YouTube",
                  "apple tv": "Apple TV+", "apple tv+": "Apple TV+", "mx player": "MX Player",
                  "amazon mx player": "MX Player", "sun nxt": "Sun NXT", "aha": "Aha", "hoichoi": "Hoichoi",
                  "lionsgate play": "Lionsgate Play", "mubi": "MUBI", "eros now": "Eros Now",
                  "shemaroome": "ShemarooMe", "manoramamax": "ManoramaMAX", "chaupal": "Chaupal",
                  "stage": "Stage", "ullu": "Ullu", "altbalaji": "ALTBalaji", "theatres": "Theaters",
                  "theaters": "Theaters", "theatrical": "Theaters", "cinemas": "Theaters"}
VERDICTS = {"blockbuster": "Blockbuster", "all time blockbuster": "Blockbuster", "superhit": "Superhit",
            "super hit": "Superhit", "hit": "Hit", "semi hit": "Hit", "average": "Average", "above average": "Average",
            "below average": "Average", "flop": "Flop", "disaster": "Flop"}
UNRELEASED = {"Planned", "In Production", "Post Production", "Rumored"}

SYSTEM = ("You extract film facts for an Indian entertainment site. Use ONLY the sources given in the message. "
          "Never use your own memory. If a value is not written in the sources, leave it empty. Return JSON only.")

FACTS_PROMPT = """Film: __TITLE__ (__YEAR__). Today: __TODAY__.
Known facts (already verified, do NOT change them):
__KNOWN__

Fill ONLY these missing items, from the sources below: __MISSING__

Return JSON with exactly these keys (empty string / empty list when the sources do not state it):
{
 "releaseDate": "YYYY-MM-DD (India theatrical release if stated)",
 "duration": "runtime as stated, e.g. 154 minutes",
 "country": "country of origin",
 "certification": "Indian CBFC certificate only (U, UA, U/A 7+, U/A 13+, U/A 16+, A, S)",
 "genres": ["Action", "Drama"],
 "languages": ["Hindi"],
 "cast": [{"actor_name": "", "characterName": ""}],
 "crew": [{"name": "", "role": "Director | Producer | Writer | Music Director | Cinematographer | Editor"}],
 "boxOffice": {"budget": "", "opening": "", "domestic": "", "overseas": "", "worldwideCollection": "",
               "verdict": "Blockbuster | Superhit | Hit | Average | Flop", "description": ""},
 "ott": [{"platform": "Netflix", "date": "YYYY-MM-DD or empty"}]
}
Rules:
- Money exactly as the source writes it, with currency and unit (e.g. "₹250 crore", "US$12 million").
  "domestic" = India collection, "overseas" = outside India, "opening" = first-day collection.
- "verdict" ONLY if a source calls the film one of those words; otherwise "".
- "boxOffice.description": 1-2 sentences summarising the box office figures you found (no guesses).
- "ott": only streaming platforms a source says the film streams / will stream on.
- cast: in billing order, max 20, with character names when stated. For an upcoming film list the announced
  cast. crew: only the six roles listed.

SOURCES:
__SOURCES__"""

CONTENT_PROMPT = """Write the movie page text for "__TITLE__" for EntertainIndia (Indian entertainment news).
Language: __LANGUAGE__. Use ONLY the facts below. Never invent cast, dates, numbers, reviews or awards.
If a fact is missing, leave that topic out (do not write "unknown").

FACTS:
__FACTS__

SOURCE TEXT (for plot and production details only):
__SOURCES__

Return JSON:
{
 "description": "Markdown, 600-900 words. Start with a 2-3 sentence introduction (title, year, language, genre, director, lead cast). Then use these ## headings, skipping any with no facts: Plot (premise only, no ending/spoilers), Cast and Characters, Production, Music, Release and Box Office, Where to Watch, Awards. Short paragraphs, factual tone.",
 "metadescription": "140-155 characters, written to win the click on Google, see META below",
 "faqs": [{"question": "", "answer": ""}]
}
META: start with the film title and cover what people search for, with real facts from FACTS only.
Released film pattern: "Dhurandhar (2025): Ranveer Singh's spy thriller - cast, story, box office collection, IMDb rating
and where to watch on Netflix." Upcoming film pattern: "Ramayana release date, cast and trailer: Ranbir Kapoor and
Sai Pallavi star in Nitesh Tiwari's epic, releasing Diwali 2026." Name only the search words you have facts for
(cast, release date, box office, rating, OTT). No quotes, emoji, hashtags, clickbait or "Discover / Explore".
FAQs: 6 to 8 questions people search for (release date, cast, director, runtime, box office, OTT, certificate,
awards), each answered in 1-2 sentences from the facts only. Skip a question when its fact is missing.
__INSTRUCTIONS__"""


# ---------------------------------------------------------------- helpers

DEVANAGARI = re.compile(r"[\u0900-\u097F]")

def _c(value: Any, limit: int | None = None) -> str:
    return cel._clean(value, limit)


def parse_movie_ident(value: Any) -> tuple[str, str, int | None]:
    """'tt1234567' / imdb link -> ('imdb', id) · '12345' / TMDB link -> ('tmdb', id) ·
    'Title (2024)' -> ('name', 'Title', 2024) · 'Title' -> ('name', 'Title', None)."""
    v = _c(value, 200)
    m = re.search(r"(tt\d{6,10})", v)
    if m:
        return "imdb", m.group(1), None
    m = re.fullmatch(r"(?:https?://(?:www\.)?themoviedb\.org/movie/)?(\d{1,10})(?:-[^\s]*)?/?", v)
    if m:
        return "tmdb", m.group(1), None
    m = re.fullmatch(r"(.+?)\s*[\(\[]?\s*((?:19|20)\d{2})\s*[\)\]]?", v)
    if m and len(m.group(1)) > 1:
        return "name", m.group(1).strip(" -,"), int(m.group(2))
    return "name", v, None


def norm(value: Any) -> str:
    return re.sub(r"[^a-z0-9\u0900-\u097f]", "", str(value or "").lower())


def crew_role(job: Any) -> str | None:
    return JOB_ROLE.get(str(job or "").strip().lower())


def platform_of(name: Any) -> str | None:
    raw = _c(name).lower()
    if not raw:
        return None
    if raw in PLATFORM_ALIAS:
        return PLATFORM_ALIAS[raw]
    for p in PLATFORMS:
        if p.lower() == raw:
            return p
    for key, p in PLATFORM_ALIAS.items():      # "Netflix Kids", "Amazon Prime Video with Ads"
        if raw.startswith(key):
            return p
    return None


def verdict_of(value: Any) -> str | None:
    return VERDICTS.get(re.sub(r"[^a-z ]", "", str(value or "").lower()).strip())


def release_type(release_date: str | None, status: str | None, today: date) -> str | None:
    if status in UNRELEASED:
        return "upcoming"
    if release_date:
        return "upcoming" if release_date > today.isoformat() else "released"
    return None


def runtime_text(minutes: Any) -> str | None:
    try:
        m = int(float(minutes))
    except (TypeError, ValueError):
        return None
    return f"{m} min" if m > 0 else None


def dedupe_people(rows: list[dict], key: str) -> list[dict]:
    seen, out = set(), []
    for r in rows:
        k = (norm(r.get(key)), r.get("role", ""))
        if k[0] and k not in seen:
            seen.add(k)
            out.append(r)
    return out


# ---------------------------------------------------------------- TMDB

async def tmdb_film(client: httpx.AsyncClient, kind: str, value: str, year: int | None,
                    notes: list[str], today: date) -> dict | None:
    if not cel.TMDB_KEY:
        notes.append("CHECK TMDB_API_KEY is not set: using Wikidata / Wikipedia instead")
        return None
    try:
        mid = None
        if kind == "tmdb":
            mid = int(value)
        elif kind == "imdb":
            found = await cel.tmdb_get(client, f"/find/{value}", external_source="imdb_id")
            hits = (found or {}).get("movie_results") or []
            mid = hits[0]["id"] if hits else None
        else:
            params: dict = {"query": value, "include_adult": "false"}
            if year:
                params["year"] = year
            data = await cel.tmdb_get(client, "/search/movie", **params)
            results = (data or {}).get("results") or []
            exact = [r for r in results if norm(r.get("title")) == norm(value) or norm(r.get("original_title")) == norm(value)]
            if year:
                exact = [r for r in exact if str(r.get("release_date") or "")[:4] in (str(year), str(year - 1), str(year + 1))]
            if exact:
                best = max(exact, key=lambda r: r.get("popularity") or 0)
                mid = best["id"]
                if len(exact) > 1 and not year:
                    others = ", ".join(f"{_c(r.get('title'))} ({str(r.get('release_date') or '?')[:4]})"
                                       for r in exact if r is not best)[:200]
                    notes.append(f"CHECK several films have this title ({others}); picked the most popular "
                                 f"({str(best.get('release_date') or '?')[:4]}). Add the year, e.g. \"{value} (2024)\", or the TMDB ID if wrong.")
        if not mid:
            return None
        d = await cel.tmdb_get(client, f"/movie/{mid}",
                               append_to_response="credits,videos,release_dates,external_ids,watch/providers,translations")
        return tmdb_facts(d, today) if d else None
    except Exception as e:  # noqa: BLE001
        notes.append(f"CHECK TMDB not reachable ({cel._err(e)}). Some Indian networks block themoviedb.org: "
                     "used Wikidata / Wikipedia instead")
        return None


def tmdb_facts(d: dict, today: date) -> dict:
    release = cel._iso_date(d.get("release_date"))
    # Certificate: India only (a US rating is not shown on an Indian site).
    cert = None
    for r in (d.get("release_dates") or {}).get("results") or []:
        if r.get("iso_3166_1") == "IN":
            cert = next((_c(x.get("certification")) for x in r.get("release_dates") or [] if _c(x.get("certification"))), None)
    videos = (d.get("videos") or {}).get("results") or []
    trailer = (next((v for v in videos if v.get("site") == "YouTube" and v.get("type") == "Trailer" and v.get("official")), None)
               or next((v for v in videos if v.get("site") == "YouTube" and v.get("type") == "Trailer"), None)
               or next((v for v in videos if v.get("site") == "YouTube" and v.get("type") == "Teaser"), None))
    credits = d.get("credits") or {}
    cast = [{"actor_name": _c(p.get("name"), 200), "characterName": _c(p.get("character"), 200),
             "tmdb_id": str(p.get("id") or ""),
             "photo_url": f"{IMG}w185{p['profile_path']}" if p.get("profile_path") else None}
            for p in (credits.get("cast") or [])[:MAX_CAST] if _c(p.get("name"))]
    crew = dedupe_people([{"name": _c(p.get("name"), 200), "role": crew_role(p.get("job")),
                           "tmdb_id": str(p.get("id") or ""),
                           "photo_url": f"{IMG}w185{p['profile_path']}" if p.get("profile_path") else None}
                          for p in credits.get("crew") or [] if crew_role(p.get("job")) and _c(p.get("name"))], "name")
    crew.sort(key=lambda p: CREW_ROLES.index(p["role"]))
    region = ((d.get("watch/providers") or {}).get("results") or {}).get("IN") or {}
    ott, seen = [], set()
    for group, status in (("flatrate", "subscription"), ("free", "free"), ("ads", "free"), ("rent", "rent"), ("buy", "rent")):
        for p in region.get(group) or []:
            plat = platform_of(p.get("provider_name"))
            if plat and plat not in seen:
                seen.add(plat)
                ott.append({"platform": plat, "watch_status": status, **({"url": region["link"]} if region.get("link") else {})})
    box = {}
    if d.get("budget"):
        box["budget"] = f"US${int(d['budget']):,}"
    if d.get("revenue"):
        box["worldwideCollection"] = f"US${int(d['revenue']):,}"
    return {
        "source": "TMDB", "tmdb_id": str(d.get("id") or ""),
        "imdb_id": d.get("imdb_id") or (d.get("external_ids") or {}).get("imdb_id"),
        "title": _c(d.get("title"), 200), "original_title": _c(d.get("original_title"), 200),
        # Hindi title from TMDB's Hindi translation (used for Hindi movies)
        "title_hi": next((_c(t.get("data", {}).get("title"), 200) for t in (d.get("translations") or {}).get("translations") or []
                          if t.get("iso_639_1") == "hi" and DEVANAGARI.search(str(t.get("data", {}).get("title") or ""))), ""),
        "releaseDate": release, "releaseType": release_type(release, d.get("status"), today),
        "duration": runtime_text(d.get("runtime")),
        "country": ", ".join(_c(c.get("name")) for c in d.get("production_countries") or [] if c.get("name")),
        "overview": _c(d.get("overview"), 3000), "tagline": _c(d.get("tagline"), 300),
        "genres": [_c(g.get("name")) for g in d.get("genres") or [] if g.get("name")],
        "languages": [_c(l.get("english_name") or l.get("name")) for l in d.get("spoken_languages") or []
                      if (l.get("english_name") or l.get("name"))],
        "certification": cert, "trailer_id": trailer.get("key") if trailer else None,
        "poster_url": f"{IMG}w780{d['poster_path']}" if d.get("poster_path") else None,
        "backdrop_url": f"{IMG}w1280{d['backdrop_path']}" if d.get("backdrop_path") else None,
        "cast": cast, "crew": crew[:MAX_CREW], "where_to_watch": ott, "boxOffice": box,
        "url": f"https://www.themoviedb.org/movie/{d.get('id')}",
    }


# ---------------------------------------------------------------- Wikidata (backup)

WD_CREW = {"P57": "Director", "P162": "Producer", "P58": "Writer", "P86": "Music Director",
           "P344": "Cinematographer", "P1040": "Editor"}


def _genre_label(label: str) -> str:
    text = re.sub(r"\s+(film|movie|cinema)$", "", label.strip(), flags=re.I)
    return text[:1].upper() + text[1:] if text else ""


async def wikidata_film_qid(client: httpx.AsyncClient, kind: str, value: str, wiki_title: str | None) -> str | None:
    if kind in ("imdb", "tmdb"):
        prop = "P345" if kind == "imdb" else "P4947"
        hits = ((await cel._wd(client, cel.WD_API, action="query", list="search",
                               srsearch=f"haswbstatement:{prop}={value}")).get("query") or {}).get("search") or []
        return hits[0]["title"] if hits else None
    if wiki_title:
        ents = (await cel._wd(client, cel.WD_API, action="wbgetentities", sites="enwiki", titles=wiki_title,
                              props="info")).get("entities") or {}
        return next((q for q in ents if q.startswith("Q")), None)
    return None


async def _entities(client: httpx.AsyncClient, ids: list[str], props: str, languages: str = "en") -> dict:
    out: dict = {}
    for i in range(0, len(ids), 50):
        data = await cel._wd(client, cel.WD_API, action="wbgetentities", ids="|".join(ids[i:i + 50]),
                             props=props, languages=languages)
        out.update(data.get("entities") or {})
    return out


def _label(ent: dict | None) -> str:
    return _c(((ent or {}).get("labels") or {}).get("en", {}).get("value"))


async def wikidata_film(client: httpx.AsyncClient, qid: str, today: date) -> dict | None:
    film = (await _entities(client, [qid], "claims|labels|sitelinks", "en|hi")).get(qid)
    if not film:
        return None
    claims = film.get("claims") or {}
    cast_rows = []
    for c in claims.get("P161", []):
        pid = (((c.get("mainsnak") or {}).get("datavalue") or {}).get("value") or {}).get("id")
        q = c.get("qualifiers") or {}
        role_q = next((((x.get("datavalue") or {}).get("value") or {}).get("id") for x in q.get("P453", [])), None)
        role_t = next((((x.get("datavalue") or {}).get("value") or {}).get("text") for x in q.get("P4633", [])), None)
        if pid:
            cast_rows.append((pid, role_q, role_t))
    crew_rows = [(pid, role) for prop, role in WD_CREW.items() for pid in cel._claim(film, prop)]
    ref = list(dict.fromkeys([p for p, _, _ in cast_rows] + [r for _, r, _ in cast_rows if r] + [p for p, _ in crew_rows]
                             + cel._claim(film, "P136") + cel._claim(film, "P364") + cel._claim(film, "P495")))
    ents = await _entities(client, ref, "labels|claims") if ref else {}

    def person(pid: str) -> tuple[str, str, str | None]:
        e = ents.get(pid) or {}
        photo = cel._claim(e, "P18")
        tmdb = (cel._claim(e, "P4985") or [""])[0]
        return _label(e), str(tmdb), cel._commons_file_url(photo[0], 300) if photo else None

    cast = []
    for pid, role_q, role_t in cast_rows[:MAX_CAST]:
        name, tmdb, photo = person(pid)
        if name and not re.fullmatch(r"Q\d+", name):
            cast.append({"actor_name": name, "characterName": _c(role_t) or _label(ents.get(role_q)) if role_q or role_t else "",
                         "tmdb_id": tmdb, "photo_url": photo})
    crew = []
    for pid, role in crew_rows:
        name, tmdb, photo = person(pid)
        if name and not re.fullmatch(r"Q\d+", name):
            crew.append({"name": name, "role": role, "tmdb_id": tmdb, "photo_url": photo})

    dates = sorted(d for d in cel._claim(film, "P577") if d and not d.endswith("-00") and not d.endswith("-01-01"))
    dates = dates or sorted(d for d in cel._claim(film, "P577") if d)
    release = dates[0] if dates and cel._iso_date(dates[0]) else None
    minutes = None
    for v in cel._claim(film, "P2047"):
        amount, _, unit = str(v).partition("|")
        try:
            minutes = float(amount) * (60 if unit == "Q25235" else 1)
        except ValueError:
            pass
    poster = (cel._claim(film, "P3383") or [None])[0]
    imdb = (cel._claim(film, "P345") or [None])[0]
    tmdb_film_id = (cel._claim(film, "P4947") or [""])[0]
    wiki_title = ((film.get("sitelinks") or {}).get("enwiki") or {}).get("title")
    return {
        "source": "Wikidata", "qid": qid, "tmdb_id": str(tmdb_film_id or ""), "imdb_id": imdb,
        "title": _label(film), "original_title": "", "releaseDate": release,
        "title_hi": _c(((film.get("labels") or {}).get("hi") or {}).get("value"), 200),
        "releaseType": release_type(release, None, today), "duration": runtime_text(minutes),
        "country": ", ".join(x for x in (_label(ents.get(q)) for q in cel._claim(film, "P495")) if x),
        "overview": "", "tagline": "",
        "genres": [g for g in (_genre_label(_label(ents.get(q))) for q in cel._claim(film, "P136")) if g and not re.fullmatch(r"Q\d+", g)],
        "languages": [l for l in (_label(ents.get(q)) for q in cel._claim(film, "P364")) if l],
        "certification": None, "trailer_id": None,
        "poster_url": cel._commons_file_url(poster, 780) if poster else None, "backdrop_url": None,
        "cast": dedupe_people(cast, "actor_name"), "crew": dedupe_people(crew, "name")[:MAX_CREW],
        "where_to_watch": [], "boxOffice": {}, "wiki_title": wiki_title,
        "url": f"https://www.wikidata.org/wiki/{qid}",
    }


# ---------------------------------------------------------------- Wikipedia

async def wiki_film(client: httpx.AsyncClient, title: str, year: int | None, page: str | None = None) -> dict:
    """The film's English Wikipedia article: plain text, infobox wikitext and the poster."""
    page = page or await ma.find_film_page(client, title, year)
    if not page:
        return {}
    data = await cel._wd(client, "https://en.wikipedia.org/w/api.php", action="query", prop="extracts|pageimages",
                         explaintext=1, piprop="original|thumbnail", pithumbsize=780, titles=page, redirects=1,
                         formatversion=2)
    pg = next(iter((data.get("query") or {}).get("pages") or []), {}) or {}
    if pg.get("missing"):
        return {}
    infobox = ""
    lead = await ma._wikitext(client, pg.get("title") or page, 0)
    m = re.search(r"\{\{\s*Infobox film.*?\n\}\}", lead, re.S | re.I)
    if m:
        infobox = m.group(0)[:6000]
    poster = (pg.get("thumbnail") or {}).get("source") or (pg.get("original") or {}).get("source")
    real = pg.get("title") or page
    return {"title": real, "url": "https://en.wikipedia.org/wiki/" + real.replace(" ", "_"),
            "text": _c(pg.get("extract"), WIKI_ARTICLE_CHARS), "infobox": infobox, "poster_url": poster}


# ---------------------------------------------------------------- OMDb (optional)

async def omdb_film(client: httpx.AsyncClient, imdb_id: str | None) -> dict:
    if not ma.OMDB_KEY or not imdb_id:
        return {}
    try:
        r = await client.get("https://www.omdbapi.com/", params={"i": imdb_id, "apikey": ma.OMDB_KEY, "plot": "full"},
                             timeout=15)
        d = r.json() if r.status_code == 200 else {}
    except Exception:  # noqa: BLE001
        return {}
    if d.get("Response") != "True":
        return {}
    val = lambda k: None if d.get(k) in (None, "", "N/A") else d.get(k)  # noqa: E731
    minutes = re.match(r"(\d+)", val("Runtime") or "")
    rel = None
    try:
        from datetime import datetime
        rel = datetime.strptime(val("Released") or "", "%d %b %Y").date().isoformat()
    except ValueError:
        pass
    rating = val("imdbRating")
    try:
        rating = f"{float(rating):.1f}" if rating and 0 < float(rating) <= 10 else None
    except ValueError:
        rating = None
    return {"imdb_rating": rating, "duration": runtime_text(minutes.group(1)) if minutes else None, "releaseDate": rel,
            "genres": [g.strip() for g in (val("Genre") or "").split(",") if g.strip()],
            "languages": [g.strip() for g in (val("Language") or "").split(",") if g.strip()],
            "country": val("Country"), "plot": val("Plot"),
            "cast": [{"actor_name": a.strip(), "characterName": "", "tmdb_id": "", "photo_url": None}
                     for a in (val("Actors") or "").split(",") if a.strip()],
            "crew": [{"name": a.strip(), "role": "Director", "tmdb_id": "", "photo_url": None}
                     for a in (val("Director") or "").split(",") if a.strip()],
            "url": f"https://www.imdb.com/title/{imdb_id}/"}


# ---------------------------------------------------------------- merge + checks

EMPTY_FACTS = {"source": None, "tmdb_id": "", "imdb_id": None, "title": "", "title_hi": "", "original_title": "", "releaseDate": None,
               "releaseType": None, "duration": None, "country": "", "overview": "", "tagline": "", "genres": [],
               "languages": [], "certification": None, "trailer_id": None, "poster_url": None, "backdrop_url": None,
               "cast": [], "crew": [], "where_to_watch": [], "boxOffice": {}, "url": None}


def fill_gaps(base: dict, extra: dict | None) -> dict:
    """Copy values from extra only where base is empty."""
    out = dict(base)
    for k, v in (extra or {}).items():
        if v in (None, "", [], {}):
            continue
        if out.get(k) in (None, "", [], {}):
            out[k] = v
    return out


MIN_CAST = 3   # TMDB often lists only 0-2 names for an upcoming film; news sites list the full cast


def missing_items(f: dict) -> list[str]:
    miss = [k for k in ("releaseDate", "duration", "country", "certification", "genres", "languages", "crew")
            if not f.get(k)]
    if len(f.get("cast") or []) < MIN_CAST:
        miss.append("cast")
    if f.get("releaseType") == "upcoming":
        return miss                      # no box office or OTT before release
    box = f.get("boxOffice") or {}
    if not box.get("domestic") or not box.get("worldwideCollection") or not box.get("verdict"):
        miss.append("boxOffice")
    if not f.get("where_to_watch"):
        miss.append("ott")
    return miss


def apply_ai_facts(f: dict, ai: dict, today: date, notes: list[str]) -> dict:
    out = dict(f)
    if not out.get("releaseDate") and cel._iso_date(ai.get("releaseDate")):
        out["releaseDate"] = ai["releaseDate"]
    for k in ("duration", "country"):
        if not out.get(k) and _c(ai.get(k)):
            out[k] = _c(ai.get(k), 100)
    cert = _c(ai.get("certification"), 20)
    if not out.get("certification") and re.fullmatch(r"(U|UA|U/A( \d+\+)?|A|S|UA \d+\+)", cert or ""):
        out["certification"] = cert
    for k in ("genres", "languages"):
        if not out.get(k):
            out[k] = [_c(x, 60) for x in ai.get(k) or [] if isinstance(x, str) and _c(x)][:8]
    if len(out.get("cast") or []) < MIN_CAST:
        # keep TMDB / Wikidata names (with photos and IDs) first, add the names the sources list
        have = {norm(p.get("actor_name")) for p in out.get("cast") or []}
        extra = [{"actor_name": _c(p.get("actor_name"), 200), "characterName": _c(p.get("characterName"), 200),
                  "tmdb_id": "", "photo_url": None}
                 for p in ai.get("cast") or [] if isinstance(p, dict) and _c(p.get("actor_name"))
                 and norm(p.get("actor_name")) not in have]
        out["cast"] = (list(out.get("cast") or []) + extra)[:20]
    if not out.get("crew"):
        out["crew"] = [{"name": _c(p.get("name"), 200), "role": p.get("role"), "tmdb_id": "", "photo_url": None}
                       for p in ai.get("crew") or [] if isinstance(p, dict) and _c(p.get("name")) and p.get("role") in CREW_ROLES]
    box_ai = ai.get("boxOffice") if isinstance(ai.get("boxOffice"), dict) else {}
    box = dict(out.get("boxOffice") or {})
    for k in ("budget", "opening", "domestic", "overseas", "worldwideCollection", "description"):
        v = _c(box_ai.get(k), 300 if k == "description" else 120)
        # Rupee figures from Indian sources beat TMDB's US$ numbers for Indian films.
        if v and (not box.get(k) or (str(box.get(k)).startswith("US$") and "₹" in v)):
            box[k] = v
    verdict = verdict_of(box_ai.get("verdict"))
    if verdict and not box.get("verdict"):
        box["verdict"] = verdict
    elif _c(box_ai.get("verdict")) and not verdict:
        notes.append(f"CHECK box-office verdict \"{_c(box_ai.get('verdict'), 40)}\" is not one of Blockbuster/Superhit/Hit/Average/Flop: left empty")
    out["boxOffice"] = box
    if not out.get("where_to_watch"):
        rows, seen = [], set()
        for o in ai.get("ott") or []:
            plat = platform_of((o or {}).get("platform")) if isinstance(o, dict) else None
            if plat and plat not in seen:
                seen.add(plat)
                rows.append({"platform": plat, "watch_status": "subscription"})
        out["where_to_watch"] = rows
    if not out.get("releaseType"):
        out["releaseType"] = release_type(out.get("releaseDate"), None, today)
    return out


def brief(f: dict) -> str:
    keep = {k: f.get(k) for k in ("title", "releaseDate", "releaseType", "duration", "country", "certification",
                                  "genres", "languages", "boxOffice", "where_to_watch")}
    keep["cast"] = [f"{p['actor_name']} as {p['characterName']}" if p.get("characterName") else p["actor_name"]
                    for p in (f.get("cast") or [])[:15]]
    keep["crew"] = [f"{p['role']}: {p['name']}" for p in f.get("crew") or []]
    keep["overview"] = f.get("overview")
    keep["tagline"] = f.get("tagline")
    import json
    return json.dumps({k: v for k, v in keep.items() if v not in (None, "", [], {})}, ensure_ascii=False)


MONTHS_EN = ("January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
             "November", "December")
MONTHS_HI = ("जनवरी", "फरवरी", "मार्च", "अप्रैल", "मई", "जून", "जुलाई", "अगस्त", "सितंबर", "अक्टूबर", "नवंबर", "दिसंबर")


def nice_date(iso: Any, language: str = "en") -> str:
    m = re.fullmatch(r"(\d{4})-(\d{2})-(\d{2})", str(iso or ""))
    if not m:
        return str(iso or "")
    y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
    return f"{d} {(MONTHS_HI if language == 'hi' else MONTHS_EN)[mo - 1]} {y}"


def movie_meta(f: dict, title: str, language: str = "en") -> str:
    """Click-friendly meta description from verified facts only (fallback when the AI line is weak)."""
    hindi = language == "hi"
    year = str(f.get("releaseDate") or "")[:4]
    leads = [p.get("actor_name") for p in (f.get("cast") or [])[:2] if p.get("actor_name")]
    director = next((p.get("name") for p in f.get("crew") or [] if p.get("role") == "Director"), "")
    genre = ((f.get("genres") or [""])[0] or "").lower()
    if f.get("releaseType") == "upcoming":
        when = nice_date(f.get("releaseDate"), language)
        if hindi:
            who = f"{' और '.join(leads)} स्टारर " if leads else ""
            return f"{title} रिलीज़ डेट, कास्ट और ट्रेलर: {who}फिल्म" + (f" {when} को रिलीज़ होगी।" if when else " की पूरी जानकारी।")
        who = f": {' and '.join(leads)} star" + (f" in {director}'s {genre} film" if director else f" in this {genre} film") if leads else ""
        return f"{title} release date, cast and trailer{who}" + (f", releasing {when}." if when else ".")
    ott = [w.get("platform") for w in f.get("where_to_watch") or [] if w.get("platform") and w.get("platform") != "Theaters"][:1]
    box = (f.get("boxOffice") or {}).get("worldwideCollection")
    if hindi:
        bits = ["कास्ट", "कहानी"] + (["बॉक्स ऑफिस कलेक्शन"] if box else []) + (["IMDb रेटिंग"] if f.get("imdb_rating") else [])
        lead = f" {' और '.join(leads)} की" if leads else ""
        return f"{title} ({year}):{lead} फिल्म की {', '.join(bits)}" + (f" और {ott[0]} पर कहां देखें।" if ott else " की पूरी जानकारी।")
    head = f"{title} ({year})" if year else title
    who = f": {leads[0]}'s {genre} film" if leads and genre else (f": {' and '.join(leads)}" if leads else "")
    bits = ["cast", "story"] + (["box office collection"] if box else []) + ([f"IMDb rating {f['imdb_rating']}"] if f.get("imdb_rating") else [])
    return f"{head}{who} - {', '.join(bits)}" + (f" and where to watch on {ott[0]}." if ott else ".")


def meta_ok(text: Any, title: str, f: dict | None = None, language: str = "en") -> str | None:
    t = re.sub(r"\s+", " ", re.sub(r"[#*_`\"“”]", "", str(text or ""))).strip()
    if len(t) < 110 and f is not None:           # too short to earn the click: build it from verified facts
        built = movie_meta(f, title, language)
        if len(built) > len(t):
            t = built
    if not t:
        return None
    if not norm(t).startswith(norm(title)[:20]):
        t = f"{title}: {t}"
    if len(t) > 160:
        t = t[:157].rsplit(" ", 1)[0].rstrip(",;:-– ") + "…"
    return t


def clean_faqs(items: Any) -> list[dict]:
    out = []
    for q in items or []:
        if isinstance(q, dict) and _c(q.get("question")) and _c(q.get("answer")):
            out.append({"question": _c(q["question"], 250), "answer": _c(q["answer"], 1500)})
    return out[:8]


def queries_for(title: str, year: int | None, have_basics: bool, f: dict | None = None) -> list[str]:
    """Searches for what is still missing, most important first (max MAX_SEARCHES)."""
    f = f or {}
    y = f" {year}" if year else ""
    qs = []
    if not have_basics:
        qs.append(f"{title}{y} film cast director release date runtime")
    elif len(f.get("cast") or []) < MIN_CAST:
        qs.append(f"{title}{y} film star cast actors and characters")
    if f.get("releaseType") == "upcoming":
        qs.append(f"{title}{y} film release date trailer cast announced")
    else:
        qs.append(f"{title}{y} film box office collection worldwide verdict")
        qs.append(f"{title}{y} film OTT release platform streaming")
    return qs[:MAX_SEARCHES]


# ---------------------------------------------------------------- Hindi names

HINDI_PROMPT = """Write each English text below in Hindi (Devanagari script), the way Hindi film news sites write it.
- People's names and film character names: transliterate the sound (Salman Khan -> सलमान खान). Never translate their meaning.
- Award ceremony names: their usual Hindi form (Filmfare Awards -> फिल्मफेयर अवॉर्ड्स, National Film Awards -> राष्ट्रीय फिल्म पुरस्कार).
- Award categories: translate (Best Actor -> सर्वश्रेष्ठ अभिनेता, Best Music Director -> सर्वश्रेष्ठ संगीत निर्देशक).
- Film titles: transliterate.
Do not add or remove information. Return JSON {"items": {"<English text>": "<Hindi>"}} with EVERY input text as a key.
TEXTS:
__TEXTS__"""


async def to_hindi(texts: list[str], notes: list[str], what: str) -> dict[str, str]:
    """One AI call: English text -> Hindi (Devanagari). Returns only valid Hindi forms."""
    todo = list(dict.fromkeys(t.strip() for t in texts if isinstance(t, str) and t.strip() and not DEVANAGARI.search(t)))
    if not todo:
        return {}
    if not cel.OPENAI_API_KEY:
        notes.append(f"CHECK OPENAI_API_KEY is not set: {what} left in English")
        return {}
    import json
    try:
        async with httpx.AsyncClient(follow_redirects=True) as client:
            out = await cel.openai_json(client, "You write Hindi text for an Indian entertainment site. Return JSON only.",
                                        HINDI_PROMPT.replace("__TEXTS__", json.dumps(todo, ensure_ascii=False)))
    except Exception as e:  # noqa: BLE001
        notes.append(f"CHECK {what} left in English: Hindi translation failed ({cel._err(e)})")
        return {}
    items = (out or {}).get("items") if isinstance(out, dict) else None
    items = items if isinstance(items, dict) else {}
    return {k: _c(v, 300) for k, v in items.items()
            if isinstance(v, str) and DEVANAGARI.search(v) and len(v) <= 3 * len(k) + 30}


async def hindi_title(f: dict, notes: list[str]) -> str:
    """Hindi movie title: TMDB Hindi translation, else Wikidata Hindi label, else AI transliteration."""
    if DEVANAGARI.search(f.get("title_hi") or ""):
        return f["title_hi"]
    got = (await to_hindi([f.get("title") or ""], notes, "title")).get((f.get("title") or "").strip())
    if got:
        notes.append(f"CHECK Hindi title \"{got}\" was written by AI (TMDB / Wikidata have no Hindi title)")
        return got
    return f.get("title") or ""


async def hindi_names(cast: list[dict], crew: list[dict], awards: list[dict], notes: list[str],
                      known: dict[str, str] | None = None) -> None:
    """Hindi movie: cast, character, crew and award names in Hindi (in place).
    English originals stay in actor_name_en / name_en, used by Strapi to find the "-hindi" celebrity profile."""
    texts: list[str] = []
    for p in cast:
        texts += [p.get("actor_name"), p.get("characterName")]
    texts += [p.get("name") for p in crew]
    for a in awards:
        texts += [a.get("title"), a.get("category"), a.get("name")]
    todo = list(dict.fromkeys(t.strip() for t in texts if isinstance(t, str) and t.strip() and not DEVANAGARI.search(t)))
    for p in cast:
        p["actor_name_en"] = p.get("actor_name")
    for p in crew:
        p["name_en"] = p.get("name")
    known = {k: v for k, v in (known or {}).items() if k and v and DEVANAGARI.search(v)}
    rest = [t for t in todo if t not in known]
    hi = {**known, **(await to_hindi(rest, notes, "cast / award names") if rest else {})}
    tr = lambda t: hi.get(t.strip(), t) if isinstance(t, str) and t.strip() else t  # noqa: E731
    for p in cast:
        p["actor_name"], p["characterName"] = tr(p.get("actor_name")), tr(p.get("characterName"))
    for p in crew:
        p["name"] = tr(p.get("name"))
    for a in awards:
        for k in ("title", "category", "name"):
            a[k] = tr(a.get(k))
    left = [t for t in todo if t not in hi]
    if left:
        notes.append(f"CHECK {len(left)} names left in English (no Hindi form returned): {', '.join(left[:5])}")


# ---------------------------------------------------------------- pipeline

async def write_movie(name: str, language: str, instructions: str = "", with_awards: bool = True) -> dict:
    started = time.monotonic()
    today = date.today()
    notes: list[str] = []
    kind, value, year = parse_movie_ident(name)
    cel.PROBLEMS.clear()
    report: dict = {"searches": 0, "sources": []}

    async with httpx.AsyncClient(follow_redirects=True) as client:
        # 1) TMDB
        facts = await tmdb_film(client, kind, value, year, notes, today)
        title = (facts or {}).get("title") or (value if kind == "name" else "")
        film_year = year or int(str((facts or {}).get("releaseDate") or "0")[:4] or 0) or None

        # 2) Wikipedia article (always: plot, production, box office text) + Wikidata backup
        wd = None
        wiki: dict = {}
        try:
            if not facts:
                qid = await wikidata_film_qid(client, kind, value, None)
                if not qid and title:
                    page = await ma.find_film_page(client, title, film_year)
                    qid = await wikidata_film_qid(client, "name", title, page) if page else None
                if qid:
                    wd = await wikidata_film(client, qid, today)
                if wd:
                    notes.append("Data from Wikidata + Wikipedia (TMDB did not return this film)")
                    title = title or wd["title"]
                    film_year = film_year or int(str(wd.get("releaseDate") or "0")[:4] or 0) or None
            if title:
                wiki = await wiki_film(client, title, film_year, (wd or {}).get("wiki_title"))
        except Exception as e:  # noqa: BLE001
            notes.append(f"CHECK Wikipedia/Wikidata not reachable ({cel._err(e)})")
        if not facts and not wd and not wiki:
            return {"ok": False, "error": f"Film not found on TMDB, Wikidata or Wikipedia: \"{name}\". "
                                          "Try \"Title (year)\", the IMDb ID (tt…) or the TMDB ID."}
        f = fill_gaps(EMPTY_FACTS, facts or wd)
        f["title"] = f.get("title") or (wiki.get("title", "").split(" (")[0]) or title
        if not f.get("title_hi") and wd and wd.get("title_hi"):
            f["title_hi"] = wd["title_hi"]
        # Hindi movie: title in Hindi (TMDB / Wikidata, else AI); the slug is still built from the English title.
        display_title = await hindi_title(f, notes) if language == "hi" else f["title"]
        if not f.get("poster_url") and wiki.get("poster_url"):
            f["poster_url"] = wiki["poster_url"]
        if facts and not facts.get("cast"):
            f = fill_gaps(f, wd)

        # 3) OMDb gaps
        omdb = await omdb_film(client, f.get("imdb_id"))
        if not ma.OMDB_KEY:
            notes.append("CHECK OMDB_API_KEY is not set: IMDb rating not filled")
        elif f.get("imdb_id") and not omdb.get("imdb_rating"):
            notes.append("CHECK IMDb rating not found on OMDb")
        if omdb:
            f = fill_gaps(f, {k: v for k, v in omdb.items() if k not in ("plot", "url")})
            if not f.get("overview") and omdb.get("plot"):
                f["overview"] = _c(omdb["plot"], 3000)
            report["sources"].append(omdb["url"])

        # 4) web search for box office / OTT (and basics when TMDB failed)
        sources: list[dict] = []
        if wiki:
            sources.append({"title": "Wikipedia", "url": wiki["url"],
                            "text": (("INFOBOX:\n" + wiki["infobox"] + "\n\n") if wiki.get("infobox") else "") + wiki["text"]})
        miss = missing_items(f)
        if miss:
            urls: list[str] = []
            for q in queries_for(f["title"], film_year, bool(facts or wd), f):
                hits = await cel.search(client, q)
                report["searches"] += 1
                for h in hits:
                    u = h.get("url") or ""
                    if u and not cel._is_blocked(u) and "wikipedia.org" not in u and u not in urls:
                        urls.append(u)
            pages = await asyncio.gather(*(cel.read_page(client, u, PAGE_CHARS) for u in urls[:PAGES_TO_READ + 2]))
            for u, text in zip(urls, pages):
                if text and len(sources) < PAGES_TO_READ + 1:
                    sources.append({"title": u.split("/")[2], "url": u, "text": text})

        # 5) AI pass 1: gaps only, from sources
        if miss and sources and cel.OPENAI_API_KEY:
            src_text = "\n\n".join(f"[{s['title']}] {s['url']}\n{s['text'][:14000]}" for s in sources)
            prompt = (FACTS_PROMPT.replace("__TITLE__", f["title"]).replace("__YEAR__", str(film_year or "year unknown"))
                      .replace("__TODAY__", today.isoformat()).replace("__KNOWN__", brief(f))
                      .replace("__MISSING__", ", ".join(miss)).replace("__SOURCES__", src_text))
            try:
                ai = await cel.openai_json(client, SYSTEM, prompt)
                f = apply_ai_facts(f, ai if isinstance(ai, dict) else {}, today, notes)
            except Exception as e:  # noqa: BLE001
                notes.append(f"CHECK AI facts pass failed ({cel._err(e)}): only TMDB/Wikidata values were used")
        elif miss and not cel.OPENAI_API_KEY:
            notes.append("CHECK OPENAI_API_KEY is not set: gaps were not filled and no description was written")
        report["sources"] = ([f["url"]] if f.get("url") else []) + [s["url"] for s in sources] + report["sources"]
        report["searches_log"] = list(cel.PROBLEMS)

        # 6) AI pass 2: description, meta description, FAQs
        content: dict = {}
        if cel.OPENAI_API_KEY:
            src_text = "\n\n".join(f"[{s['title']}] {s['text'][:9000]}" for s in sources[:3])
            prompt = (CONTENT_PROMPT.replace("__TITLE__", display_title)
                      .replace("__LANGUAGE__", "Hindi (Devanagari script)" if language == "hi" else "English")
                      .replace("__FACTS__", brief(f)).replace("__SOURCES__", src_text or "(none)")
                      .replace("__INSTRUCTIONS__", f"Editor instructions: {instructions}" if instructions else ""))
            try:
                content = await cel.openai_json(client, SYSTEM, prompt)
            except Exception as e:  # noqa: BLE001
                notes.append(f"CHECK description not written: AI failed ({cel._err(e)})")
        description = _c(content.get("description")) and str(content.get("description")).strip()
        if not description and f.get("overview"):
            description = f["overview"]
            notes.append("CHECK description = TMDB overview only (AI description not available)")

    # 7) awards (Wikipedia tables + official IIFA pages only)
    awards: list[dict] = []
    if with_awards and f.get("title"):
        try:
            res = await ma.find_awards(f["title"], film_year, f.get("tmdb_id") or None, [], instructions)
            awards = res.get("award") or []
            notes += [f"Awards: {n}" for n in (res.get("notes") or [])[:6]]
            report["sources"] += [u for u in (res.get("report") or {}).get("sources", []) if u not in report["sources"]]
        except Exception as e:  # noqa: BLE001
            notes.append(f"CHECK awards not fetched ({cel._err(e)}); use the Movie Awards page later")

    cast, crew = [dict(p) for p in f.get("cast") or []], [dict(p) for p in f.get("crew") or []]
    if language == "hi":
        await hindi_names(cast, crew, awards, notes, {f["title"]: display_title})

    notes += [f"CHECK {p}" for p in report.pop("searches_log", []) if f"CHECK {p}" not in notes]
    box = {k: v for k, v in (f.get("boxOffice") or {}).items() if v}
    fields = {
        "title": display_title,
        "title_en": f["title"],          # for the slug ("<english-title>-hindi") and lookups; not saved
        "releaseDate": f.get("releaseDate"),
        "releaseType": f.get("releaseType"),
        "duration": f.get("duration"),
        "country": f.get("country") or None,
        "trailer_id": f.get("trailer_id"),
        "description": description or None,
        "metadescription": meta_ok(content.get("metadescription"), display_title, {**f, "cast": cast, "crew": crew}, language),
        "faqs": clean_faqs(content.get("faqs")),
        "boxOffice": [box] if box else [],
        "where_to_watch": f.get("where_to_watch") or [],
        "award": awards,
        "language": "hi" if language == "hi" else "en",
    }
    for k, label in (("releaseDate", "release date"), ("poster_url", "poster"), ("cast", "cast"),
                     ("trailer_id", "trailer"), ("certification", "certificate")):
        if not (fields.get(k) if k in fields else f.get(k)):
            notes.append(f"MISSING {label}: not found in TMDB / Wikidata / Wikipedia / sources")
    report["seconds"] = round(time.monotonic() - started, 1)
    report["source"] = f.get("source") or "Wikipedia"
    return {
        "ok": True, "fields": fields, "tmdb_id": f.get("tmdb_id") or None, "imdb_id": f.get("imdb_id"),
        "media": {"poster_url": f.get("poster_url"), "backdrop_url": f.get("backdrop_url")},
        "genres": f.get("genres") or [], "languages": f.get("languages") or [],
        "release_year": str(f.get("releaseDate") or "")[:4] or (str(film_year) if film_year else None),
        "age_rating": f.get("certification"),
        "imdb_rating": f.get("imdb_rating"),
        "cast": cast, "crew": crew,
        "notes": notes, "report": report,
    }


@router.post("/movie-writer")
async def movie_writer(request: Request, x_ai_writer_secret: str = Header(default="")):
    if not cel.AI_WRITER_SECRET or x_ai_writer_secret != cel.AI_WRITER_SECRET:
        return JSONResponse({"ok": False, "error": "forbidden"}, status_code=403)
    body = await request.json()
    name = _c(body.get("name") or body.get("title") or body.get("tmdb_id") or body.get("imdb_id"), 200)
    if not name:
        return JSONResponse({"ok": False, "error": "title, IMDb ID or TMDB ID is required"}, status_code=400)
    try:
        result = await asyncio.wait_for(
            write_movie(name, "hi" if str(body.get("language") or "").lower() in ("hi", "hindi") else "en", str(body.get("instructions") or ""),
                        body.get("awards") is not False),
            timeout=TOTAL_BUDGET_SECONDS)
    except asyncio.TimeoutError:
        return JSONResponse({"ok": False, "error": "timed out"}, status_code=504)
    except Exception as e:  # noqa: BLE001
        log.exception("[movie] failed")
        return JSONResponse({"ok": False, "error": str(e)[:300]}, status_code=502)
    if not result.get("ok"):
        return JSONResponse(result, status_code=404)
    return result
