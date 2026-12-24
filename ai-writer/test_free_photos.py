"""Offline tests for free_photos.py (Commons photo via Wikidata P18, free licences only)."""
import asyncio

import httpx

import free_photos as fp


def handler(licence="CC BY-SA 4.0", desc="Indian YouTuber and streamer"):
    def h(req: httpx.Request):
        q = dict(req.url.params)
        if "wikidata" in req.url.host and q.get("action") == "wbsearchentities":
            return httpx.Response(200, json={"search": [{"id": "Q1", "label": "Tanmay Singh", "description": desc},
                                                        {"id": "Q2", "label": "Tanmay Singhania", "description": "actor"}]})
        if "wikidata" in req.url.host and q.get("action") == "wbgetentities":
            return httpx.Response(200, json={"entities": {"Q1": {"claims": {"P18": [
                {"mainsnak": {"datavalue": {"value": "Tanmay Singh 2024.jpg"}}}]}}}})
        if "commons" in req.url.host:
            return httpx.Response(200, json={"query": {"pages": {"1": {"imageinfo": [{
                "url": "https://upload.wikimedia.org/a.jpg", "thumburl": "https://upload.wikimedia.org/thumb/a.jpg",
                "descriptionurl": "https://commons.wikimedia.org/wiki/File:a.jpg", "width": 3000, "height": 2000,
                "extmetadata": {"LicenseShortName": {"value": licence}, "Artist": {"value": "<a href='x'>Jane Doe</a>"}}}]}}}})
        return httpx.Response(404)
    return httpx.MockTransport(h)


async def run(names, **kw):
    async with httpx.AsyncClient(transport=handler(**kw)) as c:
        return await fp.free_photos(c, names)

got = asyncio.run(run(["Tanmay Singh"]))
assert len(got) == 1 and got[0]["url"].startswith("https://upload.wikimedia.org/thumb/"), got
assert got[0]["credit"] == "Photo: Jane Doe via Wikimedia Commons (CC BY-SA 4.0)", got
assert asyncio.run(run(["Tanmay Singh"], licence="All rights reserved")) == []      # not a free licence
assert asyncio.run(run(["Tanmay Singh"], desc="Indian politician")) == []          # a namesake outside entertainment
assert asyncio.run(run(["Unknown Person"])) == []                                   # no exact label
print("ALL FREE PHOTO TESTS OK")
