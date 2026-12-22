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
print("ALL ARTICLE STYLE TESTS OK")
