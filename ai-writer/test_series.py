"""Offline tests for series.py (fake TMDB, TVmaze, OMDb, OpenAI). Run: python test_series.py"""
import asyncio
import json
import re

import httpx

import celebrity as cel
import series as sr

cel.TMDB_KEY, cel.OPENAI_API_KEY, sr.ma.OMDB_KEY, sr.RETRY_WAIT = "SECRETKEY", "fake", "fake", 0
cel.CELEBRITY_MODEL = "gpt-test-nano"
S: dict = {}


def reset(**kw):
    S.clear()
    S.update({"tmdb": 200, "tvmaze": 200, "calls": [], "ai": 0, "fail_season_once": False, "bad_ai": False, "wiki": 200, "wiki_search": False, "wiki_list": "", "wiki_html": ARTICLE, **kw})


IMDB = '<a href="https://www.imdb.com/title/tt6473300/">IMDb</a>'
ROWS = """<tr><td rowspan="2">1 December 2019</td><td rowspan="2">iReel Awards</td><td>Best Actor</td><td>Lead Star</td><td>Won</td></tr>
<tr><td>Best Writing</td><td>Pen One &amp; Pen Two</td><td>Nominated</td></tr>
<tr><td>5 December 2021</td><td>Filmfare OTT Awards</td><td>Best Actor</td><td>Lead Star</td><td>Won</td></tr>
<tr><td>2020</td><td>Filmfare OTT Awards</td><td>Best Actor</td><td>Lead Star</td><td>Won</td></tr>
<tr><td>2021</td><td>Asian Awards</td><td>Best Series</td><td>Mirzapur Season 1</td><td>Won</td></tr>
<tr><td>2021</td><td>Asian Awards</td><td>Best Music</td><td>Someone (Other Film)</td><td>Won</td></tr>
<tr><td>2012</td><td>Old Awards</td><td>Best Actor</td><td>Lead Star</td><td>Won</td></tr>
<tr><td>2021</td><td>New Awards</td><td>Best Actor</td><td>Lead Star</td><td>Pending</td></tr>"""
TABLE = f'<table class="wikitable"><tr><th>Date of ceremony</th><th>Award</th><th>Category</th><th>Recipient</th><th>Result</th></tr>{ROWS}</table>'
ARTICLE = TABLE + IMDB


def tv(lang="en-US"):
    return {"id": 77, "name": "Mirzapur", "overview": "A family rules Mirzapur for 20 years.", "tagline": "Power.", "first_air_date": "2018-11-16",
            "status": "Ended", "vote_average": 8.1, "vote_count": 500, "origin_country": ["IN"], "original_language": "hi",
            "spoken_languages": [{"iso_639_1": "hi", "english_name": "Hindi"}], "episode_run_time": [], "last_episode_to_air": {"runtime": 50},
            "production_companies": [{"name": "Excel"}], "genres": [{"name": "Crime"}, {"name": "Action & Adventure"}],
            "poster_path": "/p.jpg", "backdrop_path": "/b.jpg", "images": {"backdrops": [{"file_path": "/b.jpg"}, {"file_path": "/g.jpg"}]},
            "external_ids": {"imdb_id": "tt6473300", "tvdb_id": 1}, "content_ratings": {"results": [{"iso_3166_1": "US", "rating": "TV-MA"}]},
            "videos": {"results": [{"site": "YouTube", "type": "Trailer", "key": "yt"}]},
            "watch/providers": {"results": {"IN": {"link": "https://tmdb/w", "flatrate": [{"provider_name": "Amazon Prime Video"}]}}},
            "translations": {"translations": [{"iso_639_1": "hi", "data": {"name": "मिर्ज़ापुर", "overview": ""}}]},
            "reviews": {"results": [{"author": "bob", "content": "Nice", "author_details": {"rating": 8.5}}]},
            "credits": {"cast": [{"id": 1, "name": "Lead Star", "character": "Guddu"}], "crew": []},
            "seasons": [{"season_number": n, "episode_count": 2, "air_date": "2018-11-16" if n < 2 else "2020-10-23", "overview": "", "vote_average": 8} for n in (0, 1, 2)]}


def season(n):
    return {"credits": {"cast": [{"id": 1, "name": "Lead Star", "character": "Guddu", "profile_path": "/l.jpg"}],
                        "crew": [{"id": 5, "name": "Boss", "job": "Executive Producer"}]}, "videos": {"results": []},
            "watch/providers": {"results": {"IN": {"flatrate": [{"provider_name": "Amazon Prime Video"}]}}},
            "episodes": [{"episode_number": k, "name": f"Episode {k}", "overview": "Fight number 7.", "runtime": None, "air_date": "2018-11-16",
                          "vote_average": 0, "still_path": "/s.jpg", "crew": [{"id": 6, "name": "Dir One", "job": "Director"}]} for k in (1, 2)]}


MAZE = {"id": 9, "url": "https://www.tvmaze.com/shows/9", "name": "Mirzapur", "status": "Ended", "premiered": "2018-11-16", "language": "Hindi",
        "genres": ["Crime"], "averageRuntime": 50, "externals": {"imdb": "tt6473300"}, "webChannel": {"name": "Prime Video", "country": None},
        "_embedded": {"seasons": [{"number": 1, "premiereDate": "2018-11-16", "episodeOrder": 2}, {"number": 2, "premiereDate": "2020-10-22", "episodeOrder": 2}],
                      "episodes": [{"season": s, "number": k, "name": f"Real name {s}{k}", "airdate": "2018-11-16", "runtime": 45} for s in (1, 2) for k in (1, 2)],
                      "cast": [{"person": {"name": "Lead Star"}, "character": {"name": "Guddu"}}]}}


def handler(req: httpx.Request) -> httpx.Response:
    u = str(req.url)
    S["calls"].append(u)
    js = lambda d, c=200: httpx.Response(c, json=d)  # noqa: E731
    if "themoviedb" in u:
        if S["tmdb"] != 200:
            return js({}, S["tmdb"])
        if "/find/tt0000001" in u:
            return js({"movie_results": [{"title": "Some Film"}]})
        if "/find/tt0000002" in u:
            return js({"tv_episode_results": [{"id": 1}]})
        if "/find/" in u:
            return js({"tv_results": [{"id": 77}] if "tt6473300" in u else []})
        if "/search/tv" in u:
            return js({"results": [{"id": 77, "name": "Mirzapur", "first_air_date": "2018-11-16", "popularity": 5}]})
        m = re.search(r"/season/(\d+)", u)
        if m:
            if S["fail_season_once"] and m.group(1) == "2":
                S["fail_season_once"] = False
                return js({}, 429)
            return js(season(int(m.group(1))))
        return js(tv()) if "/tv/77" in u else js({}, 404)
    if "tvmaze" in u:
        if S["tvmaze"] != 200:
            return js({}, S["tvmaze"])
        if "/lookup/" in u:
            return httpx.Response(301, headers={"location": "https://api.tvmaze.com/shows/9"}) if "tt6473300" in u else js({}, 404)
        if "/search/" in u:
            return js([{"show": MAZE}])
        return js(MAZE)
    if "omdbapi" in u:
        return js({"Response": "True", "Type": "series", "imdbRating": "8.4", "imdbVotes": "90,123"})
    if "openai.com" in u:
        if req.method == "GET":
            return js({"data": [{"id": "gpt-test-nano"}]})
        S["ai"] += 1
        text = json.loads(req.content)["messages"][1]["content"]
        if "TEXTS:" not in text:
            return js({"choices": [{"message": {"content": json.dumps({"description": "हिंदी विवरण" if "Devanagari" in text else "AI text"})}}]})
        items = json.loads(text.split("TEXTS:\n")[1])
        pairs = items.items() if isinstance(items, dict) else [(t, t) for t in items]
        out = {k: "हिंदी " + ("" if S["bad_ai"] else " ".join(re.findall(r"\d+", t))) for k, t in pairs}
        return js({"choices": [{"message": {"content": json.dumps({"items": out})}}]})
    if "wikipedia" in u:
        q = req.url.params
        if S["wiki"] == 429:
            return httpx.Response(429, headers={"retry-after": "0"})
        if q["action"] == "query":
            if "titles" in q:
                return js({"query": {"pages": [{"title": "Mirzapur"}] if S["wiki_search"] else [{"title": "Mirzapur"}, {"title": "Mirzapur (TV series)"}, {"title": "Mirzapur (web series)", "missing": True}]}})
            return js({"query": {"search": [{"title": "Mirzapur (film)"}, {"title": "Mirzapur: The Show"}]}})
        page = q["page"]
        if page.startswith("List of") and S["wiki_list"]:
            return js({"parse": {"text": S["wiki_list"]}})
        if page in ("Mirzapur (TV series)", "Mirzapur: The Show"):
            return js({"parse": {"text": S["wiki_html"]}})
        return js({"parse": {"text": "<p>A city. <a href='https://www.imdb.com/title/tt7777777/'>x</a></p>"}} if page == "Mirzapur" else {"error": {"code": "missingtitle"}})
    return js({}, 500)


Real = httpx.AsyncClient
httpx.AsyncClient = lambda **kw: Real(transport=httpx.MockTransport(handler), **kw)
run = lambda name, kind="web-series", langs=("en", "hi"), **kw: asyncio.run(sr.write_series(name, kind, list(langs), **kw))  # noqa: E731
has = lambda notes, t: any(t in n for n in notes)  # noqa: E731

# 1) one request: one research run, an English and a Hindi version
reset()
r = run("tt6473300")
en, hi = r["versions"]
assert [v["fields"]["language"] for v in r["versions"]] == ["en", "hi"]
assert sum("/tv/77?" in c for c in S["calls"]) == 1, "researched once"
assert en["fields"]["title"] == "Mirzapur" and hi["fields"]["title"] == "मिर्ज़ापुर" and hi["fields"]["title_en"] == "Mirzapur"
assert en["fields"]["rating"] == 8.4 and en["fields"]["total_votes"] == 90123
assert en["genres"] == ["Crime", "Action", "Adventure"] and en["fields"]["country"] == "India"
assert en["fields"]["age_rating"] is None and has(r["notes"], "Indian age rating")       # US rating not used
s1 = en["seasons"][0]
assert len(en["seasons"]) == 2 and s1["platform"] == "Amazon Prime Video" and s1["watch_status"] == "Subscription"
assert [c["role"] for c in s1["crew"]] == ["Director"]                                     # no Executive Producer as Producer
assert s1["episodes_list"][0]["title"] == "Real name 11" and s1["episodes_list"][0]["duration"] == "45 min"
assert has(r["notes"], "season 2 date: TMDB says 2020-10-23, TVmaze says 2020-10-22")
assert has(r["notes"], "OK same in TMDB and TVmaze: release date, number of seasons")
# 2) no English sentences on the Hindi version
dev = sr.mv.DEVANAGARI.search
h1 = hi["seasons"][0]
assert dev(hi["fields"]["description"]) and "20" in hi["fields"]["description"]
assert all(dev(e["title"]) and dev(e["description"]) for e in h1["episodes_list"])
assert dev(h1["cast"][0]["name"]) and h1["cast"][0]["name_en"] == "Lead Star"
assert all(dev(q["question"]) and dev(q["answer"]) for q in hi["fields"]["faqs"]) and hi["reviews"] == []
assert en["seasons"][0]["cast"][0]["name"] == "Lead Star", "English version untouched"
for v in r["versions"]:
    assert len(v["fields"]["metadescription"]) <= 150, v["fields"]["metadescription"]
# 3) a translation that loses a number is refused; without a key the Hindi text stays empty
reset(bad_ai=True)
r = run("77")
assert r["versions"][1]["fields"]["description"] == "" and has(r["versions"][1]["notes"], "left empty")
cel.OPENAI_API_KEY = ""
reset()
r = run("77")
assert r["ok"] and r["versions"][1]["fields"]["description"] == "" and r["versions"][0]["fields"]["description"] and S["ai"] == 0
cel.OPENAI_API_KEY = "fake"
# 4) TMDB down: TVmaze alone. Both down: an error that never shows the key
reset(tmdb=503)
r = run("tt6473300", langs=["en"])
assert r["report"]["source"] == "TVmaze + OMDb + Wikipedia" and r["versions"][0]["seasons"][0]["cast"][0]["name"] == "Lead Star" and has(r["notes"], "TMDB did not answer")
reset(tmdb=503, tvmaze=503)
r = run("tt6473300")
assert not r["ok"] and r["down"] and "SECRETKEY" not in json.dumps(r)
# 5) wrong IDs are refused, busy answers are retried
reset()
assert "is a film" in run("tt0000001")["error"] and "one episode" in run("tt0000002")["error"]
assert not run("tt9999999")["ok"] and "Movie Automation" in run("https://www.themoviedb.org/movie/5-x")["error"]
assert "Did you mean" in run("Mirza")["error"]
reset(fail_season_once=True)
assert len(run("https://www.themoviedb.org/tv/77-mirzapur", langs=["en"])["versions"][0]["seasons"][1]["episodes_list"]) == 2
# 6) by name, and the optional AI description
r = run("Mirzapur (2018)", write_text=True)
assert r["versions"][0]["fields"]["description"] == "AI text" and r["versions"][1]["fields"]["description"] == "हिंदी विवरण"
# 7) awards: only from the article with the same IMDb ID, on the right season, in both languages
aw = lambda v: [[tuple(a.values()) for a in s.get("awards") or []] for s in v["seasons"]]  # noqa: E731
reset()
r = run("tt6473300")
en, hi = r["versions"]
assert aw(en) == [[("iReel Awards", "Best Actor", "Lead Star", "2019", True), ("Asian Awards", "Best Series", "Mirzapur", "2021", True),
                   ("iReel Awards", "Best Writing", "Pen One, Pen Two", "2019", False)],
                  [("Filmfare OTT Awards", "Best Actor", "Lead Star", "2020", True), ("Filmfare OTT Awards", "Best Actor", "Lead Star", "2021", True)]], aw(en)
assert all(dev(x) for s in aw(hi) for a in s for x in a[:3]) and hi["seasons"][0]["awards"][1]["award_winnerName"] == "मिर्ज़ापुर"
assert hi["seasons"][0]["awards"][0]["award_winnerName"] == hi["seasons"][0]["cast"][0]["name"]
url = "https://en.wikipedia.org/wiki/Mirzapur_(TV_series)"
assert url in r["report"]["sources"] and has(r["notes"], f"4 won, 1 nominated ({url})") and has(r["notes"], "season of 4 awards") and has(r["notes"], "2 award rows were left out")
assert not any("list=search" in c for c in S["calls"])
assert sr.sa.winner('Boss (for " The Laws of Gods and Men ") and Pen One & Two', "X") == 'Boss (for "The Laws of Gods and Men"), Pen One, Two'
assert sr.sa.winner("She – Season 2", "She") == "She" and sr.sa.winner("Shefali Shah (Season 1)", "She") == "Shefali Shah"
reset(wiki_search=True)                                                                     # found by search, still checked by IMDb ID
assert sum(map(len, aw(run("77", langs=["en"])["versions"][0]))) == 5
reset(wiki_html=TABLE + IMDB.replace("6473300", "1111111"))                                 # another series with this name
r = run("77")
assert aw(r["versions"][0]) == [[], []] and has(r["notes"], "MISSING awards: no Wikipedia article") and "Wikipedia" not in r["report"]["source"]
box = '<table class="infobox"><tr><th>No. of seasons</th><td>2</td></tr><tr><th>Release</th><td>16 November %s</td></tr></table>'
for start, count in (("2018", 5), ("2003", 0)):                                              # article without an IMDb link
    reset(wiki_html=TABLE + box % start)
    assert sum(map(len, aw(run("77", langs=["en"])["versions"][0]))) == count, start
reset(wiki_html=IMDB)
assert has(run("77")["notes"], "no awards table")
reset(wiki_html=IMDB + '<a href="/wiki/List_of_awards_and_nominations_received_by_Mirzapur_(TV_series)">l</a>', wiki_list=TABLE)
assert sum(map(len, aw(run("77", langs=["en"])["versions"][0]))) == 5
reset(wiki=429)
r = run("77")
assert r["ok"] and has(r["notes"], "Wikipedia did not answer (HTTP 429)") and not has(r["notes"], "MISSING awards")
print("meta en:", en["fields"]["metadescription"], "\nmeta hi:", hi["fields"]["metadescription"])
print(json.dumps(en["fields"]["faqs"][:3], ensure_ascii=False), json.dumps(hi["fields"]["faqs"][:3], ensure_ascii=False))
print("ALL OK")
