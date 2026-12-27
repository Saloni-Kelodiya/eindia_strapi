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


LAST = {}


async def run(responses, tags=(), search=None, tmdb_key="", known=None, kw="Samay Raina unexpected message", max_age=None, **opts):
    article = {"content_markdown": BODY}
    async with httpx.AsyncClient(transport=transport(**opts)) as client:
        got, why, imgs = await se.add_official_embed(client, article, responses, kw, list(tags), search, tmdb_key, known, max_age)
    LAST["why"], LAST["imgs"] = why, imgs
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
assert calls == ["maisamayhoon instagram unexpected message"], calls
assert got and got["why"] == "TMDB (Samay Raina)" and body.count("```embed") == 1

# 5. official post about something else (low relevance) -> no embed
other = {**OFFICIAL, "title": "Samay Raina on Instagram: new tour dates", "snippet": "tour"}
got, _ = asyncio.run(run([KG, {"organic_results": [other]}]))
assert got is None

assert "no recent post about this news" in LAST["why"], LAST

# 6. handle from the EntertainIndia profile (sent by Strapi), nickname keyword like the ScoutOP case
SCOUT = {"title": "Tanmay Singh on Instagram: 1.29M on my live! New world record",
         "link": "https://www.instagram.com/p/ScOuT12345/", "displayed_link": "Instagram · scoutop",
         "snippet": "world record live 1.29 million"}
known = [{"platform": "Instagram", "username": "scoutop", "url": None, "name": "Tanmay Singh"},
         {"platform": "YouTube", "username": None, "url": "https://www.youtube.com/@ScoutOP", "name": "Tanmay Singh"}]
got, body = asyncio.run(run([{"organic_results": [SCOUT]}], known=known,
                            kw="Scout OP Breaks World Record on Instagram Live (1.29M Peak)"))
assert got and got["handle"] == "scoutop" and got["why"] == "EntertainIndia profile (Tanmay Singh)", (got, LAST)

# 7. no handle anywhere -> one plain name search finds the knowledge panel, then the post
calls.clear()


async def name_search(q):
    calls.append(q["q"])
    return KG if q["q"] == "Samay Raina" else {"organic_results": [OFFICIAL]}

got, body = asyncio.run(run([{"organic_results": []}], tags=["Samay Raina"], search=name_search))
assert calls[0] == "Samay Raina" and got and got["why"] == "Google knowledge panel", (calls, got)

# 8. YouTube: the channel from oEmbed must be the official channel
VID = {"title": "ScoutOP world record live highlights", "link": "https://www.youtube.com/watch?v=abcdefghijk",
       "snippet": "world record live"}


def yt(author):
    def handler(req):
        if "youtube.com" in req.url.host and req.url.path == "/oembed":
            return httpx.Response(200, json={"author_url": author, "title": "World record live highlights", "html": "<iframe>"})
        return httpx.Response(404)
    return httpx.MockTransport(handler)


async def run_yt(author, results=None):
    article = {"content_markdown": BODY}
    async with httpx.AsyncClient(transport=yt(author)) as client:
        got, _, imgs = await se.add_official_embed(client, article, results or [{"organic_results": [VID]}],
                                                   "Scout OP world record live", [], None, "", known)
    LAST["imgs"] = imgs
    return got, article["content_markdown"]

got, body = asyncio.run(run_yt("https://www.youtube.com/@ScoutOP"))
assert got and got["platform"] == "YouTube" and 'src="https://www.youtube.com/embed/abcdefghijk"' in body, got
got, body = asyncio.run(run_yt("https://www.youtube.com/@SomeFanChannel"))
assert got is None and body == BODY


# 9. news: an official post older than 45 days is not used
old = {**OFFICIAL, "date": "Mar 3, 2025"}
got, body = asyncio.run(run([KG, {"organic_results": [old]}], max_age=45))
assert got is None and body == BODY
recent = {**OFFICIAL, "date": "2 days ago"}
got, _ = asyncio.run(run([KG, {"organic_results": [recent]}], max_age=45))
assert got and got["platform"] == "Instagram"

# 10. images = thumbnails of OTHER official videos about this news (never general photos)
VID2 = {"title": "ScoutOP reacts to world record live", "link": "https://www.youtube.com/watch?v=zyxwvutsrqp",
        "snippet": "world record live reaction"}
SCOUT_IG = {**SCOUT}
got, body = asyncio.run(run_yt("https://www.youtube.com/@ScoutOP", [{"organic_results": [SCOUT_IG, VID, VID2]}]))
assert got and got["platform"] == "YouTube" and "abcdefghijk" in got["url"], got   # best match is the embed
imgs = LAST["imgs"]
assert [i["url"] for i in imgs] == ["https://i.ytimg.com/vi/zyxwvutsrqp/maxresdefault.jpg"], imgs   # the OTHER video
assert imgs[0]["credit"].startswith("Image: ") and "YouTube" in imgs[0]["credit"]
got, body = asyncio.run(run_yt("https://www.youtube.com/@ScoutOP", [{"organic_results": [VID]}]))
assert got["platform"] == "YouTube" and LAST["imgs"] == []   # the embedded video is not repeated as an image
asyncio.run(run_yt("https://www.youtube.com/@SomeFanChannel", [{"organic_results": [VID, VID2]}]))
assert LAST["imgs"] == []                                     # fan channel videos never become images

# 11. dates
from datetime import date
assert se.age_days("3 days ago") == 3 and se.age_days("Dec 20, 2026", date(2026, 12, 24)) == 4
assert se.age_days("20 December 2026", date(2026, 12, 24)) == 4 and se.age_days("no date") is None


# 12. no official post -> the most popular paparazzi / fan page post about THIS news
PAP = {"title": "Viral Bhayani on Instagram: Aaradhya Bachchan annual day dance",
       "link": "https://www.instagram.com/reel/PaP12345xy/", "displayed_link": "Instagram · viralbhayani",
       "snippet": "25K likes, 310 comments - viralbhayani on December 26, 2026: Aaradhya Bachchan dances at the DAIS annual day"}
FANLOW = {"title": "fan page: Aaradhya annual day dance", "link": "https://www.instagram.com/p/LoWfan1234/",
          "displayed_link": "Instagram · aaradhya_fc", "snippet": "120 likes - aaradhya_fc: annual day dance"}
FANMID = {"title": "Aaradhya annual day dance", "link": "https://www.instagram.com/p/MiDfan1234/",
          "displayed_link": "Instagram · bolly_fc", "snippet": "3.2K likes - bolly_fc: Aaradhya annual day dance"}
OFFTOPIC = {**PAP, "title": "Viral Bhayani on Instagram: Aaradhya Bachchan airport look", "link": "https://www.instagram.com/reel/OfF12345xy/", "snippet": "90K likes - viralbhayani: airport look"}
kw = "Aaradhya Bachchan school annual day dance"
got, body = asyncio.run(run([{"organic_results": [FANLOW, OFFTOPIC, FANMID, PAP]}], tags=["Aaradhya Bachchan"], kw=kw))
assert got and got["handle"] == "viralbhayani" and "popular page" in got["why"] and "25K likes" in got["why"], (got, LAST)
assert "PaP12345xy" in body and "OfF12345xy" not in body
assert "no official account found" in LAST["why"], LAST
assert se.popularity(FANMID)["likes"] == 3200 and not se.popular_enough(se.popularity(FANLOW))

# 13. official post still wins over a more popular fan post
got, _ = asyncio.run(run([KG, {"organic_results": [{**PAP, "snippet": "900K likes - unexpected message reveal"}, OFFICIAL]}]))
assert got and got["handle"] == "maisamayhoon" and got["why"] == "Google knowledge panel", got

# 14. nothing popular enough -> one "<keyword> instagram" search, then nothing
calls.clear()


async def pop_search(q):
    calls.append(q["q"])
    return {"organic_results": [FANLOW]}

got, body = asyncio.run(run([{"organic_results": [FANLOW]}], search=pop_search, kw=kw))
assert got is None and body == BODY and calls[-2:] == [f"{kw} instagram", f"{kw} video"], calls
assert "no popular post" in LAST["why"]

# 15. popular YouTube video (views) checked through oEmbed
PV = {"title": "Aaradhya Bachchan annual day dance full video", "link": "https://www.youtube.com/watch?v=popvideo123",
      "snippet": "1.2M views · Dec 26, 2026 · annual day dance"}


def yt_any(req):
    if req.url.path == "/oembed":
        return httpx.Response(200, json={"author_url": "https://www.youtube.com/@BollyPap", "title": "Aaradhya annual day dance", "html": "<iframe>"})
    return httpx.Response(404)


async def run_pop_yt():
    article = {"content_markdown": BODY}
    async with httpx.AsyncClient(transport=httpx.MockTransport(yt_any)) as c:
        g, why, _ = await se.add_official_embed(c, article, [{"organic_results": [PV]}], kw, [], None, "", None, 45)
    return g, article["content_markdown"]

got, body = asyncio.run(run_pop_yt())
assert got and got["platform"] == "YouTube" and got["handle"] == "@bollypap" and "1.2M views" in got["why"], got
assert 'youtube.com/embed/popvideo123' in body

print("ALL SOCIAL EMBED TESTS OK")
