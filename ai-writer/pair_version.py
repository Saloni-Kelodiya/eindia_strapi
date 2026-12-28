"""Second-language version of an AI article (English <-> Hindi) from the SAME research - editors' rules, Dec 2026.

- Same story, same facts, same sections; written natively (not a literal translation), with its own H1, meta title,
  meta description, keywords and slug built from what readers of that language search (Google related searches).
- Hindi: Devanagari, names in Hindi, no Hinglish mixing; every number must match the source article.
- Both versions: no words for things the article does not have (video, photos, watch, ...) in slug / titles / meta /
  keywords unless the editor's keyword has them, and no website / newspaper / agency names anywhere (body included).
- The official / popular embed of the source article is copied under the same section.
"""
from __future__ import annotations

import json
import re
import time

# things the article does NOT provide - never promise them in slug / H1 / meta / keywords (unless in the keyword)
PROMISE_WORDS = ["video", "videos", "photo", "photos", "pics", "pictures", "images", "gallery", "watch", "live",
                 "livestream", "live stream", "download", "full episode", "clip", "clips", "trailer link",
                 "वीडियो", "फोटो", "फोटोज", "तस्वीरें", "तस्वीर", "देखें", "लाइव", "डाउनलोड"]
# websites, newspapers, channels and agencies - never named in the AI article (editors' rule)
OUTLETS = ["The Indian Express", "Indian Express", "BBC", "NDTV", "The Times of India", "Times of India", "TOI",
           "Hindustan Times", "India Today", "News18", "Bollywood Hungama", "Pinkvilla", "Koimoi", "Sacnilk",
           "Filmfare", "ETimes", "Economic Times", "The Hindu", "Firstpost", "Mid-Day", "Mid Day", "Free Press Journal",
           "Republic TV", "Aaj Tak", "AajTak", "ABP News", "ABP Live", "Zee News", "Jagran", "Dainik Jagran",
           "Dainik Bhaskar", "Amar Ujala", "Navbharat Times", "Live Hindustan", "Variety", "Deadline",
           "The Hollywood Reporter", "Reuters", "PTI", "ANI", "IANS", "Moneycontrol", "Scroll", "The Quint", "Lehren",
           "Bollywood Life", "BollywoodLife", "Wikipedia", "Box Office India", "Times Now", "OTTplay",
           "इंडियन एक्सप्रेस", "बीबीसी", "एनडीटीवी", "टाइम्स ऑफ इंडिया", "हिंदुस्तान टाइम्स", "इंडिया टुडे",
           "न्यूज18", "बॉलीवुड हंगामा", "पिंकविला", "कोइमोई", "फिल्मफेयर", "आज तक", "दैनिक भास्कर", "दैनिक जागरण",
           "अमर उजाला", "नवभारत टाइम्स", "लाइव हिंदुस्तान", "जागरण", "विकिपीडिया"]
KEEP_LATIN = {"instagram", "youtube", "netflix", "x", "twitter", "facebook", "ott", "imdb", "ipl", "bcci", "jiohotstar",
              "hotstar", "zee5", "sonyliv", "prime", "amazon", "disney", "apple", "tv", "dais", "ai", "ceo", "kbc", "ufc",
              "wwe", "fifa", "oscar", "oscars", "grammy", "emmy", "iifa", "netflix's", "k-pop", "kpop", "bts", "mx"}


def _rx(words: list[str]) -> re.Pattern:
    alts = sorted((re.escape(w) for w in words), key=len, reverse=True)
    return re.compile(r"(?<![\w\u0900-\u097f])(" + "|".join(alts) + r")(?![\w\u0900-\u097f])", re.I)


def host_names(hosts: list[str]) -> list[str]:
    """Site names from the researched hosts (pinkvilla.com -> Pinkvilla), so any outlet read is also never named."""
    out = []
    for h in hosts:
        parts = str(h or "").lower().split(".")
        stem = parts[-2] if len(parts) >= 2 else ""
        if len(stem) >= 5 and stem not in {"google", "wikipedia", "youtube", "instagram", "twitter", "facebook"}:
            out.append(stem)
    return out


def outlets_for(hosts: list[str]) -> list[str]:
    return list(dict.fromkeys(OUTLETS + host_names(hosts)))


def promise_words(keyword: str) -> list[str]:
    kw = (keyword or "").lower()
    return [w for w in PROMISE_WORDS if not re.search(r"(?<![\w\u0900-\u097f])" + re.escape(w) + r"(?![\w\u0900-\u097f])", kw)]


def title_problems(article: dict, keyword: str, outlets: list[str]) -> list[str]:
    """Slug / H1 / meta title / meta description / keywords: no promises the article cannot keep, no outlet names."""
    probs = []
    pw, ow = _rx(promise_words(keyword)), _rx(outlets)
    kws = article.get("keywords")
    fields = {"H1": article.get("h1"), "meta title": article.get("meta_title"),
              "meta description": article.get("meta_description"),
              "slug": str(article.get("slug") or "").replace("-", " "),
              "keywords": ", ".join(kws) if isinstance(kws, list) else kws}
    for name, text in fields.items():
        text = str(text or "")
        hit = pw.search(text)
        if hit:
            probs.append(f"The {name} uses \"{hit.group(1)}\" but the article has no such content - use words readers "
                         "search that the article really answers (from the related searches).")
        hit = ow.search(text)
        if hit:
            probs.append(f"The {name} names the website / outlet \"{hit.group(1)}\" - never name other websites.")
    return probs


def outlet_mentions(markdown: str, outlets: list[str]) -> list[str]:
    return list(dict.fromkeys(m.group(1) for m in _rx(outlets).finditer(markdown or "")))[:6]


def remove_outlets(text: str, outlets: list[str]) -> str:
    """Safety net for the body / FAQs: 'according to Pinkvilla' -> 'according to reports', 'पिंकविला के मुताबिक'
    -> 'रिपोर्ट्स के मुताबिक'. Other mentions are left for the rewrite (they are flagged by outlet_mentions)."""
    if not text:
        return text
    names = "|".join(sorted((re.escape(o) for o in outlets), key=len, reverse=True))
    t = re.sub(rf"\b(according to|as per|as reported by|reported by|citing|in a report by|in an interview with)\s+"
               rf"(?:the\s+)?(?:{names})(?:'s)?(?:\s+(?:report|reports|article))?", lambda m: {
                   "in an interview with": "in an interview"}.get(m.group(1).lower(), m.group(1) + " reports"), text, flags=re.I)
    t = re.sub(rf"(?:{names})\s+(?:की\s+(?:एक\s+)?रिपोर्ट\s+)?(के\s+(?:मुताबिक|अनुसार))", r"रिपोर्ट्स \1", t, flags=re.I)
    t = re.sub(r"according to reports reports", "according to reports", t, flags=re.I)
    return t


def fix_titles(article: dict, keyword: str, outlets: list[str]) -> list[str]:
    """Last safety net after the rewrite: drop promise words / outlet names from slug and keywords; in the H1 / meta
    the word is removed and the text tidied. Returns what was changed (for the editor notes)."""
    changed = []
    bad = _rx(promise_words(keyword) + outlets)
    slug = str(article.get("slug") or "")
    words = [w for w in slug.split("-") if w and not bad.fullmatch(w)]
    if words and "-".join(words) != slug:
        article["slug"] = "-".join(words)
        changed.append("slug")
    kws = article.get("keywords")
    if isinstance(kws, list):
        keep = [k for k in kws if not bad.search(str(k))]
        if len(keep) != len(kws):
            article["keywords"] = keep
            changed.append("keywords")
    for key in ("h1", "meta_title", "meta_description"):
        text = str(article.get(key) or "")
        new = re.sub(r"\s{2,}", " ", re.sub(r"\s*[:|,-]\s*(?=[:|,-]|$)", "", bad.sub("", text))).strip(" :|,-")
        new = re.sub(r"\s+([:|,!?.])", r"\1", re.sub(r"\(\s*\)", "", new)).strip()
        if new and new != text:
            article[key] = new
            changed.append(key)
    return changed


# --------------------------------------------------------------------------
# the second-language version
# --------------------------------------------------------------------------

# How big Hindi news sites write (Aaj Tak, Dainik Bhaskar, Amar Ujala, Navbharat Times, ABP, Live Hindustan):
# everyday spoken Hindi in Devanagari - English words people really use are written IN DEVANAGARI, not bookish Hindi.
HINDI_STYLE = (
    "HINDI STYLE (like Aaj Tak, Dainik Bhaskar, Amar Ujala, Navbharat Times): everyday spoken Hindi that readers use, "
    "in Devanagari - NOT bookish / shuddh Hindi and NOT Hinglish in English letters. English words that people really "
    "say in Hindi are written in Devanagari: फिल्म, बॉक्स ऑफिस, कलेक्शन, रिलीज, रिलीज डेट, ट्रेलर, एक्टर, एक्ट्रेस, फैंस, "
    "वायरल, सोशल मीडिया, सुपरहिट, स्टार कास्ट, परफॉर्मेंस, स्कूल, फंक्शन, ओटीटी. Never force rare bookish words "
    "such as चलचित्र, प्रशंसक, आय-संग्रह or प्रदर्शन-तिथि. Headlines use the same words readers "
    "type into Google (\"बॉक्स ऑफिस कलेक्शन\", \"रिलीज डेट\"). English letters only for brand names / handles readers "
    "know that way (Instagram, Netflix, YouTube, @handle). People, films, shows and places in Devanagari "
    "(आराध्या बच्चन, धीरूभाई अंबानी इंटरनेशनल स्कूल, बिग बॉस 20). Numbers as digits 0-9 (not ०-९)."
)

LANG_RULES = {
    "Hindi": "Write like a native Hindi entertainment journalist - simple, lively and natural, NOT a word-for-word "
             "translation. " + HINDI_STYLE,
    "English": ("Write polished, high-quality English like a senior entertainment journalist - natural, idiomatic, "
                "NOT a word-for-word translation. Names in their usual English spelling. No Hindi words or Devanagari "
                "except established terms (e.g. a film or song title)."),
}

PAIR_PROMPT = """You are a senior bilingual (Hindi + English) entertainment editor at EntertainIndia. Write the $target version of the article below for our $target readers. TODAY: $date.

RULES
1. SAME STORY, SAME FACTS: every fact, name, number and date exactly as in the source article (check them against the fact sheet). Same sections in the same order, the same key-details table rows (values translated where needed), the same closing section. Add no new facts, drop nothing important.
2. $lang_rules
3. CTR / SEO for $target readers: write a NEW H1, meta title (50-60 characters), meta description (140-160 characters) and 5-10 keywords using what $target readers actually search for this story - Google searches in $target: $related. It is the same story with different keywords, never a literal copy of the source title. Keep the main name / title near the start.
4. SLUG: lowercase English letters, digits and hyphens only, 3-8 words, built from the $target keywords ($slug_hint). It must be different from "$source_slug".
5. Never use words for things the article does not have - video, photos, pics, watch, live, download, full episode (वीडियो, फोटो, देखें, लाइव) - in the H1, titles, meta, keywords or slug unless they are in the keyword "$keyword".
6. Never name websites, newspapers, TV channels or news agencies (BBC, Indian Express, NDTV, Pinkvilla, PTI ...) anywhere - write "reports say" / "रिपोर्ट्स के मुताबिक" instead.
7. BODY (content_markdown): Markdown, no H1, no FAQ section, no sources section, no links, images, HTML or embeds. 1-2 key facts per section in **bold**, like the source. Short paragraphs (25-45 words).
8. FAQS: 4-6, the same questions adapted to $target, answers 1-2 short sentences, PLAIN TEXT (no ** or other markdown).
9. Money in crore / lakh (₹38.08 crore / ₹38.08 करोड़).
$problems
VERIFIED FACT SHEET:
$brief

SOURCE ARTICLE ($source_lang):
$source

Return ONLY valid JSON:
{"h1": "...", "meta_title": "...", "meta_description": "...", "slug": "...", "keywords": ["..."], "content_markdown": "...", "faqs": [{"question": "...", "answer": "..."}]}"""

DEVANAGARI_DIGITS = str.maketrans("०१२३४५६७८९", "0123456789")


def other_language(language: str) -> str:
    return "English" if str(language or "").strip().lower() in {"hindi", "hi", "हिंदी", "हिन्दी"} else "Hindi"


def latin_share(markdown: str) -> tuple[float, list[str]]:
    """Share of Latin-script words in a Hindi body (brand names aside) and the most frequent ones."""
    text = re.sub(r"```[\s\S]*?```", " ", markdown or "")
    latin = [w for w in re.findall(r"[A-Za-z][A-Za-z'+-]*", text) if w.lower() not in KEEP_LATIN and len(w) > 1]
    deva = re.findall(r"[\u0900-\u097f]+", text)
    total = len(latin) + len(deva)
    freq: dict = {}
    for w in latin:
        freq[w] = freq.get(w, 0) + 1
    return (len(latin) / total if total else 0.0), sorted(freq, key=lambda w: -freq[w])[:8]


def big_numbers(text: str) -> set:
    out = set()
    for m in re.finditer(r"(?<![\w.])(\d{1,3}(?:,\d{2,3})+|\d+(?:\.\d+)?)(?![\w])", (text or "").translate(DEVANAGARI_DIGITS)):
        n = m.group(1).replace(",", "")
        n = n.rstrip("0").rstrip(".") if "." in n else n
        try:
            if float(n) > 12:
                out.add(n)
        except ValueError:
            pass
    return out


def pair_problems(pair: dict, source: dict, target: str, keyword: str, outlets: list[str], allowed: set) -> list[str]:
    probs = []
    body = pair.get("content_markdown") or ""
    if target == "Hindi":
        share, words = latin_share(body)
        if share > 0.12:
            probs.append(f"About {int(share * 100)}% of the words are English ({', '.join(words)}) - write them in Hindi "
                         "(names in Devanagari), no Hinglish.")
    elif re.search(r"[\u0900-\u097f]{2,}", body):
        probs.append("The English version contains Devanagari text - write everything in English.")
    src, mine = big_numbers(source.get("content_markdown") or ""), big_numbers(body)
    missing, extra = sorted(src - mine)[:6], sorted(mine - src - allowed)[:6]
    if missing:
        probs.append(f"Numbers from the source article are missing or changed: {', '.join(missing)} - keep every number exactly.")
    if extra:
        probs.append(f"Numbers that are not in the source article: {', '.join(extra)} - use only the source's numbers.")
    h2 = lambda t: len(re.findall(r"(?m)^##\s", t or ""))  # noqa: E731
    if abs(h2(body) - h2(source.get("content_markdown"))) > 1:
        probs.append(f"The source has {h2(source.get('content_markdown'))} H2 sections, this version {h2(body)} - keep the same sections.")
    if str(pair.get("slug") or "").strip("-") == str(source.get("slug") or "").strip("-"):
        probs.append("The slug is the same as the source slug - build it from the other language's keywords.")
    if len([f for f in pair.get("faqs") or [] if str(f.get("question", "")).strip()]) < 4:
        probs.append("Fewer than 4 FAQs - adapt all the source FAQs.")
    probs += title_problems(pair, keyword, outlets)
    named = outlet_mentions(body + " " + " ".join(str(f.get("answer", "")) for f in pair.get("faqs") or []), outlets)
    if named:
        probs.append(f"Websites / outlets named ({', '.join(named)}) - never name other websites; say 'reports'.")
    return probs


def embed_position(markdown: str) -> tuple[str | None, int]:
    """The ```embed block of an article and the number of the H2 it sits under (0 = before the first H2)."""
    m = re.search(r"```embed\n[\s\S]*?\n```", markdown or "")
    if not m:
        return None, 0
    return m.group(0), len(re.findall(r"(?m)^##\s", markdown[:m.start()]))


def put_embed(markdown: str, block: str, h2_index: int) -> str:
    lines = (markdown or "").split("\n")
    heads = [i for i, l in enumerate(lines) if l.startswith("## ")]
    if not heads:
        return markdown.rstrip() + "\n\n" + block
    at = heads[min(max(h2_index, 1), len(heads)) - 1]
    return "\n".join(lines[:at + 1] + ["", block, ""] + lines[at + 1:])


def safe_slug(text: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", str(text or "").lower()).strip("-")
    return "-".join(s.split("-")[:9])


async def make_pair(inp: dict, analysis: dict, sheet: dict, lookup: dict, article: dict, cms: dict,
                    related: list[str], hosts: list[str]) -> tuple[dict | None, list[str]]:
    """The second-language version. Returns (pair or None, editor notes). Never raises."""
    import main as m   # same process; imported here to avoid a circular import

    target = other_language(inp.get("language"))
    source_lang = "Hindi" if target == "English" else "English"
    outlets = outlets_for(hosts)
    deadline = time.monotonic() + 300
    block, h2_index = embed_position(article.get("content_markdown") or "")
    source = {k: article.get(k) for k in ("h1", "meta_title", "meta_description", "slug", "keywords", "faqs")}
    source["content_markdown"] = re.sub(r"\n*```embed\n[\s\S]*?\n```\n*", "\n\n", article.get("content_markdown") or "")
    brief = m.dumps(m.sheet_for_writer(sheet, lookup))
    allowed = big_numbers(brief + " " + m.today_long())
    slug_hint = ("Hindi words written in English letters, e.g. aaradhya-bachchan-school-function-dance"
                 if target == "Hindi" else "plain English search words")

    def prompt(problems: str, current: dict | None) -> str:
        text = m.fill(PAIR_PROMPT, target=target, source_lang=source_lang, date=m.today_long(), lang_rules=LANG_RULES[target],
                      related=", ".join(related) or "(none - use natural search phrases)", slug_hint=slug_hint,
                      source_slug=source.get("slug") or "", keyword=inp.get("keyword") or "", brief=brief,
                      source=json.dumps(source, ensure_ascii=False, indent=1),
                      problems=problems)
        if current:
            text += "\n\nYOUR PREVIOUS VERSION (fix the problems above, keep the rest):\n" + json.dumps(current, ensure_ascii=False, indent=1)
        return text

    notes: list[str] = []
    try:
        pair = await m.ask(f"write {target} version", prompt("", None), models=await m.writer_models(), temperature=0.4,
                           effort="low", max_tokens=20000, timeout=150, deadline=deadline, tries=2)
        if not pair.get("h1") or not pair.get("content_markdown"):
            raise ValueError(f"{target} version is missing h1 or content_markdown")
        probs = pair_problems(pair, source, target, inp.get("keyword") or "", outlets, allowed)
        if probs and deadline - time.monotonic() > 60:
            fixed = await m.ask(f"fix {target} version", prompt("PROBLEMS TO FIX IN YOUR PREVIOUS VERSION:\n" + "\n".join(
                f"- {p}" for p in probs) + "\n", pair), models=await m.writer_models(), temperature=0.3, effort="low",
                max_tokens=20000, timeout=150, deadline=deadline, tries=1)
            if fixed.get("h1") and fixed.get("content_markdown"):
                pair = fixed
            probs = pair_problems(pair, source, target, inp.get("keyword") or "", outlets, allowed)
    except Exception as e:  # noqa: BLE001
        m.log.warning("[ai-writer] %s version failed: %s", target, str(e)[:200])
        return None, [f"{target.upper()} VERSION: could not be written ({str(e)[:150]}) - use Rewrite on it or write it by hand."]

    # safe automatic fixes (same as the main article) + this version's rules
    pair["content_markdown"] = str(pair.get("content_markdown") or "").translate(DEVANAGARI_DIGITS)
    m.clean_style(pair, set(), inp.get("_list_count"))
    pair["content_markdown"], _ = m.strip_process_sentences(pair["content_markdown"])
    pair["content_markdown"] = remove_outlets(pair["content_markdown"], outlets)
    for f in pair.get("faqs") or []:
        f["question"] = m.plain_text(remove_outlets(str(f.get("question", "")).translate(DEVANAGARI_DIGITS), outlets))
        f["answer"] = m.plain_text(remove_outlets(str(f.get("answer", "")).translate(DEVANAGARI_DIGITS), outlets))
    pair["slug"] = safe_slug(pair.get("slug") or pair.get("meta_title") or pair.get("h1"))
    changed = fix_titles(pair, inp.get("keyword") or "", outlets)
    if not pair["slug"] or pair["slug"] == source.get("slug"):
        pair["slug"] = safe_slug(f"{source.get('slug') or ''}-{'hindi' if target == 'Hindi' else 'english'}")
    if block:
        pair["content_markdown"] = put_embed(pair["content_markdown"], block, h2_index)

    pcms = dict(cms or {})   # classification is the same story: category, type, tags, genres, platforms...
    kws = pair.get("keywords")
    pcms.update(
        language="hi" if target == "Hindi" else "en",
        title=m._cut(pair.get("meta_title") or pair["h1"], 60),
        h1_title=m._cut(pair["h1"], 80),
        meta_description=m._cut(pair.get("meta_description") or "", 160),
        summary=m._cut(pair.get("meta_description") or pair["h1"], 200),
        meta_keywords=m._cut(", ".join(kws) if isinstance(kws, list) else str(kws or ""), 255),
        primary_image_alt=m._cut(pair["h1"], 250),
        reading_time=m.reading_minutes(m.strip_html(pair["content_markdown"])),
    )
    left = pair_problems(pair, source, target, inp.get("keyword") or "", outlets, allowed)
    notes.append(f"{target.upper()} VERSION: written from the same research"
                 + (f"; titles cleaned automatically ({', '.join(changed)})" if changed else "")
                 + (f"; please check: {' | '.join(left[:3])}" if left else "; checks passed (script, numbers, sections, titles)."))
    out = {"h1": pair["h1"], "meta_title": pair.get("meta_title"), "meta_description": pair.get("meta_description"),
           "slug": pair["slug"], "keywords": pair.get("keywords") or [], "content_markdown": pair["content_markdown"],
           "faqs": pair.get("faqs") if isinstance(pair.get("faqs"), list) else [], "cms": pcms,
           "image_alt": pcms["primary_image_alt"], "language": target}
    return out, notes
