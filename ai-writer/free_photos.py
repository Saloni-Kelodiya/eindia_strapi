"""Free-licence photos for the AI article body: Wikimedia Commons image (Wikidata P18) of a tagged person / film.

Only photos whose licence allows reuse with credit (Commons). News-site photos are never used (copyright).
Strapi crops the chosen photo to 16:9, uploads it to the Media Library with the credit as caption, and only uses
it when the EntertainIndia profile / movie entry has no 16:9 image of its own.
"""
from __future__ import annotations

import re

import httpx

WD_API = "https://www.wikidata.org/w/api.php"
COMMONS_API = "https://commons.wikimedia.org/w/api.php"
UA = {"User-Agent": "EntertainIndia-AIWriter/1.0 (entertainindia.in@gmail.com)"}
# the Wikidata entity must be someone / something from entertainment (avoids a namesake)
FIELD_WORDS = re.compile(r"actor|actress|singer|rapper|musician|comedian|youtuber|streamer|gamer|influencer|"
                         r"television|presenter|host|director|producer|film|movie|series|show|model|dancer|"
                         r"cricketer|personality|content creator|esports|composer|band", re.I)
FREE_LICENCE = re.compile(r"^(cc[ -]by|cc0|public domain|pd|gfdl)", re.I)


def _plain(html: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", str(html or ""))).strip()


async def _get(client: httpx.AsyncClient, url: str, **params) -> dict:
    try:
        r = await client.get(url, params={"format": "json", **params}, headers=UA, timeout=20)
        return r.json() if r.status_code == 200 else {}
    except Exception:  # noqa: BLE001
        return {}


async def photo_for(client: httpx.AsyncClient, name: str) -> dict | None:
    """Commons photo of the entity whose English label is exactly `name`, or None."""
    name = str(name or "").strip()
    if len(name) < 3:
        return None
    found = await _get(client, WD_API, action="wbsearchentities", search=name, language="en", type="item", limit=7)
    hits = [h for h in found.get("search") or []
            if str(h.get("label", "")).strip().lower() == name.lower() and FIELD_WORDS.search(str(h.get("description") or ""))]
    if not hits:
        return None
    ents = (await _get(client, WD_API, action="wbgetentities", ids="|".join(h["id"] for h in hits[:3]),
                       props="claims")).get("entities") or {}
    for h in hits[:3]:
        claims = (ents.get(h["id"]) or {}).get("claims") or {}
        p18 = [c.get("mainsnak", {}).get("datavalue", {}).get("value") for c in claims.get("P18") or []]
        p18 = [f for f in p18 if isinstance(f, str)]
        if not p18:
            continue
        pages = ((await _get(client, COMMONS_API, action="query", titles="File:" + p18[0], prop="imageinfo",
                             iiprop="url|size|extmetadata", iiurlwidth=1600)).get("query") or {}).get("pages") or {}
        for page in pages.values():
            info = (page.get("imageinfo") or [{}])[0]
            meta = info.get("extmetadata") or {}
            licence = _plain((meta.get("LicenseShortName") or {}).get("value"))
            if not info.get("url") or not FREE_LICENCE.search(licence):
                continue
            artist = _plain((meta.get("Artist") or {}).get("value"))[:80] or "Unknown author"
            return {
                "name": name,
                "url": info.get("thumburl") or info["url"],
                "width": info.get("thumbwidth") or info.get("width"),
                "height": info.get("thumbheight") or info.get("height"),
                "page": info.get("descriptionurl") or "",
                "credit": f"Photo: {artist} via Wikimedia Commons ({licence})",
                "alt": name,
            }
    return None


async def free_photos(client: httpx.AsyncClient, names: list, limit: int = 2) -> list:
    out = []
    for n in [x for x in names if x][:4]:
        p = await photo_for(client, n)
        if p:
            out.append(p)
        if len(out) >= limit:
            break
    return out
