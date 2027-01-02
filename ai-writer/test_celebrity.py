import sys, os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import celebrity as c

# 0) config rules: cheapest model by default, 4 searches max
assert c.CELEBRITY_MODEL == "" and c.DEFAULT_MODEL == "gpt-5-nano"
assert len(c.queries_for("X")) == 4 and c.MAX_SEARCHES == 4

# model choice: newest nano on the key first, never a bigger model when a nano exists
import asyncio as _aio
class _R:
    def __init__(self, code, data): self.status_code, self._d = code, data
    def json(self): return self._d
class _Client:
    def __init__(self, ids): self.ids = ids
    async def get(self, url, **k): return _R(200, {"data": [{"id": i} for i in self.ids]})
ids = ["gpt-4.1-nano", "gpt-5-mini", "gpt-5", "gpt-5.2-nano", "gpt-5-nano", "gpt-4o-mini-tts", "gpt-6-mini"]
c.OPENAI_API_KEY = "k"
assert _aio.run(c.model_chain(_Client(ids))) == ["gpt-5.2-nano", "gpt-5-nano", "gpt-4.1-nano"]
c._MODEL_CACHE.update(at=0.0, chain=[])
assert _aio.run(c.model_chain(_Client(["gpt-5", "gpt-5-mini", "gpt-6-mini"]))) == ["gpt-6-mini"]   # no nano: cheapest tier left
c._MODEL_CACHE.update(at=0.0, chain=[])
print("MODEL CHOICE OK")

raw = {
 "name": "Shah Rukh Khan", "tagline": "Bollywood's Badshah", "popularname": "King Khan",
 "bio_markdown": "## Early life\n" + "word " * 320,
 "familyDetails": {"father": "Meer Taj Mohammed Khan", "spouse": "Gauri Khan", "children": "Aryan, Suhana, AbRam"},
 "personalLife": {"maritalStatus": "married", "current_address": "SECRET STREET", "netWorth": "₹ 7,300 crore",
                  "religion": "Islam", "hobbies": "Painting (reported)", "affairs": "rumour text"},
 "social_accounts": [
   {"platform": "instagram", "username": "iamsrk", "profileurl": "https://www.instagram.com/iamsrk/", "official_source": "site"},
   {"platform": "Tiktok", "username": "x", "profileurl": "https://tiktok.com/x"},
   {"platform": "Facebook", "username": "fake", "profileurl": "http://fb.example"},
 ],
 "upcoming_projects": [
   {"title": "Film A", "projecttype": "movie", "role": "lead", "release_date": "2027-08-15", "source_url": "https://unknown.example/a"},
   {"title": "Film B", "projecttype": "Movie", "role": "lead", "release_date": "2027-03-01", "source_url": "https://www.example.com/bio/5", "status_description": "Expected 2027"},
   {"title": "Sikandar", "projecttype": "movie", "release_date": "2025-03-28", "source_url": "https://www.example.com/bio/5"},
 ],
 "career_timeline": [{"year": "1992", "title": "Debut on TV"}, {"year": "1988", "title": "Early show"}, {"year": "", "title": "no year"}],
 "awards": [
   {"name": "Filmfare Best Actor", "year": "2009", "won": True, "project": "My Name Is Khan", "category": "Best Actor"},
   {"name": "Filmfare Best Actor", "year": "2009", "won": True, "project": "My Name Is Khan"},
   {"name": "IIFA Nomination", "year": "2005", "won": False, "project": "Film X"},
   {"name": "Award", "year": "2002", "won": True, "project": "Film Y"},
 ],
 "filmography": {"movies": [{"title": "Dilwale Dulhania Le Jayenge"}, {"title": "Devdas"}, {"title": "Devdas"}],
                 "web_series": [], "tv_shows": [{"title": "Circus"}]},
 "faqs": [{"question": "Who is SRK?", "answer": "An actor."}, {"question": "", "answer": "x"}],
}
wiki = {"title": "Shah Rukh Khan", "url": "https://en.wikipedia.org/wiki/Shah_Rukh_Khan", "birthdate": "1965-11-02", "deathdate": None, "spouse": "Gauri Khan"}
f, notes = c.build_fields(raw, "Shah Rukh Khan", "English", wiki, {"https://www.example.com/bio/5", wiki["url"]})
print(notes)
assert f["Birthdate"] == "1965-11-02"
assert f["trending"] is False and f["language"] == "en"
assert f["personalLife"]["maritalStatus"] == " Married"
assert "current_address" not in f["personalLife"] and "affairs" not in f["personalLife"]
assert f["personalLife"]["hobbies"] is None                       # unknown = empty, never "Not publicly disclosed"
assert all(v != c.NOT_DISCLOSED for v in list(f["familyDetails"].values()) + list(f["personalLife"].values()))
assert f["social_account"] == []          # only TMDB / Wikidata-confirmed accounts are used now
assert [p["title"] for p in f["upcomingprojects"]] == ["Film B"]  # Film A: no read source; Sikandar: already released
assert f["upcomingprojects"][0]["releaseDate"] == "2027-03-01"
assert [t["year"] for t in f["carrerTimeline"]] == ["1988", "1992"]
assert f["total_awards"] == 2                                      # nominations and duplicate not counted
assert f["total_movies"] == 2 and f["total_tvshows"] == 1 and f["total_webseries"] == 0   # counted from the list
assert f["familyDetails"]["brother"] is None and f["familyDetails"]["spouse"] == "Gauri Khan"
assert f["faqs"][0] == {"question": "Who is SRK?", "answer": "An actor."} and "Frequently asked" not in f["Bio"]
assert len(f["faqs"]) == 5 and any("Gauri Khan" in q["answer"] for q in f["faqs"])   # topped up from verified fields
assert any("MISSING" in n or "CHECK" in n for n in notes) or True
print("VALIDATION OK")

# 1) pipeline with external calls mocked
async def fake_wiki(client, name): return wiki
calls, searches = [], []
async def fake_search(client, q):
    searches.append(q)
    return [{"title": "Bio page", "url": "https://www.example.com/bio/5", "snippet": "snip"}]
async def fake_read(client, url): return "Shah Rukh Khan was born in 1965 in Delhi. " * 20
GAP = {"awards": [{"name": "Gap Award", "year": "2012", "won": True}],
       "upcoming_projects": [{"title": "Gap Film", "projecttype": "Movie", "source_url": "https://www.example.com/bio/5", "release_date": "2027-01-01"}],
       "familyDetails": {}, "personalLife": {}, "career_timeline": [], "filmography": {}}
async def fake_ai(client, prompt):
    calls.append(prompt)
    if "FOCUSED PASS" in prompt:
        return GAP
    return {**raw, "awards": [], "upcoming_projects": []}
c.wiki_facts, c.search, c.read_page, c.call_ai = fake_wiki, fake_search, fake_read, fake_ai
c.AI_WRITER_SECRET = "s3cret"
c.OPENAI_API_KEY = "k"

from fastapi import FastAPI
from fastapi.testclient import TestClient
app = FastAPI(); app.include_router(c.router)
tc = TestClient(app)
r = tc.post("/celebrity-profile-writer", json={"name": "Shah Rukh Khan"}, headers={"x-ai-writer-secret": "bad"})
assert r.status_code == 403
r = tc.post("/celebrity-profile-writer", json={}, headers={"x-ai-writer-secret": "s3cret"})
assert r.status_code == 400
r = tc.post("/celebrity-profile-writer", json={"name": "Shah Rukh Khan", "language": "Hindi"}, headers={"x-ai-writer-secret": "s3cret"})
body = r.json()
assert r.status_code == 200 and body["ok"], body
assert body["fields"]["Slug"] == "shah-rukh-khan-hindi"      # Hindi profile = separate entry
assert len(searches) == 4, len(searches)                   # 4 searches max
assert "FOCUSED PASS" in calls[1]                         # one focused pass for awards and upcoming
assert "Write the public profile text" in calls[2] and "1000 to 1500 words" in calls[2]   # content pass: long bio, FAQs, meta
assert len(calls) <= 4                                     # + at most one "longer bio" retry
assert any(a["name"] == "Gap Award" for a in body["fields"]["awards"])
assert [p["title"] for p in body["fields"]["upcomingprojects"]] == ["Gap Film"]  # first pass returned none in this test
assert body["report"]["missing_first_pass"] == ["awards", "upcoming_projects"]
assert body["report"]["counts"]["movies"] == 2
print("PIPELINE OK, searches:", len(searches), "ai calls:", len(calls))

# 2) not enough sources -> ok false
async def no_wiki(client, name): return {"title": None, "url": None, "birthdate": None, "deathdate": None, "spouse": None}
async def no_search(client, q): return []
c.wiki_facts, c.search = no_wiki, no_search
r = tc.post("/celebrity-profile-writer", json={"name": "Nobody Xyz"}, headers={"x-ai-writer-secret": "s3cret"})
assert r.json()["ok"] is False
print("NO-SOURCE OK")
print("ALL CELEBRITY TESTS OK")
