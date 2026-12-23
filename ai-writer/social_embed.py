"""One Instagram / X (Twitter) embed for the AI article body - ONLY from an official account.

Rules (Dec 2026, editor's choice):
- at most ONE embed per article, placed as an HTML block right under the section heading it fits best;
- the post must come from an OFFICIAL handle: the handles Google's knowledge panel lists for the topic,
  or the instagram_id / twitter_id TMDB keeps for the celebrity / movie the article is tagged with;
- the post URL must really appear in this run's Google results (never made up, never from AI memory);
- X posts are also checked with X's public oEmbed (author must be the official handle);
- no official post found -> no embed (the article is still written).

The block travels to Strapi as a fenced ```embed code block; Strapi keeps it as a code block with
language 'embed' and writes it into Article.body as raw HTML.
"""
from __future__ import annotations

import html as htmllib
import re
from typing import Awaitable, Callable

import httpx

POST_RX = {
    "Instagram": re.compile(
        r"^https?://(?:www\.)?instagram\.com/(?:([A-Za-z0-9._]{1,30})/)?(p|reel|reels|tv)/([A-Za-z0-9_-]{5,40})", re.I),
    "Twitter": re.compile(
        r"^https?://(?:www\.|mobile\.)?(?:x|twitter)\.com/([A-Za-z0-9_]{1,15})/status(?:es)?/(\d{5,25})", re.I),
}
PROFILE_RX = {
    "Instagram": re.compile(r"^https?://(?:www\.)?instagram\.com/([A-Za-z0-9._]{1,30})/?(?:[?#].*)?$", re.I),
    "Twitter": re.compile(r"^https?://(?:www\.|mobile\.)?(?:x|twitter)\.com/([A-Za-z0-9_]{1,15})/?(?:[?#].*)?$", re.I),
}
NOT_HANDLES = {"p", "reel", "reels", "tv", "explore", "stories", "accounts", "home", "search", "i", "intent",
               "share", "hashtag", "login", "signup", "about", "privacy", "tos", "settings"}
STOP = {"the", "and", "for", "with", "from", "that", "this", "what", "which", "when", "where", "who", "how",
        "why", "are", "was", "were", "will", "new", "latest", "about", "news", "today", "2025", "2026", "2027",
        "instagram", "twitter", "post", "video", "reel", "viral", "official"}
WORDS = re.compile(r"[a-z0-9ऀ-ॿ]+")
SKIP_SECTIONS = re.compile(r"faq|frequently|quick overview|at a glance|final (word|thought)|conclusion|sawal", re.I)

SearchFn = Callable[[dict], Awaitable[dict]]


def _handle(platform: str, url: str) -> str | None:
    m = PROFILE_RX[platform].match(str(url or "").strip())
    if m and m.group(1).lower() not in NOT_HANDLES:
        return m.group(1).lower()
    return None


def _walk_urls(obj, out: list[str]) -> None:
    if isinstance(obj, dict):
        for v in obj.values():
            _walk_urls(v, out)
    elif isinstance(obj, list):
        for v in obj:
            _walk_urls(v, out)
    elif isinstance(obj, str) and obj.startswith("http"):
        out.append(obj)


def knowledge_panel_handles(responses: list[dict]) -> dict[str, dict[str, str]]:
    """Official handles from Google's knowledge panel (SerpAPI knowledge_graph / Serper knowledgeGraph)."""
    found: dict[str, dict[str, str]] = {"Instagram": {}, "Twitter": {}}
    for res in responses:
        if not isinstance(res, dict):
            continue
        urls: list[str] = []
        _walk_urls(res.get("knowledge_graph") or res.get("knowledgeGraph") or {}, urls)
        for url in urls:
            for platform in found:
                h = _handle(platform, url)
                if h:
                    found[platform].setdefault(h, "Google knowledge panel")
    return found


async def tmdb_handles(client: httpx.AsyncClient, names: list[str], tmdb_key: str,
                       base: str = "https://api.themoviedb.org/3") -> dict[str, dict[str, str]]:
    """instagram_id / twitter_id TMDB keeps for the tagged celebrities and movies (exact name match only)."""
    found: dict[str, dict[str, str]] = {"Instagram": {}, "Twitter": {}}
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


def topic_words(keyword: str, h1: str, names: list[str]) -> str:
    """The keyword minus the people / title names: an official post must match the topic, not just the name.
    A bare-name keyword ("Yung DSA") falls back to the article's H1 minus the name."""
    skip = {t for n in names for t in _terms(n)}
    for text in (keyword, h1):
        rest = [t for t in _terms(text) if t not in skip]
        if rest:
            return " ".join(rest)
    return ""


def merge_handles(*sets: dict[str, dict[str, str]]) -> dict[str, dict[str, str]]:
    out: dict[str, dict[str, str]] = {"Instagram": {}, "Twitter": {}}
    for s in sets:
        for platform, handles in (s or {}).items():
            for h, why in handles.items():
                out.setdefault(platform, {}).setdefault(h, why)
    return out


def _items(res: dict) -> list[dict]:
    if not isinstance(res, dict) or res.get("skipped"):
        return []
    return [r for key in ("organic_results", "top_stories", "news_results", "inline_videos")
            for r in (res.get(key) or []) if isinstance(r, dict)]


def _terms(text: str) -> list[str]:
    return list(dict.fromkeys(t for t in WORDS.findall(text.lower()) if len(t) >= 3 and t not in STOP))


def relevance(keyword: str, text: str) -> float:
    """Share of the TOPIC words (names already removed by topic_words) found in the post's text."""
    terms = _terms(keyword)
    if not terms:
        return 0.0
    flat = " ".join(WORDS.findall(text.lower()))
    return sum(1 for t in terms if t in flat) / len(terms)


def post_author(platform: str, url: str, item: dict) -> str | None:
    m = POST_RX[platform].match(url)
    if not m:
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


def official_posts(responses: list[dict], handles: dict[str, dict[str, str]], keyword: str) -> list[dict]:
    """Posts in the Google results whose author is an official handle, most relevant first."""
    out, seen = [], set()
    for res in responses:
        for item in _items(res):
            url = str(item.get("link") or item.get("url") or "").split("?")[0]
            for platform in POST_RX:
                author = post_author(platform, url, item)
                if not author or author not in handles.get(platform, {}):
                    continue
                key = POST_RX[platform].match(url).group(POST_RX[platform].groups)
                if key in seen:
                    continue
                seen.add(key)
                text = f"{item.get('title') or ''} {item.get('snippet') or ''}"
                out.append({"platform": platform, "url": url, "handle": author, "why": handles[platform][author],
                            "text": text.strip(), "score": relevance(keyword, text)})
    return sorted(out, key=lambda p: (-p["score"], p["platform"] != "Instagram"))


async def x_oembed(client: httpx.AsyncClient, url: str) -> dict | None:
    try:
        r = await client.get("https://publish.twitter.com/oembed",
                             params={"url": url, "dnt": "true", "omit_script": "true"}, timeout=15)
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


async def choose_embed(client: httpx.AsyncClient, responses: list[dict], handles: dict[str, dict[str, str]],
                       keyword: str, min_score: float = 0.5) -> dict | None:
    for post in official_posts(responses, handles, keyword):
        if post["platform"] == "Instagram":
            if post["score"] < min_score:
                continue
            return {**post, "html": instagram_html(post["url"])}
        data = await x_oembed(client, post["url"])
        if not data or not data.get("html"):
            continue
        author = _handle("Twitter", str(data.get("author_url") or ""))
        text = re.sub(r"<[^>]+>", " ", str(data["html"]))
        score = max(post["score"], relevance(keyword, text))
        if author != post["handle"] or score < min_score:
            continue
        return {**post, "score": score, "text": htmllib.unescape(text).strip(), "html": x_html(data["html"])}
    return None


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


async def add_official_embed(client: httpx.AsyncClient, article: dict, responses: list[dict], keyword: str,
                             tags: list[str], search: SearchFn | None, tmdb_key: str) -> dict | None:
    """Find one official post and put it in article['content_markdown']. Returns what was embedded (or None)."""
    handles = merge_handles(knowledge_panel_handles(responses), await tmdb_handles(client, tags, tmdb_key))
    if not any(handles.values()):
        return None
    names = list(tags) + [str((r.get("knowledge_graph") or r.get("knowledgeGraph") or {}).get("title") or "")
                          for r in responses if isinstance(r, dict)]
    topic = topic_words(keyword, article.get("h1") or "", names)
    if not topic:
        return None
    chosen = await choose_embed(client, responses, handles, topic)
    if not chosen and search:
        # one extra Google search that tends to list Instagram / X posts with their handle
        extra = await search({"q": f"{keyword} instagram", "_purpose": "official social post"})
        responses = list(responses) + [extra]
        chosen = await choose_embed(client, [extra], handles, topic)
    if not chosen:
        return None
    article["content_markdown"] = insert_embed(article.get("content_markdown") or "", chosen["html"], chosen["text"])
    return {k: chosen[k] for k in ("platform", "url", "handle", "why", "score")}
