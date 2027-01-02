"""Offline tests for movie_awards.py (all network calls mocked). Run: python test_movie_awards.py
Rules tested: only Wikipedia tables + official IIFA page, only the asked film, the fresh list replaces
the old one, no web search."""
import sys, os, asyncio
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from datetime import date
import celebrity as cel
import movie_awards as m

T = "Dhurandhar"
TODAY = date(2026, 12, 16)
WU = "https://en.wikipedia.org/wiki/List_of_accolades_received_by_Dhurandhar"
IIFA = "https://www.iifa.com/archive/iifa-2026/"

# 1) Wikipedia table parser (rowspan, footnotes, pending rows, list cells -> commas)
HTML = """
<table class="wikitable sortable"><tbody>
<tr><th>Award</th><th>Date of ceremony</th><th>Category</th><th>Recipient(s)</th><th>Result</th><th>Ref.</th></tr>
<tr><td rowspan="3">Chetak Screen Awards</td><td rowspan="3">5 April 2026</td><td>Best Actor (Male)</td><td>Ranveer Singh</td><td>Won</td><td><sup>[1]</sup></td></tr>
<tr><td>Best Actor in a Supporting Role (Male)</td><td>Akshaye Khanna</td><td>Won<sup>[a]</sup></td><td></td></tr>
<tr><td>Best Song</td><td><ul><li>Shashwat Sachdev</li><li>Irshad Kamil</li></ul></td><td>Pending</td><td></td></tr>
<tr><th scope="row">Filmfare Awards</th><td>11 October 2026</td><td>Best Film</td><td>Dhurandhar</td><td>Nominated</td><td></td></tr>
</tbody></table>
<table class="wikitable"><tr><th>Year</th><th>Film</th></tr><tr><td>2025</td><td>X</td></tr></table>
"""
rows = m.parse_award_tables(HTML, WU)
assert [(r["ceremony"], r["category"], r["recipient"], r["result"]) for r in rows] == [
    ("Chetak Screen Awards", "Best Actor (Male)", "Ranveer Singh", "Won"),
    ("Chetak Screen Awards", "Best Actor in a Supporting Role (Male)", "Akshaye Khanna", "Won"),
    ("Filmfare Awards", "Best Film", "Dhurandhar", "Nominated")], rows
from bs4 import BeautifulSoup
cell = ("<table class='wikitable'><tr><th>Award</th><th>Category</th><th>Recipient(s)</th><th>Result</th></tr>"
        "<tr><td>Screen</td><td>Best Song</td><td><ul><li>A</li><li>B</li></ul></td><td>Won</td></tr></table>")
assert m.parse_award_tables(cell, "u")[0]["recipient"] == "A, B"
date_first = ("<table class='wikitable'><tr><th>Date of ceremony</th><th>Award</th><th>Category</th><th>Recipient</th><th>Result</th></tr>"
              "<tr><td>19 December 2020</td><td>Filmfare</td><td>Best Film</td><td>A</td><td>Won</td></tr></table>")
assert (m.parse_award_tables(date_first, "u")[0]["ceremony"], m.parse_award_tables(date_first, "u")[0]["year"]) == ("Filmfare", "19 December 2020")
print("WIKI TABLE OK")

# 2) recipients: commas, never another film
assert m.clean_recipient("Chhaava Dhurandhar Homebound Humans in the Loop", T) == T
assert m.clean_recipient("Jyoti Deshpande, Aditya Dhar & Lokesh Dhar", T) == "Jyoti Deshpande, Aditya Dhar, Lokesh Dhar"
assert m.clean_recipient("Aditya Dhar for Dhurandhar", T) == "Aditya Dhar"
assert m.clean_recipient("Shashwat Sachdev (Dhurandhar)", T) == "Shashwat Sachdev"
assert m.credited_elsewhere("Aaman Devgan - Azaad") and m.credited_elsewhere("Alok De (Chhaava)")
assert not m.credited_elsewhere("Ranveer Singh (as Hamza)") and not m.credited_elsewhere('Shashwat Sachdev – "Ishq Jalakar"')
print("RECIPIENTS OK")

# 3) official page check: the film right after the winner must be this film
PAGE = ("IIFA Awards 2026 Popular Winners Best Picture Jyoti Deshpande, Aditya Dhar, Lokesh Dhar (Dhurandhar) "
        "Performance in a Leading Role (Male) Ranveer Singh (Dhurandhar) "
        "Performance in a Supporting Role (Male) Sanjay Dutt (Dhurandhar) Debut Winners Female Debut Rasha Thadani (Azaad) "
        "Male Debut Ahaan Panday (Saiyaara) Technical Winners Choreography Bosco Leslie Martis (War 2) "
        "Sound Mixing (Re-recording mixer) Alok De (Chhaava) Editing Shivkumar V. Panicker (Dhurandhar) "
        "IIFA Digital Awards 2026 Performance in a Supporting Role (Male) Avinash Tiwary (The Mehta Boys) ")
for ok in ("Sanjay Dutt", "Jyoti Deshpande, Aditya Dhar, Lokesh Dhar", "Shivkumar V. Panicker"):
    assert m.verify_official({"name": ok, "category": "x"}, PAGE, T), ok
for wrong in ("Ahaan Panday", "Ahaan Panday Saiyaara", "Bosco Leslie Martis", "Alok De", "Avinash Tiwary The Mehta Boys"):
    assert not m.verify_official({"name": wrong, "category": "x"}, PAGE, T), wrong
assert m.verify_official({"name": T, "category": "Best Picture"}, PAGE, T)
print("OFFICIAL CHECK OK")

# 4) pipeline: Wikipedia rows + IIFA (AI returns some other films' rows) -> only Dhurandhar, old junk replaced
calls = {"search": 0, "ai": 0, "read": []}
async def wiki_ok(client, title, year): return {"url": WU, "rows": rows, "text": ""}
async def read_iifa(client, url, limit=6000, browser=False):
    calls["read"].append(url)
    return PAGE * 2 if url == IIFA else ""
async def no_search(client, q):
    calls["search"] += 1
    return []
async def ai_iifa(client, prompt):
    calls["ai"] += 1
    assert IIFA in prompt
    rows_ = [("Best Picture", "Jyoti Deshpande, Aditya Dhar, Lokesh Dhar"), ("Performance in a Leading Role (Male)", "Ranveer Singh"),
             ("Performance in a Supporting Role (Male)", "Sanjay Dutt"), ("Male Debut", "Ahaan Panday Saiyaara"),
             ("Choreography", "Bosco Leslie Martis"), ("Sound Mixing (Re-recording mixer)", "Alok De Chhaava"),
             ("Performance in a Supporting Role (Male)", "Avinash Tiwary")]
    return {"awards": [{"ceremony": "IIFA Awards 2026", "category": c, "recipient": n, "year": "2026",
                        "result": "Won", "source_url": IIFA} for c, n in rows_]}
async def no_tmdb(client, *a, **k): return None
m.wiki_accolades, m.call_ai, m.tmdb_movie = wiki_ok, ai_iifa, no_tmdb
cel.read_page, cel.search = read_iifa, no_search

junk = [  # rows saved by older runs (from the screenshots)
    {"title": "IIFA Awards 2026", "category": "Male Debut", "year": "2026", "awardStatus": "Won", "iconType": "gold", "name": "Ahaan Panday Saiyaara"},
    {"title": "IIFA Awards 2026", "category": "Male Debut", "year": "2026", "awardStatus": "Won", "iconType": "gold", "name": "Ahaan Panday"},
    {"title": "Chetak Screen Awards", "category": "Best Production Design", "year": "2026", "awardStatus": "Nominated", "iconType": "silver", "name": "Haq Chapter 2"},
    {"title": "Chetak Screen Awards", "category": "Breakthrough New Actor (Male)", "year": "2025", "awardStatus": "Nominated", "iconType": "silver", "name": "Aaman Devgan - Azaad"},
    {"title": "Chetak Screen Awards", "category": "Best Actor in a Supporting Role (Male)", "year": "2025", "awardStatus": "Nominated", "iconType": "silver", "name": "Akshaye Khanna"},
]
r = asyncio.run(m.find_awards(T, 2025, None, junk))
got = sorted((a["title"], a["category"], a["name"], a["awardStatus"]) for a in r["award"])
assert got == sorted([
    ("Chetak Screen Awards", "Best Actor (Male)", "Ranveer Singh", "Won"),
    ("Chetak Screen Awards", "Best Actor in a Supporting Role (Male)", "Akshaye Khanna", "Won"),
    ("Filmfare Awards", "Best Film", "Dhurandhar", "Nominated"),
    ("IIFA Awards 2026", "Best Picture", "Jyoti Deshpande, Aditya Dhar, Lokesh Dhar", "Won"),
    ("IIFA Awards 2026", "Performance in a Leading Role (Male)", "Ranveer Singh", "Won"),
    ("IIFA Awards 2026", "Performance in a Supporting Role (Male)", "Sanjay Dutt", "Won"),
]), got
assert calls["search"] == 0, "no web search"
assert not any("imdb" in u for u in calls["read"]), "no IMDb"
assert r["changed"] and r["removed_summaries"] >= 4, r
assert any("Dropped 4 rows" in n for n in r["notes"]), r["notes"]
for a in r["award"]:
    assert not m.credited_elsewhere(a["name"]) and "Saiyaara" not in (a["name"] or "")
print("PIPELINE OK:", len(r["award"]), "rows, searches =", calls["search"])

# 5) nothing on Wikipedia or IIFA -> list left as it is (only rows credited to other films removed)
async def no_wiki(client, title, year): return None
async def read_nothing(client, url, limit=6000, browser=False): return ""
m.wiki_accolades, cel.read_page = no_wiki, read_nothing
keep = [{"title": "Editor Award", "category": "Special", "year": 2026, "awardStatus": "Won", "iconType": "gold", "name": "X"}]
r = asyncio.run(m.find_awards(T, 2025, None, keep + junk[3:4]))
assert [a["title"] for a in r["award"]] == ["Editor Award"] and any(n.startswith("MISSING") for n in r["notes"]), r
print("NOTHING FOUND OK")

# 6) endpoint
from fastapi import FastAPI
from fastapi.testclient import TestClient
cel.AI_WRITER_SECRET = "s3cret"
app = FastAPI(); app.include_router(m.router); tc = TestClient(app)
assert tc.post("/movie-awards-writer", json={"title": "x"}, headers={"x-ai-writer-secret": "bad"}).status_code == 403
assert tc.post("/movie-awards-writer", json={}, headers={"x-ai-writer-secret": "s3cret"}).status_code == 400
m.wiki_accolades, cel.read_page = wiki_ok, read_iifa
r = tc.post("/movie-awards-writer", json={"title": T, "year": "2025-12-05"}, headers={"x-ai-writer-secret": "s3cret"})
assert r.status_code == 200 and r.json()["ok"], r.text
print("ENDPOINT OK")
print("ALL MOVIE AWARDS TESTS OK")
