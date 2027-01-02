"""Web series / TV show / web show automation: POST /series-writer

Facts come only from free sources:
  1. TMDB (main, free key): details, seasons, episodes, cast, crew, trailer, Indian rating, OTT in India, images.
  2. TVmaze (no key): second source. Fills gaps (episode names, dates, runtimes, cast) and is compared with TMDB.
     It is the only source when TMDB does not answer. Only its facts are used: no texts, no images.
  3. OMDb (optional, OMDB_API_KEY + IMDb ID): IMDb rating and votes.
  4. Wikipedia (no key): awards, from the award tables of the series' own article (series_awards.py).
Where two sources differ the TMDB value is kept and a CHECK note shows both. What no source has stays empty and
is listed as MISSING. Nothing is guessed.

One request is researched once and gives two versions, English ("en") and Hindi ("hi"), like song.py.
Description = TMDB overview; meta description and FAQs are built from the facts. Hindi text: TMDB's own Hindi first;
what TMDB has only in English is translated by OpenAI (the cheapest model, a small cost), and stays empty without a key.
write_text=True: OpenAI writes a longer description from the facts, in both languages.

Strapi (src/utils/series-automation.ts) saves the result as a DRAFT.
"""
from __future__ import annotations

import asyncio
import copy
import json
import logging
import re
import time
from datetime import date
from typing import Any

import httpx
from fastapi import APIRouter, Header, Request
from fastapi.responses import JSONResponse

import celebrity as cel
import movie as mv
import movie_awards as ma
import series_awards as sa
from hindi import to_hindi
from seo_meta import nice_date

log = logging.getLogger("series")
router = APIRouter()

KINDS = {"web-series": "web series", "show": "TV show", "web-show": "web show"}
KINDS_HI = {"web-series": "वेब सीरीज़", "show": "टीवी शो", "web-show": "वेब शो"}
TVMAZE = "https://api.tvmaze.com"
MAX_CAST, MAX_CREW = 30, 20          # per season
MAX_EPISODES = 200                   # per season: daily serials have thousands in one season
MAX_REVIEWS, REVIEW_CHARS = 10, 2000
MAX_GALLERY = 6
META_LIMIT = 150                     # web show schema limit, used for all three
TMDB_PARALLEL = 5
TOTAL_BUDGET_SECONDS = 600
HINDI_BATCH_CHARS, HINDI_MAX_BATCHES, HINDI_PARALLEL = 4000, 40, 4
RETRY_WAIT, MAX_RETRY_WAIT = 2.0, 30

# TMDB job -> crew role in Strapi (components/crew-celebrity). Other jobs (e.g. Executive Producer) are left out.
JOB_ROLE = {"director": "Director", "writer": "Writer", "screenplay": "Writer", "story": "Writer", "teleplay": "Writer",
            "dialogue": "Writer", "producer": "Producer", "editor": "Editor", "director of photography": "Cinematographer (DP)",
            "cinematography": "Cinematographer (DP)", "costume design": "Costume Designer",
            "costume designer": "Costume Designer", "art direction": "Art Director", "art director": "Art Director",
            "makeup artist": "Makeup Artist", "assistant director": "Assistant Director",
            "first assistant director": "Assistant Director", "script supervisor": "Script Supervisor",
            "second unit director": "Second Unit Director", "gaffer": "Lighting Lead (Gaffer)",
            "visual effects supervisor": "VFX Supervisor"}
ROLE_ORDER = list(dict.fromkeys(JOB_ROLE.values()))
# TMDB's TV genres -> the genre names already used on the site
GENRES = {"action & adventure": ["Action", "Adventure"], "sci-fi & fantasy": ["Science Fiction", "Fantasy"],
          "war & politics": ["War", "Politics"], "reality": ["Reality Television"], "soap": ["Soap Opera"],
          "talk": ["Talk Show"], "talk show": ["Talk Show"], "science-fiction": ["Science Fiction"]}
COUNTRIES = {"IN": "India", "US": "United States", "GB": "United Kingdom", "KR": "South Korea", "PK": "Pakistan",
             "TR": "Turkey", "JP": "Japan", "CN": "China", "ES": "Spain", "CA": "Canada", "AU": "Australia"}
_c = mv._c


class SourceDown(Exception):
    """The source did not answer (not the same as: it does not know this title)."""


async def get_json(client: httpx.AsyncClient, url: str, params: dict | None = None, headers: dict | None = None) -> Any:
    """JSON, or None for 404. Busy / server errors are retried, then SourceDown."""
    problem = ""
    for attempt in range(3):
        wait = RETRY_WAIT * (attempt + 1)
        try:
            r = await client.get(url, params=params, headers=headers, timeout=20)
            if r.status_code == 200:
                return r.json()
            if r.status_code == 404:
                return None
            problem = f"HTTP {r.status_code}"
            if r.status_code < 500 and r.status_code != 429:
                break
            if r.headers.get("retry-after", "").isdigit():      # the source says how long to wait
                wait = max(wait, min(int(r.headers["retry-after"]) + 1, MAX_RETRY_WAIT))
        except (httpx.HTTPError, ValueError) as e:
            problem = type(e).__name__          # never the URL: it holds the key
        if attempt < 2:
            await asyncio.sleep(wait)
    raise SourceDown(problem)


async def tmdb(client: httpx.AsyncClient, path: str, **params: Any) -> Any:
    return await get_json(client, f"{cel.TMDB_BASE}{path}", {"api_key": cel.TMDB_KEY, **params})


def parse_series_ident(value: Any) -> tuple[str, str, int | None]:
    """IMDb ID / link, TMDB ID / TV link, 'Title (2020)' or 'Title'."""
    v = _c(value, 200)
    m = re.search(r"(tt\d{6,10})", v)
    if m:
        return "imdb", m.group(1), None
    m = re.search(r"themoviedb\.org/(tv|movie)/(\d+)", v)
    if m:
        return ("tmdb" if m.group(1) == "tv" else "film"), m.group(2), None
    if re.fullmatch(r"\d{1,10}", v):
        return "tmdb", v, None
    m = re.fullmatch(r"(.+?)\s*\(\s*((?:19|20)\d{2})\s*\)", v)
    return ("name", m.group(1).strip(), int(m.group(2))) if m else ("name", v, None)


def _num(value: Any) -> float | None:
    try:
        n = float(str(value).replace(",", ""))
    except (TypeError, ValueError):
        return None
    return n if n > 0 else None


def genre_names(names: list) -> list[str]:
    out: list[str] = []
    for n in names:
        for g in GENRES.get(_c(n).lower(), [_c(n)]):
            if g and g not in out:
                out.append(g)
    return out


def _photo(p: dict) -> str | None:
    return f"{mv.IMG}w185{p['profile_path']}" if p.get("profile_path") else None


def cast_rows(people: list) -> list[dict]:
    rows, seen = [], set()
    for p in people or []:
        if _c(p.get("name")) and p.get("id") not in seen:
            seen.add(p.get("id"))
            rows.append({"name": _c(p["name"], 200), "character": _c(p.get("character"), 200),
                         "tmdb_id": str(p.get("id") or ""), "photo_url": _photo(p)})
    return rows[:MAX_CAST]


def crew_rows(people: list) -> list[dict]:
    rows, seen = [], set()
    for p in people or []:
        role = JOB_ROLE.get(_c(p.get("job")).lower())
        if role and _c(p.get("name")) and (p.get("id"), role) not in seen:
            seen.add((p.get("id"), role))
            rows.append({"name": _c(p["name"], 200), "role": role, "tmdb_id": str(p.get("id") or ""), "photo_url": _photo(p)})
    rows.sort(key=lambda r: ROLE_ORDER.index(r["role"]))
    return rows[:MAX_CREW]


def trailer_key(videos: Any) -> str | None:
    yt = [v for v in (videos or {}).get("results") or [] if v.get("site") == "YouTube" and v.get("key")]
    for test in (lambda v: v.get("type") == "Trailer" and v.get("official"), lambda v: v.get("type") == "Trailer",
                 lambda v: v.get("type") == "Teaser"):
        hit = next((v for v in yt if test(v)), None)
        if hit:
            return hit["key"]
    return None


def ott_rows(providers: Any) -> list[dict]:
    """Where it streams in India (TMDB's data comes from JustWatch)."""
    region = ((providers or {}).get("results") or {}).get("IN") or {}
    rows: dict[str, dict] = {}
    for group, status in (("flatrate", "subscription"), ("free", "free"), ("ads", "free"), ("rent", "rent"), ("buy", "rent")):
        for p in region.get(group) or []:
            plat = mv.platform_of(p.get("provider_name"))
            if plat and plat not in rows:
                rows[plat] = {"platform": plat, "watch_status": status, "url": region.get("link")}
    return list(rows.values())


# ---------------------------------------------------------------- find + read TMDB

class WrongTitle(Exception):
    """The ID or name points at something that must not be saved as a series."""


async def tmdb_id_of(client: httpx.AsyncClient, kind: str, value: str, year: int | None, notes: list[str]) -> int | None:
    if kind == "tmdb":
        return int(value)
    if kind == "imdb":
        found = await tmdb(client, f"/find/{value}", external_source="imdb_id") or {}
        if found.get("tv_results"):
            return found["tv_results"][0]["id"]
        if found.get("movie_results"):
            raise WrongTitle(f"{value} is a film ({_c(found['movie_results'][0].get('title'))}), not a series. Use Movie Automation.")
        if found.get("tv_episode_results") or found.get("tv_season_results"):
            raise WrongTitle(f"{value} is the ID of one episode or season. Use the ID of the whole series.")
        return None
    data = await tmdb(client, "/search/tv", query=value, include_adult="false", **({"first_air_date_year": year} if year else {}))
    results = (data or {}).get("results") or []
    exact = [r for r in results if mv.norm(value) in (mv.norm(r.get("name")), mv.norm(r.get("original_name")))]
    label = lambda r: f"{_c(r.get('name'))} ({str(r.get('first_air_date') or '?')[:4]}, TMDB ID {r.get('id')})"  # noqa: E731
    if exact:
        best = max(exact, key=lambda r: r.get("popularity") or 0)
        if len(exact) > 1:
            notes.append(f"CHECK several series have this name; used {label(best)}. Others: "
                         + ", ".join(label(r) for r in exact if r is not best)[:300])
        return best["id"]
    if results:
        raise WrongTitle(f"No series is named exactly \"{value}\". Did you mean: {', '.join(label(r) for r in results[:4])}? Enter the ID.")
    return None


async def tmdb_series(client: httpx.AsyncClient, tv_id: int, hindi: bool, notes: list[str]) -> dict | None:
    d = await tmdb(client, f"/tv/{tv_id}", include_image_language="null", append_to_response=
                   "credits,videos,content_ratings,external_ids,watch/providers,translations,reviews,images")
    if not d:
        return None
    gate = asyncio.Semaphore(TMDB_PARALLEL)
    numbers = [s["season_number"] for s in d.get("seasons") or [] if (s.get("season_number") or 0) > 0]

    async def season(n: int, lang: str) -> dict:
        async with gate:
            try:
                return await tmdb(client, f"/tv/{tv_id}/season/{n}", language=lang,
                                  append_to_response="credits,videos,watch/providers") or {}
            except SourceDown as e:
                notes.append(f"CHECK season {n}{' (Hindi text)' if lang == 'hi-IN' else ''} did not load from TMDB ({e}): run again to fill it")
                return {}

    details = dict(zip(numbers, await asyncio.gather(*(season(n, "en-US") for n in numbers))))
    in_hindi = dict(zip(numbers, await asyncio.gather(*(season(n, "hi-IN") for n in numbers)))) if hindi else {}
    return series_facts(d, details, in_hindi, notes)


def series_facts(d: dict, details: dict[int, dict], hindi: dict[int, dict], notes: list[str]) -> dict:
    """English facts; "<key>_hi" holds TMDB's own Hindi text ("" when TMDB has none)."""
    hi = next((t.get("data") or {} for t in (d.get("translations") or {}).get("translations") or [] if t.get("iso_639_1") == "hi"), {})
    dev = lambda t: _c(t) if mv.DEVANAGARI.search(str(t or "")) else ""  # noqa: E731
    today = date.today().isoformat()
    seasons = []
    for s in d.get("seasons") or []:
        n = s.get("season_number") or 0
        if n < 1:
            continue
        det, hdet = details.get(n) or {}, hindi.get(n) or {}
        heps = {e.get("episode_number"): e for e in hdet.get("episodes") or []}
        eps = det.get("episodes") or []
        if len(eps) > MAX_EPISODES:
            notes.append(f"CHECK season {n} has {len(eps)} episodes; the first {MAX_EPISODES} are saved")
        crew = [*((det.get("credits") or {}).get("crew") or []), *(p for e in eps for p in e.get("crew") or [])]
        ott = ott_rows(det.get("watch/providers"))
        air = cel._iso_date(s.get("air_date"))
        status = "Coming Soon" if air and air > today else (
            {"subscription": "Subscription", "free": "Free"}.get(ott[0]["watch_status"]) if ott else None)
        seasons.append({
            "season_number": n, "season_description": _c(s.get("overview") or det.get("overview")),
            "season_description_hi": dev(hdet.get("overview")),
            "season_releaseDate": air, "season_episodes": s.get("episode_count") or len(eps) or None,
            "season_rating": _num(s.get("vote_average")), "season_trailer": trailer_key(det.get("videos")),
            "platform": ott[0]["platform"] if ott else None, "watch_status": status,
            "cast": cast_rows((det.get("credits") or {}).get("cast")), "crew": crew_rows(crew),
            "episodes_list": [{
                "episodes_number": e.get("episode_number"),
                "title": _c(e.get("name"), 250), "title_hi": dev((heps.get(e.get("episode_number")) or {}).get("name")),
                "description": _c(e.get("overview")), "description_hi": dev((heps.get(e.get("episode_number")) or {}).get("overview")),
                "duration": mv.runtime_text(e.get("runtime")), "release_date": cel._iso_date(e.get("air_date")),
                "rating": _num(e.get("vote_average")),
                "image_url": f"{mv.IMG}w500{e['still_path']}" if e.get("still_path") else None,
            } for e in eps[:MAX_EPISODES]]})
    names = {c.get("iso_3166_1"): _c(c.get("name")) for c in d.get("production_countries") or []}
    spoken = {l.get("iso_639_1"): _c(l.get("english_name") or l.get("name")) for l in d.get("spoken_languages") or []}
    langs = [spoken.get(d.get("original_language"), "")] + list(spoken.values())
    runtime = (d.get("episode_run_time") or [None])[0] or (d.get("last_episode_to_air") or {}).get("runtime")
    images = [b["file_path"] for b in (d.get("images") or {}).get("backdrops") or []
              if b.get("file_path") and b["file_path"] != d.get("backdrop_path")]
    return {
        "source": "TMDB", "url": f"https://www.themoviedb.org/tv/{d.get('id')}", "tmdb_id": str(d.get("id")),
        "imdb_id": (d.get("external_ids") or {}).get("imdb_id") or None, "tvdb_id": (d.get("external_ids") or {}).get("tvdb_id"),
        "title": _c(d.get("name"), 200), "title_hi": dev(hi.get("name")),
        "description": _c(d.get("overview")), "description_hi": dev(hi.get("overview")),
        "tagline": _c(d.get("tagline"), 250), "tagline_hi": dev(hi.get("tagline"))[:250],
        "releaseDate": cel._iso_date(d.get("first_air_date")), "status": d.get("status"),
        "country": ", ".join(names.get(c) or COUNTRIES.get(c, "") for c in d.get("origin_country") or [] if names.get(c) or COUNTRIES.get(c)),
        "production_company": ", ".join(_c(p.get("name")) for p in (d.get("production_companies") or [])[:3])[:250],
        "runtime": mv.runtime_text(runtime), "genres": genre_names([g.get("name") for g in d.get("genres") or []]),
        "languages": list(dict.fromkeys(x for x in langs if x)), "trailer_id": trailer_key(d.get("videos")),
        # An Indian rating only: a US one means something else
        "age_rating": next((_c(r.get("rating")) for r in (d.get("content_ratings") or {}).get("results") or []
                            if r.get("iso_3166_1") == "IN" and _c(r.get("rating"))), None),
        "rating": _num(d.get("vote_average")), "total_votes": int(d.get("vote_count") or 0) or None,
        "poster_url": f"{mv.IMG}w780{d['poster_path']}" if d.get("poster_path") else None,
        "backdrop_url": f"{mv.IMG}w1280{d['backdrop_path']}" if d.get("backdrop_path") else None,
        "gallery": [f"{mv.IMG}w1280{p}" for p in images[:MAX_GALLERY]],
        "ott": ott_rows(d.get("watch/providers")), "seasons": seasons,
        "cast": cast_rows((d.get("credits") or {}).get("cast")), "crew": crew_rows((d.get("credits") or {}).get("crew")),
        "reviews": [
            {"username": _c((r.get("author_details") or {}).get("username") or r.get("author") or "Anonymous", 200),
             "rating": (r.get("author_details") or {}).get("rating"), "comment": str(r["content"]).strip()[:REVIEW_CHARS]}
            for r in (d.get("reviews") or {}).get("results") or [] if _c(r.get("content"))][:MAX_REVIEWS],
    }


# ---------------------------------------------------------------- TVmaze

async def tvmaze_series(client: httpx.AsyncClient, kind: str, value: str, year: int | None, f: dict | None) -> dict | None:
    """Matched by IMDb / TVDB ID; by name only when the name is the same and so is the year."""
    show = None
    imdb = (f or {}).get("imdb_id") or (value if kind == "imdb" else None)
    for key, v in (("imdb", imdb), ("thetvdb", (f or {}).get("tvdb_id"))):
        if v and not show:
            show = await get_json(client, f"{TVMAZE}/lookup/shows", {key: v})
    name = (f or {}).get("title") or (value if kind == "name" else None)
    if not show and name:
        want = str((f or {}).get("releaseDate") or year or "")[:4]
        hits = [h.get("show") or {} for h in await get_json(client, f"{TVMAZE}/search/shows", {"q": name}) or []]
        same = [h for h in hits if mv.norm(h.get("name")) == mv.norm(name) and (not want or str(h.get("premiered") or "")[:4] == want)]
        show = same[0] if len(same) == 1 and (want or not f) else None
    if not show:
        return None
    full = await get_json(client, f"{TVMAZE}/shows/{show['id']}", {"embed[]": ["episodes", "seasons", "cast"]})
    return tvmaze_facts(full) if full else None


def tvmaze_facts(d: dict) -> dict:
    emb = d.get("_embedded") or {}
    channel = d.get("webChannel") or d.get("network") or {}
    seasons: dict[int, dict] = {}
    for s in emb.get("seasons") or []:
        n = s.get("number") or 0
        if 0 < n < 1900:          # some daily shows are numbered by year: not comparable
            seasons[n] = {"season_number": n, "season_releaseDate": cel._iso_date(s.get("premiereDate")),
                          "season_episodes": s.get("episodeOrder"), "episodes_list": []}
    for e in emb.get("episodes") or []:
        if e.get("season") in seasons and e.get("number"):
            seasons[e["season"]]["episodes_list"].append({
                "episodes_number": e["number"], "title": _c(e.get("name"), 250),
                "release_date": cel._iso_date(e.get("airdate")), "duration": mv.runtime_text(e.get("runtime"))})
    for s in seasons.values():
        s["season_episodes"] = len(s["episodes_list"]) or s["season_episodes"]
        s["episodes_list"] = s["episodes_list"][:MAX_EPISODES]
    plat = mv.platform_of((d.get("webChannel") or {}).get("name"))
    return {
        "source": "TVmaze", "url": d.get("url"), "title": _c(d.get("name"), 200), "imdb_id": (d.get("externals") or {}).get("imdb"),
        "releaseDate": cel._iso_date(d.get("premiered")), "status": d.get("status"),
        "country": _c((channel.get("country") or {}).get("name")), "runtime": mv.runtime_text(d.get("averageRuntime") or d.get("runtime")),
        "genres": genre_names(d.get("genres") or []), "languages": [d["language"]] if d.get("language") else [],
        "channel_platform": plat, "seasons": [seasons[n] for n in sorted(seasons)],
        "cast": [{"name": _c((x.get("person") or {}).get("name"), 200), "character": _c((x.get("character") or {}).get("name"), 200),
                  "tmdb_id": "", "photo_url": None} for x in (emb.get("cast") or [])[:MAX_CAST] if _c((x.get("person") or {}).get("name"))],
    }


# ---------------------------------------------------------------- compare + fill gaps

def finished(status: Any) -> str | None:
    return {"ended": "Completed", "canceled": "Completed", "cancelled": "Completed", "running": "Ongoing",
            "returning series": "Ongoing", "to be determined": "Ongoing"}.get(str(status or "").lower())


def combine(f: dict | None, z: dict | None, notes: list[str]) -> dict:
    """TMDB values stay; TVmaze fills what is empty; every difference and every agreement is reported."""
    if not f:
        return place_cast({**z, "tmdb_id": None}, notes)
    if not z:
        return place_cast(f, notes)
    agree: list[str] = []

    def compare(label: str, a: Any, b: Any) -> None:
        if a and b:
            if a == b:
                agree.append(label)
            else:
                notes.append(f"CHECK {label}: TMDB says {a}, TVmaze says {b}. TMDB's value was used")

    compare("release date", f["releaseDate"], z["releaseDate"])
    compare("number of seasons", len(f["seasons"]), len(z["seasons"]))
    compare("running status", finished(f["status"]), finished(z["status"]))
    for k in ("releaseDate", "runtime", "country", "genres", "languages", "imdb_id", "cast"):
        if not f.get(k) and z.get(k):
            f[k] = z[k]
    zs = {s["season_number"]: s for s in z["seasons"]}
    for s in f["seasons"]:
        o = zs.get(s["season_number"])
        if not o:
            continue
        compare(f"season {s['season_number']} episodes", s["season_episodes"], o["season_episodes"])
        compare(f"season {s['season_number']} date", s["season_releaseDate"], o["season_releaseDate"])
        s["season_episodes"] = s["season_episodes"] or o["season_episodes"]
        s["season_releaseDate"] = s["season_releaseDate"] or o["season_releaseDate"]
        same_count = s["season_episodes"] == o["season_episodes"]   # else the numbering may differ
        oeps = {e["episodes_number"]: e for e in o["episodes_list"]}
        if not s["episodes_list"]:
            s["episodes_list"] = o["episodes_list"]
        elif same_count:
            for e in s["episodes_list"]:
                x = oeps.get(e["episodes_number"]) or {}
                if x.get("title") and (not e["title"] or re.fullmatch(r"(?i)episode \d+", e["title"])):
                    e["title"], e["title_hi"] = x["title"], ""
                e["release_date"] = e["release_date"] or x.get("release_date")
                e["duration"] = e["duration"] or x.get("duration")
    if agree:
        notes.append(f"OK same in TMDB and TVmaze: {', '.join(agree[:12])}{' …' if len(agree) > 12 else ''}")
    return place_cast(f, notes)


def place_cast(f: dict, notes: list[str]) -> dict:
    """Strapi keeps cast per season. When the sources list cast only for the whole series, it goes on season 1."""
    for key in ("cast", "crew"):
        if f["seasons"] and f.get(key) and not any(s.get(key) for s in f["seasons"]):
            f["seasons"][0][key] = [dict(p) for p in f[key]]
            if len(f["seasons"]) > 1:
                notes.append(f"CHECK {key} is listed for the whole series only, not per season: saved on season {f['seasons'][0]['season_number']}")
    return f


async def omdb_rating(client: httpx.AsyncClient, imdb_id: str | None, notes: list[str]) -> dict:
    if not ma.OMDB_KEY or not imdb_id:
        return {}
    try:
        d = await get_json(client, "https://www.omdbapi.com/", {"i": imdb_id, "apikey": ma.OMDB_KEY}) or {}
    except SourceDown as e:
        notes.append(f"CHECK OMDb did not answer ({e}; the free key allows 1,000 requests a day): TMDB rating used")
        return {}
    rating, votes = _num(d.get("imdbRating")), _num(d.get("imdbVotes"))
    if d.get("Response") != "True" or d.get("Type") != "series" or not rating or rating > 10:
        return {}
    return {"rating": rating, "total_votes": int(votes) if votes else None}


async def wikipedia_awards(client: httpx.AsyncClient, f: dict, notes: list[str]) -> str | None:
    async def wiki(**params: Any) -> dict:
        code = ""
        for attempt in range(2):                 # "too busy" can also come as a normal answer
            if attempt:
                await asyncio.sleep(RETRY_WAIT * 2)
            d = await get_json(client, ma.WIKI_API, {"format": "json", "formatversion": 2, **params}, ma.WIKI_HEADERS) or {}
            code = (d.get("error") or {}).get("code")
            if not code or code == "missingtitle":
                return d
        raise SourceDown(code)

    try:
        return await sa.add_awards(wiki, f, notes)
    except SourceDown as e:
        notes.append(f"CHECK Wikipedia did not answer ({e}): awards were not checked, run again to add them")
    except Exception as e:  # noqa: BLE001  an odd table must not lose the whole entry
        log.exception("[series] awards failed")
        notes.append(f"CHECK awards could not be read from Wikipedia ({cel._err(e)})")
    return None


# ---------------------------------------------------------------- page text from facts (no AI)

def lead_cast(f: dict, n: int = 3) -> list[str]:
    people = f.get("cast") or next((s["cast"] for s in f["seasons"] if s.get("cast")), [])
    return [p["name"] for p in people[:n]]


def build_meta(f: dict, title: str, kind: str, language: str) -> str:
    """Title first, then as many real facts as fit in META_LIMIT characters."""
    year, n, otts = str(f.get("releaseDate") or "")[:4], len(f["seasons"]), [o["platform"] for o in f["ott"][:1]]
    stars = lead_cast(f, 2)
    if language == "hi":
        head = f"{title}{f' ({year})' if year else ''} {KINDS_HI[kind]}"
        parts = [f"कलाकार: {', '.join(stars)}" if stars else "", f"{n} सीज़न" if n else "",
                 "एपिसोड और रिलीज़ डेट", f"{otts[0]} पर देखें" if otts else ""]
    else:
        head = f"{title}{f' ({year})' if year else ''} {KINDS[kind]}"
        parts = [f"cast {' and '.join(stars)}" if stars else "", f"{n} season{'s' if n > 1 else ''}" if n else "",
                 "episode list and release dates", f"where to watch on {otts[0]}" if otts else ""]
    out = head[:META_LIMIT]
    sep = ": "
    for p in filter(None, parts):
        if len(out) + len(sep) + len(p) < META_LIMIT:
            out += sep + p
            sep = ", "
    return out + ("।" if language == "hi" else ".") if len(out) < META_LIMIT else out


def build_faqs(f: dict, title: str, kind: str, language: str) -> list[dict]:
    """Only questions whose answer is a fact we have."""
    hi, out = language == "hi", []
    label = KINDS_HI[kind] if hi else KINDS[kind]
    upcoming = (f.get("releaseDate") or "") > date.today().isoformat()

    def add(ok: Any, en: tuple[str, str], h: tuple[str, str]) -> None:
        if ok:
            out.append({"question": (h if hi else en)[0][:250], "answer": (h if hi else en)[1]})

    day = nice_date(f.get("releaseDate"), language) if f.get("releaseDate") else ""
    add(day, (f"When {'will' if upcoming else 'was'} {title} {'be ' if upcoming else ''}released?",
              f"{title} {'is scheduled to premiere' if upcoming else 'premiered'} on {day}."),
        (f"{title} कब रिलीज़ {'होगी' if upcoming else 'हुई'}?", f"{title} की रिलीज़ डेट {day} है।"))
    n = len(f["seasons"])
    total = sum(s["season_episodes"] or 0 for s in f["seasons"])
    complete = n and all(s["season_episodes"] for s in f["seasons"])
    add(n, (f"How many seasons of {title} are there?",
            f"{title} has {n} season{'s' if n != 1 else ''}" + (f" and {total} episodes" if complete else "") + "."),
        (f"{title} के कितने सीज़न हैं?", f"{title} के {n} सीज़न" + (f" और {total} एपिसोड" if complete else "") + " हैं।"))
    stars = ", ".join(lead_cast(f, 6))
    add(stars, (f"Who is in the cast of {title}?", f"The cast includes {stars}."), (f"{title} में कौन-कौन से कलाकार हैं?", f"कलाकारों में {stars} शामिल हैं।"))
    otts = ", ".join(o["platform"] for o in f["ott"])
    add(otts, (f"Where can I watch {title} in India?", f"{title} is available on {otts} in India."),
        (f"{title} भारत में कहाँ देख सकते हैं?", f"{title} भारत में {otts} पर उपलब्ध है।"))
    genres = ", ".join(f.get("genre_labels") or f["genres"])
    add(genres, (f"What genre is {title}?", f"{title} is a {label} in these genres: {genres}."),
        (f"{title} किस जॉनर की {label} है?", f"{title} का जॉनर: {genres}।"))
    return out


AI_PROMPT = """Write the page text for the __KIND__ "__TITLE__" for an Indian entertainment site. Language: __LANGUAGE__.
Use ONLY these facts. Never add cast, dates, numbers, plot points, reviews or awards that are not in them.
FACTS:
__FACTS__
Return JSON {"description": "Markdown, 150-350 words, short paragraphs: what it is about (no spoilers), cast, seasons, where to watch. Skip topics without facts."}
__INSTRUCTIONS__"""


async def ai_description(client: httpx.AsyncClient, f: dict, title: str, kind: str, language: str, instructions: str, notes: list[str]) -> str:
    if not cel.OPENAI_API_KEY:
        notes.append("CHECK OPENAI_API_KEY is not set: the description was not written by AI")
        return ""
    facts = {k: f.get(k) for k in ("releaseDate", "country", "genres", "languages", "production_company", "runtime") if f.get(k)}
    facts |= {"plot": f.get("description"), "cast": lead_cast(f, 12), "platforms_india": [o["platform"] for o in f["ott"]],
              "seasons": [{k: s.get(k) for k in ("season_number", "season_releaseDate", "season_episodes")} for s in f["seasons"]]}
    prompt = (AI_PROMPT.replace("__KIND__", KINDS[kind]).replace("__TITLE__", title)
              .replace("__LANGUAGE__", "Hindi (Devanagari script)" if language == "hi" else "English")
              .replace("__FACTS__", json.dumps(facts, ensure_ascii=False))
              .replace("__INSTRUCTIONS__", f"Editor instructions: {instructions}" if instructions else ""))
    try:
        out = await cel.openai_json(client, "You write for an entertainment site from given facts only. Return JSON only.", prompt)
        text = str((out or {}).get("description") or "").strip()
    except Exception as e:  # noqa: BLE001
        notes.append(f"CHECK description was not written by AI ({cel._err(e)})")
        return ""
    return "" if language == "hi" and not mv.DEVANAGARI.search(text) else text


TRANSLATE_PROMPT = """Translate each English text into natural Hindi (Devanagari script), as a Hindi entertainment site writes it.
Translate everything that is there and add nothing. Transliterate names of people, characters and places. Keep all numbers as digits.
Return JSON {"items": {"<number>": "<Hindi>"}} with every number.
TEXTS:
__TEXTS__"""


async def translate(client: httpx.AsyncClient, texts: list[str], notes: list[str]) -> dict[str, str]:
    """English -> Hindi for descriptions and episode names, in batches. A bad or missing translation is left out."""
    todo = list(dict.fromkeys(t for t in texts if t and not mv.DEVANAGARI.search(t)))
    if not todo:
        return {}
    if not cel.OPENAI_API_KEY:
        notes.append(f"CHECK OPENAI_API_KEY is not set: {len(todo)} Hindi texts that TMDB does not have were left empty")
        return {}
    batches: list[list[str]] = [[]]
    for t in todo:
        if batches[-1] and sum(map(len, batches[-1])) + len(t) > HINDI_BATCH_CHARS:
            batches.append([])
        batches[-1].append(t)
    gate, got, problems = asyncio.Semaphore(HINDI_PARALLEL), {}, []

    async def run(batch: list[str]) -> None:
        async with gate:
            try:
                out = await cel.openai_json(client, "You translate for an entertainment site. Return JSON only.",
                                            TRANSLATE_PROMPT.replace("__TEXTS__", json.dumps(dict(enumerate(batch)), ensure_ascii=False)))
                items = out.get("items") or {}
            except Exception as e:  # noqa: BLE001
                problems.append(cel._err(e))
                return
            for i, t in enumerate(batch):
                h = str(items.get(str(i)) or "").strip()
                if mv.DEVANAGARI.search(h) and len(h) <= 3 * len(t) + 40 and set(re.findall(r"\d+", t)) <= set(re.findall(r"\d+", h)):
                    got[t] = h

    await asyncio.gather(*(run(x) for x in batches[:HINDI_MAX_BATCHES]))
    if len(got) < len(todo):
        notes.append(f"CHECK {len(todo) - len(got)} of {len(todo)} Hindi texts were left empty (translation missing or wrong"
                     + (f"; {problems[0]}" if problems else "") + "): run again to fill them")
    return got


async def in_hindi(client: httpx.AsyncClient, f: dict, notes: list[str]) -> tuple[dict, str]:
    """The Hindi version of the facts. Long text with no Hindi form is emptied, so no English text gets onto the Hindi page."""
    h = copy.deepcopy(f)
    episodes = [e for s in h["seasons"] for e in s["episodes_list"]]
    slots = [(h, "description"), (h, "tagline"), *((s, "season_description") for s in h["seasons"]),
             *((e, "title") for e in episodes), *((e, "description") for e in episodes)]
    people = [p for s in h["seasons"] for k in ("cast", "crew") for p in s.get(k) or []]
    names = list(dict.fromkeys(t for p in people for t in (p["name"], p.get("character")) if t))
    awards = [a for s in h["seasons"] for a in s.get("awards") or []]
    winners = [n for a in awards for n in a["award_winnerName"].split(", ") if n != h["title"]]
    short = list(dict.fromkeys([*([] if h.get("title_hi") else [h["title"]]), *h["genres"], *names, *winners,
                                *(a[k] for a in awards for k in ("award_organization", "award_category"))]))
    chunks = [short[i:i + 80] for i in range(0, len(short), 80)]
    tr, *parts = await asyncio.gather(
        translate(client, [d.get(k) for d, k in slots if d.get(k) and not d.get(f"{k}_hi")], notes),
        *(to_hindi(c, notes, "names") for c in chunks))
    short_hi: dict[str, str] = {}
    for x in parts:
        short_hi.update(x)
    for d, k in slots:
        d[k] = d.get(f"{k}_hi") or tr.get(d.get(k) or "", "")
    for p in people:
        p["name_en"] = p["name"]                          # Strapi finds the "-hindi" profile by the English name
        p["name"] = short_hi.get(p["name"], p["name"])
        p["character"] = short_hi.get(p.get("character") or "", p.get("character"))
    h["cast"] = next((s["cast"] for s in h["seasons"] if s.get("cast")), [])
    h["genre_labels"] = [short_hi.get(g, g) for g in h["genres"]]
    h["reviews"] = []                                     # viewer reviews are in English
    title = h.get("title_hi") or short_hi.get(h["title"])
    if not title:
        title = h["title"]
        notes.append("CHECK no Hindi title found: the English title is used")
    elif not h.get("title_hi"):
        notes.append(f"CHECK the Hindi title \"{title}\" was written by AI (TMDB has none)")
    for a in awards:
        a["award_winnerName"] = ", ".join(title if n == h["title"] else short_hi.get(n, n) for n in a["award_winnerName"].split(", "))
        for k in ("award_organization", "award_category"):
            a[k] = short_hi.get(a[k], a[k])
    return h, title


# ---------------------------------------------------------------- pipeline

async def version(client: httpx.AsyncClient, f: dict, kind: str, language: str, instructions: str, write_text: bool) -> dict:
    """One Strapi entry, in one language."""
    notes: list[str] = []
    english = f["title"]
    f, title = await in_hindi(client, f, notes) if language == "hi" else (f, english)
    text = await ai_description(client, f, title, kind, language, instructions, notes) if write_text else ""
    fields = {
        "title": title, "title_en": english, "language": language, "description": text or f.get("description"),
        "metadescription": build_meta(f, title, kind, language), "faqs": build_faqs(f, title, kind, language),
        **{k: f.get(k) for k in ("releaseDate", "tagline", "country", "production_company", "runtime", "trailer_id",
                                 "age_rating", "rating", "total_votes")},
        "running_status": finished(f.get("status")), "season_count": len(f["seasons"]) or None, "where_to_watch": f["ott"],
    }
    if not fields["description"]:
        notes.append("MISSING description")
    return {"fields": fields, "tmdb_id": f.get("tmdb_id"), "imdb_id": f.get("imdb_id"),
            "media": {"poster_url": f.get("poster_url"), "backdrop_url": f.get("backdrop_url"), "gallery": f["gallery"]},
            "genres": f["genres"], "languages": f["languages"], "seasons": f["seasons"], "reviews": f["reviews"], "notes": notes}


async def write_series(name: str, kind: str, languages: list[str], instructions: str = "", write_text: bool = False) -> dict:
    """Researches the title ONCE and writes one version per language."""
    started, notes = time.monotonic(), []
    how, value, year = parse_series_ident(name)
    if how == "film":
        return {"ok": False, "error": "This is a TMDB film link. Use Movie Automation."}
    down: list[str] = []
    f = z = None
    async with httpx.AsyncClient(follow_redirects=True) as client:
        if not cel.TMDB_KEY:
            down.append("TMDB_API_KEY is not set")
        else:
            try:
                tv_id = await tmdb_id_of(client, how, value, year, notes)
                f = await tmdb_series(client, tv_id, "hi" in languages, notes) if tv_id else None
            except WrongTitle as e:
                return {"ok": False, "error": str(e)}
            except SourceDown as e:
                down.append(f"TMDB did not answer ({e})")
        try:
            if f or how != "tmdb":
                z = await tvmaze_series(client, how, value, year, f)
        except SourceDown as e:
            down.append(f"TVmaze did not answer ({e})")
        if not f and not z:
            return {"ok": False, "down": bool(down), "error": f"Not found: \"{name}\"." + (f" {'; '.join(down)}." if down else
                    " Check the ID (it must be the series, not an episode) or try \"Title (year)\".")}
        source = " + ".join(x["source"] for x in (f, z) if x)
        urls = [x["url"] for x in (f, z) if x and x.get("url")]
        notes += [f"CHECK {d}: {'not compared with a second source' if f else 'only TVmaze was used, so there are no images'}" for d in down]
        if f and not z and not down:
            notes.append("CHECK TVmaze does not list this title: facts come from TMDB alone")
        f = combine(f, z, notes)
        for k in ("ott", "gallery", "reviews"):
            f.setdefault(k, [])
        if not f["ott"] and (z or {}).get("channel_platform"):
            notes.append(f"CHECK India OTT not found; TVmaze lists {z['channel_platform']} as the original platform (not saved)")
        imdb, awards_url = await asyncio.gather(omdb_rating(client, f.get("imdb_id"), notes), wikipedia_awards(client, f, notes))
        if awards_url:
            urls.append(awards_url)
        f.update(imdb)
        if f.get("rating"):
            notes.append(f"Rating {f['rating']} is from {'IMDb (OMDb)' if imdb else 'TMDB'}")
        wanted = {"releaseDate": "release date", "trailer_id": "trailer", "age_rating": "Indian age rating", "ott": "OTT platform in India",
                  "rating": "rating", "poster_url": "poster", "backdrop_url": "backdrop", "genres": "genres", "seasons": "seasons"}
        missing = [label for k, label in wanted.items() if not f.get(k)]
        missing += [f"season {s['season_number']} {label}" for s in f["seasons"]
                    for label, k in (("cast", "cast"), ("episodes", "episodes_list")) if not s.get(k)]
        if missing:
            notes.append(f"MISSING (no source has it): {', '.join(missing)}")
        versions = await asyncio.gather(*(version(client, f, kind, lang, instructions, write_text) for lang in languages))
    return {"ok": True, "versions": versions, "notes": notes,
            "report": {"source": source + (" + OMDb" if imdb else "") + (" + Wikipedia" if awards_url else ""), "sources": urls, "seconds": round(time.monotonic() - started, 1)}}


@router.post("/series-writer")
async def series_writer(request: Request, x_ai_writer_secret: str = Header(default="")):
    if not cel.AI_WRITER_SECRET or x_ai_writer_secret != cel.AI_WRITER_SECRET:
        return JSONResponse({"ok": False, "error": "forbidden"}, status_code=403)
    body = await request.json()
    name, kind = _c(body.get("name"), 200), str(body.get("kind") or "web-series")
    if not name or kind not in KINDS:
        return JSONResponse({"ok": False, "error": "A title, IMDb ID or TMDB ID and a valid kind are required"}, status_code=400)
    try:
        result = await asyncio.wait_for(
            write_series(name, kind, [body["language"]] if body.get("language") in ("en", "hi") else ["en", "hi"],
                         str(body.get("instructions") or ""), body.get("write_text") is True), timeout=TOTAL_BUDGET_SECONDS)
    except asyncio.TimeoutError:
        return JSONResponse({"ok": False, "error": "timed out"}, status_code=504)
    except Exception as e:  # noqa: BLE001
        log.exception("[series] failed")
        return JSONResponse({"ok": False, "error": cel._err(e)}, status_code=502)
    if not result.get("ok"):
        return JSONResponse(result, status_code=503 if result.get("down") else 404)
    return result
