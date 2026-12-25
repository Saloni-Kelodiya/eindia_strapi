import sys, os, asyncio
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import celebrity as c
from datetime import date
import httpx

TODAY = date(2026, 12, 11)
PERSON = {
  "id": 1001, "name": "Test Actor", "biography": "Test Actor is an actor.", "birthday": "1980-05-02",
  "deathday": None, "place_of_birth": "Mumbai, Maharashtra, India",
  "movie_credits": {"cast": [
     {"title": "Past Film", "release_date": "2010-01-01", "character": "Hero"},
     {"title": "Future Film", "release_date": "2027-06-01", "character": "Lead"},
     {"title": "No Date", "release_date": "", "character": "x"},
  ]},
  "tv_credits": {"cast": [
     {"id": 11, "name": "Streamer Show", "first_air_date": "2020-01-01", "popularity": 9, "character": "A"},
     {"id": 12, "name": "Channel Show", "first_air_date": "2015-01-01", "popularity": 5, "character": "B"},
     {"id": 13, "name": "Coming Show", "first_air_date": "2027-03-01", "popularity": 4, "character": "C"},
  ]},
  "external_ids": {"instagram_id": "testactor", "twitter_id": "testactor_x", "facebook_id": None, "youtube_id": None},
}
TV = {11: {"networks": [{"name": "Netflix"}]}, 12: {"networks": [{"name": "Star Plus"}]}, 13: {"networks": [{"name": "Netflix"}]}}

async def fake_tmdb_get(client, path, **params):
    if path == "/search/person":
        return {"results": [{"id": 999, "name": "Test Actor Fan", "popularity": 50},
                            {"id": 1001, "name": "Test Actor", "popularity": 10}]}
    if path == "/person/1001":
        return PERSON
    if path.startswith("/tv/"):
        return TV[int(path.split("/")[2])]
    return None

async def run():
    async with httpx.AsyncClient() as client:
        c.tmdb_get = fake_tmdb_get
        # no key -> lookup skipped
        c.TMDB_KEY = ""
        assert await c.tmdb_lookup(client, "Test Actor") is None
        c.TMDB_KEY = "k"
        t = await c.tmdb_lookup(client, "Test Actor")
        assert t and t["id"] == 1001, t                     # exact name wins over the more popular fan
        assert [m["title"] for m in t["movies"]] == ["Past Film"]
        assert [u["title"] for u in t["upcoming"]] == ["Future Film", "Coming Show"]
        assert all(u["release_date"] is None and "not officially confirmed" in u["status_description"] for u in t["upcoming"])
        assert [w["title"] for w in t["web_series"]] == ["Streamer Show"]
        assert [s["title"] for s in t["tv_shows"]] == ["Channel Show"]
        assert {s["platform"]: s["profileurl"] for s in t["socials"]} == {
            "Instagram": "https://www.instagram.com/testactor/", "Twitter": "https://x.com/testactor_x"}
        assert t["birthdate"] == "1980-05-02" and t["place_of_birth"].startswith("Mumbai")
        # no exact match -> None (normal search runs)
        async def only_fan(client, path, **p):
            if path == "/search/person": return {"results": [{"id": 5, "name": "Other", "popularity": 1}]}
            return None
        c.tmdb_get = only_fan
        assert await c.tmdb_lookup(client, "Test Actor") is None
        # TMDB error -> None, never raises
        async def boom(client, path, **p): raise RuntimeError("down")
        c.tmdb_get = boom
        assert await c.tmdb_lookup(client, "Test Actor") is None
        c.tmdb_get = fake_tmdb_get
    print("TMDB LOOKUP OK")

    # queries: 2 when TMDB found, 5 when not
    assert len(c.queries_for("X", True)) == 2 and len(c.queries_for("X", False)) == 4

    # apply_tmdb: TMDB titles counted, AI extras kept, no duplicates
    raw = {"filmography": {"movies": [{"title": "Past Film"}, {"title": "AI Only Film"}], "web_series": [], "tv_shows": []},
           "upcoming_projects": [], "social_accounts": [], "personalLife": {}}
    async with httpx.AsyncClient() as client:
        t = await c.tmdb_lookup(client, "Test Actor") if False else None
    c.TMDB_KEY = "k"
    async with httpx.AsyncClient() as client:
        c.tmdb_get = fake_tmdb_get
        t = await c.tmdb_lookup(client, "Test Actor")
    m = c.apply_tmdb(raw, t)
    titles = [x["title"] for x in m["filmography"]["movies"]]
    assert titles.count("Past Film") == 1 and "AI Only Film" in titles, titles
    assert m["personalLife"]["hometown"].startswith("Mumbai")
    assert len(m["social_accounts"]) == 2
    print("APPLY OK")

    # full pipeline: TMDB found -> 2 searches; not found -> 4 searches
    wiki = {"title": "Test Actor", "url": None, "birthdate": None, "deathdate": None, "spouse": None}
    async def fake_wiki(client, name): return wiki
    async def fake_read(client, url): return "Test Actor was born in 1980. " * 20
    searches = []
    async def fake_search(client, q):
        searches.append(q)
        return [{"title": "Bio", "url": "https://www.example.com/bio/1", "snippet": "s"}]
    seen_prompts = []
    async def fake_ai(client, prompt):
        seen_prompts.append(prompt)
        return {"name": "Test Actor", "bio_markdown": "## Early life\n" + "word " * 320,
                "awards": [{"name": "Filmfare Best Actor", "year": "2011", "won": True, "project": "Past Film"}],
                "familyDetails": {}, "personalLife": {}, "career_timeline": [], "filmography": {},
                "upcoming_projects": [], "social_accounts": [], "faqs": []}
    c.wiki_facts, c.search, c.read_page, c.call_ai = fake_wiki, fake_search, fake_read, fake_ai
    c.OPENAI_API_KEY = "k"
    c.TMDB_KEY = "k"; c.tmdb_get = fake_tmdb_get
    r = await c.write_profile("Test Actor", "English", "")
    # 2 searches (TMDB found) + 2 focused family/personal searches because those fields were empty; max 4 total
    assert len(searches) == 4 and searches[2].endswith("father mother brother sister wife children family"), searches
    assert len(searches) <= c.MAX_SEARCHES
    assert "TMDB (verified" in seen_prompts[0] and "Past Film" in seen_prompts[0]
    assert r.get("ok") is not False, r
    print("PIPELINE (TMDB found) OK, searches =", len(searches))

    searches.clear()
    c.TMDB_KEY = ""
    r = await c.write_profile("Test Actor", "English", "")
    assert len(searches) == 4, searches
    print("PIPELINE (TMDB off) OK, searches =", len(searches))
    print("ALL TMDB TESTS OK")

asyncio.run(run())

# problems are reported in the error (no keys, TMDB down)
import asyncio as _a
async def _boom(client, path, **p): raise httpx.ConnectTimeout("")
async def _nowiki(client, name): return {"title": None, "url": None, "birthdate": None, "deathdate": None, "spouse": None}
async def _empty(client, q): return []
c.tmdb_get, c.wiki_facts, c.search = _boom, _nowiki, _empty
c.TMDB_KEY = "k"
r = _a.run(c.write_profile("Nobody Here", "English", ""))
assert r["ok"] is False and "TMDB not reachable (ConnectTimeout)" in r["error"], r["error"]
print("PROBLEM REPORT OK:", r["error"][:140])

# Wikipedia article + filmography tables become sources; placeholder SerpAPI keys are ignored
class _Resp:
    def __init__(self, data): self.status_code, self._d = 200, data
    def json(self): return self._d
class _WikiClient:
    async def get(self, url, params=None, **k):
        if params.get("action") == "query":
            return _Resp({"query": {"pages": [{"extract": "Shraddha Kapoor is an Indian actress. Personal life: ... " * 20}]}})
        return _Resp({"parse": {"text": "<h2>Film</h2><table><tr><th>Year</th><th>Title</th></tr>"
                                         "<tr><td>2010</td><td>Teen Patti<sup>[1]</sup></td></tr>"
                                         "<tr><td>2018</td><td>Stree</td></tr></table>" + "<p>x</p>" * 10 +
                                         "<h2>Web series</h2><table><tr><td>2025</td><td>Some Show</td></tr></table>"
                                         + "<table><tr><td>" + "filler " * 60 + "</td></tr></table>"}})
srcs = _a.run(c.wiki_pages(_WikiClient(), "Shraddha Kapoor"))
assert [s["title"] for s in srcs] == ["Wikipedia: Shraddha Kapoor", "Wikipedia: Shraddha Kapoor filmography"], srcs
f = srcs[1]["text"]
assert "2010 | Teen Patti" in f and "[1]" not in f and "## Web series" in f and "Some Show" in f, f[:300]
import importlib, os as _os
_os.environ["SERPAPI_KEYS"] = "newkey1,newkey2," + "a" * 64
importlib.reload(c)
assert c.SERPAPI_KEYS == ["a" * 64], c.SERPAPI_KEYS
print("WIKIPEDIA SOURCES + PLACEHOLDER KEYS OK")

# Wikipedia "List of awards and nominations received by <Name>" -> award rows straight from the tables
class _AwardsClient:
    async def get(self, url, params=None, **k):
        if params.get("page", "").startswith("List of awards and nominations"):
            return _Resp({"parse": {"text":
                "<table class='wikitable'><tr><th>Year</th><th>Award</th><th>Category</th><th>Nominated work</th><th>Result</th><th>Ref.</th></tr>"
                "<tr><td rowspan='2'>2014</td><td rowspan='2'>Filmfare Awards</td><td>Best Actress</td><td>Aashiqui 2</td><td>Nominated</td><td><sup>[1]</sup></td></tr>"
                "<tr><td>Best Female Playback Singer</td><td>Aashiqui 2</td><td>Nominated</td><td></td></tr>"
                "<tr><td>2019</td><td>Zee Cine Awards</td><td>Best Actor – Female</td><td>Stree</td><td>Won</td><td></td></tr></table>"}})
        return _Resp({})
aw = _a.run(c.wiki_award_rows(_AwardsClient(), "Shraddha Kapoor"))
assert [(a["name"], a["category"], a["year"], a["project"], a["won"]) for a in aw] == [
    ("Filmfare Awards", "Best Actress", "2014", "Aashiqui 2", False),
    ("Filmfare Awards", "Best Female Playback Singer", "2014", "Aashiqui 2", False),
    ("Zee Cine Awards", "Best Actor – Female", "2019", "Stree", True)], aw
# same ceremony + year, different categories -> both kept
fields, _ = c.build_fields({"awards": aw, "bio_markdown": "x"}, "Shraddha Kapoor", "English",
                           {"title": None, "url": None, "birthdate": None, "deathdate": None, "spouse": None}, set())
assert len(fields["awards"]) == 3 and fields["total_awards"] == 1, fields["awards"]
print("WIKIPEDIA AWARDS LIST OK")

# Awards page whose tables have NO award column (award name in the heading / paragraph above the table),
# found under a shorter title than the article ("Aishwarya Rai Bachchan" -> "... received by Aishwarya Rai")
AR_HTML = (
    "<h2>Awards and nominations</h2>"
    "<table class='wikitable'><tr><th>Year</th><th>Film</th><th>Category</th><th>Result</th><th>Ref.</th></tr>"
    "<tr><td>2010</td><td>—N/a</td><td>Film Actor of Decade – Female</td><td>Won</td><td></td></tr></table>"
    "<div class='mw-heading'><h3>Filmfare Awards</h3></div>"
    "<table class='wikitable'><tr><th>Year</th><th>Film</th><th>Category</th><th>Result</th><th>Ref.</th></tr>"
    "<tr><td>2000</td><td>Hum Dil De Chuke Sanam</td><td>Best Actress</td><td>Won</td><td><sup>[1]</sup></td></tr>"
    "<tr><td>2003</td><td>Devdas</td><td>Best Actress</td><td>Won</td><td></td></tr></table>"
    "<h3>Other film awards</h3><p>The <a href='/wiki/Screen_Awards'>Screen Awards</a> are presented annually.</p>"
    "<table class='wikitable'><tr><th>Year</th><th>Film</th><th>Category</th><th>Result</th><th>Ref.</th></tr>"
    "<tr><td>1998</td><td>Aur Pyaar Ho Gaya</td><td>Best Female Debut</td><td>Nominated</td><td></td></tr></table>")
class _ARClient:
    asked = []
    async def get(self, url, params=None, **k):
        if params.get("list") == "search":
            return _Resp({"query": {"search": []}})
        _ARClient.asked.append(params.get("page"))
        if params.get("page") == "List of awards and nominations received by Aishwarya Rai":
            return _Resp({"parse": {"text": AR_HTML}})
        return _Resp({"error": {"code": "missingtitle"}})
ar = _a.run(c.wiki_award_rows(_ARClient(), "Aishwarya Rai Bachchan", "Aishwarya Rai"))
assert [(a["name"], a["category"], a["year"], a["project"], a["won"]) for a in ar] == [
    ("Filmfare Awards", "Best Actress", "2000", "Hum Dil De Chuke Sanam", True),
    ("Filmfare Awards", "Best Actress", "2003", "Devdas", True),
    ("Screen Awards", "Best Female Debut", "1998", "Aur Pyaar Ho Gaya", False)], ar   # generic-heading table skipped
assert _ARClient.asked[0] == "List of awards and nominations received by Aishwarya Rai Bachchan"
# without the typed name, the "drop the surname" try still finds it
_ARClient.asked = []
assert len(_a.run(c.wiki_award_rows(_ARClient(), "Aishwarya Rai Bachchan"))) == 3
print("AWARDS PAGE BY SHORT NAME + HEADINGS OK")
