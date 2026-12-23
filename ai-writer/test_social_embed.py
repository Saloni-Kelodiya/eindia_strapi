"""Offline tests for social_embed.py (one official Instagram / X embed)."""
import asyncio
import json

import httpx

import social_embed as se

BODY = """**Samay Raina** got an unexpected message from a fan.

## Who Is Samay Raina?

Samay Raina is a comedian.

## What Did Samay Raina Reveal About the Unexpected Message?

He shared the message in a reel and reacted to it.

## Frequently Asked Questions

### Q?

A."""

KG = {"knowledge_graph": {"title": "Samay Raina", "profiles": [
    {"name": "Instagram", "link": "https://www.instagram.com/maisamayhoon/"},
    {"name": "X (Twitter)", "link": "https://twitter.com/ReheSamay"}]}}
FAN = {"title": "Samay Raina unexpected message reel", "link": "https://www.instagram.com/reel/FANFAN123/",
       "displayed_link": "Instagram · samay_fanclub", "snippet": "Samay Raina unexpected message"}
OFFICIAL = {"title": "Samay Raina on Instagram: unexpected message from a fan",
            "link": "https://www.instagram.com/reel/DhP7YdqNOj5/?hl=en",
            "displayed_link": "Instagram · maisamayhoon", "snippet": "the unexpected message ... reveal"}
TWEET = {"title": "Samay Raina on X", "link": "https://x.com/ReheSamay/status/1871234567890123456",
         "snippet": "unexpected message"}


def transport(oembed_author="https://twitter.com/ReheSamay", tmdb=None):
    def handler(req: httpx.Request):
        if "publish.twitter.com" in req.url.host:
            return httpx.Response(200, json={"author_url": oembed_author,
                                             "html": '<blockquote class="twitter-tweet"><p>That unexpected message!</p></blockquote>'})
        if "themoviedb" in req.url.host:
            path = req.url.path
            if path.endswith("/search/person"):
                return httpx.Response(200, json={"results": [{"id": 9, "name": "Samay Raina", "popularity": 3}]})
            if path.endswith("/external_ids"):
                return httpx.Response(200, json=tmdb or {})
            return httpx.Response(200, json={"results": []})
        return httpx.Response(404)
    return httpx.MockTransport(handler)


async def run(responses, tags=(), search=None, tmdb_key="", **kw):
    article = {"content_markdown": BODY}
    async with httpx.AsyncClient(transport=transport(**kw)) as client:
        got = await se.add_official_embed(client, article, responses, "Samay Raina unexpected message",
                                          list(tags), search, tmdb_key)
    return got, article["content_markdown"]


# 1. official Instagram post chosen, fan account rejected, placed under the fitting heading
got, body = asyncio.run(run([KG, {"organic_results": [FAN, OFFICIAL]}]))
assert got and got["platform"] == "Instagram" and got["handle"] == "maisamayhoon", got
assert got["why"] == "Google knowledge panel"
assert body.count("```embed") == 1 and "FANFAN123" not in body
assert 'data-instgrm-permalink="https://www.instagram.com/reel/DhP7YdqNOj5/?utm_source=ig_embed' in body
assert "instagram.com/embed.js" in body
head = body.index("## What Did Samay Raina Reveal")
assert head < body.index("```embed") < body.index("He shared the message"), body
assert body.index("```embed") < body.index("## Frequently")

# 2. no official handle known -> no embed, body untouched
got, body = asyncio.run(run([{"organic_results": [FAN, OFFICIAL]}]))
assert got is None and body == BODY

# 3. X post: oEmbed author must be the official handle
got, body = asyncio.run(run([KG, {"organic_results": [TWEET]}]))
assert got and got["platform"] == "Twitter" and "twitter-tweet" in body and "widgets.js" in body
got, body = asyncio.run(run([KG, {"organic_results": [TWEET]}], oembed_author="https://twitter.com/someoneelse"))
assert got is None and body == BODY

# 4. handle from TMDB + the one extra search finds the post
calls = []


async def fake_search(q):
    calls.append(q["q"])
    return {"organic_results": [OFFICIAL]}

got, body = asyncio.run(run([{"organic_results": []}], tags=["Samay Raina"], search=fake_search, tmdb_key="k",
                            tmdb={"instagram_id": "maisamayhoon"}))
assert calls == ["Samay Raina unexpected message instagram"], calls
assert got and got["why"] == "TMDB (Samay Raina)" and body.count("```embed") == 1

# 5. official post about something else (low relevance) -> no embed
other = {**OFFICIAL, "title": "Samay Raina on Instagram: new tour dates", "snippet": "tour"}
got, _ = asyncio.run(run([KG, {"organic_results": [other]}]))
assert got is None

print("ALL SOCIAL EMBED TESTS OK")
