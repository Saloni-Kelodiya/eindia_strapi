"""Offline tests for movie.py (fake TMDB, Wikipedia, Wikidata, Serper, OpenAI). Run: python test_movie.py"""
import asyncio
import json
from datetime import date

import httpx

import celebrity as cel
import movie as m

cel.TMDB_KEY = "fake"
cel.OPENAI_API_KEY = "fake"
cel.SERPER_API_KEY = "fake"
cel.SERPAPI_KEYS = []
cel.CELEBRITY_MODEL = "gpt-test-nano"
m.ma.OMDB_KEY = ""
TODAY = date.today()
STATE = {"tmdb_down": False, "prompts": []}

TMDB_MOVIE = {
    "id": 555, "imdb_id": "tt7654321", "title": "Test Film", "original_title": "Test Film", "status": "Released",
    "release_date": "2024-03-08", "runtime": 154, "overview": "A cop hunts a smuggler.", "tagline": "One shot.",
    "budget": 0, "revenue": 0,
    "genres": [{"name": "Action"}, {"name": "Thriller"}], "spoken_languages": [{"english_name": "Hindi"}],
    "production_countries": [{"name": "India"}], "poster_path": "/p.jpg", "backdrop_path": "/b.jpg",
    "credits": {"cast": [{"id": 9, "name": "Lead Star", "character": "Inspector Rao", "profile_path": "/l.jpg"},
                         {"id": 10, "name": "Side Star", "character": "Smuggler"}],
                "crew": [{"id": 20, "name": "Big Director", "job": "Director", "profile_path": "/d.jpg"},
                         {"id": 21, "name": "Tune Maker", "job": "Original Music Composer"},
                         {"id": 20, "name": "Big Director", "job": "Director"},
                         {"id": 22, "name": "Grip Guy", "job": "Key Grip"}]},
    "videos": {"results": [{"site": "YouTube", "type": "Teaser", "key": "tz"},
                           {"site": "YouTube", "type": "Trailer", "key": "tr1", "official": True}]},
    "release_dates": {"results": [{"iso_3166_1": "US", "release_dates": [{"certification": "R"}]},
                                  {"iso_3166_1": "IN", "release_dates": [{"certification": ""}, {"certification": "UA"}]}]},
    "translations": {"translations": [{"iso_639_1": "en", "data": {"title": ""}},
                                      {"iso_639_1": "hi", "data": {"title": "टेस्ट फ़िल्म"}}]},
    "watch/providers": {"results": {"IN": {"link": "https://tmdb/watch", "flatrate": [{"provider_name": "Netflix"}],
                                           "rent": [{"provider_name": "Apple TV"}, {"provider_name": "Unknown Box"}]}}},
}
WD_FILM = {"Q100": {"labels": {"en": {"value": "Test Film"}, "hi": {"value": "टेस्ट फ़िल्म (विकि)"}}, "sitelinks": {"enwiki": {"title": "Test Film (2024 film)"}},
                    "claims": {
    "P577": [{"mainsnak": {"datavalue": {"value": {"time": "+2024-03-08T00:00:00Z"}}}}],
    "P2047": [{"mainsnak": {"datavalue": {"value": {"amount": "+154", "unit": "http://www.wikidata.org/entity/Q7727"}}}}],
    "P136": [{"mainsnak": {"datavalue": {"value": {"id": "Q1"}}}}],
    "P364": [{"mainsnak": {"datavalue": {"value": {"id": "Q2"}}}}],
    "P495": [{"mainsnak": {"datavalue": {"value": {"id": "Q3"}}}}],
    "P57": [{"mainsnak": {"datavalue": {"value": {"id": "Q4"}}}}],
    "P161": [{"mainsnak": {"datavalue": {"value": {"id": "Q5"}}},
              "qualifiers": {"P4633": [{"datavalue": {"value": {"text": "Inspector Rao"}}}]}}],
    "P345": [{"mainsnak": {"datavalue": {"value": "tt7654321"}}}],
    "P4947": [{"mainsnak": {"datavalue": {"value": "555"}}}],
}}}
WD_REFS = {"Q1": {"labels": {"en": {"value": "action film"}}}, "Q2": {"labels": {"en": {"value": "Hindi"}}},
           "Q3": {"labels": {"en": {"value": "India"}}},
           "Q4": {"labels": {"en": {"value": "Big Director"}}, "claims": {}},
           "Q5": {"labels": {"en": {"value": "Lead Star"}}, "claims": {
               "P4985": [{"mainsnak": {"datavalue": {"value": "9"}}}],
               "P18": [{"mainsnak": {"datavalue": {"value": "Lead Star.jpg"}}}]}}}
WIKI_TEXT = ("Test Film is a 2024 Indian Hindi-language action thriller film directed by Big Director. "
             "It was made on a budget of ₹80 crore. The film grossed ₹310 crore worldwide, including ₹250 crore in India.")


def handler(request: httpx.Request) -> httpx.Response:
    u = request.url
    host, p, q = u.host, u.path, dict(u.params)
    J = lambda o, s=200: httpx.Response(s, json=o)  # noqa: E731
    if host == "api.themoviedb.org":
        if STATE["tmdb_down"]:
            raise httpx.ConnectError("blocked")
        if p == "/3/search/movie":
            return J({"results": [{"id": 555, "title": "Test Film", "release_date": "2024-03-08", "popularity": 50},
                                  {"id": 556, "title": "Test Film", "release_date": "1990-01-01", "popularity": 2}]})
        if p == "/3/find/tt7654321":
            return J({"movie_results": [{"id": 555}]})
        if p == "/3/movie/555":
            return J(TMDB_MOVIE)
        return J({}, 404)
    if host == "en.wikipedia.org":
        if q.get("list") == "search":
            return J({"query": {"search": [{"title": "Test Film (2024 film)"}]}})
        if q.get("action") == "parse":
            return J({"parse": {"wikitext": "{{Infobox film\n| name = Test Film\n| budget = ₹80 crore\n| gross = ₹310 crore\n}}\nlead"}})
        if "extracts" in q.get("prop", ""):
            return J({"query": {"pages": [{"title": "Test Film (2024 film)", "extract": WIKI_TEXT,
                                           "thumbnail": {"source": "https://upload.wikimedia.org/wikipedia/en/p.jpg"}}]}})
    if host == "www.wikidata.org":
        if q.get("list") == "search":
            return J({"query": {"search": [] if "tt0000001" in q.get("srsearch", "") else [{"title": "Q100"}]}})
        if q.get("action") == "wbgetentities":
            if q.get("sites") == "enwiki":
                return J({"entities": {"Q100": {}}})
            ids = q.get("ids", "").split("|")
            return J({"entities": {i: (WD_FILM | WD_REFS).get(i, {}) for i in ids}})
    if host == "google.serper.dev":
        return J({"organic": [{"title": "Box office", "link": "https://boxoffice.example.com/test-film", "snippet": ""},
                              {"title": "yt", "link": "https://www.youtube.com/watch?v=1", "snippet": ""}]})
    if host == "boxoffice.example.com":
        return httpx.Response(200, headers={"content-type": "text/html"},
                              text="<html><body><p>Test Film is declared a Superhit. Opening day ₹20 crore. "
                                   "Streaming on Amazon Prime Video from 3 May.</p></body></html>")
    if host == "www.omdbapi.com":
        return J({"Response": "True", "imdbRating": "8.1", "Runtime": "154 min", "Plot": "N/A"})
    if host == "api.openai.com":
        if p == "/v1/models":
            return J({"data": [{"id": "gpt-test-nano"}]})
        prompt = json.loads(request.content)["messages"][1]["content"]
        STATE["prompts"].append(prompt)
        if prompt.startswith("Write each English text"):
            hi = {"Lead Star": "लीड स्टार", "Inspector Rao": "इंस्पेक्टर राव", "Side Star": "साइड स्टार",
                  "Smuggler": "तस्कर", "Big Director": "बिग डायरेक्टर", "Filmfare Awards": "फिल्मफेयर अवॉर्ड्स",
                  "Best Film": "सर्वश्रेष्ठ फिल्म", "Test Film": "टेस्ट फिल्म", "Tune Maker": "Tune Maker"}
            texts = json.loads(prompt.split("TEXTS:\n", 1)[1])
            out = {"items": {t: hi[t] for t in texts if t in hi}}
            return J({"choices": [{"message": {"content": json.dumps(out, ensure_ascii=False)}}]})
        if prompt.startswith("Film:"):
            out = {"releaseDate": "", "duration": "", "country": "", "certification": "UA", "genres": [], "languages": [],
                   "cast": [], "crew": [], "ott": [{"platform": "Amazon Prime Video"}, {"platform": "Fake TV"}],
                   "boxOffice": {"budget": "₹80 crore", "opening": "₹20 crore", "domestic": "₹250 crore",
                                 "worldwideCollection": "₹310 crore", "verdict": "Superhit",
                                 "description": "Grossed ₹310 crore worldwide."}}
        else:
            out = {"description": "Test Film is a 2024 Hindi action thriller.\n\n## Plot\nA cop hunts a smuggler.",
                   "metadescription": "A 2024 Hindi action thriller directed by Big Director, starring Lead Star as a cop chasing a smuggler across Mumbai.",
                   "faqs": [{"question": "When was Test Film released?", "answer": "On 8 March 2024."}, {"question": "", "answer": "x"}]}
        return J({"choices": [{"message": {"content": json.dumps(out)}}]})
    return httpx.Response(404)


_Real = httpx.AsyncClient
m.httpx.AsyncClient = lambda **kw: _Real(transport=httpx.MockTransport(handler), **kw)

# ---- helpers
assert m.parse_movie_ident("Don (2006)") == ("name", "Don", 2006)
assert m.parse_movie_ident("https://www.imdb.com/title/tt0461936/") == ("imdb", "tt0461936", None)
assert m.parse_movie_ident("https://www.themoviedb.org/movie/20453-3-idiots") == ("tmdb", "20453", None)
assert m.parse_movie_ident("3 Idiots") == ("name", "3 Idiots", None)
assert m.platform_of("Netflix Basic with Ads") == "Netflix" and m.platform_of("Disney+ Hotstar") == "JioHotstar"
assert m.platform_of("Unknown Box") is None
assert m.verdict_of("Super Hit") == "Superhit" and m.verdict_of("decent") is None
assert m.release_type("2999-01-01", "Released", TODAY) == "upcoming" and m.release_type("2001-01-01", None, TODAY) == "released"
assert m.release_type(None, "Post Production", TODAY) == "upcoming"
assert m.meta_ok("A thriller.", "Test Film").startswith("Test Film:")
assert len(m.meta_ok("Test Film " + "word " * 60, "Test Film")) <= 160
print("HELPERS OK")

# ---- 1) TMDB path
r = asyncio.run(m.write_movie("Test Film", "en", "", with_awards=False))
assert r["ok"], r
f = r["fields"]
assert r["tmdb_id"] == "555" and r["imdb_id"] == "tt7654321"
assert f["title"] == "Test Film" and f["releaseDate"] == "2024-03-08" and f["releaseType"] == "released"
assert f["duration"] == "154 min" and f["country"] == "India" and f["trailer_id"] == "tr1"
assert r["age_rating"] == "UA"                                    # India certificate, not the US "R"
assert r["genres"] == ["Action", "Thriller"] and r["languages"] == ["Hindi"] and r["release_year"] == "2024"
assert [c["actor_name"] for c in r["cast"]] == ["Lead Star", "Side Star"] and r["cast"][0]["photo_url"].endswith("/l.jpg")
assert [(c["name"], c["role"]) for c in r["crew"]] == [("Big Director", "Director"), ("Tune Maker", "Music Director")]
assert f["where_to_watch"] == [{"platform": "Netflix", "watch_status": "subscription", "url": "https://tmdb/watch"},
                               {"platform": "Apple TV+", "watch_status": "rent", "url": "https://tmdb/watch"}]
assert f["boxOffice"] == [{"budget": "₹80 crore", "opening": "₹20 crore", "domestic": "₹250 crore",
                           "worldwideCollection": "₹310 crore", "verdict": "Superhit", "description": "Grossed ₹310 crore worldwide."}], f["boxOffice"]
assert r["media"]["poster_url"].endswith("w780/p.jpg") and r["media"]["backdrop_url"].endswith("w1280/b.jpg")
assert f["description"].startswith("Test Film is") and f["metadescription"].startswith("Test Film")
assert f["faqs"] == [{"question": "When was Test Film released?", "answer": "On 8 March 2024."}]
assert any("several films have this title" in n for n in r["notes"]), r["notes"]
assert r["report"]["searches"] <= 2 and r["report"]["source"] == "TMDB"
facts_prompt = next(p for p in STATE["prompts"] if p.startswith("Film:"))
assert "₹310 crore" in facts_prompt and "Superhit" in facts_prompt          # sources reached the AI
print("TMDB PATH OK")

# ---- 2) TMDB blocked: Wikidata + Wikipedia
STATE["tmdb_down"] = True
r = asyncio.run(m.write_movie("tt7654321", "hi", "", with_awards=False))
assert r["ok"], r
f = r["fields"]
assert r["report"]["source"] == "Wikidata" and r["tmdb_id"] == "555" and r["imdb_id"] == "tt7654321"
assert f["title"] == "टेस्ट फ़िल्म (विकि)" and f["title_en"] == "Test Film"      # Hindi movie: Wikidata Hindi label
assert f["releaseDate"] == "2024-03-08" and f["duration"] == "154 min"
assert r["genres"] == ["Action"] and r["languages"] == ["Hindi"] and f["country"] == "India"
assert r["cast"] == [{"actor_name": "लीड स्टार", "characterName": "इंस्पेक्टर राव", "tmdb_id": "9",       # Hindi movie
                      "photo_url": "https://commons.wikimedia.org/wiki/Special:FilePath/Lead_Star.jpg?width=300",
                      "actor_name_en": "Lead Star"}]
assert r["crew"][0]["name_en"] == "Big Director" and r["crew"][0]["role"] == "Director"
assert r["media"]["poster_url"] == "https://upload.wikimedia.org/wikipedia/en/p.jpg"   # Wikipedia poster
assert f["where_to_watch"] == [{"platform": "Amazon Prime Video", "watch_status": "subscription"}]  # "Fake TV" dropped
assert f["boxOffice"][0]["verdict"] == "Superhit" and f["language"] == "hi"
assert any("TMDB not reachable" in n for n in r["notes"]) and any("Wikidata" in n for n in r["notes"])
assert "Hindi (Devanagari script)" in STATE["prompts"][-1]
print("WIKIDATA FALLBACK OK")

# ---- 3) awards are added from movie_awards.find_awards
async def fake_awards(title, year, tmdb_id, existing, instructions=""):
    assert title == "Test Film" and year == 2024
    return {"award": [{"title": "Filmfare Awards", "category": "Best Film", "name": "Test Film", "year": 2025,
                       "awardStatus": "Won", "iconType": "gold"}], "notes": ["Sources: Wikipedia (1 table rows)"], "report": {}}
m.ma.find_awards = fake_awards
STATE["tmdb_down"] = False
r = asyncio.run(m.write_movie("Test Film (2024)", "en"))
assert r["fields"]["award"][0]["category"] == "Best Film" and any(n.startswith("Awards:") for n in r["notes"])
print("AWARDS OK")

# ---- 4) unknown film
STATE["tmdb_down"] = True
_old = handler
r = asyncio.run(m.write_movie("tt0000001", "en", with_awards=False))
assert r["ok"] is False and "not found" in r["error"]
print("NOT FOUND OK")

# ---- 5) IMDb rating (OMDb) + Hindi names
STATE["tmdb_down"] = False
m.ma.OMDB_KEY = "fake"
r = asyncio.run(m.write_movie("Test Film (2024)", "hi"))
assert r["imdb_rating"] == "8.1", r.get("imdb_rating")
c = r["cast"]
assert c[0]["actor_name"] == "लीड स्टार" and c[0]["actor_name_en"] == "Lead Star" and c[0]["characterName"] == "इंस्पेक्टर राव"
assert r["crew"][0] == {**r["crew"][0], "name": "बिग डायरेक्टर", "name_en": "Big Director"}
assert r["crew"][1]["name"] == "Tune Maker" and any("left in English" in n and "Tune Maker" in n for n in r["notes"])  # no Hindi form: kept
a = r["fields"]["award"][0]
assert (a["title"], a["category"], a["name"]) == ("फिल्मफेयर अवॉर्ड्स", "सर्वश्रेष्ठ फिल्म", "टेस्ट फ़िल्म")  # film = same Hindi title as the movie
r_en = asyncio.run(m.write_movie("Test Film (2024)", "en"))
assert r_en["cast"][0]["actor_name"] == "Lead Star" and "actor_name_en" not in r_en["cast"][0]  # English: unchanged
m.ma.OMDB_KEY = ""
r = asyncio.run(m.write_movie("Test Film (2024)", "en", with_awards=False))
assert r["imdb_rating"] is None and any("OMDB_API_KEY" in n for n in r["notes"])
# Hindi title: TMDB's Hindi translation; English title kept for the slug
r = asyncio.run(m.write_movie("Test Film (2024)", "hi", with_awards=False))
assert r["fields"]["title"] == "टेस्ट फ़िल्म" and r["fields"]["title_en"] == "Test Film"
assert r["fields"]["metadescription"].startswith("टेस्ट फ़िल्म")
assert any('Write the movie page text for "टेस्ट फ़िल्म"' in p for p in STATE["prompts"][-3:])
r = asyncio.run(m.write_movie("Test Film (2024)", "en", with_awards=False))
assert r["fields"]["title"] == "Test Film"                                 # English movie: unchanged
# TMDB down: Wikidata Hindi label
STATE["tmdb_down"] = True
r = asyncio.run(m.write_movie("tt7654321", "hi", with_awards=False))
assert r["fields"]["title"] == "टेस्ट फ़िल्म (विकि)" and r["fields"]["title_en"] == "Test Film"
# no Hindi title anywhere: AI transliteration, with a CHECK note
STATE["tmdb_down"] = False
TMDB_MOVIE["translations"] = {"translations": []}
r = asyncio.run(m.write_movie("Test Film (2024)", "hi", with_awards=False))
assert r["fields"]["title"] == "टेस्ट फिल्म" and any("written by AI" in n for n in r["notes"]), r["fields"]["title"]
print("IMDB RATING + HINDI NAMES OK")
# ---- 6) meta description fallback (from facts) + searches by need + upcoming cast
F = {"releaseDate": "2025-12-05", "releaseType": "released", "genres": ["Action"], "imdb_rating": "8.4",
     "cast": [{"actor_name": "Ranveer Singh"}, {"actor_name": "Akshaye Khanna"}], "crew": [{"name": "Aditya Dhar", "role": "Director"}],
     "where_to_watch": [{"platform": "Netflix"}], "boxOffice": {"worldwideCollection": "₹1,300 crore"}}
assert m.meta_ok("Short.", "Dhurandhar", F) == ("Dhurandhar (2025): Ranveer Singh and Akshaye Khanna in an action film - cast, story, "
                                               "box office collection, IMDb rating and where to watch on Netflix.")
import seo_meta
hi_meta = m.meta_ok("", "धुरंधर", F, "hi")
assert "एक्शन" in hi_meta and not seo_meta.check(hi_meta, "धुरंधर", seo_meta.MOVIE_INTENTS, "hi"), hi_meta     # Hindi genre, passes check
U = {"releaseDate": "2026-11-08", "releaseType": "upcoming", "genres": ["Drama"],
     "cast": [{"actor_name": "Ranbir Kapoor"}, {"actor_name": "Sai Pallavi"}], "crew": [{"name": "Nitesh Tiwari", "role": "Director"}]}
assert m.meta_ok("", "Ramayana", U).endswith("releasing 8 November 2026.")
assert m.meta_ok("", "रामायण", U, "hi").endswith("8 नवंबर 2026 को रिलीज़ होगी।")
good = "Dhurandhar (2025): Ranveer Singh's spy thriller - cast, story, box office collection, IMDb rating and where to watch on Netflix."
assert m.meta_ok(good, "Dhurandhar", F) == good
assert m.queries_for("Ramayana", 2026, True, {"releaseType": "upcoming", "cast": []}) == [
    "Ramayana 2026 film star cast actors and characters", "Ramayana 2026 film release date trailer cast announced"]
assert m.missing_items({**U, "cast": U["cast"][:1]}) == ["duration", "country", "certification", "languages", "cast"]  # no box office / OTT
got = m.apply_ai_facts({**m.EMPTY_FACTS, **U, "cast": [{"actor_name": "Ranbir Kapoor", "tmdb_id": "1", "photo_url": "x"}]},
                       {"cast": [{"actor_name": "Ranbir Kapoor"}, {"actor_name": "Sai Pallavi", "characterName": "Sita"},
                                 {"actor_name": "Yash", "characterName": "Ravana"}]}, TODAY, [])
assert [(p["actor_name"], p.get("tmdb_id")) for p in got["cast"]] == [("Ranbir Kapoor", "1"), ("Sai Pallavi", ""), ("Yash", "")]
print("META + UPCOMING CAST OK")
print("ALL MOVIE TESTS OK")
