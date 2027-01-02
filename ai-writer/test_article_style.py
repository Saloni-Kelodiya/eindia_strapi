"""Offline tests for the AI Writer house style (Dec 2026). Run: python test_article_style.py"""
import main

# headings: the editors' reference articles pass, repetitive / generic headings are caught
ref = ["Road House 2 Trailer Released on Prime Video",
       "What Is the Story of Road House 2? Dalton Enters a Dangerous Underground Fighting World",
       "Road House 2 Cast Features Popular UFC and Professional Fighters", "Who Is Directing Road House 2?",
       "Road House 2 Release Date: When and Where to Watch?", "Final Verdict"]
assert main.heading_problems({"keyword": "Road House 2 trailer", "topic": "Road House 2 trailer"}, ref) == []
ref2 = ["Man Enters Janhvi Kapoor's House by Posing as a Film Writer", "Police Arrest Suspect in Janhvi Kapoor House Theft Case",
        "Janhvi Kapoor to Share Screen Space With Tiger Shroff in Lag Ja Gale"]
assert main.heading_problems({"keyword": "Janhvi Kapoor house theft"}, ref2) == []
bad = ["Janhvi Kapoor House Theft: What Happened", "Janhvi Kapoor House Theft: Police Action",
       "Janhvi Kapoor House Theft: Accused Details", "Overview", "Conclusion"]
probs = main.heading_problems({"keyword": "Janhvi Kapoor house theft"}, bad)
assert any("Generic headings" in p for p in probs) and any("same" in p and "pattern" in p for p in probs), probs

# copied wording from a source page is detected
src = "A 33-year-old man has been arrested. The accused stole a designer shirt and jeans worth around Rs 50,000 and misbehaved with a house help."
assert main.copied_sentences("The accused stole a designer shirt and jeans worth around Rs 50,000 and misbehaved with a house help. Fine.", src)
assert not main.copied_sentences("Police say the man took a shirt and a pair of jeans, together worth about Rs 50,000.", src)

# no links, images, embeds or "Also Read" lines survive in the body
art = {"content_markdown": "Intro about [Janhvi Kapoor](https://entertainindia.com/celebrities/janhvi-kapoor) here.\n\n"
                           "![Pic](https://img.entertainindia.com/a.webp \"X\")\n\n"
                           "**Also Read:** <u>[Other](https://entertainindia.com/news/x)</u>\n\n"
                           "<blockquote class=\"twitter-tweet\"><p>t</p></blockquote>\n"
                           "<script async src=\"https://platform.x.com/widgets.js\"></script>\n\n"
                           "Second paragraph with https://example.com/page inside.", "faqs": []}
main.clean_style(art)
body = art["content_markdown"]
assert "http" not in body and "<" not in body and "Also Read" not in body and "![" not in body, body
assert body.startswith("Intro about Janhvi Kapoor here.")

# related searches + People also ask from Google results
terms = main.related_terms([{"related_searches": [{"query": "road house 2 release date"}, {"query": "Road House 2 trailer"}],
                             "related_questions": [{"question": "Who is in Road House 2?"}]}], "Road House 2 trailer")
assert terms == ["road house 2 release date", "Who is in Road House 2?"], terms

# a story-specific closing heading counts as the conclusion
assert main.re.match(main.CLOSING_HEAD, "Final Verdict") and main.re.match(main.CLOSING_HEAD, "What's Next for Janhvi Kapoor?")
# Serper backup search passes related searches / People also ask in the SerpAPI shape
import asyncio, httpx
class _R:
    status_code = 200
    content = b"{}"
    text = "{}"
    def json(self):
        return {"organic": [], "relatedSearches": [{"query": "road house 2 cast"}], "peopleAlsoAsk": [{"question": "Is Road House 2 on Prime?"}]}
class _C:
    async def post(self, *a, **k):
        return _R()
if hasattr(main, "_serper_search"):
    main.SERPER_API_KEY = main.SERPER_API_KEY or "k"
    res = asyncio.run(main._serper_search(_C(), {"q": "Road House 2"}, {"location": "India", "hl": "en", "gl": "in", "device": "desktop"}))
    assert main.related_terms([res], "Road House 2") == ["road house 2 cast", "Is Road House 2 on Prime?"], res
# rescue research: too few readable pages -> search with context, then Google snippets as an extra source
import asyncio as _aio
calls = []
async def fake_search(client, q, inp):
    calls.append(q["q"])
    return {"organic_results": [{"title": f"Yung DSA result {i}", "link": f"https://news{i}.example.com/a", "snippet": f"Yung DSA won Bigg Boss 20 detail {i} and more words here"} for i in range(5)]}
async def fake_read(client, cands, want, prefix, max_chars):
    return [{**cands[0], "id": "R1", "text": "Yung DSA, the rapper, won Bigg Boss 20 on 21 December. " * 30}]
main.serp_search, main.read_pages = fake_search, fake_read
inp = {"topic": "Yung DSA", "related_searches": ["yung dsa bigg boss 20", "bigg boss winners list"]}
srcs = [{"id": "S1", "url": "https://instagram.com/x", "title": "x", "text": "(page could not be read - snippet only)"}]
merged, readable, extra = _aio.run(main.too_few_pages_rescue(None, inp, [], srcs, 7000))
assert calls[0] == "yung dsa bigg boss 20" and "who is Yung DSA" in calls, calls      # related search with context first
assert readable == 1 and any(x.get("snippets") for x in merged) and merged[0]["id"] == "S1", merged
assert "Bigg Boss 20" in next(x for x in merged if x.get("snippets"))["text"]
# the Google-snippets source must work everywhere a read page works (KeyError 'snippet' broke articles, Dec 28)
snip = main.snippet_source([{"organic_results": [{"title": f"T{i}", "link": f"https://site{i}.com/a", "snippet": f"fact {i}"} for i in range(6)]}], "kw")
snip["id"] = "S9"
block = main.source_block(snip)
assert "[S9]" in block and "fact 3" in block and "SNIPPET:" in block, block
assert main.source_block({"id": "S1", "title": "only a title"}).startswith("[S1] only a title")   # missing keys never crash
main.top_excerpts({"top_sources": ["S9"]}, [snip])
main.evidence_block([{"query": "q", "reason": "r", "claim_ids": [], "hits": [{"title": "t", "url": "u", "host": "h"}]}])

# an English article written in Hindi (Hindi keyword, language "English") is sent back
hin = {"content_markdown": "सलमान खान की फिल्म का टीजर आया।\n\n## टीजर\n\nफैंस ने पसंद किया।", "h1": "सलमान खान की Monster का टीजर", "faqs": []}
assert any("must be in ENGLISH" in p for p in main.style_problems({"keyword": "सलमान खान टीजर", "language": "English"}, hin, {}))
assert not any("must be in ENGLISH" in p for p in main.style_problems({"keyword": "सलमान खान टीजर", "language": "Hindi"}, hin, {}))
eng = {"content_markdown": "Salman Khan's Monster teaser is out.\n\n## Teaser\n\nFans loved the film Kick 2 (किक 2) look.", "h1": "Salman Khan's Monster Teaser", "faqs": []}
assert not any("must be in ENGLISH" in p for p in main.style_problems({"keyword": "x", "language": "English"}, eng, {}))

# tags: English name + Hindi name (tag.name / tag.hindi_name), never a Hindi tag name
t = main.tag_names([{"name": "Sayali Kamble Patil", "hindi_name": "सायली कांबले पाटिल"}, {"name": "दिल राजू", "hindi_name": "Dil Raju"},
                    "Monster", {"name": "Sayali Kamble Patil", "hindi_name": "x"}])
assert t["tags"] == ["Sayali Kamble Patil", "Dil Raju", "Monster"], t
assert t["tag_hindi"] == {"Sayali Kamble Patil": "सायली कांबले पाटिल", "Dil Raju": "दिल राजू"}, t
assert main.tag_names(["सलमान खान"])["tags_hindi_only"] == ["सलमान खान"]

print("ALL ARTICLE STYLE TESTS OK")
