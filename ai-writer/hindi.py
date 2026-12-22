"""English -> Hindi (Devanagari) for Hindi movie and celebrity pages. Shared by movie.py and celebrity.py.

One AI call per page for all short texts (names, award names, places, schools, phrases). Verified Hindi names from
TMDB / Wikidata are used first by the callers; this is only for what those sources do not have.
"""
from __future__ import annotations

import json
import re

import httpx

import celebrity as cel

DEVANAGARI = re.compile(r"[\u0900-\u097F]")

HINDI_PROMPT = """Write each English text below in Hindi (Devanagari script), the way Hindi film news sites write it.
- People's names and film character names: transliterate the sound (Salman Khan -> सलमान खान). Never translate their meaning.
- Award ceremony names: their usual Hindi form (Filmfare Awards -> फिल्मफेयर अवॉर्ड्स, National Film Awards -> राष्ट्रीय फिल्म पुरस्कार).
- Award categories: translate (Best Actor -> सर्वश्रेष्ठ अभिनेता, Best Music Director -> सर्वश्रेष्ठ संगीत निर्देशक).
- Film and show titles: transliterate.
- Places, schools, colleges, religions, nationalities and short phrases: natural Hindi (Mumbai -> मुंबई, Hindu -> हिंदू,
  Indian -> भारतीय, "Swaroop Sampat (married in 1987)" -> "स्वरूप संपत (1987 में शादी)").
- Keep numbers, years, ₹ / $ amounts and units as they are (₹100 crore -> ₹100 करोड़, 5'8" stays 5'8").
Do not add or remove information. Return JSON {"items": {"<English text>": "<Hindi>"}} with EVERY input text as a key.
TEXTS:
__TEXTS__"""


async def to_hindi(texts: list, notes: list[str], what: str) -> dict[str, str]:
    """One AI call: English text -> Hindi. Returns only valid Hindi forms (texts already in Hindi are skipped)."""
    todo = list(dict.fromkeys(t.strip() for t in texts if isinstance(t, str) and t.strip() and not DEVANAGARI.search(t)))
    if not todo:
        return {}
    if not cel.OPENAI_API_KEY:
        notes.append(f"CHECK OPENAI_API_KEY is not set: {what} left in English")
        return {}
    try:
        async with httpx.AsyncClient(follow_redirects=True) as client:
            out = await cel.openai_json(client, "You write Hindi text for an Indian entertainment site. Return JSON only.",
                                        HINDI_PROMPT.replace("__TEXTS__", json.dumps(todo, ensure_ascii=False)))
    except Exception as e:  # noqa: BLE001
        notes.append(f"CHECK {what} left in English: Hindi translation failed ({cel._err(e)})")
        return {}
    items = (out or {}).get("items") if isinstance(out, dict) else None
    items = items if isinstance(items, dict) else {}
    got = {k: cel._clean(v, 600) for k, v in items.items()
           if isinstance(v, str) and DEVANAGARI.search(v) and len(v) <= 3 * len(k) + 40}
    left = [t for t in todo if t not in got]
    if left:
        notes.append(f"CHECK {len(left)} {what} left in English (no Hindi form returned): {', '.join(left[:5])}")
    return got
