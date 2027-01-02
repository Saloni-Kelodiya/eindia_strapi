"""Offline tests for the v2 celebrity writer (IDs, images, posters, professions, co-stars, FAQs).
All network calls are mocked. Run: python test_celebrity_v2.py"""
import sys, os, asyncio
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from datetime import date
import httpx
import celebrity as c

# 1) input parsing: name, IMDb id, TMDB id / TMDB link
assert c.parse_ident("nm1234567") == ("imdb", "nm1234567")
assert c.parse_ident("https://www.imdb.com/name/nm1234567/") == ("imdb", "nm1234567")
assert c.parse_ident("224513") == ("tmdb", "224513")
assert c.parse_ident("https://www.themoviedb.org/person/224513-shraddha-kapoor") == ("tmdb", "224513")
assert c.parse_ident("Shraddha Kapoor") == ("name", "Shraddha Kapoor")
print("IDENT OK")

PERSON = {
    "id": 77, "name": "Test Star", "gender": 1, "known_for_department": "Acting", "popularity": 30,
    "biography": "Test Star is an Indian actress.", "birthday": "1987-03-03", "deathday": None,
    "place_of_birth": "Mumbai, India", "profile_path": "/main.jpg", "also_known_as": ["TS", "टेस्ट स्टार"],
    "images": {"profiles": [{"file_path": "/main.jpg", "vote_average": 5}, {"file_path": "/second.jpg", "vote_average": 4}]},
    "tagged_images": {"results": [{"file_path": "/portrait.jpg", "aspect_ratio": 0.667, "image_type": "profile", "vote_average": 9},
                                  {"file_path": "/still.jpg", "aspect_ratio": 1.778, "image_type": "still", "vote_average": 6},
                                  {"file_path": "/wide.jpg", "aspect_ratio": 1.778, "image_type": "backdrop", "vote_average": 5}]},
    "movie_credits": {
        "cast": [{"id": 1, "title": "First Hit", "release_date": "2013-04-26", "poster_path": "/p1.jpg", "popularity": 20},
                 {"id": 2, "title": "Big Film", "release_date": "2018-08-31", "poster_path": "/p2.jpg", "popularity": 30},
                 {"id": 3, "title": "Next One", "release_date": "2027-05-01", "poster_path": "/p3.jpg", "character": "Lead"}],
        "crew": [{"job": "Playback Singer"}, {"job": "Playback Singer"}, {"job": "Producer"}]},
    "tv_credits": {"cast": [], "crew": []},
    "external_ids": {"imdb_id": "nm1234567", "instagram_id": "teststar"},
}
calls = []


async def fake_tmdb_get(client, path, **params):
    calls.append(path)
    if path == "/find/nm1234567":
        return {"person_results": [{"id": 77}]}
    if path == "/person/77":
        assert "images" in params.get("append_to_response", "")
        return PERSON
    if path == "/movie/1/credits":
        return {"cast": [{"id": 77, "name": "Test Star"}, {"id": 9, "name": "Co Star"}, {"id": 8, "name": "Other"}]}
    if path == "/movie/2/credits":
        return {"cast": [{"id": 9, "name": "Co Star"}]}
    return None


async def run_lookup():
    c.TMDB_KEY, c.tmdb_get = "k", fake_tmdb_get
    async with httpx.AsyncClient() as client:
        return await c.tmdb_lookup(client, "", ("imdb", "nm1234567"))

t = asyncio.run(run_lookup())
assert t["id"] == 77 and t["imdb_id"] == "nm1234567"
assert t["avatar_url"] == "https://image.tmdb.org/t/p/w500/main.jpg"
assert t["bg_url"] == "https://image.tmdb.org/t/p/w1280/wide.jpg"            # 16:9 backdrop, never the 2:3 profile photo
assert t["name_hi"] == "टेस्ट स्टार"                                             # Hindi name from TMDB also_known_as
assert c.backdrop_16x9([{"file_path": "/p.jpg", "aspect_ratio": 0.667}]) is None  # no 16:9 image -> empty
assert t["professions"] == ["Actress", "Singer"]                               # producer done once: not listed
assert t["costars"] == [] and t["female"] is True     # co-stars are no longer collected (no extra TMDB calls)
assert [m["poster_url"] for m in t["movies"]] == ["https://image.tmdb.org/t/p/w342/p1.jpg", "https://image.tmdb.org/t/p/w342/p2.jpg"]
assert t["upcoming"][0]["poster_url"].endswith("/p3.jpg") and t["upcoming"][0]["release_date"] is None
print("TMDB V2 OK")

# 2) fields: FAQs in their own field, timeline / upcoming posters, popularname fallback
raw = {"name": "Test Star", "bio_markdown": "word " * 400,
       "career_timeline": [{"year": "2013", "title": "Debut as lead in First Hit"}, {"year": "2015", "title": "Award season"}],
       "upcoming_projects": [{"title": "Next One", "projecttype": "Movie", "source_url": t["url"], "status_description": "TMDB lists a release in 2027-05; not officially confirmed"}],
       "faqs": [{"question": "Who is Test Star?", "answer": "An Indian actress."}]}
wiki = {"title": None, "url": None, "birthdate": "1987-03-03", "deathdate": None, "spouse": None}
f, notes = c.build_fields(raw, "Test Star", "English", wiki, {t["url"]}, t)
assert f["faqs"][0] == {"question": "Who is Test Star?", "answer": "An Indian actress."}
assert any(q["question"] == "When was Test Star born?" and "1987-03-03" in q["answer"] for q in f["faqs"])
assert f["carrerTimeline"][0]["poster_url"].endswith("/p1.jpg") and f["carrerTimeline"][1]["poster_url"] is None
assert f["upcomingprojects"][0]["poster_url"].endswith("/p3.jpg")
assert f["popularname"] is None and f["trending"] is False      # TMDB alternate names are not nicknames
print("FIELDS V2 OK")

# 3) whole run by IMDb id: returns tmdb_id, media, professions, related
async def fake_wiki(client, name): return {"title": None, "url": None, "birthdate": None, "deathdate": None, "spouse": None}
async def no_pages(client, title, *a): return []
async def fake_search(client, q): return [{"title": "Bio", "url": "https://news.example/test-star", "snippet": "s"}]
async def fake_read(client, url, *a, **k): return "Test Star is an Indian actress and singer. " * 20
async def fake_ai(client, prompt):
    assert "Test Star" in prompt
    return dict(raw, professions=["singer", "Actress"], familyDetails={"father": "Big Dad", "spouse": "Mr Star (m. 2015)"})
c.wiki_facts, c.wiki_pages, c.wiki_award_rows = fake_wiki, no_pages, no_pages
c.search, c.read_page, c.call_ai = fake_search, fake_read, fake_ai
r = asyncio.run(c.write_profile("", "English", "", ("imdb", "nm1234567")))
assert r["ok"] and r["report"]["name"] == "Test Star", r
assert r["tmdb_id"] == "77" and r["media"]["avatar_url"].endswith("/main.jpg")
assert r["professions"] == ["Actress", "Singer"], r["professions"]                     # no duplicates
assert [x["relation"] for x in r["related"]] == ["Father: Big Dad", "Husband: Mr Star"], r["related"]
print("RUN BY IMDB ID OK")

# 4) unknown id -> clear error, no draft
async def none_get(client, path, **p): return {"person_results": []}
c.tmdb_get = none_get
r = asyncio.run(c.write_profile("", "English", "", ("imdb", "nm0000001")))
assert r["ok"] is False and "nm0000001" in r["error"]
print("UNKNOWN ID OK")

# 5) meta description: whole words, max 160, starts with / contains the name, rebuilt when missing
long_meta = "Test Star is an Indian actress and singer known for First Hit, Big Film and many other popular Hindi films that " \
            "became blockbusters across the country and abroad"
m = c.make_meta(long_meta, "Test Star")
assert len(m) <= 160 and m.endswith(".") and not m.endswith(" .") and "abroa" not in m, m
assert long_meta.startswith(m[:-1])                                   # cut at a word, never mid-word
m2 = c.make_meta("", "Test Star", "Actress and singer", "## Early life\nTest Star is an Indian actress who rose to fame with First Hit in 2013 and Big Film in 2018.")
assert m2.startswith("Test Star is an Indian actress") and len(m2) <= 160, m2
m3 = c.make_meta('"Bollywood star" with **many** hits, best known for First Hit and Big Film in Hindi cinema #actress', "Test Star")
assert m3.startswith("Test Star:") and '"' not in m3 and "*" not in m3 and "#" not in m3, m3
print("META OK")

# 6) the bio comes from the content pass (long), never the first-pass placeholder
assert c.build_fields({"bio_markdown": "leave empty: the biography is written in a later step"}, "X", "English",
                      {"title": None, "url": None, "birthdate": None, "deathdate": None, "spouse": None})[0]["Bio"] == ""
print("BIO PLACEHOLDER OK")

# 7) height in feet, nicknames, verified socials only
for given, want in [("173 cm", "5'8\""), ("1.73 m", "5'8\""), ("5 ft 8 in", "5'8\""), ("5′ 8″", "5'8\""),
                    ("5 feet 11 inches", "5'11\""), ("Height: 180cm", "5'11\""), ("tall", None), ("", None)]:
    assert c.height_feet(given) == want, (given, c.height_feet(given))
assert c.clean_nicknames(["Sallu, Bhaijaan; Salman Khan", "Sallu / Prem"], "Salman Khan") == "Sallu, Bhaijaan, Prem"
notes = []
socials = c.verified_socials([
    {"platform": "Instagram", "username": "beingsalmankhan", "profileurl": "https://www.instagram.com/beingsalmankhan/", "official_source": "TMDB external IDs"},
    {"platform": "Twitter", "username": "salmankhanfanclub", "profileurl": "https://x.com/salmankhanfanclub", "official_source": "Wikidata"},
    {"platform": "Facebook", "username": "salman", "profileurl": "https://www.facebook.com/salman", "official_source": "news site"}], notes)
assert [x["platform"] for x in socials] == ["Instagram"] and socials[0]["verified"] is True
assert any("only accounts confirmed by TMDB or Wikidata" in n for n in notes)
print("HEIGHT / NICKNAMES / SOCIALS OK")
# 8) family / personal gaps: placeholders count as empty
raw = {"familyDetails": {"father": "Not publicly disclosed", "spouse": "Swaroop Sampat", "children": "Aditya Rawal"},
       "personalLife": {"hometown": "", "religion": "Hindu", "education": "NMCC", "height": "5'7\"", "netWorth": "unknown"}}
assert c.personal_gaps(raw) == ["family.father", "family.mother", "family.brother", "family.sister", "personal.hometown", "personal.netWorth"]
assert c._fill_dict({"father": "Not publicly disclosed"}, {"father": "Dahyalal Rawal"}, ("father",))["father"] == "Dahyalal Rawal"
assert c.family_queries("Paresh Rawal")[0] == "Paresh Rawal father mother brother sister wife children family"
print("FAMILY GAPS OK")
# 9) meta description: too-short AI line -> built from verified facts (age, spouse, films)
facts = {"Birthdate": "1955-05-30", "familyDetails": {"spouse": "Swaroop Sampat (m. 1987)"},
         "personalLife": {"maritalStatus": " Married"}, "carrerTimeline": [{"title": "Hera Pheri"}, {"title": "OMG"}], "language": "en"}
from datetime import date as _d
meta = c.make_meta("Paresh Rawal is an actor.", "Paresh Rawal", facts=facts)
age = _d.today().year - 1955 - ((_d.today().month, _d.today().day) < (5, 30))
assert meta == f"Paresh Rawal biography: age {age}, wife Swaroop Sampat, Hera Pheri and OMG films, net worth, family and latest movies.", meta
assert c.make_meta("", "परेश रावल", facts={**facts, "language": "hi"}).endswith("परिवार और ताज़ा फिल्में।")
import seo_meta
# a long but generic AI line fails the CTR check (few search words) and is rebuilt from facts, with a note
notes = []
generic = "Paresh Rawal is a well-known Indian actor and politician who has worked in many Hindi films over several decades now."
assert seo_meta.check(generic, "Paresh Rawal", seo_meta.CELEB_INTENTS, "en")
assert c.make_meta(generic, "Paresh Rawal", facts=facts, notes=notes).startswith("Paresh Rawal biography: age")
assert any("Meta description rebuilt" in n for n in notes)
assert seo_meta.check("Discover Paresh Rawal biography: age, wife, family, movies, net worth and more about the veteran actor of Hindi cinema.",
                      "Paresh Rawal", seo_meta.CELEB_INTENTS, "en")                     # filler + wrong start
good = "Paresh Rawal biography: age 71, wife Swaroop Sampat, Hera Pheri and OMG films, Padma Shri winner, family, net worth and latest movies."
assert c.make_meta(good, "Paresh Rawal", facts=facts) == good                     # a good AI line is kept
print("META OK")
# 10) Hindi profile: name, family, personal life, award names in Hindi (verified Hindi name wins)
import hindi
SEEN = []
async def fake_to_hindi(texts, notes, what):
    SEEN.extend(t for t in texts if t)
    return {"Salim Khan": "सलीम खान", "Mumbai": "मुंबई", "Hindu": "हिंदू", "Filmfare Awards": "फिल्मफेयर अवॉर्ड्स",
            "Best Actor": "सर्वश्रेष्ठ अभिनेता", "Maine Pyar Kiya": "मैंने प्यार किया", "Salman Khan": "सलमान खान (AI)"}
hindi.to_hindi = fake_to_hindi
F = {"name": "Salman Khan", "language": "hi", "familyDetails": {"father": "Salim Khan", "mother": None},
     "personalLife": {"maritalStatus": "Single", "hometown": "Mumbai", "religion": "Hindu", "height": "5'8\""},
     "awards": [{"name": "Filmfare Awards", "category": "Best Actor", "project": "Maine Pyar Kiya", "year": "1990", "won": True}],
     "metadescription": "Salman Khan biography: age 60, Maine Pyar Kiya and Dabangg films, family, movies and latest news."}
notes = []
h = asyncio.run(c.hindi_profile(F, "Salman Khan", "सलमान ख़ान", notes))
assert h["name"] == "सलमान ख़ान" and h["name_en"] == "Salman Khan"           # TMDB / Wikidata Hindi name, not AI
assert "Salman Khan" not in SEEN                                               # name not sent to AI when known
assert h["familyDetails"]["father"] == "सलीम खान" and h["personalLife"]["hometown"] == "मुंबई"
assert h["personalLife"]["maritalStatus"] == "Single" and h["personalLife"]["height"] == "5'8\""   # fixed list / number kept
assert (h["awards"][0]["name"], h["awards"][0]["category"], h["awards"][0]["project"]) == ("फिल्मफेयर अवॉर्ड्स", "सर्वश्रेष्ठ अभिनेता", "मैंने प्यार किया")
assert h["metadescription"].startswith("सलमान ख़ान biography")
h2 = asyncio.run(c.hindi_profile(F, "Salman Khan", "", notes))
assert h2["name"] == "सलमान खान (AI)" and any("written by AI" in n for n in notes)  # no verified Hindi name: AI + CHECK
print("HINDI PROFILE OK")
print("ALL CELEBRITY V2 TESTS OK")
