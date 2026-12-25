"""Offline tests for the Wikidata backup used when TMDB fails (all network calls mocked).
Run: python test_wikidata.py"""
import sys, os, asyncio
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from datetime import date
import httpx
import celebrity as c

ENTITY = {"Q42": {
    "labels": {"en": {"value": "Test Star"}},
    "claims": {
        "P21": [{"mainsnak": {"datavalue": {"value": {"id": "Q6581072"}}}}],                    # female
        "P106": [{"mainsnak": {"datavalue": {"value": {"id": "Q33999"}}}},                     # actor
                 {"mainsnak": {"datavalue": {"value": {"id": "Q177220"}}}}],                   # singer
        "P18": [{"mainsnak": {"datavalue": {"value": "Test Star 2019.jpg"}}}],
        "P373": [{"mainsnak": {"datavalue": {"value": "Test Star"}}}],
        "P345": [{"mainsnak": {"datavalue": {"value": "nm1234567"}}}],
        "P4985": [{"mainsnak": {"datavalue": {"value": "224513"}}}],
        "P569": [{"mainsnak": {"datavalue": {"value": {"time": "+1987-03-03T00:00:00Z"}}}}],
        "P2003": [{"mainsnak": {"datavalue": {"value": "teststar"}}}],
        "P1449": [{"mainsnak": {"datavalue": {"value": {"text": "Tessie", "language": "en"}}}},
                  {"mainsnak": {"datavalue": {"value": {"text": "\u091f\u0947\u0938", "language": "hi"}}}}],
        "P2048": [{"mainsnak": {"datavalue": {"value": {"amount": "+1.65", "unit": "http://www.wikidata.org/entity/Q11573"}}}}],
    }}}
OCC = {"Q33999": {"labels": {"en": {"value": "actor"}}}, "Q177220": {"labels": {"en": {"value": "singer"}}}}


async def fake_wd(client, url, **p):
    if p.get("list") == "search":
        assert p["srsearch"] == "haswbstatement:P345=nm1234567"
        return {"query": {"search": [{"title": "Q42"}]}}
    if p.get("action") == "wbgetentities" and p.get("sites") == "enwiki":
        return {"entities": {"Q42": {}}}
    if p.get("action") == "wbgetentities" and p.get("ids") == "Q42":
        return {"entities": ENTITY}
    if p.get("action") == "wbgetentities":
        return {"entities": OCC}
    if p.get("list") == "categorymembers":
        return {"query": {"categorymembers": [{"title": "File:Test Star 2019.jpg"}, {"title": "File:Logo.svg"},
                                              {"title": "File:Test Star at an event.jpg"}]}}
    if p.get("prop") == "pageimages":
        return {"query": {"pages": [{"title": "First Hit", "thumbnail": {"source": "https://upload.wikimedia.org/wikipedia/en/p1.jpg"}}]}}
    return {}


async def fake_sparql(client, q):
    if "wdt:P22" in q:      # family
        E = "http://www.wikidata.org/entity/"; P = "http://www.wikidata.org/prop/direct/"
        return [{"p": P + "P22", "personLabel": "Star Father", "gender": E + "Q6581097"},
                {"p": P + "P26", "personLabel": "Star Husband", "gender": E + "Q6581097", "tmdb": "555"},
                {"p": P + "P3373", "personLabel": "Star Sister", "gender": E + "Q6581072"},
                {"p": P + "P40", "personLabel": "Q999"}]
    return [
        {"film": "Q1", "filmLabel": "First Hit", "date": "2013-04-26T00:00:00Z", "type": "http://www.wikidata.org/entity/Q11424",
         "article": "https://en.wikipedia.org/wiki/First_Hit"},
        {"film": "Q2", "filmLabel": "Big Show", "date": "2021-01-01T00:00:00Z", "type": "http://www.wikidata.org/entity/Q526877"},
        {"film": "Q3", "filmLabel": "Next One", "date": "2027-05-01T00:00:00Z", "type": "http://www.wikidata.org/entity/Q11424"},
    ]

c._wd, c._sparql = fake_wd, fake_sparql


async def run(ident=None, title=None):
    async with httpx.AsyncClient() as client:
        return await c.wikidata_lookup(client, ident, title)

w = asyncio.run(run(("imdb", "nm1234567")))
assert w["source"] == "Wikidata" and w["id"] == "Q42" and w["tmdb_id"] == "224513" and w["name"] == "Test Star"
assert w["avatar_url"] == "https://commons.wikimedia.org/wiki/Special:FilePath/Test_Star_2019.jpg?width=500"
assert w["bg_url"].startswith("https://commons.wikimedia.org/wiki/Special:FilePath/Test_Star_at_an_event.jpg")   # not the same photo, not an svg
assert w["professions"] == ["Actress", "Singer"]
assert w["birthdate"] == "1987-03-03"
assert [m["title"] for m in w["movies"]] == ["First Hit"] and w["movies"][0]["poster_url"].endswith("/p1.jpg")
assert [m["title"] for m in w["web_series"]] == ["Big Show"]
assert w["upcoming"][0]["title"] == "Next One" and w["upcoming"][0]["release_date"] is None
assert w["socials"] == [{"platform": "Instagram", "username": "teststar", "profileurl": "https://www.instagram.com/teststar/",
                         "official_source": "Wikidata"}]
assert w["costars"] == []
assert w["relatives"] == [{"name": "Star Father", "relation": "Father", "tmdb_id": ""},
                          {"name": "Star Husband", "relation": "Husband", "tmdb_id": "555"},
                          {"name": "Star Sister", "relation": "Sister", "tmdb_id": ""}]          # Q-only label dropped
assert w["family"]["father"] == "Star Father" and w["family"]["spouse"] == "Star Husband" and w["family"]["sister"] == "Star Sister"
assert w["nicknames"] == ["Tessie"] and w["height"] == "5'5\""
assert asyncio.run(run(None, "Test Star"))["id"] == "Q42"                                          # by Wikipedia title
print("WIKIDATA FACTS OK")

# full run with TMDB down: Wikidata fills photos, professions, related, socials, upcoming; 4 searches
async def tmdb_down(client, path, **p): raise httpx.ConnectError("blocked")
async def fake_wiki(client, name): return {"title": "Test Star", "url": "https://en.wikipedia.org/wiki/Test_Star",
                                           "birthdate": None, "deathdate": None, "spouse": None}
async def none_list(client, title, *a): return []
searches = []
async def fake_search(client, q):
    searches.append(q)
    return [{"title": "Bio", "url": "https://news.example/test-star", "snippet": "s"}]
async def fake_read(client, url, *a, **k): return "Test Star is an Indian actress. " * 30
async def fake_ai(client, prompt):
    return {"name": "Test Star", "bio_markdown": "word " * 1000, "faqs": [{"question": "Who is Test Star?", "answer": "An actress."}],
            "career_timeline": [{"year": "2013", "title": "Debut in First Hit"}], "metadescription": "Test Star is an Indian actress known for First Hit and Big Show, and a singer with many popular Hindi songs."}
c.TMDB_KEY, c.tmdb_get = "k", tmdb_down
c.wiki_facts, c.wiki_pages, c.wiki_award_rows = fake_wiki, none_list, none_list
c.search, c.read_page, c.call_ai = fake_search, fake_read, fake_ai
r = asyncio.run(c.write_profile("Test Star", "English", ""))
assert r["ok"] and r["report"]["facts_source"] == "Wikidata", r
assert r["media"]["avatar_url"].startswith("https://commons.wikimedia.org/") and r["media"]["bg_url"]
assert r["professions"][:2] == ["Actress", "Singer"]
assert [x["relation"] for x in r["related"]][:3] == ["Father: Star Father", "Husband: Star Husband", "Sister: Star Sister"]
assert r["related"][1]["tmdb_id"] == "555"
assert r["fields"]["familyDetails"]["father"] == "Star Father" and r["fields"]["personalLife"]["height"] == "5'5\""
assert "Tessie" in (r["fields"]["popularname"] or "")
assert r["tmdb_id"] == "224513"
assert r["fields"]["social_account"][0]["platform"] == "Instagram"
assert [p["title"] for p in r["fields"]["upcomingprojects"]] == ["Next One"]
assert r["fields"]["carrerTimeline"][0]["poster_url"].endswith("/p1.jpg")
assert r["fields"]["Birthdate"] == "1987-03-03"
assert len(searches) == 4
assert any("came from Wikidata" in n for n in r["notes"])
print("RUN WITH TMDB DOWN OK")

# an IMDb id still works when TMDB is down
r = asyncio.run(c.write_profile("", "English", "", ("imdb", "nm1234567")))
assert r["ok"] and r["report"]["name"] == "Test Star"
print("IMDB ID VIA WIKIDATA OK")
print("ALL WIKIDATA TESTS OK")
