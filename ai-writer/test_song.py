"""Offline tests for song.py (fake iTunes, Wikipedia, YouTube, Serper, OpenAI). Run: python test_song.py"""
import asyncio
import json

import httpx

import celebrity as cel
import seo_meta
import song as s

cel.OPENAI_API_KEY = "fake"
cel.SERPER_API_KEY = "fake"
cel.SERPAPI_KEYS = []
cel.CELEBRITY_MODEL = "gpt-test-nano"
STATE = {"itunes": True, "wiki": True, "prompts": [], "searches": []}

ART = "https://is1-ssl.mzstatic.com/image/thumb/Music/x.jpg/100x100bb.jpg"


def track(name, album, artist, day="2022-07-17", ms=268000):
    return {"trackName": name, "collectionName": album, "artistName": artist, "releaseDate": f"{day}T12:00:00Z",
            "trackTimeMillis": ms, "primaryGenreName": "Bollywood", "artworkUrl100": ART, "trackViewUrl": "https://music.apple.com/in/1"}


TRACKS = [track('Test Song (Lo-Fi Remix)', "Test Film", "Tune Maker"),
          track('Test Song (From "Test Film")', 'Test Song (From "Test Film") - Single', "Tune Maker, Voice One & Word Smith", "2022-09-01"),
          track("Test Song", "Test Film (Original Motion Picture Soundtrack)", "Tune Maker, Voice One & Word Smith"),
          track("Test Song", "Old Album", "Somebody Else", "1999-01-01"),
          track("Test Song Two", "Test Film", "Tune Maker")]
FILM_WIKITEXT = """{{Infobox film | name = Test Film}}
{{Track listing
| extra_column = Singer(s)
| all_music = [[Tune Maker]]
| title1 = Other Song | extra1 = Wrong Person | lyrics1 = Nobody | length1 = 3:00
| title2 = [[Test Song]]<ref>{{cite web|title=x}}</ref> | extra2 = [[Voice One (singer)|Voice One]], {{nowrap|Voice Two}} | lyrics2 = [[Word Smith]] | length2 = 4:28
}}"""


def handler(request: httpx.Request) -> httpx.Response:
    u = request.url
    host, p, q = u.host, u.path, dict(u.params)
    J = lambda o, st=200: httpx.Response(st, json=o)  # noqa: E731
    if host == "itunes.apple.com":
        if STATE.get("busy"):
            STATE["busy"] -= 1
            return J({}, 403)
        assert q["country"] == "IN" and q["entity"] == "song"
        return J({"results": TRACKS if STATE["itunes"] and "test song" in q["term"].lower() else []})
    if host == "en.wikipedia.org":
        if not STATE["wiki"]:
            return J({"query": {"search": []}})
        if q.get("list") == "search":
            return J({"query": {"search": [{"title": "Test Song (disambiguation)"}, {"title": "Test Film"}]}})
        if q.get("action") == "parse":
            return J({"parse": {"wikitext": FILM_WIKITEXT if q["page"] == "Test Film" else "x"}})
        return J({"query": {"pages": [{"title": "Test Film", "extract": "Test Film is a film. Test Song was released on the T-Series label."}]}})
    if host == "www.youtube.com":
        known = {"officialAAA": ("Test Song - Test Film | Voice One", "T-Series"), "fanuploadBB": ("Test Song full", "Random Uploads"),
                 "lyricalCCCC": ("Test Song Lyrical", "T-Series")}
        vid = q["url"][-11:]
        return J({"title": known[vid][0], "author_name": known[vid][1]}) if vid in known else J({}, 404)
    if host == "i.ytimg.com":
        return httpx.Response(200, content=b"x")
    if host == "google.serper.dev":
        STATE["searches"].append(json.loads(request.content)["q"])
        return J({"organic": [{"title": "Test Song", "link": f"https://www.youtube.com/watch?v={v}", "snippet": ""}
                              for v in ("fanuploadBB", "lyricalCCCC", "officialAAA")]
                  + [{"title": "Test Song - Voice One", "link": "https://open.spotify.com/track/abc?si=1", "snippet": "Test Film"},
                     {"title": "Test Song (Remix)", "link": "https://gaana.com/song/test-song-remix", "snippet": "Test Film"},
                     {"title": "Test Song", "link": "https://www.jiosaavn.com/song/test-song/Zz9", "snippet": "by Nobody Known"}]
                  + ([{"title": "Test Song - Song Download from Test Film - JioSaavn", "link": "https://www.jiosaavn.com/song/test-song-from-test-film/Ab1?autoplay=enabled", "snippet": ""},
                      {"title": "Test Song Again", "link": "https://gaana.com/song/test-song-again", "snippet": "Test Film"}]
                     if "site:jiosaavn.com" in STATE["searches"][-1] else [])
                  + [{"title": "Test Song credits", "link": "https://news.example.com/a", "snippet": ""},
                     {"title": "Unrelated", "link": "https://news.example.com/b", "snippet": ""}]} if STATE["searches"][-1].startswith("Test Song") else {"organic": []})
    if host == "news.example.com":
        assert p == "/a", "an unrelated page was read"
        return httpx.Response(200, headers={"content-type": "text/html"},
                              text="<p>Test Song is a Hindi song from Test Film sung by Voice One, music by Tune Maker, lyrics by Word Smith.</p>")
    if host == "api.openai.com":
        if p == "/v1/models":
            return J({"data": [{"id": "gpt-test-nano"}]})
        prompt = json.loads(request.content)["messages"][1]["content"]
        STATE["prompts"].append(prompt)
        if prompt.startswith("Write each English text"):
            hi = {"Test Song": "टेस्ट सॉन्ग", "Test Film": "टेस्ट फिल्म", "Voice One": "वॉयस वन", "Tune Maker": "ट्यून मेकर"}
            out = {"items": {t: hi[t] for t in json.loads(prompt.split("TEXTS:\n", 1)[1]) if t in hi}}
        elif prompt.startswith("Song:"):
            out = {"album": "Test Film", "singers": ["Voice One", "Made Up Singer"], "composers": ["Tune Maker"], "lyricists": ["Word Smith"],
                   "label": "T-Series", "languages": ["Hindi"] if STATE["wiki"] is False else [], "genres": ["Ignored"],
                   "releaseDate": "", "duration": "9:99"}
        else:
            hindi = "Language: Hindi" in prompt and not STATE.get("bad_hindi")
            out = {"body": ("टेस्ट सॉन्ग एक रोमांटिक गाना है। " if hindi else "Test Song is a romantic song from Test Film. ") * 6, "metadescription": "Discover this song!", "genres": ["romantic", "Made Up"]}
        return J({"choices": [{"message": {"content": json.dumps(out)}}]})
    return httpx.Response(404)


_Real = httpx.AsyncClient
s.httpx.AsyncClient = lambda **kw: _Real(transport=httpx.MockTransport(handler), **kw)
run = lambda *a: asyncio.run(s.write_song(*a))  # noqa: E731
names = lambda rows: [r["name"] for r in rows]  # noqa: E731

# ---- helpers
assert s.parse_song_ident("Kesariya - Brahmastra") == ("Kesariya", "Brahmastra", None) == s.parse_song_ident("Kesariya (Brahmastra)")
assert s.parse_song_ident("Kesariya | Arijit Singh") == ("Kesariya", "Arijit Singh", None)
assert s.parse_song_ident("Ta-Ra-Rum") == ("Ta-Ra-Rum", "", None)
assert s.parse_song_ident("https://youtu.be/BddP6PYo2gs?si=x") == ("", "", "BddP6PYo2gs")
assert s.parse_song_ident("https://www.youtube.com/watch?list=1&v=BddP6PYo2gs")[2] == "BddP6PYo2gs"
assert s.clean_title('Kesariya (From "Brahmastra")') == ("Kesariya", "Brahmastra")
assert s.clean_album("Animal (Original Motion Picture Soundtrack)") == "Animal" and s.clean_album('X (From "Y") - Single') == "Y"
assert s.mmss(268000) == "4:28" and s.mmss(None) is None and s.valid_duration("9:99") is None
assert s.split_names("[[Pritam]], [[A (singer)|Arijit Singh]] & {{hlist|X One|Y Two}}") == ["Pritam", "Arijit Singh", "X One", "Y Two"]
assert s.official_channel("T-Series", []) and s.official_channel("Voice One Official", ["Voice One"]) and not s.official_channel("Fan Zone", ["Voice One"])
assert s.video_titles("Kesariya Video Song | Brahmastra (Official)")[0] == ("Kesariya", "Brahmastra")
assert ("Test Song", "Test Film") in s.video_titles("Test Song - Test Film | Voice One")
OST = "{{Infobox album | type = soundtrack | artist = %s }}{{Track listing | extra_column = Singer(s) | title1 = [[Test Song]] | extra1 = Voice One }}"
ost = lambda artist: s.wiki_facts([{"kind": "album", "wikitext": OST % artist}], "Test Song")  # noqa: E731
assert ost("[[Tune Maker]]")["composers"] == ["Tune Maker"] and ost("[[Tune Maker]]")["singers"] == ["Voice One"]
assert not ost("[[Tune Maker]] and Second Maker").get("composers") and not ost("Various artists").get("composers")
# body: the format of the live pages, also when the AI returns headings, lists or notes on its sources
draft = """## About the Song
मंगल रंग फिल्म Ramayana का एक गीत है। इसे कुमार V (विषयसूची के अनुसार) ने गाया है।

## Singers and Music
**गायक और संगीत**
- इसका संगीत [ए. आर. रहमान](https://x.in/a) ने दिया है।
The official video is on YouTube.
यह जानकारी दिए गए तथ्यों पर आधारित है। गीत (हिंदी) मंगल रंगों की बात करता है।"""
assert s.house_body(draft, "मंगल रंग", "Ramayana", "hi") == (
    "**मंगल रंग** फिल्म **Ramayana** का एक गीत है। इसे कुमार V ने गाया है।\n\n"
    "इसका संगीत ए. आर. रहमान ने दिया है। गीत (हिंदी) मंगल रंगों की बात करता है।"), s.house_body(draft, "मंगल रंग", "Ramayana", "hi")
assert s.house_body("मंगल रंगों का गीत मंगल रंग।", "मंगल रंग", "", "hi") == "मंगल रंगों का गीत **मंगल रंग**।"
assert s.house_body("Dhoom Again is from Dhoom.", "Dhoom Again", "Dhoom", "en") == "**Dhoom Again** is from **Dhoom**."
assert s.house_body("Kesariya\nis #1. According to the credits, X sang it.", "Kesariya", "Kesariya", "en") == "**Kesariya** is #1."
assert s.house_body(None, "X", "", "en") == ""
facts = s.brief({"title": "X", "duration": "4:37", "label": "Super Cassettes Industries Private Limited", "video": {"title": "X (Official) | A | B", "channel": "T-Series"}})
assert "T-Series" in facts and not any(x in facts for x in ("4:37", "Super", "Official"))
print("HELPERS OK")

# ---- 1) iTunes + Wikipedia film page with a track listing
r = run("Test Song", "en")
f = r["fields"]
assert r["ok"] and f["title"] == "Test Song" and f["album"] == "Test Film" and f["duration"] == "4.28"
assert f["releaseDate"] == "2022-07-17", f["releaseDate"]                       # earliest date of the same recording, not the re-release
assert names(r["singers"]) == ["Voice One", "Voice Two"], r["singers"]          # from the right row of the track listing
assert names(r["artists"]) == ["Tune Maker", "Word Smith"] and r["genres"] == ["Romantic"] and r["category"] == "Bollywood"
assert r["platforms"] == [{"name": "YouTube", "url": "https://www.youtube.com/watch?v=officialAAA"},
                          {"name": "Spotify", "url": "https://open.spotify.com/track/abc"},
                          {"name": "Apple Music", "url": "https://music.apple.com/in/1"},
                          {"name": "Jiosaavn", "url": "https://www.jiosaavn.com/song/test-song-from-test-film/Ab1"}], r["platforms"]   # remix / other song skipped
assert any(n.startswith("MISSING links: Gaana ") for n in r["notes"])
assert "maxresdefault" in r["thumbnail_url"]   # label channel, full video
assert any("other songs have this title" in n and "Old Album" in n for n in r["notes"]), r["notes"]
assert f["metadescription"].startswith("Test Song") and not seo_meta.check(f["metadescription"], "Test Song", seo_meta.SONG_INTENTS, "en"), f["metadescription"]
assert r["report"]["searches"] <= s.MAX_SEARCHES and len(STATE["searches"]) == 3, STATE["searches"]     # credits known: video, music sites, then Gaana alone
assert "NEVER quote" in STATE["prompts"][-1]
print("ITUNES + WIKIPEDIA OK")

# ---- 2) hint picks the other song
r = run("Test Song - Old Album", "en")
assert r["fields"]["album"] == "Old Album" and r["fields"]["releaseDate"] == "1999-01-01"
print("HINT OK")

# ---- 3) no Wikipedia: AI fills gaps from pages; invented names are dropped
STATE.update(wiki=False)
r = run("Test Song", "en")
assert names(r["singers"]) == ["Voice One"] and r["languages"] == ["Hindi"], r
assert any("Made Up Singer" in n for n in r["notes"]) and r["fields"]["duration"] == "4.28"
print("AI GAPS OK")

# ---- 4) Hindi page
r = run("Test Song", "hi")
assert r["fields"]["title"] == "टेस्ट सॉन्ग" and r["fields"]["title_en"] == "Test Song" and r["fields"]["language"] == "hi"
assert r["singers"] == [{"name": "वॉयस वन", "name_en": "Voice One"}]
assert r["fields"]["metadescription"].startswith("टेस्ट सॉन्ग") and "Devanagari" in STATE["prompts"][-1]
STATE.update(wiki=True)
STATE["searches"].clear()
both = asyncio.run(s.write_songs("Test Song", ["en", "hi"]))["versions"]
assert [v["fields"]["language"] for v in both] == ["en", "hi"] and len(STATE["searches"]) == 3      # researched once
assert both[0]["fields"]["title"] == "Test Song" and both[0]["fields"]["body"].startswith("**Test Song** is a romantic song from **Test Film**. Test Song is")
assert both[1]["fields"]["title"] == "टेस्ट सॉन्ग" and both[1]["fields"]["body"].startswith("**टेस्ट सॉन्ग** एक")
same = ("platforms", "genres", "category", "thumbnail_url", "languages")
assert all(both[0][k] == both[1][k] for k in same) and both[0]["fields"]["releaseDate"] == both[1]["fields"]["releaseDate"]
STATE["bad_hindi"] = True                                    # English text for the Hindi page is not saved
both = asyncio.run(s.write_songs("Test Song", ["en", "hi"]))["versions"]
assert both[0]["fields"]["body"] and both[1]["fields"]["body"] is None and any("not written in Hindi" in n for n in both[1]["notes"])
assert not any("not written in" in n for n in both[0]["notes"])
STATE.update(bad_hindi=False, wiki=False)
print("HINDI + BOTH LANGUAGES OK")

# ---- 5) YouTube link, no OpenAI key, not found
r = run("https://youtu.be/officialAAA", "en")
assert r["fields"]["title"] == "Test Song" and r["platforms"][0]["url"].endswith("officialAAA")
cel.OPENAI_API_KEY = ""
r = run("Test Song", "en")
assert r["singers"] == [] and names(r["artists"]) == ["Tune Maker", "Voice One", "Word Smith"] and r["fields"]["body"] is None
assert any("singer unknown" in n for n in r["notes"])
# iTunes busy: retried, then named in the error
s.get_retry.__defaults__ = ((0, 0),)
STATE["busy"] = 2
assert run("Test Song", "en")["report"]["source"] == "iTunes"
STATE.update(busy=99, wiki=False)
assert "too many requests" in run("Zzz Nothing", "en")["error"]
STATE["busy"] = 0
STATE["itunes"] = False
r = run("Zzz Nothing", "en")
assert r["ok"] is False and "not found" in r["error"]
assert run("https://youtu.be/missingXXXX", "en")["ok"] is False
print("LINK / NO KEY / NOT FOUND OK")
print("ALL SONG TESTS OK")
