"""Meta descriptions that earn the click (celebrity + movie + song pages), English and Hindi.

Every AI meta description is checked: starts with the name / title, 120-158 characters, at least 3 words people search
for (age, wife, movies, net worth / cast, release date, box office, OTT ...) and no filler. If it fails, a meta
description is built from VERIFIED facts only: several versions from richest to simplest, the first one that fits wins.
"""
from __future__ import annotations

import re
from datetime import date
from typing import Any

MIN_LEN, MAX_LEN = 120, 158

CELEB_INTENTS = {
    "en": ("biography", "age", "wife", "husband", "spouse", "family", "children", "movies", "films", "net worth",
           "height", "award", "career", "education", "birthday"),
    "hi": ("जीवनी", "उम्र", "पत्नी", "पति", "परिवार", "बच्चे", "फिल्में", "फिल्मों", "नेटवर्थ", "हाइट", "लंबाई",
           "अवॉर्ड", "पुरस्कार", "करियर", "शिक्षा", "जन्मदिन"),
}
MOVIE_INTENTS = {
    "en": ("cast", "release date", "box office", "collection", "rating", "review", "ott", "where to watch",
           "trailer", "story", "plot", "budget", "songs", "streaming"),
    "hi": ("कास्ट", "स्टारकास्ट", "रिलीज", "रिलीज़", "बॉक्स ऑफिस", "कलेक्शन", "रेटिंग", "रिव्यू", "ओटीटी", "कहां देखें",
           "ट्रेलर", "कहानी", "बजट", "गाने"),
}
SONG_INTENTS = {
    "en": ("song", "singer", "sung by", "music", "composer", "lyrics", "lyricist", "video", "release date", "released",
           "film", "movie", "album"),
    "hi": ("गाना", "गाने", "सिंगर", "गायक", "गायिका", "संगीत", "म्यूजिक", "गीतकार", "बोल", "वीडियो", "रिलीज", "रिलीज़",
           "फिल्म", "एल्बम"),
}
FILLER = ("discover", "explore", "learn about", "find out", "everything you need", "dive into", "unveil", "jaaniye",
          "जानिए सब कुछ", "click here", "must read", "!!", "you won't believe")

MONTHS_EN = ("January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
             "November", "December")
MONTHS_HI = ("जनवरी", "फरवरी", "मार्च", "अप्रैल", "मई", "जून", "जुलाई", "अगस्त", "सितंबर", "अक्टूबर", "नवंबर", "दिसंबर")


def tidy(text: Any) -> str:
    t = re.sub(r"[#*_`\[\]\"“”]", "", str(text or ""))
    return re.sub(r"\s+", " ", t).strip()


def _norm(text: Any) -> str:
    return re.sub(r"[^a-z0-9\u0900-\u097f]", "", str(text or "").lower())


def check(text: Any, name: str, intents: dict, language: str) -> list[str]:
    """Problems with a meta description (empty list = good)."""
    t = tidy(text)
    problems = []
    if not t:
        return ["empty"]
    if not _norm(t).startswith(_norm(name)[:20]):
        problems.append("does not start with the name")
    if not MIN_LEN <= len(t) <= MAX_LEN:
        problems.append(f"{len(t)} characters (want {MIN_LEN}-{MAX_LEN})")
    words = intents["hi" if language == "hi" else "en"] + (intents["en"] if language == "hi" else ())
    found = {w for w in words if w in t.lower()}
    if len(found) < 3:
        problems.append(f"only {len(found)} search words")
    if any(f in t.lower() for f in FILLER):
        problems.append("filler words")
    return problems


def pick(variants: list[str]) -> str:
    """First version that fits 120-158 characters; else the longest one under 158."""
    vs = [tidy(v) for v in variants if v]
    for v in vs:
        if MIN_LEN <= len(v) <= MAX_LEN:
            return v
    short = [v for v in vs if len(v) <= MAX_LEN]
    return max(short, key=len) if short else (vs[-1][:MAX_LEN - 1].rsplit(" ", 1)[0] + "." if vs else "")


def nice_date(iso: Any, language: str = "en") -> str:
    m = re.fullmatch(r"(\d{4})-(\d{2})-(\d{2})", str(iso or ""))
    if not m:
        return str(iso or "")
    y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
    return f"{d} {(MONTHS_HI if language == 'hi' else MONTHS_EN)[mo - 1]} {y}"


def _join(items: list[str], language: str) -> str:
    items = [i for i in items if i]
    if len(items) < 2:
        return "".join(items)
    return ", ".join(items[:-1]) + (" और " if language == "hi" else " and ") + items[-1]


# ---------------------------------------------------------------- celebrity

def celebrity_meta(name: str, f: dict, today: date | None = None) -> str:
    today = today or date.today()
    hi = f.get("language") == "hi"
    fam, pl = f.get("familyDetails") or {}, f.get("personalLife") or {}
    age = None
    born = str(f.get("Birthdate") or "")
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", born) and not f.get("deathDate"):
        y, m_, d = map(int, born.split("-"))
        age = today.year - y - ((today.month, today.day) < (m_, d))
    spouse = re.sub(r"\s*\(.*?\)", "", tidy(fam.get("spouse"))).split(",")[0].strip()
    female = str(f.get("gender") or "").lower() == "female"
    kids = [k.strip() for k in re.sub(r"\(.*?\)", "", tidy(fam.get("children"))).split(",") if k.strip()]
    films = [tidy(t.get("title")) for t in (f.get("carrerTimeline") or []) if t.get("title")]
    films = films[-2:]
    award = next((tidy(a.get("name")) for a in f.get("awards") or [] if a.get("won") and a.get("name")), "")
    worth = tidy(pl.get("netWorth"))
    worth = worth if re.search(r"\d", worth) else ""

    if hi:
        p_age = f"उम्र {age} साल" if age else ""
        p_sp = f"{'पति' if female else 'पत्नी'} {spouse}" if spouse else ""
        p_kids = f"{len(kids)} बच्चे" if kids else ""
        p_films = f"{_join(films, 'hi')} जैसी फिल्में" if films else ""
        p_award = f"{award} विजेता" if award else ""
        p_worth = f"नेटवर्थ {worth}" if worth else "नेटवर्थ"
        head, tails = f"{name} की जीवनी", ("परिवार और ताज़ा फिल्में।", "परिवार और करियर।", "करियर।")
    else:
        p_age = f"age {age}" if age else ""
        p_sp = f"{'husband' if female else 'wife'} {spouse}" if spouse else ""
        p_kids = f"{len(kids)} {'child' if len(kids) == 1 else 'children'}" if kids else ""
        p_films = f"{_join(films, 'en')} films" if films else ""
        p_award = f"{award} winner" if award else ""
        p_worth = f"net worth {worth}" if worth else "net worth"
        head, tails = f"{name} biography", ("family and latest movies.", "family and career.", "career.")
    orders = [
        [p_age, p_sp, p_kids, p_films, p_award, p_worth],
        [p_age, p_sp, p_films, p_award, p_worth],
        [p_age, p_sp, p_films, p_worth],
        [p_age, p_sp, p_films],
        [p_age, p_films],
        [p_age, p_sp],
    ]
    variants = []
    for tail in tails:                 # keep "family and latest movies" (search words); drop details first
        for parts in orders:
            parts = [p for p in parts if p]
            variants.append(f"{head}: {', '.join(parts + [tail[:-1]])}{tail[-1]}" if parts else f"{head}: {tail}")
    return pick(variants)


# ---------------------------------------------------------------- movie

GENRE_HI = {"action": "एक्शन", "drama": "ड्रामा", "thriller": "थ्रिलर", "comedy": "कॉमेडी", "romance": "रोमांटिक",
            "horror": "हॉरर", "crime": "क्राइम", "adventure": "एडवेंचर", "fantasy": "फैंटेसी", "history": "ऐतिहासिक",
            "mystery": "मिस्ट्री", "family": "फैमिली", "animation": "एनिमेशन", "biography": "बायोपिक", "war": "वॉर",
            "science fiction": "साइंस फिक्शन", "music": "म्यूजिकल", "musical": "म्यूजिकल", "sport": "स्पोर्ट्स",
            "documentary": "डॉक्यूमेंट्री", "epic": "महाकाव्य"}


def _a(word: str) -> str:
    return "an" if word[:1].lower() in "aeiou" else "a"


def movie_meta(f: dict, title: str, language: str = "en") -> str:
    hi = language == "hi"
    year = str(f.get("releaseDate") or "")[:4]
    cast = [tidy(p.get("actor_name")) for p in (f.get("cast") or [])[:3] if p.get("actor_name")]
    director = next((tidy(p.get("name")) for p in f.get("crew") or [] if p.get("role") == "Director"), "")
    genre = tidy((f.get("genres") or [""])[0]).lower()
    if hi:
        genre = genre if re.search(r"[\u0900-\u097F]", genre) else GENRE_HI.get(genre, "")
    ott = next((w.get("platform") for w in f.get("where_to_watch") or [] if w.get("platform") not in (None, "Theaters")), "")
    box = tidy((f.get("boxOffice") or {}).get("worldwideCollection"))
    rating = tidy(f.get("imdb_rating"))
    variants = []
    if f.get("releaseType") == "upcoming":
        when = nice_date(f.get("releaseDate"), language)
        for leads in (cast[:3], cast[:2], cast[:1], []):
            for with_dir in (True, False):
                if hi:
                    who = f"{_join(leads, 'hi')} स्टारर" if leads else ""
                    by = f"{director} की" if with_dir and director else ""
                    film = " ".join(x for x in (who, by, f"{genre} फिल्म" if genre else "फिल्म") if x)
                    variants.append(f"{title} रिलीज़ डेट, कास्ट, ट्रेलर और कहानी: {film}" + (f" {when} को रिलीज़ होगी।" if when else " की पूरी जानकारी।"))
                else:
                    who = f"{_join(leads, 'en')} star in" if leads else "Get"
                    by = f"{director}'s" if with_dir and director else "the"
                    film = f"{who} {by} {genre + ' ' if genre else ''}film".replace("Get the", "All about the")
                    variants.append(f"{title} release date, cast, trailer and story: {film}" + (f", releasing {when}." if when else "."))
        return pick(variants)
    head = f"{title} ({year})" if year else title
    for leads in (cast[:2], cast[:1], []):
        for with_dir in (True, False):
            for with_num in (True, False):
                if hi:
                    who = f"{_join(leads, 'hi')} की" if leads else ""
                    by = f"{director} निर्देशित" if with_dir and director else ""
                    bits = ["कास्ट", "कहानी"] + (["बॉक्स ऑफिस कलेक्शन" + (f" {box}" if with_num else "")] if box else []) \
                        + ([f"IMDb रेटिंग {rating}" if with_num else "IMDb रेटिंग"] if rating else [])
                    film = " ".join(x for x in (who, by, f"{genre} फिल्म" if genre else "फिल्म") if x)
                    variants.append(f"{head}: {film} की {', '.join(bits)}" + (f" और {ott} पर कहां देखें।" if ott else " और रिव्यू।"))
                else:
                    who = f"{_join(leads, 'en')} in" if leads else ""
                    kind = f"{genre} film" if genre else "film"
                    by = f"{director}'s" if with_dir and director else (_a(kind) if leads else "")
                    film = " ".join(x for x in (who, by, kind) if x)
                    bits = ["cast", "story"] + ([f"box office collection{' ' + box if with_num else ''}"] if box else []) \
                        + ([f"IMDb rating {rating}" if with_num else "IMDb rating"] if rating else [])
                    variants.append(f"{head}: {film} - {', '.join(bits)}" + (f" and where to watch on {ott}." if ott else " and review."))
    return pick(variants)


# ---------------------------------------------------------------- song

def song_meta(f: dict, language: str = "en") -> str:
    hi = language == "hi"
    title, album = tidy(f.get("title")), tidy(f.get("album"))
    album = "" if _norm(album) == _norm(title) else album
    singers, composers, writers = ([tidy(n) for n in f.get(k) or []][:2] for k in ("singers", "composers", "lyricists"))
    when = nice_date(f.get("releaseDate"), language)
    variants = []
    for n in (2, 1):
        for with_writer in (True, False):
            for with_date in (True, False):
                if hi:
                    bits = [f"सिंगर {_join(singers[:n], 'hi')}" if singers else "", f"संगीत {_join(composers[:n], 'hi')}" if composers else "",
                            f"गीतकार {_join(writers[:n], 'hi')}" if with_writer and writers else "",
                            f"रिलीज़ {when}" if with_date and when else ""]
                    head = f"{title} गाना" + (f" ({album})" if album else "")
                    tails = (" जानें गाने का मतलब, वीडियो और पूरी जानकारी।", " वीडियो और पूरी जानकारी।", "")
                    stop = "।"
                else:
                    bits = [f"sung by {_join(singers[:n], 'en')}" if singers else "", f"music by {_join(composers[:n], 'en')}" if composers else "",
                            f"lyrics by {_join(writers[:n], 'en')}" if with_writer and writers else "",
                            f"released {when}" if with_date and when else ""]
                    head = f"{title} song" + (f" from {album}" if album else "")
                    tails = (" Know the song's meaning, singer, music video and full credits.", " Watch the video and see full credits.", "")
                    stop = "."
                bits = [b for b in bits if b]
                line = f"{head}: {', '.join(bits)}{stop}" if bits else f"{head}{stop}"
                variants += [line + t for t in tails]
    return pick(variants)


# ---------------------------------------------------------------- choose

def choose(ai_text: Any, name: str, built: str, intents: dict, language: str, notes: list[str] | None = None) -> str:
    """The AI line when it passes the check, else the fact-built one (if that is better)."""
    ai = tidy(ai_text)
    problems = check(ai, name, intents, language)
    if not problems:
        return ai
    if built and len(check(built, name, intents, language)) < len(problems):
        if notes is not None and ai:
            notes.append(f"Meta description rebuilt from verified facts (AI line: {'; '.join(problems)})")
        return built
    return ai or built
