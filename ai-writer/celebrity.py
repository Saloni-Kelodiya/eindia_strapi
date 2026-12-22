"""Celebrity profile writer for EntertainIndia (Strapi `celebrities_profiles`).

Flow: 5 Google searches (SerpAPI with failover, Serper backup) -> read the top pages
-> Wikipedia for birth/death dates and spouse -> AI (lowest-cost model) drafts JSON
for the Strapi schema -> focused second pass for any mandatory section still empty
-> code checks every field (enums, dates, sources, duplicates, counts).

Mounted from main.py with:  app.include_router(celebrity_router)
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
from urllib.parse import quote

import httpx
from bs4 import BeautifulSoup
from fastapi import APIRouter, Header, Request
from fastapi.responses import JSONResponse

log = logging.getLogger("ai-writer.celebrity")
router = APIRouter()

AI_WRITER_SECRET = os.getenv("AI_WRITER_SECRET", "")
OPENAI_API_KEY = os.getenv("OPENAI_API_KEY", "").strip()
# Lowest-cost model by default (same as OPENAI_MODEL=cheapest in main.py).
# The fallback is used only when the lowest model is not available on the key.
# Lowest-cost OpenAI model: the newest "nano" model your key can use (asked from OpenAI, so a
# retired model name never breaks the writer). CELEBRITY_MODEL in .env forces one model first.
CELEBRITY_MODEL = os.getenv("CELEBRITY_MODEL", "").strip()
DEFAULT_MODEL = "gpt-5-nano"     # used only when the model list cannot be read
_MODEL_CACHE: dict = {"at": 0.0, "chain": []}
SERPER_API_KEY = os.getenv("SERPER_API_KEY", "").strip()
# real SerpAPI keys are 64 characters; placeholders like "newkey1" are ignored (Serper is used instead)
SERPAPI_KEYS = [k.strip() for k in os.getenv("SERPAPI_KEYS", "").split(",") if len(k.strip()) >= 32]
MAX_SEARCHES = 4          # rule: at most 4 Serper/SerpAPI searches per celebrity
PAGES_TO_READ = 4
PAGE_CHARS = 6000
TOTAL_BUDGET_SECONDS = 600
TMDB_KEY = os.getenv("TMDB_API_KEY", "").strip()   # free key from themoviedb.org (Settings > API)
TMDB_BASE = "https://api.themoviedb.org/3"
# TMDB has no "web series" flag: a show counts as a web series when a streaming platform broadcasts it.
STREAMERS = ("netflix", "amazon", "prime video", "disney", "hotstar", "jiocinema", "zee5", "sonyliv", "voot",
             "mx player", "apple tv", "hbo", "hulu", "alt balaji", "eros now")
NOT_DISCLOSED = "Not publicly disclosed"

# ---- Strapi enums (must match the schema JSON exactly) -------------------
SOCIAL_PLATFORMS = {"instagram": "Instagram", "twitter": "Twitter", "x": "Twitter", "x (twitter)": "Twitter",
                    "facebook": "Facebook", "youtube": "YouTube"}
PROJECT_TYPES = {"movie": "Movie", "film": "Movie", "web series": "Web Series", "tv show": "TV Show",
                 "music video": "Music Video", "ott film": "OTT Film"}
# NOTE: the schema stores " Married" with a leading space. Kept as-is so the value matches Strapi.
MARITAL = {"single": "Single", "married": " Married", "divorced": "Divorced"}

FAMILY_KEYS = ("father", "mother", "spouse", "brother", "sister", "children")
PERSONAL_KEYS = ("maritalStatus", "religion", "hobbies", "education", "netWorth", "hometown", "nationality",
                 "height", "real_name")
MANDATORY_PERSONAL = ("religion", "hobbies", "education", "hometown", "nationality")

# Speculation is never published (requirement: no private, speculative or unverified information).
RUMOUR = re.compile(r"\b(reported|reportedly|rumou?rs?|allegedly|speculat\w*|linked to|affairs?)\b", re.I)

SKIP_HOSTS = ("youtube.com", "instagram.com", "facebook.com", "twitter.com", "x.com", "pinterest.", "reddit.com",
              "quora.com", "tiktok.com")

SYSTEM = (
    "You write verified celebrity profile data for EntertainIndia, an Indian entertainment website. "
    "Use ONLY the facts in the SOURCES and WIKIPEDIA blocks. Never guess, assume or fill gaps from memory. "
    "Do not include rumours, speculation, affairs or claims marked 'reported'. "
    "Never state an unconfirmed release date as confirmed. Never include private addresses, "
    "phone numbers or unverified relationships. Do not mention sources or research inside the text. "
    "Keep the bio in English unless the requested language is Hindi."
)

PROMPT = """Create the celebrity profile JSON for: {name}
Requested language: {language}  (write Bio in this language)
Today's date: {today}
Extra editor instructions: {instructions}

WIKIPEDIA (verified structured facts): {wiki}

TMDB (verified; primary source for filmography, dates, biography and social links): {tmdb}

SOURCES (numbered, use only these):
{sources}

Return ONE JSON object with exactly these keys:
{{
  "name": "full correct name",
  "tagline": "one short line about identity or achievement (max 120 chars)",
  "popularname": "the nicknames fans commonly call this person, comma-separated, exactly as the sources state them (e.g. for Salman Khan: Sallu, Bhaijaan); '' if the sources name none",
  "bio_markdown": "leave empty: the biography is written in a later step",
  "metadescription": "",
  "familyDetails": {{"father": "full name", "mother": "full name", "spouse": "full name(s), with marriage year if stated", "brother": "ALL brothers, full names, comma-separated", "sister": "ALL sisters, full names, comma-separated", "children": "ALL children, full names, comma-separated"}},
  "personalLife": {{"maritalStatus": "Single|Married|Divorced|''", "religion": "", "hobbies": "", "education": "schools, colleges, degrees", "netWorth": "only if a source states it", "hometown": "", "nationality": "", "height": "as the source gives it (cm, m or feet)", "real_name": "birth name if different"}},
  "social_accounts": [{{"platform": "Instagram|Twitter|Facebook|YouTube", "username": "", "profileurl": "", "official_source": "where it was confirmed"}}],
  "upcoming_projects": [{{"title": "", "projecttype": "Movie|Web Series|TV Show|Music Video|OTT Film", "role": "", "director_production": "", "release_date": "YYYY-MM-DD or ''", "status_description": "e.g. announced, filming, expected 2027 (not confirmed)", "source_url": "the exact URL from SOURCES that states this project"}}],
  "career_timeline": [{{"year": "YYYY", "title": "event with a meaningful one-line description"}}],
  "awards": [{{"name": "", "organization": "", "category": "", "year": "YYYY", "won": true, "project": "", "ceremony": ""}}],
  "filmography": {{"movies": [{{"title": "", "year": "YYYY", "source_url": ""}}], "web_series": [{{"title": "", "year": "YYYY", "source_url": ""}}], "tv_shows": [{{"title": "", "year": "YYYY", "source_url": ""}}]}},
  "professions": ["Actor / Actress / Singer / Director / Producer ... as the sources state"],
  "faqs": []
}}

Rules: MANDATORY sections are awards, upcoming_projects, familyDetails, personalLife, career_timeline and
filmography. Fill them completely from SOURCES. Include EVERY award and nomination the SOURCES state (with year);
nominations have "won": false. Include EVERY announced, upcoming or in-production project whose release date is
after today, with its source_url. Projects that were already released (such as last year's films) are NOT upcoming.
List every movie, web series and TV show the SOURCES name, each once, with its year.
If SOURCES say nothing about a field, leave it empty. Fill familyDetails and personalLife as completely as the sources
allow (every parent, sibling, spouse and child they name; marital status; height). social_accounts: only the person's
own official accounts named in the sources, never fan, tribute or copycat pages. Leave bio_markdown, metadescription
and faqs empty: they are written in the next step from these facts."""

# Content pass: the long biography, FAQs, meta description and tagline, from the checked facts + full sources.
CONTENT_PROMPT = """Write the public profile text for __NAME__ for EntertainIndia (Indian entertainment news).
Language: __LANGUAGE__ (write every value in this language). Today: __TODAY__.

VERIFIED FACTS (already checked; use them, never contradict them):
__FACTS__

SOURCES (full text; every sentence you write must be supported by the facts or these sources):
__SOURCES__

Return ONE JSON object:
{"bio_markdown": "...", "faqs": [{"question": "...", "answer": "..."}], "metadescription": "...", "tagline": "..."}

bio_markdown — a detailed biography of 1000 to 1500 words in Markdown, with these ## headings in this order
(leave out a heading only when the sources say nothing for it):
## Early life and family background
## Education
## Career beginnings
## Breakthrough
## Career highlights   (year by year: film or series titles, roles, directors and co-stars when the sources name them)
## Recent and upcoming work
## Other work   (singing, production, business, brand endorsements, television)
## Awards and recognition   (name the awards, categories, years and films)
## Personal life
## Public image and philanthropy
Write full paragraphs of 3 to 5 sentences, rich in specific facts: years, titles, roles, places, names. No filler,
no opinions, no rumours, affairs or speculation, no "reportedly". Do not mention sources or research.

faqs — 6 to 8 questions people search for (age and birth date, hometown, family, education, debut film, best-known
films, awards, upcoming projects, net worth only if the sources state it). Each answer 1 to 3 full sentences of facts.

metadescription — 140 to 155 characters, written to win the click on Google. Start with the full name, then what
people search for, backed by concrete facts from FACTS: age or birth year, spouse, two best-known films, a top award.
Pattern: "Paresh Rawal biography: age 70, wife Swaroop Sampat, Hera Pheri and OMG films, Padma Shri, family and
latest movies." Use only search words you have facts for (biography, age, wife/husband, family, movies, awards,
net worth). Write it in the profile language. No quotes, emoji, hashtags, markdown, clickbait or words like
"Discover", "Explore", "Learn about".

tagline — one line of at most 100 characters about identity or achievement."""

# Second pass: only the mandatory sections that the first pass left empty, from the same sources.
GAP_PROMPT = """FOCUSED PASS for __NAME__ (today: __TODAY__). Fill ONLY these missing sections: __MISSING__.
Return ONE JSON object with keys for those sections only, in these shapes:
{"awards": [{"name": "", "organization": "", "category": "", "year": "YYYY", "won": true, "project": "", "ceremony": "", "source_url": ""}],
 "upcoming_projects": [{"title": "", "projecttype": "Movie|Web Series|TV Show|Music Video|OTT Film", "role": "", "release_date": "YYYY-MM-DD or ''", "status_description": "", "source_url": ""}],
 "familyDetails": {"father": "", "mother": "", "spouse": "", "brother": "", "sister": "", "children": ""},
 "personalLife": {"maritalStatus": "Single|Married|Divorced|''", "religion": "", "hobbies": "", "education": "", "netWorth": "", "hometown": "", "nationality": "", "height": "", "real_name": ""},
 "career_timeline": [{"year": "YYYY", "title": ""}],
 "filmography": {"movies": [{"title": "", "year": "YYYY", "source_url": ""}], "web_series": [{"title": "", "year": "YYYY", "source_url": ""}], "tv_shows": [{"title": "", "year": "YYYY", "source_url": ""}]}}
Include every award or nomination the sources state. Include only upcoming projects with a release date after today.
Use only what the sources say. Empty values are allowed when the sources say nothing. Do not guess.

SOURCES:
__SOURCES__"""


# ---- helpers ---------------------------------------------------------------

PROBLEMS: list[str] = []   # network / key problems seen in the current run (shown to the editor)


def _err(e: Exception) -> str:
    """Exception text that is never blank (httpx timeouts have an empty message)."""
    return f"{type(e).__name__}: {str(e)[:120]}" if str(e) else type(e).__name__


def _problem(text: str) -> None:
    if text not in PROBLEMS:
        PROBLEMS.append(text)
        log.warning("[celebrity] %s", text)


def _clean(value: Any, limit: int | None = None) -> str:
    text = re.sub(r"\s+", " ", str(value or "")).strip()
    return text[:limit].rstrip() if limit and len(text) > limit else text


def _slug(name: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    return s[:80] or "celebrity"


def _year(value: Any) -> str | None:
    m = re.search(r"(19|20)\d{2}", str(value or ""))
    return m.group(0) if m else None


def _iso_date(value: Any) -> str | None:
    text = str(value or "").strip()
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
        return None
    try:
        date.fromisoformat(text)
        return text
    except ValueError:
        return None


def _is_blocked(url: str) -> bool:
    return any(h in url.lower() for h in SKIP_HOSTS)


def _clean_list(value: Any) -> list:
    return [x for x in (value or []) if isinstance(x, dict)]


def _safe(value: Any, limit: int) -> str | None:
    """Text for the profile, or None when it is empty or speculative."""
    text = _clean(value, limit)
    if not text or RUMOUR.search(text):
        return None
    return text


# ---- TMDB (primary source: free API, saves search credits) --------------

async def tmdb_get(client: httpx.AsyncClient, path: str, **params: Any) -> dict | None:
    r = await client.get(f"{TMDB_BASE}{path}", params={"api_key": TMDB_KEY, **params}, timeout=20)
    return r.json() if r.status_code == 200 else None


IMG = "https://image.tmdb.org/t/p/"
IMDB_ID_RX = re.compile(r"^nm\d{5,10}$")


def parse_ident(value: Any) -> tuple[str, str]:
    """'nm1234567' -> ('imdb', id) · '12345' -> ('tmdb', id) · anything else -> ('name', text)."""
    v = _clean(value, 120)
    m = re.search(r"(nm\d{5,10})", v)
    if m:
        return "imdb", m.group(1)
    m = re.fullmatch(r"(?:https?://www\.themoviedb\.org/person/)?(\d{1,10})(?:-.*)?", v)
    if m:
        return "tmdb", m.group(1)
    return "name", v


async def tmdb_lookup(client: httpx.AsyncClient, name: str, ident: tuple[str, str] | None = None) -> dict | None:
    """Find the person on TMDB by name, IMDb id (nm…) or TMDB id. None = no key or not found."""
    if not TMDB_KEY:
        return None
    try:
        kind, value = ident or ("name", name)
        pid = None
        if kind == "imdb":
            found = await tmdb_get(client, f"/find/{value}", external_source="imdb_id")
            hits = (found or {}).get("person_results") or []
            pid = hits[0]["id"] if hits else None
        elif kind == "tmdb":
            pid = int(value)
        else:
            data = await tmdb_get(client, "/search/person", query=value, include_adult="false")
            exact = [p for p in (data or {}).get("results", []) if _clean(p.get("name")).lower() == value.lower()]
            if exact:
                pid = max(exact, key=lambda p: p.get("popularity") or 0)["id"]
        if not pid:
            return None
        person = await tmdb_get(client, f"/person/{pid}",
                                append_to_response="movie_credits,tv_credits,external_ids,images,tagged_images")
        return await tmdb_facts(client, person, date.today()) if person else None
    except Exception as e:  # noqa: BLE001
        _problem(f"TMDB not reachable ({_err(e)}). Some Indian networks block themoviedb.org: try another network or a VPN/DNS change")
        return None


# ---- Wikidata (backup when TMDB fails: free, reachable in India) ---------------
# Returns the SAME shape as tmdb_facts(), so the rest of the pipeline does not change.

WD_API = "https://www.wikidata.org/w/api.php"
WD_SPARQL = "https://query.wikidata.org/sparql"
COMMONS_API = "https://commons.wikimedia.org/w/api.php"
WD_OCCUPATION = {"actor": "Actor", "film actor": "Actor", "television actor": "Actor", "stage actor": "Actor",
                 "actress": "Actress", "singer": "Singer", "playback singer": "Singer", "film director": "Director",
                 "director": "Director", "film producer": "Producer", "producer": "Producer", "screenwriter": "Writer",
                 "model": "Model", "dancer": "Dancer", "television presenter": "TV Host", "comedian": "Comedian",
                 "composer": "Music Composer", "film editor": "Editor", "cinematographer": "Cinematographer"}
WD_WEB_SERIES, WD_TV_SERIES = {"Q526877"}, {"Q5398426", "Q15416"}


def _commons_file_url(file_name: str, width: int) -> str:
    return f"https://commons.wikimedia.org/wiki/Special:FilePath/{quote(file_name.replace(' ', '_'))}?width={width}"


def _claim(entity: dict, prop: str) -> list:
    out = []
    for c in (entity.get("claims") or {}).get(prop, []):
        v = ((c.get("mainsnak") or {}).get("datavalue") or {}).get("value")
        if isinstance(v, dict) and "id" in v:
            v = v["id"]
        elif isinstance(v, dict) and "time" in v:
            v = _iso_date(v["time"].lstrip("+")[:10])
        elif isinstance(v, dict) and "text" in v:          # monolingual text (nicknames)
            v = v["text"]
        elif isinstance(v, dict) and "amount" in v:        # quantity (height): "1.73|Q11573"
            v = f"{v['amount'].lstrip('+')}|{str(v.get('unit', '')).rsplit('/', 1)[-1]}"
        if v:
            out.append(v)
    return out


async def _wd(client: httpx.AsyncClient, url: str, **params: Any) -> dict:
    r = await client.get(url, params={"format": "json", **params}, headers=WIKI_HEADERS, timeout=30)
    return r.json() if r.status_code == 200 else {}


async def _sparql(client: httpx.AsyncClient, query: str) -> list[dict]:
    data = await _wd(client, WD_SPARQL, query=query)
    return [{k: v.get("value") for k, v in row.items()} for row in (data.get("results") or {}).get("bindings", [])]


async def wikidata_qid(client: httpx.AsyncClient, ident: tuple[str, str] | None, wiki_title: str | None) -> str | None:
    """Q-id from an IMDb id (P345), a TMDB person id (P4985) or the English Wikipedia title."""
    kind, value = ident or ("name", "")
    if kind in ("imdb", "tmdb"):
        prop = "P345" if kind == "imdb" else "P4985"
        hits = ((await _wd(client, WD_API, action="query", list="search", srsearch=f"haswbstatement:{prop}={value}"))
                .get("query") or {}).get("search") or []
        return hits[0]["title"] if hits else None
    if wiki_title:
        ents = (await _wd(client, WD_API, action="wbgetentities", sites="enwiki", titles=wiki_title, props="info")
                ).get("entities") or {}
        return next((q for q in ents if q.startswith("Q")), None)
    return None


async def _film_posters(client: httpx.AsyncClient, titles: list[str]) -> dict:
    """Poster thumbnails of the films' English Wikipedia pages, 50 titles per call."""
    out = {}
    for i in range(0, len(titles), 50):
        data = await _wd(client, "https://en.wikipedia.org/w/api.php", action="query", prop="pageimages",
                         piprop="thumbnail", pithumbsize=342, titles="|".join(titles[i:i + 50]), formatversion=2)
        for pg in (data.get("query") or {}).get("pages", []):
            if (pg.get("thumbnail") or {}).get("source"):
                out[pg["title"]] = pg["thumbnail"]["source"]
    return out


WD_REL = {"P22": "Father", "P25": "Mother", "P26": "Spouse", "P3373": "Sibling", "P40": "Child"}


def _wd_height(values: list) -> str | None:
    for v in values:
        amount, _, unit = str(v).partition("|")
        try:
            n = float(amount)
        except ValueError:
            continue
        cm = n * 100 if unit == "Q11573" else n if unit == "Q174728" else None   # metre / centimetre
        if cm:
            return height_feet(f"{cm} cm")
    return None


async def wikidata_family(client: httpx.AsyncClient, qid: str) -> list[dict]:
    """Father, mother, spouse(s), siblings, children with their gender and TMDB id (verified links)."""
    rows = await _sparql(client, f"""SELECT ?p ?person ?personLabel ?gender ?tmdb WHERE {{
      VALUES ?p {{ wdt:P22 wdt:P25 wdt:P26 wdt:P3373 wdt:P40 }} wd:{qid} ?p ?person .
      OPTIONAL {{ ?person wdt:P21 ?gender }} OPTIONAL {{ ?person wdt:P4985 ?tmdb }}
      SERVICE wikibase:label {{ bd:serviceParam wikibase:language "en". }} }}""")
    out, seen = [], set()
    for r in rows:
        name = _clean(r.get("personLabel"), 150)
        prop = str(r.get("p", "")).rsplit("/", 1)[-1]
        if not name or name.startswith("Q") or prop not in WD_REL or (name, prop) in seen:
            continue
        seen.add((name, prop))
        g = str(r.get("gender", "")).rsplit("/", 1)[-1]
        rel = WD_REL[prop]
        if prop == "P26":
            rel = "Wife" if g == "Q6581072" else "Husband" if g == "Q6581097" else "Spouse"
        elif prop == "P3373":
            rel = "Sister" if g == "Q6581072" else "Brother" if g == "Q6581097" else "Sibling"
        elif prop == "P40":
            rel = "Daughter" if g == "Q6581072" else "Son" if g == "Q6581097" else "Child"
        out.append({"name": name, "relation": rel, "tmdb_id": r.get("tmdb") or ""})
    return out


def family_from_relatives(relatives: list[dict]) -> dict:
    by = lambda *rels: ", ".join(r["name"] for r in relatives if r["relation"] in rels)
    return {"father": by("Father"), "mother": by("Mother"), "spouse": by("Wife", "Husband", "Spouse"),
            "brother": by("Brother"), "sister": by("Sister"), "children": by("Son", "Daughter", "Child")}


async def wikidata_facts(client: httpx.AsyncClient, qid: str, today: date, light: bool = False) -> dict | None:
    ent = ((await _wd(client, WD_API, action="wbgetentities", ids=qid, props="claims|labels|sitelinks",
                      languages="en|hi")).get("entities") or {}).get(qid)
    if not ent:
        return None
    name = _clean(((ent.get("labels") or {}).get("en") or {}).get("value"), 150)
    url = f"https://www.wikidata.org/wiki/{qid}"
    female = "Q6581072" in _claim(ent, "P21")

    # professions: occupation labels
    occ = _claim(ent, "P106")[:12]
    labels = ((await _wd(client, WD_API, action="wbgetentities", ids="|".join(occ), props="labels", languages="en"))
              .get("entities") or {}) if occ else {}
    professions = []
    for q in occ:
        lab = _clean(((labels.get(q) or {}).get("labels") or {}).get("en", {}).get("value")).lower()
        prof = WD_OCCUPATION.get(lab)
        if prof == "Actor" and female:
            prof = "Actress"
        if prof:
            professions.append(prof)

    relatives = await wikidata_family(client, qid)
    nicknames = [_clean(n, 60) for n in _claim(ent, "P1449") if re.fullmatch(r"[A-Za-z][A-Za-z .'-]{1,40}", _clean(n))]
    extras = {"relatives": relatives, "family": family_from_relatives(relatives), "nicknames": nicknames,
              "height": _wd_height(_claim(ent, "P2048")), "female": female}

    # photos: P18 for the avatar, another photo from the person's Commons category for the background
    photo = None if light else (_claim(ent, "P18") or [None])[0]
    bg = None
    cat = None if light else (_claim(ent, "P373") or [None])[0]
    if cat:
        files = ((await _wd(client, COMMONS_API, action="query", list="categorymembers", cmtype="file", cmlimit=30,
                            cmtitle=f"Category:{cat}")).get("query") or {}).get("categorymembers", [])
        for f in files:
            fn = f.get("title", "").replace("File:", "", 1)
            if fn.lower().endswith((".jpg", ".jpeg")) and fn.replace(" ", "_") != (photo or "").replace(" ", "_"):
                bg = fn
                break

    # films / series (cast member), with release dates and English Wikipedia titles; and co-stars
    works = [] if light else await _sparql(client, f"""SELECT ?film ?filmLabel ?date ?article ?type WHERE {{
      ?film wdt:P161 wd:{qid} . OPTIONAL {{ ?film wdt:P577 ?date }} OPTIONAL {{ ?film wdt:P31 ?type }}
      OPTIONAL {{ ?article schema:about ?film ; schema:isPartOf <https://en.wikipedia.org/> }}
      SERVICE wikibase:label {{ bd:serviceParam wikibase:language "en". }} }}""")
    films: dict = {}
    for w in works:
        key = w.get("film")
        f = films.setdefault(key, {"title": _clean(w.get("filmLabel"), 200), "date": None, "types": set(),
                                   "article": None})
        d = _iso_date((w.get("date") or "")[:10])
        if d and (not f["date"] or d < f["date"]):
            f["date"] = d
        if w.get("type"):
            f["types"].add(w["type"].rsplit("/", 1)[-1])
        if w.get("article"):
            f["article"] = w["article"].rsplit("/wiki/", 1)[-1].replace("_", " ")
    posters = await _film_posters(client, [f["article"] for f in films.values() if f["article"]])
    movies, web, tv, upcoming = [], [], [], []
    for f in films.values():
        if not f["title"] or f["title"].startswith("Q"):
            continue
        poster = posters.get(f["article"]) if f["article"] else None
        kind = "web" if f["types"] & WD_WEB_SERIES else "tv" if f["types"] & WD_TV_SERIES else "movie"
        if f["date"] and f["date"] > today.isoformat():
            upcoming.append({"title": f["title"], "projecttype": {"web": "Web Series", "tv": "TV Show"}.get(kind, "Movie"),
                             "role": None, "release_date": None, "poster_url": poster, "source_url": url,
                             "status_description": f"Wikidata lists a release in {f['date'][:7]}; not officially confirmed"})
            continue
        item = {"title": f["title"], "year": (f["date"] or "")[:4] or None, "source_url": url, "poster_url": poster}
        (web if kind == "web" else tv if kind == "tv" else movies).append(item)

    socials = []
    for platform, prop, base in (("Instagram", "P2003", "https://www.instagram.com/{}/"), ("Twitter", "P2002", "https://x.com/{}"),
                                 ("Facebook", "P2013", "https://www.facebook.com/{}"),
                                 ("YouTube", "P2397", "https://www.youtube.com/channel/{}")):
        handle = _clean((_claim(ent, prop) or [""])[0], 100)
        if handle:
            socials.append({"platform": platform, "username": handle, "profileurl": base.format(quote(handle)),
                            "official_source": "Wikidata"})

    name_hi = _clean(((ent.get("labels") or {}).get("hi") or {}).get("value"), 150)
    return {"id": qid, "tmdb_id": (_claim(ent, "P4985") or [None])[0], "source": "Wikidata", "name": name, "url": url,
            "name_hi": name_hi if DEVANAGARI.search(name_hi) else "",
            "imdb_id": (_claim(ent, "P345") or [None])[0], "popularity": 0, "also_known_as": [],
            "avatar_url": _commons_file_url(photo, 500) if photo else None,
            "bg_url": _commons_file_url(bg, 1000) if bg else None,
            "professions": list(dict.fromkeys(professions)), "costars": [], "biography": "", **extras,
            "birthdate": (_claim(ent, "P569") or [None])[0], "deathdate": (_claim(ent, "P570") or [None])[0],
            "place_of_birth": None, "movies": movies, "web_series": web, "tv_shows": tv, "upcoming": upcoming,
            "socials": socials}


async def wikidata_lookup(client: httpx.AsyncClient, ident: tuple[str, str] | None, wiki_title: str | None,
                          light: bool = False) -> dict | None:
    """light=True: only family, nicknames, height and verified socials (used next to TMDB)."""
    try:
        qid = await wikidata_qid(client, ident, wiki_title)
        return await wikidata_facts(client, qid, date.today(), light) if qid else None
    except Exception as e:  # noqa: BLE001
        _problem(f"Wikidata could not be read ({_err(e)})")
        return None


DEPT_TO_PROFESSION = {"Directing": "Director", "Writing": "Writer", "Production": "Producer",
                      "Sound": "Music Composer", "Camera": "Cinematographer", "Editing": "Editor"}
JOB_TO_PROFESSION = {"Director": "Director", "Producer": "Producer", "Writer": "Writer", "Screenplay": "Writer",
                     "Playback Singer": "Singer", "Singer": "Singer", "Original Music Composer": "Music Composer",
                     "Music Director": "Music Composer", "Choreographer": "Choreographer"}


def tmdb_professions(person: dict) -> list[str]:
    """known_for_department + crew jobs done at least twice -> profession names."""
    out = []
    dept = person.get("known_for_department")
    if dept == "Acting":
        out.append("Actress" if person.get("gender") == 1 else "Actor")
    elif dept in DEPT_TO_PROFESSION:
        out.append(DEPT_TO_PROFESSION[dept])
    counts: dict = {}
    for c in (person.get("movie_credits") or {}).get("crew", []) + (person.get("tv_credits") or {}).get("crew", []):
        prof = JOB_TO_PROFESSION.get(c.get("job"))
        if prof:
            counts[prof] = counts.get(prof, 0) + 1
    out += [p for p, n in sorted(counts.items(), key=lambda kv: -kv[1]) if n >= 2]
    return list(dict.fromkeys(out))


async def tmdb_costars(client: httpx.AsyncClient, pid: int, movies: list[dict], limit: int = 10) -> list[dict]:
    """Most frequent co-stars across the person's 6 most popular released films."""
    top = sorted(movies, key=lambda m: m.get("popularity") or 0, reverse=True)[:6]
    credits = await asyncio.gather(*(tmdb_get(client, f"/movie/{m['tmdb_id']}/credits") for m in top if m.get("tmdb_id")))
    seen: dict = {}
    for m, cr in zip(top, credits):
        for c in ((cr or {}).get("cast") or [])[:12]:
            if c.get("id") == pid or not c.get("name"):
                continue
            e = seen.setdefault(c["id"], {"name": _clean(c["name"], 150), "tmdb_id": str(c["id"]), "films": []})
            e["films"].append(m["title"])
    ranked = sorted(seen.values(), key=lambda e: -len(e["films"]))[:limit]
    return [{"name": e["name"], "tmdb_id": e["tmdb_id"], "relation": "Co-star in " + ", ".join(e["films"][:3])}
            for e in ranked]


async def tmdb_facts(client: httpx.AsyncClient, person: dict, today: date) -> dict:
    pid = person.get("id")
    url = f"https://www.themoviedb.org/person/{pid}"
    movies, upcoming = [], []
    for m in (person.get("movie_credits") or {}).get("cast", []):
        title, rd = _clean(m.get("title"), 200), _iso_date(m.get("release_date"))
        if not title or not rd:
            continue
        poster = IMG + "w342" + m["poster_path"] if m.get("poster_path") else None
        if rd <= today.isoformat():
            movies.append({"title": title, "year": rd[:4], "source_url": url, "poster_url": poster,
                           "tmdb_id": m.get("id"), "popularity": m.get("popularity") or 0})
        else:
            upcoming.append({"title": title, "projecttype": "Movie", "role": _clean(m.get("character"), 200) or None,
                             "release_date": None,  # future dates on TMDB are not official: never stored as confirmed
                             "status_description": f"TMDB lists a release in {rd[:7]}; not officially confirmed",
                             "source_url": url, "poster_url": poster})
    shows = sorted((t for t in (person.get("tv_credits") or {}).get("cast", []) if t.get("name")),
                   key=lambda t: t.get("popularity") or 0, reverse=True)[:25]
    details = await asyncio.gather(*(tmdb_get(client, f"/tv/{t['id']}") for t in shows))
    web, tv = [], []
    for t, det in zip(shows, details):
        title = _clean(t.get("name"), 200)
        aired = _iso_date(t.get("first_air_date"))
        nets = " ".join(_clean(n.get("name")) for n in (det or {}).get("networks", [])).lower()
        is_web = any(s in nets for s in STREAMERS)
        poster = IMG + "w342" + t["poster_path"] if t.get("poster_path") else None
        if aired and aired > today.isoformat():
            upcoming.append({"title": title, "projecttype": "Web Series" if is_web else "TV Show",
                             "role": _clean(t.get("character"), 200) or None, "release_date": None,
                             "status_description": f"TMDB lists a first air date of {aired[:7]}; not officially confirmed",
                             "source_url": url, "poster_url": poster})
        else:
            (web if is_web else tv).append({"title": title, "year": (aired or "")[:4] or None, "source_url": url,
                                           "poster_url": poster})
    ext = person.get("external_ids") or {}
    socials = []
    for platform, key, base in (
        ("Instagram", "instagram_id", "https://www.instagram.com/{}/"),
        ("Twitter", "twitter_id", "https://x.com/{}"),
        ("Facebook", "facebook_id", "https://www.facebook.com/{}"),
        ("YouTube", "youtube_id", "https://www.youtube.com/channel/{}"),
    ):
        handle = _clean(ext.get(key), 100)
        if handle:
            socials.append({"platform": platform, "username": handle, "profileurl": base.format(quote(handle)),
                            "official_source": "TMDB external IDs"})
    profiles = sorted((person.get("images") or {}).get("profiles") or [],
                      key=lambda i: (i.get("vote_average") or 0, i.get("width") or 0), reverse=True)
    main = person.get("profile_path")
    # Background poster must be 16:9: a backdrop still the person is tagged in (profile photos are 2:3). None = empty.
    bg = backdrop_16x9((person.get("tagged_images") or {}).get("results") or [])
    return {"id": pid, "tmdb_id": str(pid), "source": "TMDB", "name": _clean(person.get("name"), 150), "url": url,
            "imdb_id": ext.get("imdb_id"), "popularity": person.get("popularity") or 0,
            "also_known_as": [_clean(a, 150) for a in (person.get("also_known_as") or [])][:5],
            "avatar_url": IMG + "w500" + main if main else None,
            "bg_url": IMG + "w1280" + bg if bg else None,
            "name_hi": next((_clean(a, 150) for a in person.get("also_known_as") or [] if DEVANAGARI.search(str(a))), ""),
            "professions": tmdb_professions(person),
            "costars": [], "female": person.get("gender") == 1,
            "biography": _clean(person.get("biography"), 3000),
            "birthdate": _iso_date(person.get("birthday")), "deathdate": _iso_date(person.get("deathday")),
            "place_of_birth": _clean(person.get("place_of_birth"), 200) or None,
            "movies": movies, "web_series": web, "tv_shows": tv, "upcoming": upcoming, "socials": socials}


def tmdb_brief(t: dict) -> str:
    """Compact TMDB facts for the AI prompt and the Sources list."""
    return json.dumps({
        "name": t["name"], "biography": t["biography"], "birthdate": t["birthdate"],
        "deathdate": t["deathdate"], "place_of_birth": t["place_of_birth"],
        "movies": [m["title"] for m in t["movies"]][:150],
        "web_series": [m["title"] for m in t["web_series"]][:100],
        "tv_shows": [m["title"] for m in t["tv_shows"]][:100],
        "upcoming": [u["title"] for u in t["upcoming"]][:50],
    }, ensure_ascii=False)


def apply_tmdb(raw: dict, t: dict) -> dict:
    """TMDB facts come first; the AI draft only adds what TMDB does not have."""
    raw = dict(raw)
    fm = raw.get("filmography") if isinstance(raw.get("filmography"), dict) else {}
    raw["filmography"] = {
        "movies": _merge(t["movies"], fm.get("movies"), ("title",)),
        "web_series": _merge(t["web_series"], fm.get("web_series"), ("title",)),
        "tv_shows": _merge(t["tv_shows"], fm.get("tv_shows"), ("title",)),
    }
    raw["upcoming_projects"] = _merge(t["upcoming"], raw.get("upcoming_projects"), ("title",))
    raw["social_accounts"] = _merge(t["socials"], raw.get("social_accounts"), ("platform",))
    pl = dict(raw.get("personalLife") or {})
    if not _clean(pl.get("hometown")) and t.get("place_of_birth"):
        pl["hometown"] = t["place_of_birth"]
    raw["personalLife"] = pl
    return raw


# ---- search --------------------------------------------------------------

async def _serpapi(client: httpx.AsyncClient, q: str) -> list[dict] | None:
    for key in list(SERPAPI_KEYS):
        try:
            r = await client.get("https://serpapi.com/search.json",
                                 params={"engine": "google", "q": q, "num": 8, "api_key": key, "gl": "in", "hl": "en"},
                                 timeout=25)
            data = r.json()
        except Exception as e:  # noqa: BLE001
            _problem(f"SerpAPI not reachable ({_err(e)})")
            continue
        if r.status_code == 200 and "organic_results" in data:
            return [{"title": o.get("title", ""), "url": o.get("link", ""), "snippet": o.get("snippet", "")}
                    for o in data.get("organic_results", [])]
        _problem(f"SerpAPI key ...{key[-4:]} refused ({r.status_code}): out of searches or wrong key")
        continue
    return None


async def _serper(client: httpx.AsyncClient, q: str) -> list[dict]:
    if not SERPER_API_KEY:
        _problem("SERPER_API_KEY not set (backup search): add it to .env" if SERPAPI_KEYS
                 else "No search key set: add SERPER_API_KEY (or SERPAPI_KEYS) to .env")
        return []
    try:
        r = await client.post("https://google.serper.dev/search", json={"q": q, "num": 8, "gl": "in", "hl": "en"},
                              headers={"X-API-KEY": SERPER_API_KEY, "Content-Type": "application/json"}, timeout=25)
        data = r.json()
    except Exception as e:  # noqa: BLE001
        _problem(f"Serper not reachable ({_err(e)})")
        return []
    if r.status_code != 200:
        _problem(f"Serper refused the key ({r.status_code}): out of credits or wrong SERPER_API_KEY")
    return [{"title": o.get("title", ""), "url": o.get("link", ""), "snippet": o.get("snippet", "")}
            for o in data.get("organic", [])] if r.status_code == 200 else []


async def search(client: httpx.AsyncClient, q: str) -> list[dict]:
    res = await _serpapi(client, q)
    if res is None:
        res = await _serper(client, q)
    return res


def queries_for(name: str, tmdb_found: bool = False) -> list[str]:
    if tmdb_found:
        # TMDB already gives filmography, dates, biography and social links: search only for what it lacks.
        return [
            f"{name} awards nominations Filmfare National Film Awards IIFA list",
            f"{name} family parents spouse siblings children nickname height personal life education",
        ][:MAX_SEARCHES]
    qs = [
        f"{name} biography family parents spouse siblings nickname height education personal life",
        f"{name} movies web series filmography list career",
        f"{name} awards nominations Filmfare National Film Awards IIFA list",
        f"{name} upcoming movies announced release {date.today().year} {date.today().year + 1}",
    ]
    return qs[:MAX_SEARCHES]


async def read_page(client: httpx.AsyncClient, url: str, limit: int = PAGE_CHARS, browser: bool = False) -> str:
    ua = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) "
          "Chrome/124.0 Safari/537.36") if browser else "Mozilla/5.0 (compatible; EntertainIndiaBot/1.0)"
    try:
        r = await client.get(url, timeout=25, follow_redirects=True,
                             headers={"User-Agent": ua, "Accept-Language": "en-US,en;q=0.9"})
        if r.status_code != 200 or "html" not in r.headers.get("content-type", ""):
            return ""
        soup = BeautifulSoup(r.text, "html.parser")
        for tag in soup(["script", "style", "nav", "footer", "header", "form", "aside"]):
            tag.decompose()
        return _clean(soup.get_text(" "), limit)
    except Exception:  # noqa: BLE001
        return ""


# ---- Wikipedia (verified structured facts) -----------------------------

WIKI_HEADERS = {"User-Agent": "EntertainIndia-AIWriter/1.0 (entertainindia.in@gmail.com)"}
WIKI_ARTICLE_CHARS = 40000       # whole article: career, family, personal life
WIKI_FILMOGRAPHY_CHARS = 30000


async def wiki_pages(client: httpx.AsyncClient, title: str | None) -> list[dict]:
    """Free, full sources from Wikipedia: the article text (career, family, personal life) and the
    '<Name> filmography' page (all films / web series / TV, from its tables)."""
    if not title:
        return []
    out: list[dict] = []
    api = "https://en.wikipedia.org/w/api.php"
    try:
        r = await client.get(api, timeout=20, headers=WIKI_HEADERS, params={
            "action": "query", "prop": "extracts", "explaintext": 1, "titles": title, "redirects": 1,
            "format": "json", "formatversion": 2})
        page = ((r.json().get("query") or {}).get("pages") or [{}])[0] if r.status_code == 200 else {}
        text = _clean(page.get("extract"), WIKI_ARTICLE_CHARS)
        if len(text) > 300:
            out.append({"title": f"Wikipedia: {title}", "url": "https://en.wikipedia.org/wiki/" + title.replace(" ", "_"),
                        "text": text})
        fpage = f"{title} filmography"
        r = await client.get(api, timeout=20, headers=WIKI_HEADERS, params={
            "action": "parse", "page": fpage, "prop": "text", "redirects": 1, "format": "json", "formatversion": 2})
        html = ((r.json().get("parse") or {}).get("text")) if r.status_code == 200 else ""
        if html:
            soup = BeautifulSoup(html, "html.parser")
            for sup in soup.find_all("sup"):
                sup.decompose()
            parts = []
            for el in soup.find_all(["h2", "h3", "table"]):
                if el.name == "table":
                    rows = [" | ".join(c.get_text(" ", strip=True) for c in tr.find_all(["th", "td"]))
                            for tr in el.find_all("tr")]
                    parts.append("\n".join(rw for rw in rows if rw.strip()))
                else:
                    parts.append("## " + el.get_text(" ", strip=True))
            ftext = "\n".join(parts)[:WIKI_FILMOGRAPHY_CHARS]
            if len(ftext) > 300:
                out.append({"title": f"Wikipedia: {fpage}",
                            "url": "https://en.wikipedia.org/wiki/" + fpage.replace(" ", "_"), "text": ftext})
    except Exception as e:  # noqa: BLE001
        _problem(f"Wikipedia article could not be read ({_err(e)})")
    return out


async def _awards_page_candidates(client: httpx.AsyncClient, title: str, name: str | None) -> list[str]:
    """The awards list is often titled with a shorter name than the article
    ('Aishwarya Rai Bachchan' -> 'List of awards and nominations received by Aishwarya Rai')."""
    names = [title, name or ""]
    words = title.split()
    if len(words) > 2:
        names.append(" ".join(words[:-1]))
    pages = []
    for n in dict.fromkeys(x.strip() for x in names if x and x.strip()):
        pages += [f"List of awards and nominations received by {n}", f"List of accolades received by {n}"]
    try:   # Wikipedia search catches any other title
        r = await client.get("https://en.wikipedia.org/w/api.php", timeout=20, headers=WIKI_HEADERS, params={
            "action": "query", "list": "search", "srlimit": 5, "format": "json",
            "srsearch": f'intitle:"received by" {words[0] if words else title}'})
        first = (words[0] if words else title).lower()
        for hit in ((r.json().get("query") or {}).get("search") or []) if r.status_code == 200 else []:
            t = hit.get("title", "")
            if re.match(r"^List of (awards and nominations|accolades) received by ", t) and first in t.lower():
                pages.append(t)
    except Exception:  # noqa: BLE001
        pass
    return list(dict.fromkeys(pages))


async def wiki_award_rows(client: httpx.AsyncClient, title: str | None, name: str | None = None) -> list[dict]:
    """'List of awards and nominations received by <Name>' read straight from its tables (no AI):
    every award, category, year, work and Won / Nominated exactly as Wikipedia lists it."""
    if not title:
        return []
    try:
        from movie_awards import parse_award_tables   # same table reader as the movie awards writer
    except ImportError:
        _problem("movie_awards.py is missing next to celebrity.py: Wikipedia awards list skipped")
        return []
    rows: list[dict] = []
    for page in await _awards_page_candidates(client, title, name):
        try:
            r = await client.get("https://en.wikipedia.org/w/api.php", timeout=20, headers=WIKI_HEADERS, params={
                "action": "parse", "page": page, "prop": "text", "redirects": 1, "format": "json", "formatversion": 2})
            html = ((r.json().get("parse") or {}).get("text")) if r.status_code == 200 else ""
        except Exception as e:  # noqa: BLE001
            _problem(f"Wikipedia awards list could not be read ({_err(e)})")
            return []
        if not html:
            continue
        url = "https://en.wikipedia.org/wiki/" + page.replace(" ", "_")
        for row in parse_award_tables(html, url):
            year = _year(row.get("year")) or _year(row.get("ceremony"))
            if not year or not _clean(row.get("ceremony")):
                continue
            rows.append({"name": _clean(row["ceremony"], 200), "ceremony": _clean(row["ceremony"], 200),
                         "category": _clean(row.get("category"), 200), "year": year,
                         "project": _clean(row.get("recipient"), 200), "won": row.get("result") == "Won",
                         "source_url": url})
        if rows:
            break
    return rows


async def wiki_facts(client: httpx.AsyncClient, name: str) -> dict:
    facts: dict = {"title": None, "birthdate": None, "deathdate": None, "spouse": None, "url": None}
    try:
        r = await client.get("https://en.wikipedia.org/w/api.php", timeout=20, params={
            "action": "query", "prop": "revisions|info", "rvprop": "content", "rvslots": "main",
            "inprop": "url", "titles": name, "redirects": 1, "format": "json", "formatversion": 2},
            headers={"User-Agent": "EntertainIndia-AIWriter/1.0 (entertainindia.in@gmail.com)"})
        if r.status_code != 200:
            _problem(f"Wikipedia refused the request ({r.status_code})")
            return facts
        page = (r.json().get("query") or {}).get("pages") or [{}]
        page = page[0]
        if not page.get("revisions"):
            # name typed in another case ("Shraddha kapoor"): use Wikipedia search for the right title
            s = await client.get("https://en.wikipedia.org/w/api.php", timeout=20, params={
                "action": "query", "list": "search", "srsearch": name, "srlimit": 1, "format": "json"},
                headers={"User-Agent": "EntertainIndia-AIWriter/1.0 (entertainindia.in@gmail.com)"})
            hits = (s.json().get("query") or {}).get("search") or []
            if not hits or hits[0].get("title", "").lower() != name.lower():
                return facts
            r = await client.get("https://en.wikipedia.org/w/api.php", timeout=20, params={
                "action": "query", "prop": "revisions|info", "rvprop": "content", "rvslots": "main",
                "inprop": "url", "titles": hits[0]["title"], "redirects": 1, "format": "json", "formatversion": 2},
                headers={"User-Agent": "EntertainIndia-AIWriter/1.0 (entertainindia.in@gmail.com)"})
            page = ((r.json().get("query") or {}).get("pages") or [{}])[0]
            if not page.get("revisions"):
                return facts
        wikitext = page["revisions"][0]["slots"]["main"]["content"]
        facts["title"], facts["url"] = page.get("title"), page.get("fullurl")
    except Exception as e:  # noqa: BLE001
        _problem(f"Wikipedia not reachable ({_err(e)})")
        return facts

    m = re.search(r"birth_date\s*=\s*\{\{[^}]*?(\d{4})\s*\|\s*(\d{1,2})\s*\|\s*(\d{1,2})", wikitext, re.I)
    if m:
        facts["birthdate"] = _iso_date(f"{m.group(1)}-{int(m.group(2)):02d}-{int(m.group(3)):02d}")
    m = re.search(r"death_date\s*=\s*\{\{[^}]*?(\d{4})\s*\|\s*(\d{1,2})\s*\|\s*(\d{1,2})", wikitext, re.I)
    if m:
        facts["deathdate"] = _iso_date(f"{m.group(1)}-{int(m.group(2)):02d}-{int(m.group(3)):02d}")
    m = re.search(r"\|\s*spouse\s*=\s*(.+)", wikitext, re.I)
    if m:
        facts["spouse"] = _clean(re.sub(r"\[\[(?:[^|\]]*\|)?([^\]]+)\]\]|\{\{[^}]*\}\}|<[^>]+>", r"\1", m.group(1)), 200)
    return facts


# ---- AI call -------------------------------------------------------------

def _version(model: str) -> tuple:
    return tuple(int(x) for x in re.findall(r"\d+", model)) or (0,)


async def model_chain(client: httpx.AsyncClient) -> list[str]:
    """Cheapest models first: newest nano, then older nanos. A mini only if the key has no nano at all."""
    if _MODEL_CACHE["chain"] and time.monotonic() - _MODEL_CACHE["at"] < 3600:
        return _MODEL_CACHE["chain"]
    chain: list[str] = [CELEBRITY_MODEL] if CELEBRITY_MODEL else []
    try:
        r = await client.get("https://api.openai.com/v1/models", timeout=20,
                             headers={"Authorization": f"Bearer {OPENAI_API_KEY}"})
        ids = [m.get("id", "") for m in (r.json().get("data") or [])] if r.status_code == 200 else []
    except Exception as e:  # noqa: BLE001
        log.warning("[ai] could not list OpenAI models: %s", _err(e))
        ids = []
    nanos = sorted((m for m in ids if re.fullmatch(r"gpt-\d+(\.\d+)?-nano", m)), key=_version, reverse=True)
    minis = sorted((m for m in ids if re.fullmatch(r"gpt-\d+(\.\d+)?-mini", m)), key=_version, reverse=True)
    chain += nanos[:3] or minis[:1] or ([] if ids else [DEFAULT_MODEL])
    chain = list(dict.fromkeys(chain))
    if ids:
        _MODEL_CACHE.update(at=time.monotonic(), chain=chain)
    log.info("[ai] OpenAI models to use: %s", ", ".join(chain))
    return chain


async def openai_json(client: httpx.AsyncClient, system: str, prompt: str) -> dict:
    if not OPENAI_API_KEY:
        raise RuntimeError("OPENAI_API_KEY is not set")
    errors = []
    for model in await model_chain(client):
        body = {"model": model, "response_format": {"type": "json_object"},
                "messages": [{"role": "system", "content": system}, {"role": "user", "content": prompt}]}
        r = await client.post("https://api.openai.com/v1/chat/completions", json=body, timeout=240,
                              headers={"Authorization": f"Bearer {OPENAI_API_KEY}"})
        if r.status_code == 200:
            return json.loads(r.json()["choices"][0]["message"]["content"])
        msg = ""
        try:
            msg = r.json().get("error", {}).get("message", "")
        except Exception:  # noqa: BLE001
            msg = r.text
        errors.append(f"{model}: {r.status_code} {msg[:140]}")
        if r.status_code not in (400, 404):  # key / quota problem: another model will not help
            break
        _MODEL_CACHE["chain"] = []        # model refused: list models again next time
    raise RuntimeError("OpenAI error: " + " | ".join(errors or ["no model available on this key"]))


async def call_ai(client: httpx.AsyncClient, prompt: str) -> dict:
    return await openai_json(client, SYSTEM, prompt)


# ---- mandatory sections ----------------------------------------------------

DEVANAGARI = re.compile(r"[\u0900-\u097F]")


def backdrop_16x9(images: list[dict]) -> str | None:
    """Best TMDB image with a 16:9 shape (aspect 1.70-1.85), backdrops first; None when there is none."""
    ok = [i for i in images if i.get("file_path") and 1.70 <= float(i.get("aspect_ratio") or 0) <= 1.85]
    ok.sort(key=lambda i: (i.get("image_type") == "backdrop", i.get("vote_average") or 0, i.get("width") or 0), reverse=True)
    return ok[0]["file_path"] if ok else None


HINDI_PERSONAL = ("religion", "hobbies", "education", "netWorth", "hometown", "nationality", "current_address",
                  "affairs", "real_name")      # maritalStatus is a fixed list, height stays 5'8"


async def hindi_profile(fields: dict, english_name: str, hindi_name: str, notes: list[str]) -> dict:
    """Hindi profile: name, family, personal life and award names in Hindi.
    Name: TMDB / Wikidata Hindi name first, AI otherwise. English name kept in name_en (slug, tag, lookups)."""
    from hindi import to_hindi                     # hindi.py imports this module
    fam, pl = dict(fields.get("familyDetails") or {}), dict(fields.get("personalLife") or {})
    awards = [dict(a) for a in fields.get("awards") or []]
    texts = [english_name if not DEVANAGARI.search(hindi_name or "") else None]
    texts += [fam.get(k) for k in FAMILY_KEYS] + [pl.get(k) for k in HINDI_PERSONAL]
    for a in awards:
        texts += [a.get("name"), a.get("category"), a.get("project")]
    hi = await to_hindi(texts, notes, "profile texts")
    tr = lambda t: hi.get(t.strip(), t) if isinstance(t, str) and t.strip() else t  # noqa: E731
    name_hi = hindi_name if DEVANAGARI.search(hindi_name or "") else tr(english_name)
    if name_hi and name_hi != english_name and not DEVANAGARI.search(hindi_name or ""):
        notes.append(f"CHECK Hindi name \"{name_hi}\" was written by AI (TMDB / Wikidata have no Hindi name)")
    for k in FAMILY_KEYS:
        fam[k] = tr(fam.get(k))
    for k in HINDI_PERSONAL:
        pl[k] = tr(pl.get(k))
    for a in awards:
        for k in ("name", "category", "project"):
            a[k] = tr(a.get(k))
    out = {**fields, "name": name_hi or english_name, "name_en": english_name,
           "familyDetails": fam, "personalLife": pl, "awards": awards}
    meta = out.get("metadescription") or ""
    if name_hi and english_name and english_name in meta:
        meta = meta.replace(english_name, name_hi)
    elif name_hi and meta and name_hi not in meta:
        meta = f"{name_hi}: {meta}"
    out["metadescription"] = make_meta(meta, name_hi) if meta else meta
    return out


def _known(value: Any, limit: int) -> str | None:
    v = _safe(value, limit)
    return None if not v or v.strip().lower() in ("not publicly disclosed", "not disclosed", "unknown", "n/a") else v


PERSONAL_GAP_KEYS = ("hometown", "religion", "education", "height", "netWorth")


def personal_gaps(raw: dict) -> list[str]:
    """Family / personal fields still empty (these are what editors notice first)."""
    fam, pl = raw.get("familyDetails") or {}, raw.get("personalLife") or {}
    return ([f"family.{k}" for k in ("father", "mother", "brother", "sister", "spouse", "children") if not _known(fam.get(k), 500)]
            + [f"personal.{k}" for k in PERSONAL_GAP_KEYS if not _known(pl.get(k), 500)])


def family_queries(name: str) -> list[str]:
    return [f"{name} father mother brother sister wife children family",
            f"{name} height religion hometown education net worth"]


def missing_sections(raw: dict) -> list[str]:
    """Mandatory sections the first AI pass left empty."""
    missing = []
    if not _clean_list(raw.get("awards")):
        missing.append("awards")
    if not _clean_list(raw.get("upcoming_projects")):
        missing.append("upcoming_projects")
    fam = raw.get("familyDetails") or {}
    if not any(_clean(fam.get(k)) for k in FAMILY_KEYS):
        missing.append("familyDetails")
    pl = raw.get("personalLife") or {}
    if not any(_clean(pl.get(k)) for k in PERSONAL_KEYS):
        missing.append("personalLife")
    if not _clean_list(raw.get("career_timeline")):
        missing.append("career_timeline")
    fm = raw.get("filmography") or {}
    if not any(_clean_list(fm.get(k)) for k in ("movies", "web_series", "tv_shows")):
        missing.append("filmography")
    return missing


def _merge(first: Any, second: Any, keys: tuple) -> list:
    """Keep the first pass, add items from the second pass that are not already there."""
    out, seen = [], set()
    for item in _clean_list(first) + _clean_list(second):
        key = tuple(_clean(item.get(k)).lower() for k in keys)
        if key in seen or not key[0]:
            continue
        seen.add(key)
        out.append(item)
    return out


def _fill_dict(first: Any, second: Any, keys: tuple) -> dict:
    """Take each field from the first pass; use the second pass only where the first is empty."""
    a = dict(first or {})
    b = second or {}
    for k in keys:
        if not _known(a.get(k), 2000) and _known(b.get(k), 2000):    # "Not publicly disclosed" counts as empty
            a[k] = b[k]
    return a


def _upcoming_ok(p: dict, today: date) -> bool:
    """A project is upcoming only if its release is still ahead of today."""
    release = _iso_date(p.get("release_date"))
    if release:
        return release >= today.isoformat()
    text = _clean(p.get("status_description"))
    y = _year(text)
    if y and int(y) < today.year:
        return False
    return bool(re.search(r"announc|upcoming|in production|filming|pre-?production|expected|yet to release|unreleased"
                          r"|lists a release|first air date|not officially confirmed", text, re.I))


def _titles(items: Any) -> list[str]:
    seen, out = set(), []
    for it in _clean_list(items):
        t = _clean(it.get("title"), 200)
        if t and t.lower() not in seen:
            seen.add(t.lower())
            out.append(t)
    return out


# ---- validation: the code decides what can reach Strapi ----------------

def height_feet(value: Any) -> str | None:
    """Any height ('173 cm', '1.73 m', '5 ft 8 in', '5′8″', '5 feet 8 inches') -> feet and inches: 5'8\"."""
    t = _clean(value).lower().replace("′", "'").replace("’", "'").replace("″", '"').replace("''", '"')
    if not t:
        return None
    m = re.search(r"(\d)\s*(?:'|ft|feet|foot)\s*(\d{1,2}(?:\.\d+)?)?\s*(?:\"|in|inch|inches)?", t)
    if m:
        ft, inch = int(m.group(1)), round(float(m.group(2) or 0))
    else:
        cm = None
        m = re.search(r"(\d{3}(?:\.\d+)?)\s*cm", t) or re.search(r"(\d{3})(?!\d)", t)
        if m:
            cm = float(m.group(1))
        else:
            m = re.search(r"([12]\.\d{1,2})\s*(?:m|metres?|meters?)\b", t)
            cm = float(m.group(1)) * 100 if m else None
        if not cm or not 100 <= cm <= 250:
            return None
        total = round(cm / 2.54)
        ft, inch = divmod(total, 12)
    if inch == 12:
        ft, inch = ft + 1, 0
    return f"{ft}'{inch}\"" if 3 <= ft <= 8 else None


def clean_nicknames(values: list, name: str) -> str | None:
    """Fan nicknames, comma-separated, without the full name or duplicates ('Sallu, Bhaijaan')."""
    out, seen = [], {name.lower()}
    for v in values:
        for part in re.split(r"[,;/|]|\band\b", str(v or "")):
            nick = _clean(part.strip(" '\"“”()."), 60)
            if nick and nick.lower() not in seen and len(nick) >= 2 and not RUMOUR.search(nick):
                seen.add(nick.lower())
                out.append(nick)
    return ", ".join(out[:8]) or None


FAN_HANDLE = re.compile(r"fan|club|army|updates|daily|lovers|world|fc$|_fc|official_?fan|tribute|edits|unofficial", re.I)
VERIFIED_SOURCES = ("TMDB external IDs", "Wikidata")


def verified_socials(items: list, notes: list) -> list[dict]:
    """Only accounts confirmed by TMDB external IDs or Wikidata; never fan or copycat pages."""
    out, seen, dropped = [], set(), 0
    for s in items or []:
        platform = SOCIAL_PLATFORMS.get(_clean(s.get("platform")).lower())
        url = _clean(s.get("profileurl"))
        handle = _clean(s.get("username"), 100)
        if (not platform or not url.startswith("https://") or platform in seen
                or _clean(s.get("official_source")) not in VERIFIED_SOURCES or FAN_HANDLE.search(handle or url)):
            dropped += bool(platform and platform not in seen)
            continue
        seen.add(platform)
        out.append({"platform": platform, "username": handle, "profileurl": url[:500], "verified": True})
    if dropped:
        notes.append(f"CHECK {dropped} social link(s) not added: only accounts confirmed by TMDB or Wikidata are used.")
    return out


FAMILY_REL = {"father": "Father", "mother": "Mother", "brother": "Brother", "sister": "Sister", "children": "Child"}


def family_related(family: dict, relatives: list[dict], female: bool | None) -> list[dict]:
    """Family members to link as related celebrities: relation text = relationship + name only."""
    out, seen = [], set()
    def add(name: str, rel: str, tmdb_id: str = ""):
        name = _clean(re.sub(r"\s*\(.*?\)", "", name), 150)
        if name and name.lower() not in seen and name != NOT_DISCLOSED and len(name) >= 3:
            seen.add(name.lower())
            out.append({"name": name, "tmdb_id": tmdb_id, "relation": f"{rel}: {name}"})
    for r in relatives or []:
        add(r["name"], r["relation"], r.get("tmdb_id", ""))
    for key, value in (family or {}).items():
        if not value or value == NOT_DISCLOSED:
            continue
        rel = FAMILY_REL.get(key) or ("Husband" if female else "Wife" if female is False else "Spouse")
        for name in re.split(r",|;|&|\band\b", value):
            add(name, rel)
    return out[:12]


def apply_extras(raw: dict, ex: dict | None) -> dict:
    """Wikidata's verified family, height, nicknames and socials fill what the AI left empty."""
    if not ex:
        return raw
    raw = dict(raw)
    raw["familyDetails"] = _fill_dict(raw.get("familyDetails"), ex.get("family"), FAMILY_KEYS)
    pl = dict(raw.get("personalLife") or {})
    if not _clean(pl.get("height")) and ex.get("height"):
        pl["height"] = ex["height"]
    raw["personalLife"] = pl
    raw["popularname"] = ", ".join(x for x in [_clean(raw.get("popularname")), ", ".join(ex.get("nicknames") or [])] if x)
    raw["social_accounts"] = _merge(ex.get("socials") or [], raw.get("social_accounts"), ("platform",))
    return raw


def content_facts(raw: dict, wiki: dict, tmdb: dict | None) -> dict:
    """The checked facts the content pass writes from (compact)."""
    fm = raw.get("filmography") if isinstance(raw.get("filmography"), dict) else {}
    titles = lambda k: [f"{_clean(x.get('title'))} ({_year(x.get('year')) or '?'})" for x in _clean_list(fm.get(k))][:80]
    return {
        "name": _clean(raw.get("name")), "birthdate": wiki.get("birthdate") or (tmdb or {}).get("birthdate"),
        "deathdate": wiki.get("deathdate") or (tmdb or {}).get("deathdate"),
        "place_of_birth": (tmdb or {}).get("place_of_birth"),
        "family": raw.get("familyDetails") or {}, "personal": raw.get("personalLife") or {},
        "movies": titles("movies"), "web_series": titles("web_series"), "tv_shows": titles("tv_shows"),
        "awards": [{k: a.get(k) for k in ("name", "category", "year", "project", "won")} for a in _clean_list(raw.get("awards"))][:60],
        "career_timeline": _clean_list(raw.get("career_timeline"))[:40],
        "upcoming": [_clean(p.get("title")) for p in _clean_list(raw.get("upcoming_projects"))][:15],
        "professions": raw.get("professions") or (tmdb or {}).get("professions") or [],
    }


def meta_from_facts(name: str, f: dict, today: date | None = None) -> str:
    """Click-friendly fallback built only from verified fields."""
    today = today or date.today()
    hindi = f.get("language") == "hi"
    bits = []
    born = str(f.get("Birthdate") or "")
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", born) and not f.get("deathDate"):
        y, m_, d = map(int, born.split("-"))
        age = today.year - y - ((today.month, today.day) < (m_, d))
        bits.append(f"उम्र {age} साल" if hindi else f"age {age}")
    spouse = re.sub(r"\s*\(.*?\)", "", _clean((f.get("familyDetails") or {}).get("spouse"))).split(",")[0].strip()
    if spouse:
        pl = f.get("personalLife") or {}
        word = "husband" if str(f.get("gender") or "").lower() == "female" else "wife"
        bits.append(f"जीवनसाथी {spouse}" if hindi else (f"{word} {spouse}" if pl.get("maritalStatus") == " Married" else f"spouse {spouse}"))
    films = [t.get("title") for t in (f.get("carrerTimeline") or []) if t.get("title")][-2:]
    if films:
        bits.append((" और ".join(films) + " जैसी फिल्में") if hindi else (" and ".join(films) + " films"))
    tail = "परिवार, फिल्में और ताज़ा खबरें।" if hindi else "family, movies and latest news."
    head = f"{name} की जीवनी" if hindi else f"{name} biography"
    return f"{head}: {', '.join(bits)}, {tail}" if bits else f"{head}: {tail}"


def make_meta(text: Any, name: str, tagline: str = "", bio: str = "", facts: dict | None = None) -> str | None:
    """A clean meta description of at most 160 characters: whole words, one sentence, starts with the name."""
    def tidy(t: str) -> str:
        t = re.sub(r"[#*_`\[\]\"“”]|\s+", lambda m: " " if m.group(0).isspace() else "", str(t or "")).strip()
        return re.sub(r"\s+", " ", t)

    def fit(t: str) -> str:
        if len(t) <= 160:
            return t if t.endswith((".", "!", "?", "।")) or len(t) > 157 else t.rstrip(",;:- ") + "."
        cut = t[:157].rsplit(" ", 1)[0].rstrip(",;:-–— ")
        return cut + "."

    meta = tidy(text)
    if len(meta) < 110 and facts is not None:  # too short to earn the click: build it from verified facts
        built = tidy(meta_from_facts(name, facts))
        if len(built) > len(meta):
            meta = built
    if len(meta) < 70:                         # missing or too thin: build it from the tagline / bio
        plain = tidy(re.sub(r"^#+.*$", "", bio or "", flags=re.M))
        first = re.split(r"(?<=[.!?])\s", plain)[0] if plain else ""
        meta = first if len(first) >= 70 else f"{name}: {tidy(tagline)}. {first}".strip()
    if name and name.lower() not in meta.lower():
        meta = f"{name}: {meta}"
    meta = fit(meta)
    return meta if len(meta) >= 40 else None


def faq_topup(faqs: list[dict], name: str, f: dict) -> list[dict]:
    """Make sure there are at least 5 FAQs, adding fact-only ones from the checked fields."""
    have = {_clean(q.get("question")).lower() for q in faqs}
    extra = []
    if f.get("Birthdate"):
        extra.append((f"When was {name} born?", f"{name} was born on {f['Birthdate']}."))
    home = (f.get("personalLife") or {}).get("hometown")
    if home and home != NOT_DISCLOSED:
        extra.append((f"Where is {name} from?", f"{name} is from {home}."))
    spouse = (f.get("familyDetails") or {}).get("spouse")
    if spouse and spouse != NOT_DISCLOSED:
        extra.append((f"Who is {name}'s spouse?", f"{name} is married to {spouse}."))
    won = [a for a in f.get("awards") or [] if a.get("won")]
    if won:
        first = won[0]
        extra.append((f"How many awards has {name} won?",
                      f"{name} has won {len(won)} award{'s' if len(won) != 1 else ''}, including the {first['name']}"
                      + (f" for {first['project']}" if first.get("project") else "") + f" in {first['year']}."))
    up = [p["title"] for p in f.get("upcomingprojects") or [] if p.get("title")]
    if up:
        extra.append((f"What are {name}'s upcoming projects?", f"{name}'s upcoming projects include {', '.join(up[:3])}."))
    out = list(faqs)
    for q, a in extra:
        if len(out) >= 8:
            break
        if len(out) < 5 and q.lower() not in have:
            out.append({"question": q, "answer": a})
    return out


def _words(text: str) -> int:
    return len(re.findall(r"\w+", text or ""))


def build_fields(raw: dict, name: str, language: str, wiki: dict, source_urls: set | None = None,
                 tmdb: dict | None = None) -> tuple[dict, list[str]]:
    """Turn the AI draft into Strapi-ready fields. Returns (fields, notes)."""
    notes: list[str] = []
    today = date.today()
    tm = tmdb or {}
    film_posters = {(f["title"].lower(), f.get("year")): f["poster_url"]
                    for f in (tm.get("movies") or []) + (tm.get("web_series") or []) + (tm.get("tv_shows") or [])
                    if f.get("poster_url") and f.get("title")}
    posters = {u["title"].lower(): u["poster_url"] for u in tm.get("upcoming") or [] if u.get("poster_url")}

    birth = wiki.get("birthdate")
    if not birth:
        notes.append("MISSING birthdate: not in Wikipedia; editor must add it.")

    family_raw = raw.get("familyDetails") or {}
    family = {}
    # Unknown = empty (never "Not publicly disclosed": a placeholder blocks later runs from filling the field).
    for k in FAMILY_KEYS:
        v = _safe(family_raw.get(k), 500)
        family[k] = None if not v or v == NOT_DISCLOSED else v
    if wiki.get("spouse") and not family["spouse"]:
        family["spouse"] = _safe(wiki["spouse"], 500)

    pl = raw.get("personalLife") or {}
    personal = {
        "maritalStatus": MARITAL.get(_clean(pl.get("maritalStatus")).lower()),
        "religion": _known(pl.get("religion"), 200),
        "hobbies": _known(pl.get("hobbies"), 500),
        "education": _known(pl.get("education"), 500),
        "netWorth": _safe(pl.get("netWorth"), 100),
        "hometown": _known(pl.get("hometown"), 200),
        "nationality": _known(pl.get("nationality"), 100),
        "height": height_feet(pl.get("height")),
        "real_name": _safe(pl.get("real_name"), 200),
        # affairs and current_address are deliberately NOT generated (speculative / private).
    }

    socials = verified_socials(raw.get("social_accounts"), notes)
    if _clean(pl.get("height")) and not personal["height"]:
        notes.append(f"CHECK height '{_clean(pl.get('height'), 40)}' could not be converted to feet; add it as 5'8\".")

    urls = source_urls or set()
    projects, dropped = [], 0
    for p in _clean_list(raw.get("upcoming_projects")):
        title = _clean(p.get("title"), 200)
        ptype = PROJECT_TYPES.get(_clean(p.get("projecttype")).lower())
        url = _clean(p.get("source_url") or p.get("official_source"))
        if not title or not ptype or url not in urls:
            dropped += 1
            continue  # a project must be backed by a page we actually read
        if not _upcoming_ok(p, today):
            dropped += 1
            continue  # already released or no longer upcoming (e.g. last year's film)
        projects.append({"title": title, "projecttype": ptype, "role": _clean(p.get("role"), 200) or None,
                         "releaseDate": _iso_date(p.get("release_date")),
                         "discription": _clean(p.get("status_description"), 500) or None,
                         "poster_url": p.get("poster_url") or posters.get(title.lower())})
    if dropped:
        notes.append(f"{dropped} upcoming project(s) removed: no source page or already released.")

    timeline = []
    for t in _clean_list(raw.get("career_timeline")):
        y, title = _year(t.get("year")), _clean(t.get("title"), 300)
        if y and title and not RUMOUR.search(title):
            # poster of the film this milestone names (same year on TMDB), uploaded by Strapi
            low = title.lower()
            poster = next((u for (ft, fy), u in film_posters.items() if fy == y and len(ft) >= 3 and ft in low), None)
            timeline.append({"year": y, "title": title, "poster_url": poster})
    timeline.sort(key=lambda x: x["year"])

    awards, akeys = [], set()
    for a in _clean_list(raw.get("awards")):
        y, aname = _year(a.get("year")), _clean(a.get("name"), 200)
        if not y or not aname:
            continue
        # same award = same name, year and work, and the same category (a row without a category matches any)
        base, cat = (aname.lower(), y, _clean(a.get("project")).lower()), _clean(a.get("category")).lower()
        if any(k[:3] == base and (not cat or not k[3] or k[3] == cat) for k in akeys):
            continue
        akeys.add(base + (cat,))
        awards.append({"name": aname, "category": _clean(a.get("category"), 200), "year": y,
                       "project": _clean(a.get("project"), 200), "won": a.get("won") is True})
    awards.sort(key=lambda x: x["year"])

    fm = raw.get("filmography") if isinstance(raw.get("filmography"), dict) else {}
    movies, series, shows = _titles(fm.get("movies")), _titles(fm.get("web_series")), _titles(fm.get("tv_shows"))

    bio = str(raw.get("bio_markdown") or "").strip()
    if bio.lower().startswith("leave empty"):      # first-pass placeholder, never a bio
        bio = ""
    faqs = [f for f in _clean_list(raw.get("faqs")) if _clean(f.get("question")) and _clean(f.get("answer"))]
    faq_items = [{"question": _clean(f["question"], 250), "answer": _clean(f["answer"], 1500)} for f in faqs
                 if not RUMOUR.search(f"{f['question']} {f['answer']}")][:8]
    if _words(bio) < 600:
        notes.append(f"CHECK Bio is shorter than planned ({_words(bio)} words): the sources had little more to say.")

    total_awards = sum(1 for a in awards if a["won"])  # nominations are not counted
    fields = {
        "name": _clean(raw.get("name"), 150) or name,
        # Hindi profile = separate entry, Slug "<english-name>-hindi"
        "Slug": _slug(name) + ("-hindi" if language.strip().lower() in {"hindi", "hi"} else ""),
        "Bio": bio,
        "Birthdate": birth,
        "deathDate": wiki.get("deathdate"),
        "tagline": _clean(raw.get("tagline"), 150) or None,
        "language": "hi" if language.strip().lower() in {"hindi", "hi"} else "en",
        "trending": False,                      # rule: always default false
        "metadescription": make_meta(raw.get("metadescription"), _clean(raw.get("name"), 150) or name,
                                     _clean(raw.get("tagline")), bio),
        "faqs": faq_items,
        "popularname": clean_nicknames([raw.get("popularname")], _clean(raw.get("name"), 150) or name),
        "familyDetails": family,
        "personalLife": personal,
        "social_account": socials,
        "upcomingprojects": projects,
        "carrerTimeline": timeline,
        "awards": awards,
        "total_awards": total_awards,
        "total_movies": len(movies),            # counted from the filmography list, never a guessed number
        "total_tvshows": len(shows),
        "total_webseries": len(series),
    }

    fields["faqs"] = faq_topup(faq_items, fields["name"], fields)
    if len(fields["faqs"]) < 5:
        notes.append(f"CHECK only {len(fields['faqs'])} FAQs could be written from verified facts.")
    # Meta description: AI's line if it is long enough to earn the click, else built from the verified fields.
    fields["metadescription"] = make_meta(raw.get("metadescription"), fields["name"], _clean(raw.get("tagline")), bio,
                                          facts={**fields, "gender": "female" if (tmdb or {}).get("female") else ""})
    if not fields["metadescription"]:
        notes.append("MISSING meta description: editor must write it.")

    # Mandatory sections: say clearly what is still missing so the editor fills it.
    if not awards:
        notes.append("MISSING awards: none found in sources; editor must add them.")
    if not projects:
        notes.append("MISSING upcoming projects: none announced in sources; editor must check.")
    if not movies:
        notes.append("MISSING movies: none found in sources; editor must check.")
    if not series:
        notes.append("CHECK web series: none found in sources.")
    if not timeline:
        notes.append("MISSING career timeline: editor must add it.")
    notes.append("Manual fields (movies, articles, galleries, category, industry, author) were not touched; trending stays false.")
    return fields, notes


# ---- the pipeline --------------------------------------------------------

async def write_profile(name: str, language: str, instructions: str, ident: tuple[str, str] | None = None) -> dict:
    started = time.monotonic()
    report: dict = {"name": name, "started": date.today().isoformat(), "model": CELEBRITY_MODEL or "newest nano"}
    PROBLEMS.clear()
    if not TMDB_KEY:
        _problem("TMDB_API_KEY not set: Wikidata and Wikipedia are used instead")
    async with httpx.AsyncClient() as client:
        tmdb = None
        if ident and ident[0] != "name":          # IMDb / TMDB id: TMDB tells us who it is, else Wikidata
            tmdb = await tmdb_lookup(client, name, ident) or await wikidata_lookup(client, ident, None)
            if not tmdb:
                why = "; ".join(PROBLEMS) or "neither TMDB nor Wikidata has a person with that ID"
                return {"ok": False, "error": f"Could not find {ident[1]} ({why}). Try the name instead.",
                        "report": report}
            name = tmdb["name"]
            report["name"] = name
        wiki = await wiki_facts(client, name)
        if tmdb is None:
            tmdb = await tmdb_lookup(client, name)
        if tmdb is None:                            # TMDB blocked / no key / not listed: Wikidata gives the same data
            tmdb = await wikidata_lookup(client, None, wiki.get("title"))
            if tmdb:
                _problem("TMDB not used: photos, filmography, co-stars and socials came from Wikidata / Wikipedia")
        real_tmdb = bool(tmdb and tmdb.get("source") == "TMDB")
        # family links, nicknames, height and verified socials come from Wikidata in every run
        extras = tmdb if (tmdb and tmdb.get("source") == "Wikidata") else await wikidata_lookup(
            client, ident if ident and ident[0] != "name" else None, wiki.get("title"), light=True)
        results = await asyncio.gather(*(search(client, q) for q in queries_for(name, real_tmdb)))
        seen, candidates = set(), []
        for batch in results:
            for item in batch:
                url = item["url"]
                if not url or url in seen or _is_blocked(url):
                    continue
                seen.add(url)
                candidates.append(item)
        candidates = candidates[:PAGES_TO_READ + 4]
        pages = await asyncio.gather(*(read_page(client, c["url"]) for c in candidates))
        sources = []
        for c, text in zip(candidates, pages):
            body = text or c.get("snippet", "")
            if body:
                sources.append({"title": c["title"], "url": c["url"], "text": body})
        sources = sources[:PAGES_TO_READ + 2]
        # Wikipedia article + filmography first: free, complete, and reachable when TMDB is blocked
        wiki_src, wiki_awards = await asyncio.gather(wiki_pages(client, wiki.get("title")),
                                                     wiki_award_rows(client, wiki.get("title"), name))
        sources = wiki_src + sources
        report["wikipedia_award_rows"] = len(wiki_awards)
        if tmdb:
            sources.insert(0, {"title": f"{tmdb.get('source', 'TMDB')}: {tmdb['name']}", "url": tmdb["url"],
                               "text": tmdb_brief(tmdb)})
        report["sources"] = [{"title": s["title"], "url": s["url"]} for s in sources]
        if wiki.get("url"):
            report["sources"].insert(0, {"title": wiki.get("title"), "url": wiki["url"]})

        if len(sources) < 2 and not wiki.get("url") and not tmdb:
            why = (" Problems: " + "; ".join(PROBLEMS)) if PROBLEMS else " Check the spelling or add the profile manually."
            return {"ok": False, "error": "Not enough sources found for this name." + why,
                    "report": report}

        src_text = "\n\n".join(f"[S{i + 1}] {s['title']} ({s['url']})\n{s['text']}" for i, s in enumerate(sources))
        wiki_text = json.dumps({k: v for k, v in wiki.items() if k != "url" and v}, ensure_ascii=False) or "none"
        today = date.today().isoformat()
        tmdb_text = tmdb_brief(tmdb) if tmdb else "none"
        prompt = PROMPT.format(name=name, language=language or "English", today=today,
                               instructions=instructions or "none", wiki=wiki_text, tmdb=tmdb_text, sources=src_text)
        raw = await call_ai(client, prompt)
        if wiki_awards:   # exact rows from the Wikipedia awards list come first
            raw["awards"] = _merge(wiki_awards, raw.get("awards"), ("name", "year", "category", "project"))
        if tmdb:
            raw = apply_tmdb(raw, tmdb)

        missing = missing_sections(raw)
        report["missing_first_pass"] = missing
        if missing:
            log.info("[celebrity] mandatory sections missing after first pass: %s", ", ".join(missing))
            gap = await call_ai(client, GAP_PROMPT.replace("__NAME__", name).replace("__TODAY__", today)
                                .replace("__MISSING__", ", ".join(missing)).replace("__SOURCES__", src_text))
            raw["awards"] = _merge(raw.get("awards"), gap.get("awards"), ("name", "year", "category", "project"))
            raw["upcoming_projects"] = _merge(raw.get("upcoming_projects"), gap.get("upcoming_projects"), ("title",))
            raw["career_timeline"] = _merge(raw.get("career_timeline"), gap.get("career_timeline"), ("year", "title"))
            raw["familyDetails"] = _fill_dict(raw.get("familyDetails"), gap.get("familyDetails"), FAMILY_KEYS)
            raw["personalLife"] = _fill_dict(raw.get("personalLife"), gap.get("personalLife"), PERSONAL_KEYS)
            gfm = gap.get("filmography") if isinstance(gap.get("filmography"), dict) else {}
            rfm = raw.get("filmography") if isinstance(raw.get("filmography"), dict) else {}
            raw["filmography"] = {k: _merge(rfm.get(k), gfm.get(k), ("title",)) for k in ("movies", "web_series", "tv_shows")}

        raw = apply_extras(raw, extras)

        # Family / personal still thin (e.g. father, siblings, hometown, height): one focused search round,
        # within the 4-search limit, then a gap pass on those pages only.
        gaps = personal_gaps(raw)
        spare = MAX_SEARCHES - len(queries_for(name, real_tmdb))
        report["personal_gaps"] = gaps
        if len(gaps) >= 2 and spare > 0:
            fq = family_queries(name)[:spare]
            found = await asyncio.gather(*(search(client, q) for q in fq))
            report["family_searches"] = len(fq)
            urls = []
            for batch in found:
                for item in batch:
                    u = item.get("url")
                    if u and u not in seen and not _is_blocked(u) and u not in urls:
                        urls.append(u)
            texts = await asyncio.gather(*(read_page(client, u) for u in urls[:4]))
            fam_src = [{"title": u.split("/")[2], "url": u, "text": t} for u, t in zip(urls, texts) if t]
            if fam_src:
                fam_text = "\n\n".join(f"[F{i + 1}] {x['title']} ({x['url']})\n{x['text']}" for i, x in enumerate(fam_src))
                gap = await call_ai(client, GAP_PROMPT.replace("__NAME__", name).replace("__TODAY__", today)
                                    .replace("__MISSING__", "familyDetails, personalLife (only the empty fields: "
                                             + ", ".join(gaps) + ")")
                                    .replace("__SOURCES__", fam_text + "\n\n" + src_text[:20000]))
                raw["familyDetails"] = _fill_dict(raw.get("familyDetails"), gap.get("familyDetails"), FAMILY_KEYS)
                raw["personalLife"] = _fill_dict(raw.get("personalLife"), gap.get("personalLife"), PERSONAL_KEYS)
                report["sources"] += [{"title": x["title"], "url": x["url"]} for x in fam_src]
                src_text += "\n\n" + fam_text
        # content pass: long biography + FAQs + meta description + tagline from the checked facts
        facts = content_facts(raw, wiki, tmdb)
        cprompt = (CONTENT_PROMPT.replace("__NAME__", name).replace("__LANGUAGE__", language or "English")
                   .replace("__TODAY__", today).replace("__FACTS__", json.dumps(facts, ensure_ascii=False))
                   .replace("__SOURCES__", src_text))
        try:
            content = await call_ai(client, cprompt)
        except Exception as e:  # noqa: BLE001
            _problem(f"Biography / FAQ step failed ({_err(e)}): facts were saved, the text is short")
            content = {}
        if content and _words(str(content.get("bio_markdown", ""))) < 800 and time.monotonic() - started < TOTAL_BUDGET_SECONDS - 60:
            log.info("[celebrity] bio too short, asking for the full length")
            try:
                longer = await call_ai(client, cprompt + "\n\nYour biography was too short. Write the full 1000 to 1500 "
                                       "words, using every fact in the facts and sources above.")
            except Exception:  # noqa: BLE001
                longer = {}
            if longer and _words(str(longer.get("bio_markdown", ""))) > _words(str(content.get("bio_markdown", ""))):
                content = {**content, "bio_markdown": longer["bio_markdown"]}
        for key in ("bio_markdown", "faqs", "metadescription", "tagline"):
            if content.get(key):
                raw[key] = content[key]

        source_urls = {s["url"] for s in sources} | ({wiki["url"]} if wiki.get("url") else set())

    if tmdb:  # birthdate / death date fallback from TMDB when Wikipedia has none
        wiki = {**wiki, "birthdate": wiki.get("birthdate") or tmdb.get("birthdate"),
                "deathdate": wiki.get("deathdate") or tmdb.get("deathdate")}
    fields, notes = build_fields(raw, name, language, wiki, source_urls, tmdb)
    if fields.get("language") == "hi":
        english = fields.get("name") if not DEVANAGARI.search(fields.get("name") or "") else name
        fields = await hindi_profile(fields, english, (tmdb or {}).get("name_hi") or (extras or {}).get("name_hi") or "", notes)
    report["tmdb"] = bool(tmdb and tmdb.get("source") == "TMDB")
    report["facts_source"] = (tmdb or {}).get("source")
    notes += [f"CHECK {p}" for p in PROBLEMS]
    report["seconds"] = round(time.monotonic() - started, 1)
    report["counts"] = {"awards": len(fields["awards"]), "upcoming_projects": len(fields["upcomingprojects"]),
                        "movies": fields["total_movies"], "web_series": fields["total_webseries"],
                        "tv_shows": fields["total_tvshows"]}
    ai_profs = [_clean(p, 60).title() for p in raw.get("professions") or [] if isinstance(p, str) and _clean(p)]
    professions = list(dict.fromkeys((tmdb or {}).get("professions", []) + ai_profs))[:5]
    return {"ok": True, "fields": fields, "notes": notes, "report": report,
            # used by Strapi: tmdb_id, images to upload, relations to resolve (never created except Profession)
            "tmdb_id": (tmdb or {}).get("tmdb_id"),
            "media": {"avatar_url": (tmdb or {}).get("avatar_url"), "bg_url": (tmdb or {}).get("bg_url")},
            "professions": professions,
            # related celebrities = family members (Strapi links only those who already have a profile)
            "related": family_related(fields.get("familyDetails"), (extras or {}).get("relatives"),
                                      (extras or tmdb or {}).get("female"))}


@router.post("/celebrity-profile-writer")
async def celebrity_profile_writer(request: Request, x_ai_writer_secret: str = Header(default="")):
    if not AI_WRITER_SECRET or x_ai_writer_secret != AI_WRITER_SECRET:
        return JSONResponse({"error": "Unauthorized"}, status_code=403)
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        body = {}
    raw_in = _clean(body.get("imdb_id") or body.get("tmdb_id") or body.get("name"), 120)
    if not raw_in:
        return JSONResponse({"error": "name, IMDb ID or TMDB ID is required"}, status_code=400)
    ident = parse_ident(raw_in)
    name = raw_in if ident[0] == "name" else ""
    try:
        result = await asyncio.wait_for(
            write_profile(name, _clean(body.get("language"), 20) or "English", _clean(body.get("instructions"), 1000), ident),
            timeout=TOTAL_BUDGET_SECONDS)
    except asyncio.TimeoutError:
        return JSONResponse({"ok": False, "error": "Timed out while researching. Try again."}, status_code=504)
    except Exception as e:  # noqa: BLE001
        log.exception("[celebrity] failed")
        return JSONResponse({"ok": False, "error": str(e)[:300]}, status_code=500)
    return result
