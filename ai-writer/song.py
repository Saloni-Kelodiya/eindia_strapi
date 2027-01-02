"""Song automation: POST /song-writer

Same approach as movie.py, for the Song content type:
  1. Apple's iTunes Search API (free, no key, India store): exact title, album, duration, release date, genre, cover art.
     Its artist line mixes composer, singers and lyricist ("Pritam, Arijit Singh & Amitabh Bhattacharya"), so it is
     never used to decide who SANG the song.
  2. Wikipedia: the song's own article (only if it has a song / single infobox), else the album / film page. The
     "Track listing" template gives singer, composer, lyricist and length per song.
  3. YouTube: a link the editor typed or one Google returned, checked with YouTube oEmbed. Only a video whose title
     has the song name AND whose channel is a music label / the artist is used.
  4. At most 4 web searches (Serper/SerpAPI): credits, video, then the Spotify / JioSaavn / Gaana pages still missing.
  5. AI (cheapest OpenAI nano) pass 1 fills ONLY gaps from those sources, and every name must really appear in them;
     pass 2 writes the body and meta description from the collected facts. No lyrics are ever quoted (copyright).

One research run gives an English AND a Hindi page (two Song entries) unless one language is asked for.
Returns data for the Song schema; Strapi (src/api/song/services/ai-song.ts) saves it as a DRAFT.
"""
from __future__ import annotations

import asyncio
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
import movie_awards as ma
import seo_meta
from hindi import DEVANAGARI, to_hindi
from movie import norm

log = logging.getLogger("song")
router = APIRouter()

MAX_SEARCHES = 4                # same limit as celebrity.py: credits, video, then the streaming links still missing
PAGES_TO_READ = 3
PAGE_CHARS = 6000
WIKI_CHARS = 14000
MAX_PEOPLE = 8
MIN_BODY_CHARS = 120            # Song.body has minLength 120
TOTAL_BUDGET_SECONDS = 420
ITUNES = "https://itunes.apple.com/search"
WIKI_API = "https://en.wikipedia.org/w/api.php"

# Another recording of the song: skipped unless the editor typed that word.
VERSION_WORDS = re.compile(r"\b(remix|lo-?fi|cover|karaoke|instrumental|reprise|unplugged|slowed|reverb|mashup|"
                           r"tribute|ringtone|8d|sped up|dj|acoustic|live|jhankar)\b", re.I)
LABELS = ("tseries", "zeemusic", "sonymusic", "saregama", "tips", "yrf", "erosnow", "speedrecords", "venus",
          "timesmusic", "adityamusic", "lahari", "thinkmusic", "suntv", "muzik247", "desimusicfactory", "whitehill",
          "jjustmusic", "warnermusic", "universalmusic", "vevo", "geetmp3", "junglee", "mangomusic", "anandaudio",
          "shemaroo", "ultrabollywood", "panoramamusic", "playdmf", "vyrl", "wavemusic")
YOUTUBE_ID = re.compile(r"(?:youtube\.com/(?:watch\?(?:[^\s#]*&)?v=|shorts/|live/|embed/)|youtu\.be/)([A-Za-z0-9_-]{11})", re.I)
# Genres are moods / styles on the site (a filter on the music pages), not iTunes' "Bollywood" or "Regional Indian".
DEFAULT_GENRES = ("Romantic", "Dance", "Party Hits", "Pop", "Sad", "Hip Hop", "Devotional Pop")
# iTunes genre or song language -> the site's category, which is part of the song page's address (/bollywood/music/...).
CATEGORY = {"bollywood": "Bollywood", "tollywood": "Tollywood", "telugu": "Tollywood", "bhojpuri": "Bhojiwood", "english": "Hollywood"}
STREAMING = {"Spotify": re.compile(r"^https?://open\.spotify\.com/(?:intl-\w+/)?track/\w+", re.I),
             "Jiosaavn": re.compile(r"^https?://(?:www\.)?jiosaavn\.com/song/([^/?#]+)/[^/?#]+", re.I),
             "Gaana": re.compile(r"^https?://(?:www\.)?gaana\.com/song/([^/?#]+)", re.I),
             "Apple Music": re.compile(r"^https?://music\.apple\.com/[a-z]{2}/(?:song/[^?#]+|album/[^?#]+\?i=\d+)", re.I)}
SITES = {"Jiosaavn": "jiosaavn.com/song", "Spotify": "open.spotify.com/track", "Gaana": "gaana.com/song"}

SYSTEM = ("You extract music facts for an Indian entertainment site. Use ONLY the sources given in the message. "
          "Never use your own memory. If a value is not written in the sources, leave it empty. Return JSON only.")

FACTS_PROMPT = """Song: __TITLE____ALBUM__. Today: __TODAY__.
Known facts (already verified, do NOT change them):
__KNOWN__

Fill ONLY these missing items, from the sources below: __MISSING__

Return JSON with exactly these keys (empty string / empty list when the sources do not state it):
{
 "album": "film or album name", "releaseDate": "YYYY-MM-DD", "duration": "m:ss",
 "singers": ["people who SING this song"], "composers": ["music by"], "lyricists": ["lyrics by"],
 "label": "music label", "languages": ["Hindi"]
}
Rules:
- The sources may list many songs: use only the row / sentence about "__TITLE__".
- The "credited artists" line mixes composer, lyricist and singers: it does not tell you who sings.
- An actor who appears in the video is NOT a singer unless a source says they sang it.
- Names exactly as the source spells them.

SOURCES:
__SOURCES__"""

CONTENT_PROMPT = """Write the song page text for "__TITLE__" for EntertainIndia (Indian entertainment news).
Language: __LANGUAGE__. Use ONLY the facts below. Never invent people, dates, numbers, chart positions or awards.
If a fact is missing, leave that topic out (do not write "unknown").
NEVER quote, translate or paraphrase line by line the song's lyrics: describe the theme in your own words instead.

FACTS:
__FACTS__

SOURCE TEXT (for background only; it may also describe other songs, ignore those):
__SOURCES__

Return JSON:
{
 "body": "70-130 words (shorter when there are few facts; never pad), in the style of the site's other song pages: one flowing paragraph, or two short ones separated by a blank line. NO headings, lists, bold, links or tables. The first sentence starts with the song title and says what kind of song it is and which film / album it is from. Then, in natural sentences, who sings it, who composed it and who wrote the lyrics, and its mood or theme. Mention the release date or the video only if it reads naturally. Write for a music fan: no duration, no video title, no channel handle, no remarks about sources, credits lists or missing information.",
 "metadescription": "130-155 characters, written to win the click on Google. Start with the song title; name the singer, film / album, composer, lyricist and release date you have. No quotes, emoji, hashtags, clickbait or Discover / Explore.",
 "genres": ["1 or 2 that clearly fit the song's mood or style, ONLY from this list: __GENRES__. Empty list when unsure."]
}
__INSTRUCTIONS__"""


# ---------------------------------------------------------------- helpers

def _c(value: Any, limit: int | None = None) -> str:
    return cel._clean(value, limit)


def youtube_id(value: Any) -> str | None:
    m = YOUTUBE_ID.search(str(value or ""))
    return m.group(1) if m else None


def parse_song_ident(value: Any) -> tuple[str, str, str | None]:
    """'Kesariya - Brahmastra' / 'Kesariya (Brahmastra)' / 'Kesariya | Arijit Singh' -> (title, hint, None);
    a YouTube link -> ('', '', video id)."""
    v = _c(value, 200)
    vid = youtube_id(v)
    if vid:
        return "", "", vid
    m = re.fullmatch(r"(.+?)\s*[\(\[](.+?)[\)\]]", v) or re.fullmatch(r"(.+?)\s+[-–—|]\s+(.+)", v) \
        or re.fullmatch(r"(.+?)\s*\|\s*(.+)", v)
    if m:
        return m.group(1).strip(), m.group(2).strip(), None
    return v, "", None


def clean_title(raw: Any) -> tuple[str, str]:
    """iTunes 'Kesariya (From "Brahmastra")' -> ('Kesariya', 'Brahmastra')."""
    t = _c(raw, 200)
    m = re.search(r"[\(\[]\s*from\s+[\"“'‘]?(.+?)[\"”'’]?\s*[\)\]]", t, re.I)
    album = m.group(1).strip() if m else ""
    t = re.sub(r"\s*[\(\[]\s*(from|feat\.?|ft\.?|with)\b.*?[\)\]]", "", t, flags=re.I).strip()
    return t, album


def clean_album(raw: Any) -> str:
    t = _c(raw, 200)
    inner = clean_title(t)[1]
    if inner:
        return inner
    t = re.sub(r"\s+-\s+(single|ep)$", "", t, flags=re.I)
    return re.sub(r"\s*[\(\[][^\(\)\[\]]*(soundtrack|ost)[^\(\)\[\]]*[\)\]]", "", t, flags=re.I).strip()


def mmss(ms: Any) -> str | None:
    try:
        s = round(int(ms) / 1000)
    except (TypeError, ValueError):
        return None
    return f"{s // 60}:{s % 60:02d}" if s > 0 else None


def valid_duration(value: Any) -> str | None:
    m = re.fullmatch(r"0?(\d{1,2}):([0-5]\d)", _c(value))
    return f"{int(m.group(1))}:{m.group(2)}" if m else None


def split_names(value: Any) -> list[str]:
    """Wikitext or plain credit line -> names. '[[Pritam]], [[A (singer)|Arijit Singh]] & X' -> [Pritam, Arijit Singh, X]."""
    t = ma._strip_wikitext(str(value or ""))
    t = re.sub(r"\[\[(?:[^\[\]|]*\|)?([^\[\]|]*)\]\]", r"\1", t)
    t = re.sub(r"<br\s*/?>|\n|\{\{\s*(?:hlist|flatlist|plainlist|ubl|unbulleted list|nowrap)\s*\||\}\}", ",", t, flags=re.I)
    t = re.sub(r"<[^>]+>|'{2,}|\([^)]*\)", "", t)
    out: list[str] = []
    for part in re.split(r",|;|\||\*|•|&|\band\b|\bfeat\.?(?=\s)|\bft\.?(?=\s)", t):
        name = _c(part, 100).strip(" .:-–")
        if len(name) > 1 and "{" not in name and "=" not in name and norm(name) not in {norm(x) for x in out}:
            out.append(name)
    return out[:MAX_PEOPLE]


# ---------------------------------------------------------------- iTunes

def pick_track(results: list[dict], title: str, hint: str, notes: list[str]) -> dict | None:
    """The original recording with exactly this title; the hint (film, album or artist) must match when given."""
    typed_version = VERSION_WORDS.search(f"{title} {hint}")
    exact = []
    for r in results:
        name, album = clean_title(r.get("trackName"))
        if norm(name) != norm(title):
            continue
        if not typed_version and VERSION_WORDS.search(f"{r.get('trackName')} {r.get('collectionName')}"):
            continue
        exact.append({**r, "_title": name, "_album": album or clean_album(r.get("collectionName"))})
    if hint:
        h = norm(hint)
        exact = [r for r in exact if h and any(h in norm(r.get(k)) for k in ("trackName", "collectionName", "artistName"))]
    if not exact:
        return None
    best = exact[0]                                     # iTunes order = relevance
    mine = {norm(n) for n in split_names(best.get("artistName"))}
    others = {}
    for r in exact[1:]:
        if not mine & {norm(n) for n in split_names(r.get("artistName"))}:
            others[norm(r["_album"])] = f"{r['_album']} by {_c(r.get('artistName'), 60)}"
    if others and not hint:
        notes.append(f"CHECK other songs have this title ({'; '.join(list(others.values())[:3])}); used the one from "
                     f"\"{best['_album']}\". Add the film or singer, e.g. \"{title} - {next(iter(others.values())).split(' by ')[0]}\", if wrong.")
    # The same recording is often sold on several albums: its earliest date is the real release date.
    same = [r for r in exact if norm(r["_album"]) == norm(best["_album"]) and r.get("releaseDate")
            and mine & {norm(n) for n in split_names(r.get("artistName"))}]
    if same:
        best = {**best, "releaseDate": min(str(r["releaseDate"]) for r in same)}
    return best


async def get_retry(client: httpx.AsyncClient, url: str, waits: tuple = (4, 12), **kw: Any) -> httpx.Response:
    """GET that waits and retries when the free API says "too many requests" (iTunes answers 403, Wikipedia 429)."""
    for wait in (*waits, None):
        r = await client.get(url, **kw)
        if r.status_code not in (403, 429, 503) or wait is None:
            return r
        await asyncio.sleep(wait)
    raise AssertionError


async def itunes_song(client: httpx.AsyncClient, title: str, hint: str, notes: list[str]) -> dict:
    try:
        r = await get_retry(client, ITUNES, params={"term": f"{title} {hint}".strip(), "country": "IN", "media": "music",
                                             "entity": "song", "limit": 50}, timeout=20)
        if r.status_code != 200:
            raise RuntimeError("too many requests, try again in a minute" if r.status_code in (403, 429) else f"HTTP {r.status_code}")
        results = json.loads(r.text).get("results") or []
    except Exception as e:  # noqa: BLE001
        notes.append(f"CHECK iTunes not reachable ({cel._err(e)}): album, duration, date and cover come from other sources")
        return {}
    t = pick_track(results, title, hint, notes)
    if not t:
        return {}
    genre = _c(t.get("primaryGenreName"), 60)
    art = str(t.get("artworkUrl100") or "")
    return {
        "title": t["_title"], "album": t["_album"], "duration": mmss(t.get("trackTimeMillis")),
        "releaseDate": cel._iso_date(str(t.get("releaseDate") or "")[:10]),
        "store_genre": genre,
        "credited": split_names(t.get("artistName")),
        "cover_url": re.sub(r"/\d+x\d+bb\.", "/1200x1200bb.", art) if art else None,
        "url": t.get("trackViewUrl"),
    }


# ---------------------------------------------------------------- Wikipedia

def template_params(text: str, name: str) -> list[dict[str, str]]:
    """Top-level parameters of every {{name ...}} template (nested templates and links are kept inside values)."""
    out = []
    for m in re.finditer(r"\{\{\s*" + name + r"\b", text, re.I):
        depth, i, parts, last = 0, m.start(), [], m.start()
        while i < len(text):
            two = text[i:i + 2]
            if two in ("{{", "[["):
                depth += 1
                i += 2
            elif two in ("}}", "]]"):
                depth -= 1
                if depth == 0:
                    parts.append(text[last:i])
                    break
                i += 2
            else:
                if text[i] == "|" and depth == 1:
                    parts.append(text[last:i])
                    last = i + 1
                i += 1
        params = {}
        for p in parts[1:]:
            k, eq, v = p.partition("=")
            if eq:
                params[k.strip().lower()] = v.strip()
        out.append(params)
    return out


def track_credits(wikitext: str, title: str) -> dict:
    """Singer / composer / lyricist / length of one song from the {{Track listing}} templates of a page."""
    for t in template_params(wikitext, "track ?listing"):
        for key, value in t.items():
            m = re.fullmatch(r"title(\d+)", key)
            shown = re.sub(r"\[\[(?:[^\[\]|]*\|)?([^\[\]|]*)\]\]", r"\1", ma._strip_wikitext(value))
            if not m or norm(shown.strip("\"' ")) != norm(title):
                continue
            n = m.group(1)
            extra_is_singer = re.search(r"sing|vocal|artist|perform", t.get("extra_column", ""), re.I)
            return {
                "singers": split_names(t.get(f"extra{n}")) if extra_is_singer else [],
                "composers": split_names(t.get(f"music{n}") or t.get("all_music")),
                "lyricists": split_names(t.get(f"lyrics{n}") or t.get("all_lyrics")),
                "duration": valid_duration(t.get(f"length{n}")),
            }
    return {}


async def _wiki(client: httpx.AsyncClient, **params: Any) -> dict:
    r = await get_retry(client, WIKI_API, params={"format": "json", "formatversion": 2, **params},
                        headers=ma.WIKI_HEADERS, timeout=20)
    if r.status_code != 200:
        raise RuntimeError(f"HTTP {r.status_code}")
    return r.json()


async def _page(client: httpx.AsyncClient, page: str, kind: str) -> dict:
    parsed = await _wiki(client, action="parse", page=page, prop="wikitext", redirects=1)
    wikitext = (parsed.get("parse") or {}).get("wikitext") or ""
    if not wikitext:
        return {}
    data = await _wiki(client, action="query", prop="extracts", explaintext=1, titles=page, redirects=1)
    pg = next(iter((data.get("query") or {}).get("pages") or []), {}) or {}
    return {"kind": kind, "title": page, "url": "https://en.wikipedia.org/wiki/" + page.replace(" ", "_"),
            "wikitext": wikitext, "text": _c(pg.get("extract"), 60000)}


async def _find(client: httpx.AsyncClient, query: str, title: str, reject: str = r"$^") -> list[str]:
    data = await _wiki(client, action="query", list="search", srsearch=query, srlimit=6)
    hits = [h.get("title", "") for h in (data.get("query") or {}).get("search", [])]
    return [t for t in hits if norm(re.sub(r"\s*\(.*\)$", "", t)) == norm(title) and not re.search(reject, t, re.I)][:3]


async def wiki_song(client: httpx.AsyncClient, title: str, album: str, people: list[str]) -> list[dict]:
    """The song's own article and / or the album (film) page that lists it. A page must be about THIS song."""
    pages: list[dict] = []
    known = [norm(x) for x in [album, *people] if len(norm(x)) > 3]
    for t in await _find(client, f"{title} {album} song", title, r"\((?!.*(song|single)).*\)"):
        pg = await _page(client, t, "song")
        # Same title, other song: the article must name the album or one of the credited artists.
        if pg and re.search(r"\{\{\s*infobox (song|single)", pg["wikitext"], re.I) \
                and (not known or any(k in norm(pg["wikitext"]) for k in known)):
            pages.append(pg)
            break
    if album and norm(album) != norm(title) or not pages:
        for t in await _find(client, f"{album or title} soundtrack film", album or title, r"\(.*(song|series|novel).*\)"):
            pg = await _page(client, t, "album")
            if pg and track_credits(pg["wikitext"], title):
                pages.append(pg)
                break
    return pages


def wiki_facts(pages: list[dict], title: str) -> dict:
    out: dict = {}
    for pg in pages:
        got = track_credits(pg["wikitext"], title)
        if pg["kind"] == "song":
            box = next(iter(template_params(pg["wikitext"], "infobox (?:song|single)")), {})
            # "artist" mixes composer and singers on Indian song pages, so it is not read as the singer.
            composers = split_names(box.get("composer"))
            got = {**got, "composers": composers or got.get("composers"),
                   "lyricists": split_names(box.get("lyricist")) or got.get("lyricists"),
                   "label": next(iter(split_names(box.get("label"))), "")}
        elif not got.get("composers"):
            # Soundtrack page: the album's artist is the composer (only when it is one name, so it is surely this song's).
            box = next(iter(template_params(pg["wikitext"], "infobox album")), {})
            artist = split_names(box.get("artist"))
            if "soundtrack" in box.get("type", "").lower() and len(artist) == 1 and norm(artist[0]) != "variousartists":
                got = {**got, "composers": artist}
        for k, v in got.items():
            if v and not out.get(k):
                out[k] = v
    return out


def around(text: str, title: str, limit: int = WIKI_CHARS) -> str:
    """Long film page: the introduction plus the paragraphs around the song's name."""
    if len(text) <= limit:
        return text
    parts, used = [text[:3000]], 3000
    for m in re.finditer(re.escape(title), text[3000:], re.I):
        if used >= limit:
            break
        a = 3000 + m.start()
        parts.append(text[max(3000, a - 500):a + 900])
        used += 1400
    return "\n...\n".join(parts)[:limit]


# ---------------------------------------------------------------- YouTube

async def youtube_video(client: httpx.AsyncClient, vid: str) -> dict:
    """Title and channel from YouTube's public oEmbed ({} when the video is private or gone)."""
    try:
        r = await client.get("https://www.youtube.com/oembed", timeout=15,
                             params={"url": f"https://www.youtube.com/watch?v={vid}", "format": "json"})
        d = r.json() if r.status_code == 200 else {}
    except Exception:  # noqa: BLE001
        return {}
    return {"id": vid, "title": _c(d.get("title"), 300), "channel": _c(d.get("author_name"), 200)} if d.get("title") else {}


def official_channel(channel: str, people: list[str]) -> bool:
    c = norm(channel)
    return bool(c) and (any(x in c for x in LABELS) or any(len(norm(p)) > 3 and norm(p) in c for p in people))


def video_titles(video_title: str) -> list[tuple[str, str]]:
    """(song, film) guesses from a video title, best first: 'Kesariya - Brahmastra | Ranbir' -> ('Kesariya', 'Brahmastra')..."""
    bits = [b.strip() for b in re.split(r"[|:]|\s[-–—]\s|[\(\[\)\]]", video_title) if b.strip()]
    bits = [b for b in bits if not re.fullmatch(r"(official|full|lyrical|lyric|audio|video|song|music|\W)+", b, re.I)] or [video_title]
    first = bits[0]
    short = re.sub(r"\s+(full|official|lyrical|lyric|video|audio|song)\b.*$", "", first, flags=re.I)
    film = bits[1] if len(bits) > 1 else ""
    guesses = [(short, film), (first, film), (film, first), (short, ""), (first, "")]
    return list(dict.fromkeys(g for g in guesses if g[0]))


async def pick_video(client: httpx.AsyncClient, hits: list[dict], title: str, people: list[str]) -> dict:
    ids = list(dict.fromkeys(filter(None, (youtube_id(h.get("url")) for h in hits))))[:5]
    videos = [v for v in await asyncio.gather(*(youtube_video(client, i) for i in ids)) if v]
    videos = [v for v in videos if norm(title) in norm(v["title"]) and not VERSION_WORDS.search(v["title"])
              and official_channel(v["channel"], people)]
    # The full video beats the lyrical one, and both beat a teaser.
    rank = lambda v: 2 if re.search(r"teaser|promo|making", v["title"], re.I) else int(bool(re.search(r"lyric|audio", v["title"], re.I)))  # noqa: E731
    return min(videos, key=rank) if videos else {}


def is_song_page(platform: str, link: re.Match, hit_title: str, title: str) -> bool:
    """The result must be this very song, not a longer title or another version ("Kesariya Rang", "Kesariya Remix")."""
    if VERSION_WORDS.search(hit_title) and not VERSION_WORDS.search(title):
        return False
    if platform in ("Jiosaavn", "Gaana"):                 # .../song/kesariya, .../song/ranjha-from-shershaah, .../song/kesariya-42
        rest = norm(link.group(1)).removeprefix(norm(title))
        return norm(link.group(1)).startswith(norm(title)) and (not rest or rest.isdigit() or rest.startswith("from"))
    head = re.split(r"\s[-–—|]\s", hit_title)[0]          # "Kesariya (From "Brahmastra") - song and lyrics by Pritam | Spotify"
    return norm(clean_title(head)[0]) == norm(title)


def streaming_links(hits: list[dict], title: str, where: str, people: list[str]) -> dict[str, str]:
    """Spotify / JioSaavn / Gaana / Apple Music pages of this song from the search results (one each)."""
    out: dict[str, str] = {}
    keys = [norm(x) for x in [where, *people] if len(norm(x)) > 2]
    for h in hits:
        # Same title, other song: the film or one of the artists must be named.
        if keys and not any(k in norm(f"{h.get('title')} {h.get('snippet')} {h.get('url')}") for k in keys):
            continue
        for name, rx in STREAMING.items():
            m = rx.match(str(h.get("url") or ""))
            if m and is_song_page(name, m, str(h.get("title") or ""), title):
                out.setdefault(name, m.group(0))
    return out


async def thumbnail_for(client: httpx.AsyncClient, vid: str | None) -> str | None:
    if not vid:
        return None
    url = f"https://i.ytimg.com/vi/{vid}/maxresdefault.jpg"      # 1280x720; missing on some old videos
    try:
        r = await client.get(url, timeout=15)
        return url if r.status_code == 200 else None
    except Exception:  # noqa: BLE001
        return None


# ---------------------------------------------------------------- AI gaps + text

def missing_items(f: dict) -> list[str]:
    return [k for k in ("album", "releaseDate", "duration", "singers", "composers", "lyricists", "label", "languages")
            if not f.get(k)]


def apply_ai_facts(f: dict, ai: dict, source_text: str, notes: list[str]) -> dict:
    """Fills gaps only. A name the sources do not contain is dropped (the AI made it up)."""
    out, hay, dropped = dict(f), norm(source_text), []

    def known(value: Any, limit: int = 100) -> str:
        v = _c(value, limit) if isinstance(value, str) else ""
        if v and norm(v) not in hay:
            dropped.append(v)
            return ""
        return v

    for k in ("singers", "composers", "lyricists", "languages"):
        if not out.get(k):
            out[k] = [x for x in (known(v) for v in (ai.get(k) or []) if v) if x][:MAX_PEOPLE]
    for k in ("album", "label"):
        if not out.get(k):
            out[k] = known(ai.get(k))
    if not out.get("releaseDate"):
        out["releaseDate"] = cel._iso_date(ai.get("releaseDate"))
        if out["releaseDate"]:
            notes.append(f"CHECK release date {out['releaseDate']} was read from web pages by AI")
    if not out.get("duration") and valid_duration(ai.get("duration")) and _c(ai.get("duration")) in source_text:
        out["duration"] = valid_duration(ai.get("duration"))
    if dropped:
        notes.append(f"Dropped (not written in any source): {', '.join(dropped[:6])}")
    return out


def brief(f: dict) -> str:
    keep = {"song": f.get("title"), "film / album": f.get("album"), "singers": f.get("singers"),
            "music composers": f.get("composers"), "lyricists": f.get("lyricists"),
            "credited artists (roles not stated)": None if f.get("singers") else f.get("credited"),
            "release date": f.get("releaseDate"),
            "music label": "T-Series" if norm(f.get("label")).startswith("supercassettes") else f.get("label"),
            "language": f.get("languages"), "genre": f.get("genres"),
            "official video": f"on YouTube, channel {f['video']['channel']}" if f.get("video") else None}
    return json.dumps({k: v for k, v in keep.items() if v}, ensure_ascii=False)


# Text about the sources instead of the song: "(विषयसूची के अनुसार)", "according to the credits", "not mentioned in the facts".
SOURCE_TALK = re.compile(r"विषय\s?-?सूची|(?:स्रोत|स्रोतों|क्रेडिट|क्रेडिट्स|तथ्यों) के अनुसार|दिए गए (?:तथ्य|स्रोत)|(?:तथ्यों|स्रोतों|स्रोत) में"
                         r"|table of contents|(?:according to|as per|based on|mentioned in|listed in|stated in) (?:the )?(?:\w+ )?"
                         r"(?:sources?|facts|credits|contents?|track ?list(?:ing)?)\b|(?:provided|given|available) (?:facts|sources?|information)", re.I)
WORD = r"\w\u0900-\u0963\u0966-\u097F"            # \w does not cover Hindi vowel signs


def house_body(raw: Any, title: str, album: str, language: str) -> str:
    """The body in the format of the live song pages, whatever Markdown the AI returned: plain paragraphs, no
    headings (the page has its own), the song and the film / album in bold at their first mention."""
    paragraphs = []
    for block in re.split(r"\n\s*\n", str(raw or "").replace("\r", "")):
        lines = []
        for line in block.split("\n"):
            line = line.strip()
            if re.match(r"#{1,6}(\s|$)", line) or re.fullmatch(r"(\*\*|__)[^*_]+(\*\*|__):?|[-*_=]{3,}", line):
                continue                                # heading, a bold line used as one, or a rule
            line = re.sub(r"^(?:[-*•>]|\d+[.)])\s+", "", line)
            line = re.sub(r"!?\[([^\]]*)\]\([^)]*\)", r"\1", line)
            lines.append(re.sub(r"\*+|`+|__", "", line))
        text = re.sub(r"\s*\([^()]*\)", lambda m: "" if SOURCE_TALK.search(m.group()) else m.group(), " ".join(lines))
        kept = [x for x in re.split(r"(?<=[.!?।])\s+", text) if not SOURCE_TALK.search(x)
                # an English sentence on the Hindi page
                and not (language == "hi" and not re.search(r"[\u0900-\u097F]", x) and len(re.findall(r"[A-Za-z]{2,}", x)) > 3)]
        if text := _c(" ".join(kept)):
            paragraphs.append(text)
    body = "\n\n".join(paragraphs)
    for name in sorted({title, album} - {"", None}, key=len, reverse=True):
        for m in re.finditer(rf"(?<![{WORD}]){re.escape(name)}(?![{WORD}])", body, re.I):
            if body[:m.start()].count("**") % 2 == 0:   # not inside a longer name that is already bold
                body = f"{body[:m.start()]}**{m.group()}**{body[m.end():]}"
                break
    return body


async def write_page(client: httpx.AsyncClient, f: dict, sources: list[dict], language: str, instructions: str,
                     allowed: list[str]) -> dict:
    """The page in one language, from facts that are the same for both: names, body, meta description, genre."""
    notes: list[str] = []
    # Hindi page: Hindi title and names; English stays for the slug and the profile lookup.
    hi: dict[str, str] = {}
    if language == "hi":
        hi = await to_hindi([f["title"], f["album"], *f["singers"], *f["composers"], *f["lyricists"], *f["credited"]], notes, "names")
    tr = lambda t: hi.get(t, t)  # noqa: E731
    shown = {**f, "title": tr(f["title"]), "album": tr(f["album"]),
             **{k: [tr(n) for n in f[k]] for k in ("singers", "composers", "lyricists", "credited")}}
    content: dict = {}
    if cel.OPENAI_API_KEY:
        prompt = (CONTENT_PROMPT.replace("__TITLE__", shown["title"])
                  .replace("__LANGUAGE__", "Hindi (every sentence in Hindi, Devanagari script, names too)" if language == "hi" else "English")
                  .replace("__GENRES__", ", ".join(allowed))
                  .replace("__FACTS__", brief(shown))
                  .replace("__SOURCES__", "\n\n".join(s["text"][:7000] for s in sources[:3]) or "(none)")
                  .replace("__INSTRUCTIONS__", f"Editor instructions: {instructions}" if instructions else ""))
        try:
            got = await cel.openai_json(client, SYSTEM, prompt)
            content = got if isinstance(got, dict) else {}
        except Exception as e:  # noqa: BLE001
            notes.append(f"CHECK body not written: AI failed ({cel._err(e)})")
    raw_body = str(content.get("body") or "").strip()
    body = ""
    if raw_body and not in_language(raw_body, language):
        notes.append(f"CHECK body was not written in {'Hindi' if language == 'hi' else 'English'} and was left empty: run the song again")
    elif raw_body:
        body = house_body(raw_body, shown["title"], shown["album"], language)
        if len(body) < MIN_BODY_CHARS:
            notes.append("CHECK body was too short (under 120 characters) and was left empty: run the song again")
            body = ""
    raw_meta = _c(content.get("metadescription"))
    meta = seo_meta.choose(raw_meta if in_language(raw_meta, language) else "", shown["title"],
                           seo_meta.song_meta(shown, language), seo_meta.SONG_INTENTS, language, notes)
    picked = {norm(g) for g in content.get("genres") or [] if isinstance(g, str)}
    return {"language": language, "tr": tr, "title": shown["title"], "album": shown["album"], "body": body, "meta": meta,
            "genres": [g for g in allowed if norm(g) in picked][:2], "notes": notes}


def in_language(text: str, language: str) -> bool:
    """Hindi text is mostly Devanagari letters, English text mostly is not."""
    hindi, latin = len(re.findall(r"[\u0900-\u097F]", text)), len(re.findall(r"[A-Za-z]", text))
    return hindi > latin if language == "hi" else latin >= hindi


async def write_song(name: str, language: str, instructions: str = "", genres: list[str] | None = None) -> dict:
    """One language."""
    got = await write_songs(name, [language], instructions, genres)
    return got["versions"][0] if got["ok"] else got


async def write_songs(name: str, languages: list[str], instructions: str = "", genres: list[str] | None = None) -> dict:
    """Researches the song ONCE and writes one page per language: {"ok": True, "versions": [...]}."""
    started = time.monotonic()
    notes: list[str] = []
    cel.PROBLEMS.clear()
    report: dict = {"searches": 0, "sources": [], "source": None}
    title, hint, vid = parse_song_ident(name)
    video: dict = {}

    async with httpx.AsyncClient(follow_redirects=True) as client:
        if vid:                                                     # the editor chose this video: use it as given
            video = await youtube_video(client, vid)
            if not video:
                return {"ok": False, "error": "YouTube did not return this video (private, removed or wrong link). Type the song name instead."}
            tries = video_titles(video["title"])
            title = tries[0][0]

        # 1) iTunes
        it: dict = {}
        for t, h in tries if vid else [(title, hint)]:
            it = await itunes_song(client, t, h, notes)
            if it or any("iTunes not reachable" in n for n in notes):
                break
        f: dict = {"title": it.get("title") or title, "album": it.get("album") or "", "singers": [], "composers": [],
                   "lyricists": [], "label": "", "languages": [], "genres": [], "releaseDate": None, "duration": None,
                   "credited": [], **{k: v for k, v in it.items() if v}}
        if it.get("url"):
            report["sources"].append(it["url"])
            report["source"] = "iTunes"

        # 2) Wikipedia
        pages: list[dict] = []
        try:
            pages = await wiki_song(client, f["title"], f["album"] or hint, f["credited"])
        except Exception as e:  # noqa: BLE001
            notes.append(f"CHECK Wikipedia not reachable ({cel._err(e)})")
        for k, v in wiki_facts(pages, f["title"]).items():
            if v and not f.get(k):
                f[k] = v
        if not f["album"] and any(p["kind"] == "album" for p in pages):
            f["album"] = re.sub(r"\s*\(.*\)$", "", next(p["title"] for p in pages if p["kind"] == "album"))
        report["source"] = report["source"] or ("Wikipedia" if pages else None)
        sources = [{"url": p["url"], "text": around(p["text"], f["title"])} for p in pages]

        # 3) web search: credits, then the official video
        def people() -> list[str]:
            return [*f["credited"], *f["singers"], *f["composers"]]

        hits: list[dict] = []
        where = f["album"] or hint
        if not (f["singers"] and f["composers"] and f["lyricists"]) or not report["source"]:
            hits += await cel.search(client, _c(f"{f['title']} {where} song singer music composer lyricist label"))
            report["searches"] += 1
        if not video:
            video = await pick_video(client, hits, f["title"], people())
        if report["searches"] < MAX_SEARCHES:
            more = await cel.search(client, _c(f"{f['title']} {where} song youtube spotify jiosaavn gaana"))
            report["searches"] += 1
            hits += more
            video = video or await pick_video(client, more, f["title"], people())
        links = {"Apple Music": it["url"].split("&uo=")[0]} if it.get("url") else {}
        links = {**streaming_links(hits, f["title"], where, people()), **links}
        # One search over the missing music sites together, then one site at a time while searches are left.
        missing_sites = [n for n in SITES if n not in links]
        for names in [missing_sites] + [[n] for n in missing_sites if len(missing_sites) > 1]:
            names = [n for n in names if n not in links]
            if not names or report["searches"] >= MAX_SEARCHES:
                continue
            found = await cel.search(client, _c(f"{f['title']} {where} " + " OR ".join(f"site:{SITES[n]}" for n in names)))
            report["searches"] += 1
            links = {**streaming_links(found, f["title"], where, people()), **links}
        # Only pages about this song (title in the search result) are read.
        urls = list(dict.fromkeys(h["url"] for h in hits if h.get("url") and not cel._is_blocked(h["url"])
                                  and "wikipedia.org" not in h["url"]
                                  and norm(f["title"]) in norm(f"{h.get('title')} {h.get('snippet')}")))
        texts = await asyncio.gather(*(cel.read_page(client, u, PAGE_CHARS) for u in urls[:PAGES_TO_READ + 2]))
        web = [{"url": u, "text": t} for u, t in zip(urls, texts) if t and norm(f["title"]) in norm(t)]
        sources += web[:PAGES_TO_READ]
        if video:
            f["video"] = video
        if not report["source"]:
            if not sources and not video:
                down = [n.removeprefix("CHECK ").split("): ")[0] for n in notes if "not reachable" in n]
                why = f" ({'; '.join([*down, *cel.PROBLEMS][:3])})" if down or cel.PROBLEMS else ""
                return {"ok": False, "error": f"Song not found: \"{name}\"{why}. Try \"Title - Film\", \"Title - Singer\" or its YouTube link."}
            report["source"] = "Web" if sources else "YouTube"

        # 4) AI pass 1: gaps only, from the sources
        miss = missing_items(f)
        facts_text = "\n\n".join(filter(None, [
            f"[iTunes] credited artists (roles not stated): {', '.join(f['credited'])}" if f["credited"] else "",
            f"[YouTube] {video['title']} (channel: {video['channel']})" if video else "",
            *(f"[{s['url']}]\n{s['text']}" for s in sources)]))
        if not cel.OPENAI_API_KEY:
            notes.append("CHECK OPENAI_API_KEY is not set: gaps were not filled and no body was written")
        elif miss and facts_text:
            prompt = (FACTS_PROMPT.replace("__TITLE__", f["title"]).replace("__ALBUM__", f" ({f['album']})" if f["album"] else "")
                      .replace("__TODAY__", date.today().isoformat()).replace("__KNOWN__", brief(f))
                      .replace("__MISSING__", ", ".join(miss)).replace("__SOURCES__", facts_text))
            try:
                ai = await cel.openai_json(client, SYSTEM, prompt)
                f = apply_ai_facts(f, ai if isinstance(ai, dict) else {}, facts_text, notes)
            except Exception as e:  # noqa: BLE001
                notes.append(f"CHECK AI facts pass failed ({cel._err(e)}): only iTunes / Wikipedia values were used")

        # 5) the page in each language: one research run, so the facts are the same in all of them
        allowed = [_c(g, 60) for g in genres or [] if _c(g)] or list(DEFAULT_GENRES)
        written = await asyncio.gather(*(write_page(client, f, sources, lang, instructions, allowed) for lang in languages))
        f["genres"] = next((w["genres"] for w in written if w["genres"]), [])
        thumb = await thumbnail_for(client, video.get("id"))

    # song_singer = who sings; song_artists = the other people behind the song (composer, then lyricist).
    singer_keys = {norm(n) for n in f["singers"]}
    artists = list(dict.fromkeys([*f["composers"], *f["lyricists"]]))
    if not artists and not f["singers"]:
        artists = f["credited"]
        if artists:
            notes.append("CHECK singer unknown: the credited artists were saved under song_artists, move the singer to song_singer")
    elif not artists:
        artists = [n for n in f["credited"] if norm(n) not in singer_keys]
    for k, label in (("singers", "singer"), ("composers", "music composer"), ("lyricists", "lyricist"),
                     ("releaseDate", "release date"), ("duration", "duration"), ("languages", "song language"), ("genres", "genre")):
        if not f.get(k):
            notes.append(f"MISSING {label}: not found in iTunes / Wikipedia / web pages")
    if not video:
        notes.append("MISSING YouTube link: no video from a music label or the artist was found")
    notes += [f"CHECK {p}" for p in cel.PROBLEMS]
    category = next((CATEGORY[k] for k in (str(x).lower() for x in [f.get("store_genre"), *f["languages"][:1]]) if k in CATEGORY), None)
    platforms = [{"name": "YouTube", "url": f"https://www.youtube.com/watch?v={video['id']}"}] if video else []
    platforms += [{"name": n, "url": links[n]} for n in ("Spotify", "Apple Music", "Jiosaavn", "Gaana") if n in links]
    lost = [n for n in ("Spotify", "Apple Music", "Jiosaavn", "Gaana") if n not in links]
    if lost:
        notes.append(f"MISSING links: {', '.join(lost)} (this song's page was not found there)")
    report["sources"] += [s["url"] for s in sources]
    report["seconds"] = round(time.monotonic() - started, 1)
    def version(w: dict) -> dict:
        rows = lambda names: [{"name": w["tr"](n), "name_en": n} for n in names]  # noqa: E731
        return {
            "ok": True,
            "fields": {
                "title": w["title"], "title_en": f["title"],       # title_en: slug and lookups only
                "album": w["album"] or None, "releaseDate": f.get("releaseDate"),
                "duration": (f.get("duration") or "").replace(":", ".") or None,      # the site shows 4.28, not 4:28
                "body": w["body"] or None, "metadescription": w["meta"] or None, "language": w["language"],
            },
            "album_en": f["album"] or None,
            "platforms": platforms, "category": category,
            # The 16:9 video thumbnail first (the field is a thumbnail), else the square cover art.
            "thumbnail_url": thumb or f.get("cover_url"),
            "singers": rows(f["singers"]), "artists": rows(artists[:MAX_PEOPLE]),
            "genres": f["genres"], "languages": f["languages"],
            "notes": [*notes, *w["notes"]], "report": report,
        }

    return {"ok": True, "versions": [version(w) for w in written]}


@router.post("/song-writer")
async def song_writer(request: Request, x_ai_writer_secret: str = Header(default="")):
    if not cel.AI_WRITER_SECRET or x_ai_writer_secret != cel.AI_WRITER_SECRET:
        return JSONResponse({"ok": False, "error": "forbidden"}, status_code=403)
    body = await request.json()
    name = _c(body.get("name") or body.get("title"), 200)
    if not name:
        return JSONResponse({"ok": False, "error": "song title or YouTube link is required"}, status_code=400)
    # Default: English and Hindi from one research run. "en" or "hi" alone writes only that one.
    asked = str(body.get("language") or "").lower()
    languages = ["hi"] if asked in ("hi", "hindi") else ["en"] if asked in ("en", "english") else ["en", "hi"]
    try:
        genres = body.get("genres") if isinstance(body.get("genres"), list) else None
        result = await asyncio.wait_for(write_songs(name, languages, str(body.get("instructions") or ""), genres),
                                        timeout=TOTAL_BUDGET_SECONDS)
    except asyncio.TimeoutError:
        return JSONResponse({"ok": False, "error": "timed out"}, status_code=504)
    except Exception as e:  # noqa: BLE001
        log.exception("[song] failed")
        return JSONResponse({"ok": False, "error": str(e)[:300]}, status_code=502)
    return result if result.get("ok") else JSONResponse(result, status_code=404)
