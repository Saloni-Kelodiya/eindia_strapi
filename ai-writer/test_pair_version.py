"""Offline tests for pair_version.py (Hindi / English version from the same research, title + outlet rules)."""
import asyncio

import main
import pair_version as pv

EN = {
    "h1": "Aaradhya Bachchan Dances at DAIS Annual Day",
    "meta_title": "Aaradhya Bachchan Annual Day Dance at DAIS",
    "meta_description": "Aaradhya Bachchan danced to Jai Jai Shiv Shankar at the DAIS annual day on 19 December 2026.",
    "slug": "aaradhya-bachchan-annual-day-dance",
    "keywords": ["aaradhya bachchan dance", "dais annual day"],
    "content_markdown": ("**Aaradhya Bachchan danced at the DAIS annual day** on 19 December 2026.\n\nShe performed to a 1974 classic.\n\n"
                         "## Aaradhya Bachchan Performs at DAIS\n\n```embed\n<blockquote class=\"instagram-media\"></blockquote>\n```\n\n"
                         "The school event drew 500 guests.\n\n## Why the Song Worked\n\nThe song is from 1974.\n\n"
                         "## Final Verdict\n\nA viral moment."),
    "faqs": [{"question": "Where did she dance?", "answer": "At DAIS."}] * 4,
}
CMS = {"main_category": "news", "category": "Bollywood", "typecontent": "CelebrityNews", "tags": ["Aaradhya Bachchan"],
       "language": "en", "title": "x", "h1_title": "x", "meta_description": "x", "summary": "x", "meta_keywords": "x"}

BAD = {  # Hinglish, a number missing, "video" + an outlet in the titles, outlet in the body, ** in FAQs
    "h1": "आराध्या बच्चन का स्कूल डांस Video", "meta_title": "Pinkvilla: आराध्या बच्चन डांस", "meta_description": "आराध्या",
    "slug": "aaradhya-bachchan-annual-day-dance", "keywords": ["आराध्या बच्चन डांस वीडियो"],
    "content_markdown": ("**आराध्या बच्चन** ने school annual day function पर dance performance दी, Pinkvilla के मुताबिक।\n\n"
                         "## आराध्या का परफॉर्मेंस\n\nकार्यक्रम में 500 मेहमान थे।\n\n## गाना क्यों चला\n\nगाना 1974 का है।\n\n## आखिरी बात\n\nवायरल पल।"),
    "faqs": [{"question": "**कहाँ**?", "answer": "DAIS में।"}] * 4,
}
GOOD = {
    "h1": "आराध्या बच्चन ने स्कूल फंक्शन में किया डांस", "meta_title": "आराध्या बच्चन का स्कूल फंक्शन डांस",
    "meta_description": "आराध्या बच्चन ने 19 दिसंबर 2026 को धीरूभाई अंबानी इंटरनेशनल स्कूल के वार्षिक समारोह में 1974 के गाने पर डांस किया।",
    "slug": "Aaradhya Bachchan School Function Dance!", "keywords": ["आराध्या बच्चन डांस", "आराध्या स्कूल फंक्शन"],
    "content_markdown": ("**आराध्या बच्चन ने 19 दिसंबर 2026 को स्कूल के वार्षिक समारोह में डांस किया।**\n\nउन्होंने 1974 के एक क्लासिक गाने पर परफॉर्म किया।\n\n"
                         "## धीरूभाई अंबानी इंटरनेशनल स्कूल में आराध्या का परफॉर्मेंस\n\nकार्यक्रम में ५०० मेहमान पहुंचे।\n\n"
                         "## गाना इतना पसंद क्यों आया\n\nयह गाना 1974 का है।\n\n## आखिरी बात\n\nएक वायरल पल।"),
    "faqs": [{"question": "**आराध्या ने कहाँ डांस किया?**", "answer": "स्कूल के [वार्षिक समारोह](https://x.com) में।"}] * 4,
}

calls = []


async def fake_ask(label, prompt, **kw):
    calls.append((label, prompt))
    return dict(BAD) if len(calls) == 1 else dict(GOOD)


async def fake_models():
    return ["fake"]

main.ask, main.writer_models = fake_ask, fake_models
inp = {"keyword": "Aaradhya Bachchan school annual day dance", "language": "English", "topic": "x"}
pair, notes = asyncio.run(pv.make_pair(inp, {}, {"facts": []}, {}, dict(EN), CMS, ["आराध्या बच्चन डांस"], ["pinkvilla.com"]))

assert len(calls) == 2 and calls[0][0] == "write Hindi version" and calls[1][0] == "fix Hindi version", [c[0] for c in calls]
fix_prompt = calls[1][1]
for problem in ("English", "500", "Video", "Pinkvilla", "same as the source slug"):
    assert problem in fix_prompt, problem
assert pair["language"] == "Hindi" and pair["cms"]["language"] == "hi"
assert pair["slug"] == "aaradhya-bachchan-school-function-dance" and pair["slug"] != EN["slug"], pair["slug"]
assert "५००" not in pair["content_markdown"] and "500" in pair["content_markdown"]           # digits 0-9
lines = pair["content_markdown"].split("\n")
first_h2 = next(i for i, l in enumerate(lines) if l.startswith("## "))
assert "```embed" in "\n".join(lines[first_h2:first_h2 + 3]), pair["content_markdown"]      # embed under the 1st H2, as in English
assert pair["faqs"][0] == {"question": "आराध्या ने कहाँ डांस किया?", "answer": "स्कूल के वार्षिक समारोह में।"}
assert pair["cms"]["tags"] == ["Aaradhya Bachchan"] and pair["cms"]["category"] == "Bollywood"   # same classification
assert pair["cms"]["title"].startswith("आराध्या") and pair["cms"]["meta_keywords"].startswith("आराध्या")
assert notes and notes[0].startswith("HINDI VERSION: written from the same research"), notes

# Hindi -> English works the same way
assert pv.other_language("Hindi") == "English" and pv.other_language("English") == "Hindi"

# titles: promise words and outlet names
outlets = pv.outlets_for(["www.koimoi.com"])
probs = pv.title_problems({"h1": "Watch Aaradhya's Dance Video", "slug": "koimoi-aaradhya-dance", "keywords": []},
                          "Aaradhya Bachchan dance", outlets)
assert any("\"Watch\"" in p or "\"Video\"" in p for p in probs) and any("koimoi" in p for p in probs), probs
assert pv.title_problems({"h1": "ScoutOP's Instagram Live Record"}, "ScoutOP Instagram live record", outlets) == []  # in the keyword
art = {"h1": "Aaradhya Dance Video: DAIS Annual Day", "meta_title": "Aaradhya Bachchan Dance Photos", "slug": "aaradhya-dance-video-koimoi",
       "keywords": ["aaradhya dance video", "dais annual day"]}
changed = pv.fix_titles(art, "Aaradhya dance", outlets)
assert art["slug"] == "aaradhya-dance" and art["keywords"] == ["dais annual day"], art
assert art["h1"] == "Aaradhya Dance: DAIS Annual Day" and art["meta_title"] == "Aaradhya Bachchan Dance", art
assert set(changed) == {"slug", "keywords", "h1", "meta_title"}

# body: outlet names
body = pv.remove_outlets("According to Pinkvilla, she danced. As per The Indian Express report, it was viral. पिंकविला के मुताबिक यह वायरल है।", pv.OUTLETS)
assert body == "According to reports, she danced. As per reports, it was viral. रिपोर्ट्स के मुताबिक यह वायरल है।", body
assert pv.outlet_mentions("Reports say she danced; BBC and NDTV covered it.", pv.OUTLETS) == ["BBC", "NDTV"]
assert pv.outlet_mentions("She danced at the annual day.", pv.OUTLETS) == []

# style check of the main article now flags outlet names and promise words
probs = main.style_problems({"keyword": "Aaradhya dance", "word_min": 0}, {"content_markdown": "Intro text that is long enough here.\n\nMore intro text for the reader today.\n\n## A\n\nAccording to NDTV the event was big and colourful for everyone.", "h1": "Aaradhya Dance Video", "faqs": []}, {"hosts": []})
assert any("NDTV" in p for p in probs) and any("Video" in p for p in probs), probs

# house Hindi style: in the pair prompt and in Hindi-first articles, not in English ones
assert "बॉक्स ऑफिस" in calls[0][1] and "Aaj Tak" in calls[0][1] and "Never force rare bookish words" in calls[0][1]
assert pv.HINDI_STYLE in main.style_block({}, [], {}, "Hindi") and pv.HINDI_STYLE not in main.style_block({}, [], {}, "English")
# Hindi words written in Devanagari (रिलीज, बॉक्स ऑफिस) are not counted as Hinglish
share, _ = pv.latin_share("फिल्म की रिलीज डेट और बॉक्स ऑफिस कलेक्शन पर फैंस की नजर है, Instagram पर पोस्ट वायरल है।")
assert share == 0.0, share

print("ALL PAIR VERSION TESTS OK")
