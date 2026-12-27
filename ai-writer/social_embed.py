"""One Instagram / X (Twitter) / YouTube embed for the AI article body - ONLY from an official account.

Rules (Dec 2026, editor's choice):
- at most ONE embed per article, placed as an HTML block right under the section heading it fits best;
- the post must come from an OFFICIAL account. Official handles come from:
    1. Strapi: verified social accounts of the celebrity profiles named in the keyword (sent as official_handles),
    2. Google's knowledge panel (a plain search for the person's name when the keyword search shows none),
    3. TMDB external_ids (instagram_id / twitter_id) of the tagged celebrity / movie (exact name match);
- the post URL must really appear in Google results (never made up, never from AI memory);
- X and YouTube posts are also checked with their public oEmbed (author must be the official account);
- the post text must match the topic words (names removed) and, for news, the post must be recent (max_age_days);
- IMAGES: only visuals of THIS news - the 16:9 thumbnail of an official YouTube video about it (never a general
  photo of the person, never a news-site photo);
- no official post -> a POPULAR page's post (paparazzi / fan pages allowed, editors' choice Dec 27): it must show
  enough likes / views / followers in Google's result (POPULAR_MIN_LIKES / _VIEWS / _FOLLOWERS), match the topic and
  be recent; the most popular one wins. Nothing popular enough -> no embed (the article is still written).
  Images stay official-only (a thumbnail copied as an image is not an embed).

The block travels to Strapi as a fenced ```embed code block; Strapi keeps it as a code block with
language 'embed' and writes it into Article.body as raw HTML.
"""
from __future__ import annotations

import html as htmllib
import json
import os
import re
from datetime import date, timedelta
from typing import Awaitable, Callable

import httpx

PLATFORMS = ("Instagram", "Twitter", "YouTube")
POST_RX = {
    "Instagram": re.compile(
        r"^https?://(?:www\.)?instagram\.com/(?:([A-Za-z0-9._]{1,30})/)?(p|reel|reels|tv)/([A-Za-z0-9_-]{5,40})", re.I),
    "Twitter": re.compile(
        r"^https?://(?:www\.|mobile\.)?(?:x|twitter)\.com/([A-Za-z0-9_]{1,15})/status(?:es)?/(\d{5,25})", re.I),
    "YouTube": re.compile(
        r"^https?://(?:www\.|m\.)?(?:youtube\.com/(?:watch\?(?:.*&)?v=|shorts/|live/)|youtu\.be/)()([A-Za-z0-9_-]{11})", re.I),
}
PROFILE_RX = {
    "Instagram": re.compile(r"^https?://(?:www\.)?instagram\.com/([A-Za-z0-9._]{1,30})/?(?:[?#].*)?$", re.I),
    "Twitter": re.compile(r"^https?://(?:www\.|mobile\.)?(?:x|twitter)\.com/([A-Za-z0-9_]{1,15})/?(?:[?#].*)?$", re.I),
    "YouTube": re.compile(r"^https?://(?:www\.|m\.)?youtube\.com/(@[A-Za-z0-9._-]{2,40}|channel/UC[A-Za-z0-9_-]{20,24}"
                          r"|c/[A-Za-z0-9._-]{2,60}|user/[A-Za-z0-9._-]{2,60})/?(?:[?#].*)?$", re.I),
}
NOT_HANDLES = {"p", "reel", "reels", "tv", "explore", "stories", "accounts", "home", "search", "i", "intent",
               "share", "hashtag", "login", "signup", "about", "privacy", "tos", "settings"}
STOP = {"the", "and", "for", "with", "from", "that", "this", "what", "which", "when", "where", "who", "how",
        "why", "are", "was", "were", "will", "new", "latest", "about", "news", "today", "2025", "2026", "2027",
        "instagram", "twitter", "youtube", "post", "video", "reel", "viral", "official", "his", "her", "their"}
WORDS = re.compile(r"[a-z0-9ऀ-ॿ]+")
SKIP_SECTIONS = re.compile(r"faq|frequently|quick overview|at a glance|final (word|thought|verdict)|conclusion|sawal", re.I)

SearchFn = Callable[[dict], Awaitable[dict]]
Handles = dict  # platform -> {handle: why it counts as official}


def empty() -> Handles:
    return {p: {} for p in PLATFORMS}


def _handle(platform: str, url: str) -> str | None:
    m = PROFILE_RX[platform].match(str(url or "").strip())
    if not m:
        return None
    h = m.group(1).lower()
    return None if h in NOT_HANDLES else h


def _walk_urls(obj, out: list) -> None:
    if isinstance(obj, dict):
        for v in obj.values():
            _walk_urls(v, out)
    elif isinstance(obj, list):
        for v in obj:
            _walk_urls(v, out)
    elif isinstance(obj, str) and obj.startswith("http"):
        out.append(obj)


def _kg(res) -> dict:
    return (res.get("knowledge_graph") or res.get("knowledgeGraph") or {}) if isinstance(res, dict) else {}


def knowledge_panel_handles(responses: list) -> Handles:
    """Official handles from Google's knowledge panel (SerpAPI knowledge_graph / Serper knowledgeGraph)."""
    found = empty()
    for res in responses:
        urls: list = []
        _walk_urls(_kg(res), urls)
        for url in urls:
            for platform in PLATFORMS:
                h = _handle(platform, url)
                if h:
                    found[platform].setdefault(h, "Google knowledge panel")
    return found


def strapi_handles(items: list) -> Handles:
    """official_handles sent by Strapi: verified social accounts of celebrity profiles named in the keyword."""
    found = empty()
    for it in items or []:
        if not isinstance(it, dict):
            continue
        platform = {"twitter": "Twitter", "x": "Twitter", "instagram": "Instagram", "youtube": "YouTube"}.get(
            str(it.get("platform") or "").strip().lower())
        if not platform:
            continue
        who = str(it.get("name") or "").strip()
        h = _handle(platform, str(it.get("url") or "")) if it.get("url") else None
        if not h and it.get("username"):
            u = str(it["username"]).strip().lstrip("@").lower()
            h = ("@" + u) if platform == "YouTube" and not u.startswith(("channel/", "c/", "user/")) else u
        if h and h not in NOT_HANDLES:
            found[platform].setdefault(h, f"EntertainIndia profile ({who})" if who else "EntertainIndia profile")
    return found


async def tmdb_handles(client: httpx.AsyncClient, names: list, tmdb_key: str,
                       base: str = "https://api.themoviedb.org/3") -> Handles:
    """instagram_id / twitter_id TMDB keeps for the tagged celebrities and movies (exact name match only)."""
    found = empty()
    if not tmdb_key:
        return found

    async def get(path: str, **params) -> dict:
        try:
            r = await client.get(f"{base}{path}", params={"api_key": tmdb_key, **params}, timeout=15)
            return r.json() if r.status_code == 200 else {}
        except Exception:  # noqa: BLE001
            return {}

    for name in [n for n in names if n][:3]:
        low = name.strip().lower()
        hit = None
        people = (await get("/search/person", query=name, include_adult="false")).get("results") or []
        exact = [p for p in people if str(p.get("name", "")).strip().lower() == low]
        if exact:
            hit = ("person", max(exact, key=lambda p: p.get("popularity") or 0)["id"])
        else:
            movies = (await get("/search/movie", query=name, include_adult="false")).get("results") or []
            exact = [m for m in movies if str(m.get("title", "")).strip().lower() == low]
            if exact:
                hit = ("movie", max(exact, key=lambda m: m.get("popularity") or 0)["id"])
        if not hit:
            continue
        ext = await get(f"/{hit[0]}/{hit[1]}/external_ids")
        for platform, key in (("Instagram", "instagram_id"), ("Twitter", "twitter_id")):
            h = str(ext.get(key) or "").strip().lstrip("@").lower()
            if h and h not in NOT_HANDLES:
                found[platform].setdefault(h, f"TMDB ({name})")
    return found


def merge_handles(*sets: Handles) -> Handles:
    out = empty()
    for s in sets:
        for platform, handles in (s or {}).items():
            for h, why in handles.items():
                out.setdefault(platform, {}).setdefault(h, why)
    return out


def _items(res: dict) -> list:
    if not isinstance(res, dict) or res.get("skipped"):
        return []
    return [r for key in ("organic_results", "top_stories", "news_results", "inline_videos", "video_results")
            for r in (res.get(key) or []) if isinstance(r, dict)]


def _terms(text: str) -> list:
    return list(dict.fromkeys(t for t in WORDS.findall(text.lower()) if len(t) >= 3 and t not in STOP))


def relevance(topic: str, text: str) -> float:
    """Share of the TOPIC words (names already removed by topic_words) found in the post's text."""
    terms = _terms(topic)
    if not terms:
        return 0.0
    flat = " ".join(WORDS.findall(text.lower()))
    return sum(1 for t in terms if t in flat) / len(terms)


def relevant(topic: str, text: str) -> bool:
    """At least 2 topic words in the post text (or every topic word when the topic has only one)."""
    terms = _terms(topic)
    flat = " ".join(WORDS.findall(text.lower()))
    return bool(terms) and sum(1 for t in terms if t in flat) >= min(2, len(terms))


def topic_words(keyword: str, h1: str, names: list) -> str:
    """The keyword minus the people / title names: an official post must match the topic, not just the name.
    A bare-name keyword ("Yung DSA") falls back to the article's H1 minus the name."""
    skip = {t for n in names for t in _terms(n)}
    for text in (keyword, h1):
        rest = [t for t in _terms(text) if t not in skip]
        if rest:
            return " ".join(rest)
    return ""


MONTHS = {m: i for i, m in enumerate(["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}


def age_days(text: str, today: date | None = None) -> int | None:
    """Age of a post from Google's date ("2 days ago", "Dec 23, 2026", "23 Dec 2026") or X's oEmbed date. None = unknown."""
    today = today or date.today()
    t = str(text or "").lower()
    m = re.search(r"(\d+)\s*(minute|min|hour|hr|day|week|month|year)s?\s+ago", t)
    if m:
        n, unit = int(m.group(1)), m.group(2)
        return {"minute": 0, "min": 0, "hour": 0, "hr": 0, "day": n, "week": 7 * n, "month": 30 * n, "year": 365 * n}[unit]
    for rx, order in ((r"\b([a-z]{3})[a-z]*\.? (\d{1,2}),? (20\d\d)", "mdy"), (r"\b(\d{1,2}) ([a-z]{3})[a-z]*,? (20\d\d)", "dmy")):
        m = re.search(rx, t)
        if m:
            mon, day = (m.group(1), m.group(2)) if order == "mdy" else (m.group(2), m.group(1))
            if mon[:3] in MONTHS:
                try:
                    return (today - date(int(m.group(3)), MONTHS[mon[:3]], int(day))).days
                except ValueError:
                    return None
    return None


def too_old(texts: list, max_age_days: int | None) -> bool:
    if not max_age_days:
        return False
    ages = [a for a in (age_days(x) for x in texts) if a is not None]
    return bool(ages) and min(ages) > max_age_days


def post_author(platform: str, url: str, item: dict) -> str | None:
    m = POST_RX[platform].match(url)
    if not m or platform == "YouTube":   # a YouTube channel is only known from YouTube's oEmbed
        return None
    if platform == "Twitter" or m.group(1):
        h = m.group(1).lower()
        return None if h in NOT_HANDLES else h
    # instagram.com/p/CODE has no handle: Google shows it as "Instagram · handle" or "(@handle)"
    for field in ("displayed_link", "source", "title", "snippet"):
        text = str(item.get(field) or "")
        mm = re.search(r"Instagram\s*[·•|-]\s*@?([A-Za-z0-9._]{1,30})", text) or re.search(r"\(@([A-Za-z0-9._]{1,30})\)", text)
        if mm:
            return mm.group(1).lower().rstrip(".")
    return None


def candidate_posts(responses: list, handles: Handles, topic: str) -> list:
    """Posts in the Google results that may be official: Instagram / X by handle, YouTube checked later by oEmbed."""
    out, seen = [], set()
    for res in responses:
        for item in _items(res):
            raw = str(item.get("link") or item.get("url") or "")
            for platform in PLATFORMS:
                url = raw if platform == "YouTube" else raw.split("?")[0]
                m = POST_RX[platform].match(url)
                if not m:
                    continue
                author = None
                if platform == "YouTube":
                    if not handles.get("YouTube"):
                        continue
                else:
                    author = post_author(platform, url, item)
                    if not author or author not in handles.get(platform, {}):
                        continue
                key = m.group(POST_RX[platform].groups)
                if key in seen:
                    continue
                seen.add(key)
                text = f"{item.get('title') or ''} {item.get('snippet') or ''}"
                out.append({"platform": platform, "url": url, "id": key, "handle": author, "date": str(item.get("date") or ""),
                            "why": handles[platform].get(author, "") if author else "",
                            "text": text.strip(), "score": relevance(topic, text)})
    order = {"Instagram": 0, "Twitter": 1, "YouTube": 2}
    return sorted(out, key=lambda p: (-p["score"], order[p["platform"]]))


async def oembed(client: httpx.AsyncClient, platform: str, url: str) -> dict | None:
    endpoint, params = {"Twitter": ("https://publish.twitter.com/oembed", {"dnt": "true", "omit_script": "true"}),
                        "YouTube": ("https://www.youtube.com/oembed", {"format": "json"})}[platform]
    try:
        r = await client.get(endpoint, params={"url": url, **params}, timeout=15)
        return r.json() if r.status_code == 200 else None
    except Exception:  # noqa: BLE001
        return None


def instagram_html(url: str) -> str:
    link = htmllib.escape(url.rstrip("/") + "/?utm_source=ig_embed&utm_campaign=loading", quote=True)
    return (
        f'<blockquote class="instagram-media" data-instgrm-captioned data-instgrm-permalink="{link}" '
        'data-instgrm-version="14" style="background:#FFF; border:0; border-radius:3px; '
        'box-shadow:0 0 1px 0 rgba(0,0,0,0.5),0 1px 10px 0 rgba(0,0,0,0.15); margin:1px; max-width:540px; '
        'min-width:326px; padding:0; width:99.375%; width:-webkit-calc(100% - 2px); width:calc(100% - 2px);">'
        f'<div style="padding:16px;"><a href="{link}" style="background:#FFFFFF; line-height:0; padding:0 0; '
        'text-align:center; text-decoration:none; width:100%;" target="_blank">View this post on Instagram</a>'
        '</div></blockquote>\n<script async src="//www.instagram.com/embed.js"></script>'
    )


def x_html(oembed_html: str) -> str:
    return oembed_html.strip() + '\n<script async src="https://platform.twitter.com/widgets.js" charset="utf-8"></script>'


def youtube_html(video_id: str, title: str) -> str:
    return (f'<iframe width="560" height="315" src="https://www.youtube.com/embed/{video_id}" '
            f'title="{htmllib.escape(title or "YouTube video", quote=True)}" frameborder="0" '
            'allow="accelerometer; autoplay; clipboard-write; encrypted-media; gyroscope; picture-in-picture; web-share" '
            'referrerpolicy="strict-origin-when-cross-origin" allowfullscreen></iframe>')


async def choose_embed(client: httpx.AsyncClient, responses: list, handles: Handles, topic: str,
                       max_age_days: int | None = None, skip: set | None = None) -> dict | None:
    for post in candidate_posts(responses, handles, topic):
        if post["id"] in (skip or set()) or too_old([post["date"], post["text"]], max_age_days):
            continue
        if post["platform"] == "Instagram":
            if relevant(topic, post["text"]):
                return {**post, "html": instagram_html(post["url"])}
            continue
        data = await oembed(client, post["platform"], post["url"])
        if not data:
            continue
        if post["platform"] == "Twitter":
            if not data.get("html"):
                continue
            author = _handle("Twitter", str(data.get("author_url") or ""))
            text = htmllib.unescape(re.sub(r"<[^>]+>", " ", str(data["html"]))).strip()
            if author != post["handle"] or not relevant(topic, post["text"] + " " + text) or too_old([text], max_age_days):
                continue
            return {**post, "text": text, "html": x_html(data["html"])}
        # YouTube: the channel from oEmbed must be an official channel
        author = _handle("YouTube", str(data.get("author_url") or ""))
        if not author or author not in handles.get("YouTube", {}):
            continue
        title = str(data.get("title") or "")
        if not relevant(topic, post["text"] + " " + title):
            continue
        return {**post, "handle": author, "why": handles["YouTube"][author], "text": title,
                "html": youtube_html(post["id"], title)}
    return None


def post_queries(handles: Handles, topic: str, limit: int = 2) -> list:
    """Searches that list an official account's posts about the topic (Instagram first, then X, then YouTube)."""
    out = []
    for platform in PLATFORMS:
        for h in list(handles.get(platform, {}))[:1]:
            if platform == "Instagram":
                out.append(f"{h} instagram {topic}")
            elif platform == "Twitter":
                out.append(f"site:x.com/{h} {topic}")
            else:
                out.append(f"{h.lstrip('@').split('/')[-1]} youtube {topic}")
    return out[:limit]


def insert_embed(markdown: str, block_html: str, text: str) -> str:
    """Put the ```embed block right under the H2 whose section fits the post best (first H2 if none fits)."""
    block = "```embed\n" + block_html.replace("```", "") + "\n```"
    lines = (markdown or "").split("\n")
    heads = [i for i, l in enumerate(lines) if l.startswith("## ") and not SKIP_SECTIONS.search(l)]
    if not heads:
        return (markdown.rstrip() + "\n\n" + block) if markdown.strip() else block
    post_terms = set(_terms(text))

    def score(i: int) -> int:
        end = next((j for j in range(i + 1, len(lines)) if lines[j].startswith("## ")), len(lines))
        return len(post_terms & set(_terms(" ".join(lines[i:min(end, i + 6)]))))

    best = max(heads, key=lambda i: (score(i), -i))
    return "\n".join(lines[:best + 1] + ["", block, ""] + lines[best + 1:])


async def news_images(client: httpx.AsyncClient, responses: list, handles: Handles, topic: str,
                      max_age_days: int | None, skip: set, limit: int = 2) -> list:
    """16:9 thumbnails of OFFICIAL YouTube videos about THIS news (channel checked by oEmbed, topic + date checked).
    The video already embedded is skipped. Nothing else ever becomes a body image."""
    out, used = [], set(skip)
    yt_only = {"Instagram": {}, "Twitter": {}, "YouTube": handles.get("YouTube", {})}
    while len(out) < limit:
        v = await choose_embed(client, responses, yt_only, topic, max_age_days, used)
        if not v:
            break
        used.add(v["id"])
        out.append({"kind": "youtube_thumbnail", "name": v["text"][:90] or "YouTube video",
                    "url": f"https://i.ytimg.com/vi/{v['id']}/maxresdefault.jpg", "video": v["url"],
                    "alt": v["text"][:120], "credit": f"Image: {v['text'][:90]} - YouTube / {v['handle']}",
                    "why": v["why"]})
    return out


# ---- popular pages (paparazzi / fan pages) when no official post exists ----
POPULAR_EMBEDS = os.getenv("POPULAR_EMBEDS", "true").lower() != "false"
MIN_LIKES = int(os.getenv("POPULAR_MIN_LIKES", "1000"))
MIN_VIEWS = int(os.getenv("POPULAR_MIN_VIEWS", "20000"))
MIN_FOLLOWERS = int(os.getenv("POPULAR_MIN_FOLLOWERS", "100000"))
COUNT_RX = re.compile(r"(\d+(?:[.,]\d+)?)\s*(k|m|b|lakh|lac|crore|million|billion)?\+?\s*"
                      r"(likes?|followers?|views?|subscribers?|reactions?)\b", re.I)
MULT = {"k": 1e3, "m": 1e6, "million": 1e6, "b": 1e9, "billion": 1e9, "lakh": 1e5, "lac": 1e5, "crore": 1e7}


def popularity(item: dict) -> dict:
    """Likes / views / followers shown in Google's result ("25K likes, 300 comments - viralbhayani on ...",
    "Instagram · 12M+ followers", "1.2M views"). Unknown = 0."""
    parts = []
    for k in ("displayed_link", "source", "snippet", "title", "extensions", "rich_snippet", "about_this_result"):
        v = item.get(k)
        parts.append(v if isinstance(v, str) else json.dumps(v, ensure_ascii=False) if v else "")
    out = {"likes": 0, "views": 0, "followers": 0}
    if isinstance(item.get("views"), (int, float)):
        out["views"] = int(item["views"])
    for m in COUNT_RX.finditer(" ".join(parts)):
        n = float(m.group(1).replace(",", "")) * MULT.get((m.group(2) or "").lower(), 1)
        kind = m.group(3).lower()
        key = "likes" if kind.startswith(("like", "reaction")) else "views" if kind.startswith("view") else "followers"
        out[key] = max(out[key], int(n))
    return out


def popular_enough(pop: dict) -> bool:
    return pop["likes"] >= MIN_LIKES or pop["views"] >= MIN_VIEWS or pop["followers"] >= MIN_FOLLOWERS


def _pop_text(pop: dict) -> str:
    def fmt(n):
        return f"{n / 1e6:.1f}M".replace(".0M", "M") if n >= 1e6 else f"{n / 1e3:.0f}K" if n >= 1e3 else str(n)
    return ", ".join(f"{fmt(v)} {k}" for k, v in pop.items() if v) or "popularity unknown"


def popular_posts(responses: list, topic: str) -> list:
    """Any account's Instagram / X / YouTube post in the Google results that is popular enough, most popular first."""
    out, seen = [], set()
    for res in responses:
        for item in _items(res):
            raw = str(item.get("link") or item.get("url") or "")
            for platform in PLATFORMS:
                url = raw if platform == "YouTube" else raw.split("?")[0]
                m = POST_RX[platform].match(url)
                if not m:
                    continue
                key = m.group(POST_RX[platform].groups)
                pop = popularity(item)
                if key in seen or not popular_enough(pop):
                    continue
                seen.add(key)
                text = f"{item.get('title') or ''} {item.get('snippet') or ''}"
                out.append({"platform": platform, "url": url, "id": key, "handle": post_author(platform, url, item),
                            "date": str(item.get("date") or ""), "text": text.strip(), "pop": pop,
                            "rank": pop["likes"] * 20 + pop["views"] + pop["followers"] // 100})
    return sorted(out, key=lambda p: -p["rank"])


async def choose_popular(client: httpx.AsyncClient, responses: list, topic: str, max_age_days: int | None) -> dict | None:
    for post in popular_posts(responses, topic):
        if too_old([post["date"], post["text"]], max_age_days):
            continue
        why = f"popular page, not an official account ({_pop_text(post['pop'])})"
        if post["platform"] == "Instagram":
            if relevant(topic, post["text"]):
                return {**post, "handle": post["handle"] or "unknown", "why": why, "html": instagram_html(post["url"])}
            continue
        data = await oembed(client, post["platform"], post["url"])
        if not data:
            continue          # deleted / private / not embeddable
        if post["platform"] == "Twitter":
            text = htmllib.unescape(re.sub(r"<[^>]+>", " ", str(data.get("html") or ""))).strip()
            if not data.get("html") or not relevant(topic, post["text"] + " " + text) or too_old([text], max_age_days):
                continue
            return {**post, "handle": _handle("Twitter", str(data.get("author_url") or "")) or post["handle"] or "unknown",
                    "why": why, "text": text, "html": x_html(data["html"])}
        title = str(data.get("title") or "")
        if not relevant(topic, post["text"] + " " + title):
            continue
        return {**post, "handle": _handle("YouTube", str(data.get("author_url") or "")) or str(data.get("author_name") or "unknown"),
                "why": why, "text": title, "html": youtube_html(post["id"], title)}
    return None


async def add_official_embed(client: httpx.AsyncClient, article: dict, responses: list, keyword: str,
                             tags: list, search: SearchFn | None, tmdb_key: str,
                             known: list | None = None, max_age_days: int | None = None) -> tuple:
    """Find one official post about THIS news and put it in article['content_markdown'].
    Returns (what was embedded or None, a short reason for the editor report, news images)."""
    responses = list(responses)
    names = list(tags) + [str(_kg(r).get("title") or "") for r in responses] + \
        [str(k.get("name") or "") for k in (known or []) if isinstance(k, dict)]
    handles = merge_handles(strapi_handles(known or []), knowledge_panel_handles(responses),
                            await tmdb_handles(client, tags, tmdb_key))
    if not any(handles.values()) and search and tags:
        # the keyword search showed no knowledge panel: search the main person / title by name
        extra = await search({"q": tags[0], "_purpose": "official accounts (knowledge panel)"})
        responses.append(extra)
        names.append(str(_kg(extra).get("title") or ""))
        handles = merge_handles(handles, knowledge_panel_handles([extra]))
    topic = topic_words(keyword, article.get("h1") or "", names)
    if not topic:
        return None, "the keyword has no topic words besides the names", []
    found = ", ".join(f"{p} {h if h.startswith('@') else '@' + h}" for p in PLATFORMS for h in handles.get(p, {}))
    chosen = None
    if any(handles.values()):
        chosen = await choose_embed(client, responses, handles, topic, max_age_days)
        if not chosen and search:
            for q in post_queries(handles, topic):
                extra = await search({"q": q, "_purpose": "official social post"})
                responses.append(extra)
                chosen = await choose_embed(client, [extra], handles, topic, max_age_days)
                if chosen:
                    break
    images = await news_images(client, responses, handles, topic, max_age_days, {chosen["id"]} if chosen else set()) \
        if any(handles.values()) else []
    why_official = (f"official accounts {found}: no recent post about this news" if found
                    else "no official account found (EntertainIndia profiles, Google knowledge panel, TMDB)")
    if not chosen and POPULAR_EMBEDS:
        # no official post: the most popular paparazzi / fan page post about this news
        chosen = await choose_popular(client, responses, topic, max_age_days)
        if not chosen and search:
            for q in (f"{keyword} instagram", f"{keyword} video"):
                extra = await search({"q": q, "_purpose": "popular social post"})
                responses.append(extra)
                chosen = await choose_popular(client, [extra], topic, max_age_days)
                if chosen:
                    break
        if not chosen:
            return None, (f"{why_official}; no popular post (>= {MIN_LIKES} likes / {MIN_VIEWS} views / "
                          f"{MIN_FOLLOWERS} followers) about this news either"), images
    if not chosen:
        return None, why_official, images
    article["content_markdown"] = insert_embed(article.get("content_markdown") or "", chosen["html"], chosen["text"])
    return {k: chosen[k] for k in ("platform", "url", "handle", "why")}, why_official if "popular" in chosen["why"] else f"official accounts {found}", images
