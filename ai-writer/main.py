"""
Strapi AI Article Writer - called by the AI Writer page in Strapi admin.

Research + fact-check pipeline:
  1. Normalize input from Strapi
  2. Gemini plans extra Google searches (+ how fresh results must be)
  3. SerpAPI: keyword + planned queries + a Google News search
  4. Rank candidates, read up to 10 relevant pages (with their publish dates)
  5. ANALYZE: Gemini scores every source (relevance / freshness / authority) and
     extracts every specific claim with a verbatim quote
  6. VERIFY: extra Google searches for time-sensitive, single-source or
     conflicting claims (release dates, postponements, budgets, box office...)
  7. RECONCILE: Gemini builds a fact sheet - newest reliable evidence wins,
     each fact gets a status (confirmed / reported / conflicting / corrected)
     and the 5 best sources are chosen
  8. WRITE: the article is written ONLY from the fact sheet
  9. FACT-CHECK: every factual sentence is checked against the fact sheet and
     wrong or unsupported sentences are fixed or removed
 10. CMS FIELDS: every field of the manual Article form (category, typecontent / related_to,
     summary, tags, genres, pros/cons...) following the field guide rules
 11. Return JSON to Strapi; a full research report is saved in ./runs/
 12. /featured-image: OpenAI makes a 16:9 JPG hero image when the editor clicks the button
"""

import asyncio
import base64
import contextvars
import difflib
import hashlib
import json
import logging
import os
import re
import time
from datetime import datetime
from pathlib import Path
from string import Template
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

import httpx
from bs4 import BeautifulSoup
from dotenv import load_dotenv
from fastapi import FastAPI, Header, Request
from fastapi.responses import JSONResponse
from google import genai
from google.genai import types

# Keys: ai-writer/.env first, then the Strapi .env next to it (so the server needs only one .env file)
load_dotenv(Path(__file__).parent / ".env")
load_dotenv(Path(__file__).parent.parent / ".env")

AI_WRITER_SECRET = os.getenv("AI_WRITER_SECRET", "")
SERPAPI_KEY = os.getenv("SERPAPI_KEY", "")
# Several SerpAPI keys (comma-separated): used in turn; a key that fails (bad key, out of searches,
# rate limit) is skipped and the other one is used.
SERPAPI_KEYS = list(dict.fromkeys(k for k in re.split(r"[,\s]+", os.getenv("SERPAPI_KEYS", "") + "," + SERPAPI_KEY) if k))
# Hard limit of Google searches per article (saves SerpAPI credits). First round = topic searches,
# the rest goes to fact-verification searches.
SERPER_API_KEY = os.getenv("SERPER_API_KEY", "").strip()  # backup search (serper.dev) when SerpAPI fails / runs out
MAX_SEARCHES = int(os.getenv("MAX_SEARCHES_PER_ARTICLE", "6"))
FIRST_ROUND_SEARCHES = int(os.getenv("FIRST_ROUND_SEARCHES", "4"))
RESCUE_SEARCHES = int(os.getenv("RESCUE_SEARCHES", "3"))  # extra synonym searches, only when the topic is not found
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "")
# OpenAI (paid) is the main AI when OPENAI_API_KEY is set; Gemini is then only a backup.
OPENAI_API_KEY = os.getenv("OPENAI_API_KEY", "").strip()
OPENAI_MODEL = os.getenv("OPENAI_MODEL", "").strip()            # empty = newest GPT model your key has
OPENAI_FAST_MODEL = os.getenv("OPENAI_FAST_MODEL", "").strip()  # for planning searches; empty = newest mini
# OPENAI_MODEL=cheapest -> the lowest-cost GPT model on your key (nano) for every step
CHEAPEST = OPENAI_MODEL.lower() in ("cheapest", "lowest", "nano")
if CHEAPEST:
    OPENAI_MODEL = OPENAI_FAST_MODEL = ""
OPENAI_REASONING_EFFORT = os.getenv("OPENAI_REASONING_EFFORT", "").strip()  # force low/medium/high for all steps
USE_GEMINI_BACKUP = os.getenv("USE_GEMINI_BACKUP", "true").lower() != "false"
TIMEZONE = os.getenv("TIMEZONE", "Asia/Kolkata")


def _timezone():
    """Windows has no time-zone database: use the tzdata package, else a fixed offset (India = UTC+5:30)."""
    try:
        return ZoneInfo(TIMEZONE)
    except Exception:  # noqa: BLE001  (ZoneInfoNotFoundError on Windows without tzdata)
        from datetime import timedelta, timezone
        if re.search(r"kolkata|calcutta|india|ist", TIMEZONE, re.I):
            return timezone(timedelta(hours=5, minutes=30), "IST")
        return timezone.utc


TZ = _timezone()

PLANNER_MODEL = os.getenv("PLANNER_MODEL", "gemini-3.1-flash-lite")
# Leave empty to pick automatically: the newest "flash" models this API key can use
WRITER_MODEL = os.getenv("WRITER_MODEL", "").strip()
BACKUP_WRITER_MODEL = os.getenv("BACKUP_WRITER_MODEL", "").strip()

PAGES_TO_READ = int(os.getenv("PAGES_TO_READ", "10"))          # pages analysed
TOP_SOURCES = int(os.getenv("TOP_SOURCES", "5"))               # sources the article is built on
MAX_VERIFY_SEARCHES = int(os.getenv("MAX_VERIFY_SEARCHES", "6"))  # extra fact-check searches
SEARCH_VARIATIONS = int(os.getenv("SEARCH_VARIATIONS", "3"))   # keyword variations searched (rule 4)
GEMINI_TIMEOUT_SECONDS = int(os.getenv("GEMINI_TIMEOUT_SECONDS", "300"))
# fast (default): ~2 minutes, one research call + writing + quick check
# deep: full multi-step research with verification searches and rewrite (5-10 minutes)
RESEARCH_MODE = os.getenv("RESEARCH_MODE", "deep").strip().lower()
TOTAL_BUDGET_SECONDS = int(os.getenv("TOTAL_BUDGET_SECONDS", "240" if RESEARCH_MODE == "fast" else "600"))  # 10 minutes
# deep mode time plan (seconds from start): research + fact sheet must be done by RESEARCH_BY,
# writing by WRITE_BY; the rest is for the final review.
RESEARCH_BY = int(os.getenv("RESEARCH_BY", "420"))  # research must finish by 7 min
WRITE_BY = int(os.getenv("WRITE_BY", "540"))  # writing must finish by 9 min; last minute = final review
MAX_CLAIMS = int(os.getenv("MAX_CLAIMS", "50"))
FETCH_TIMEOUT = float(os.getenv("FETCH_TIMEOUT", "8"))
SAVE_RUN_REPORTS = os.getenv("SAVE_RUN_REPORTS", "true").lower() != "false"
RUNS_DIR = Path(__file__).parent / "runs"

# Gemini is optional (only used when GEMINI_API_KEY is set)
gemini = genai.Client(
    api_key=GEMINI_API_KEY,
    http_options=types.HttpOptions(timeout=(GEMINI_TIMEOUT_SECONDS + 30) * 1000),
) if GEMINI_API_KEY else None
log = logging.getLogger("uvicorn.error")  # shows up in the uvicorn terminal
app = FastAPI(title="Strapi AI Article Writer")
# Celebrity profiles (celebrity.py): POST /celebrity-profile-writer
from celebrity import router as celebrity_router  # noqa: E402
app.include_router(celebrity_router)
# Movie awards (movie_awards.py): POST /movie-awards-writer
from movie_awards import router as movie_awards_router  # noqa: E402
app.include_router(movie_awards_router)
# Movie automation (movie.py): POST /movie-writer
from movie import router as movie_router  # noqa: E402
import social_embed  # noqa: E402
import pair_version  # noqa: E402
app.include_router(movie_router)
# Song automation (song.py): POST /song-writer
from song import router as song_router  # noqa: E402
app.include_router(song_router)
# Web series / TV show / web show automation (series.py): POST /series-writer
from series import router as series_router  # noqa: E402
app.include_router(series_router)

class WriterError(Exception):
    """An error with a message meant for the Strapi admin."""


def fill(template: str, **values) -> str:
    """Fill $placeholders (JSON braces in prompts stay untouched)."""
    return Template(template).safe_substitute(**values)


def dumps(obj) -> str:
    return json.dumps(obj, ensure_ascii=False, indent=1)


RULES_FILE = Path(__file__).parent / "rules.md"


BRAND_FILE = Path(__file__).parent / "brand.md"
# lessons learned from editors (sent by Strapi with every request) - per request, async-safe
LEARNED = contextvars.ContextVar("learned", default="")


def load_rules() -> str:
    """The editable editorial rulebook (rules.md) + brand profile (brand.md) + lessons learned
    from our editors. Files are re-read for every article (no restart needed)."""
    try:
        rules = RULES_FILE.read_text(encoding="utf-8").strip()
    except Exception:  # noqa: BLE001
        rules = "(no rulebook file found)"
    try:
        rules += "\n\n# PART D - ENTERTAININDIA BRAND PROFILE\n\n" + BRAND_FILE.read_text(encoding="utf-8").strip()
    except Exception:  # noqa: BLE001
        pass
    return rules + LEARNED.get()


def learned_block(lessons: list) -> str:
    lessons = [str(x).strip() for x in lessons or [] if str(x).strip()][:40]
    if not lessons:
        return ""
    return ("\n\n# PART E - LESSONS LEARNED FROM OUR EDITORS (follow them; they come from real edits to "
            "earlier articles, newest first; the rulebook above still wins on accuracy)\n"
            + "\n".join(f"- {x[:300]}" for x in lessons))


# --------------------------------------------------------------------------
# 1. Normalize input
# --------------------------------------------------------------------------

HL_CODES = {
    "english": "en", "hindi": "hi", "spanish": "es", "french": "fr", "german": "de",
    "portuguese": "pt", "italian": "it", "dutch": "nl", "arabic": "ar", "japanese": "ja",
    "korean": "ko", "chinese": "zh-cn", "russian": "ru", "bengali": "bn", "tamil": "ta",
    "telugu": "te", "marathi": "mr", "gujarati": "gu", "urdu": "ur",
}


EVERGREEN = re.compile(r"all[- ]time|\bever\b|greatest|classic|timeless|cult\b", re.I)
RATING_WORDS = re.compile(r"rat(ed|ing)|imdb|review|score", re.I)


def is_evergreen(topic: str) -> bool:
    return bool(EVERGREEN.search(topic or ""))


def list_core(topic: str) -> str:
    """'top 10 highest rated Indian movies of all time' -> 'highest rated Indian movies of all time'."""
    return re.sub(r"^\s*(the\s+)?(top|best)\s+\d+\s+", "", topic or "", flags=re.I).strip() or topic


TOPIC_STOP = {"the", "a", "an", "of", "in", "on", "for", "and", "to", "with", "is", "are", "list", "ranked", "best"}


def search_topic(keyword: str, h1: str) -> str:
    """What to research. The H1 often narrows the keyword ("top 10 highest rated movies" +
    H1 "top 10 highest rated Indian movies of all time"): then the H1 is the real topic, otherwise
    the research finds the wrong thing (global lists instead of Indian ones)."""
    head = re.split(r"[:|?]", h1 or "")[0].strip()  # "Dhurandhar Budget: How Much..." -> "Dhurandhar Budget"
    if not head:
        return keyword
    words = lambda t: {w for w in re.findall(r"[a-z0-9\u0900-\u097f]+", t.lower()) if w not in TOPIC_STOP}
    extra = words(head) - words(keyword)
    return head if extra and len(head.split()) <= 14 else keyword


def normalize_input(body: dict) -> dict:
    keyword = str(body.get("keyword") or "").strip()
    if not keyword:
        raise WriterError("keyword is required")
    language = str(body.get("language") or "English").strip()

    secondary = body.get("secondary_keywords") or []
    if not isinstance(secondary, list):
        secondary = re.split(r"[\n,]", str(secondary))

    try:
        word_count = int(float(body.get("word_count") or 2000))
    except (TypeError, ValueError):
        word_count = 2000

    h1 = str(body.get("h1") or "").strip()
    # length range: from the form (Article 900-1200, News 600-1000) or around the old single word count
    word_count = min(max(word_count, 300), 6000)
    try:
        word_min = int(float(body.get("word_min") or 0)) or int(word_count * 0.85)
        word_max = int(float(body.get("word_max") or 0)) or int(word_count * 1.15)
    except (TypeError, ValueError):
        word_min, word_max = int(word_count * 0.85), int(word_count * 1.15)
    word_min, word_max = max(300, min(word_min, word_max)), min(6000, max(word_min, word_max))
    word_count = (word_min + word_max) // 2
    return {
        "keyword": keyword,
        "topic": search_topic(keyword, h1),
        "h1": h1,
        "location": str(body.get("location") or "United States").strip(),
        "language": language,
        "hl": HL_CODES.get(language.lower(), "en"),
        "device": "mobile" if body.get("device") == "mobile" else "desktop",
        "word_count": min(max(word_count, 300), 6000),
        "content_type": "news" if str(body.get("content_type") or "").lower() == "news" else "article",
        "word_min": word_min,
        "word_max": word_max,
        "secondary_keywords": [str(s).strip() for s in secondary if str(s).strip()],
        "page_type": str(body.get("page_type") or "blog post").strip(),
        "format": str(body.get("format") or "SEO article").strip(),
        "author_name": body.get("author_name") or "",
        "instructions": str(body.get("instructions") or "").strip(),
        "lessons": [str(x) for x in (body.get("lessons") or []) if str(x).strip()][:40],
        "style_samples": [x for x in (body.get("style_samples") or []) if isinstance(x, dict)][:3],
        # verified social accounts of EntertainIndia celebrity profiles named in the keyword (sent by Strapi)
        "official_handles": [x for x in (body.get("official_handles") or []) if isinstance(x, dict)][:12],
        # Strapi asks for the other language's version too (English <-> Hindi) from the same research
        "pair": bool(body.get("pair")),
    }


# --------------------------------------------------------------------------
# Gemini helpers
# --------------------------------------------------------------------------

def today() -> datetime:
    return datetime.now(TZ)


def today_long() -> str:
    d = today()
    return f"{d.day} {d:%B %Y}"


def parse_json_text(text: str) -> dict:
    """Parse JSON from a model reply, tolerating ``` fences or extra text."""
    text = (text or "").strip()
    text = re.sub(r"^```(?:json)?\s*", "", text, flags=re.I)
    text = re.sub(r"```\s*$", "", text)
    try:
        return json.loads(text, strict=False)
    except json.JSONDecodeError:
        match = re.search(r"\{[\s\S]*\}", text)
        if not match:
            raise WriterError("Gemini did not return JSON: " + text[:300])
        return json.loads(match.group(0), strict=False)


_available_models: set | None = None
_openai_models: set | None = None
DEAD_MODELS: set = set()  # models that returned 404 (retired / not allowed for this key)
BUSY_UNTIL: dict = {}      # model -> time until which we skip it (overloaded / out of quota)
NO_THINKING_CFG: set = set()  # models that reject the thinking / reasoning setting
NO_TEMPERATURE: set = set()   # OpenAI models that reject a custom temperature


def is_openai(model: str) -> bool:
    return not model.startswith("gemini")


def _version(name: str) -> tuple:
    m = re.match(r"(?:gemini|gpt)-(\d+)(?:\.(\d+))?", name)
    return (int(m.group(1)), int(m.group(2) or 0)) if m else (0, 0)


async def available_models() -> set | None:
    """Gemini model names this API key can call (cached). None if the list can't be fetched."""
    global _available_models
    if not GEMINI_API_KEY:
        return None
    if _available_models is None:
        names = set()
        try:
            async def collect():
                async for m in await gemini.aio.models.list():
                    actions = getattr(m, "supported_actions", None) or []
                    if actions and "generateContent" not in actions:
                        continue
                    names.add(str(m.name).split("/")[-1])
            await asyncio.wait_for(collect(), timeout=20)
            log.info("[ai-writer] Gemini models available: %s",
                     ", ".join(sorted(n for n in names if "flash" in n or "pro" in n)))
        except Exception as e:  # noqa: BLE001
            log.warning("[ai-writer] could not list Gemini models: %s", str(e)[:200])
        _available_models = names
    return _available_models or None


async def openai_models() -> set | None:
    """OpenAI model names this API key can use (cached)."""
    global _openai_models
    if not OPENAI_API_KEY:
        return None
    if _openai_models is None:
        names = set()
        try:
            async with httpx.AsyncClient(timeout=20) as client:
                r = await client.get("https://api.openai.com/v1/models",
                                     headers={"Authorization": f"Bearer {OPENAI_API_KEY}"})
            if r.status_code == 200:
                names = {m.get("id", "") for m in r.json().get("data", [])}
                log.info("[ai-writer] OpenAI GPT models available: %s",
                         ", ".join(sorted(n for n in names if re.fullmatch(r"gpt-[\d.]+(-mini)?", n))))
            else:
                log.warning("[ai-writer] could not list OpenAI models: %s %s", r.status_code, r.text[:200])
        except Exception as e:  # noqa: BLE001
            log.warning("[ai-writer] could not list OpenAI models: %s", str(e)[:200])
        _openai_models = names
    return _openai_models or None


async def openai_chain(fast: bool = False) -> list[str]:
    """Best OpenAI models first: the newest flagship GPT (or the newest mini for quick steps)."""
    if not OPENAI_API_KEY:
        return []
    avail = await openai_models()
    if CHEAPEST:
        # lowest-cost models for EVERY step: newest nano first, then minis as a fallback
        if avail:
            nanos = sorted((n for n in avail if re.fullmatch(r"gpt-\d+(\.\d+)?-nano", n)), key=_version, reverse=True)
            minis = sorted((n for n in avail if re.fullmatch(r"gpt-\d+(\.\d+)?-mini", n)), key=_version)
            return nanos[:2] + minis[:1]
        return ["gpt-5-nano", "gpt-5-mini"]
    chain = [m for m in ((OPENAI_FAST_MODEL,) if fast else ()) + (OPENAI_MODEL,) if m]
    if avail:
        flagship = sorted((n for n in avail if re.fullmatch(r"gpt-\d+(\.\d+)?", n)), key=_version, reverse=True)
        minis = sorted((n for n in avail if re.fullmatch(r"gpt-\d+(\.\d+)?-mini", n)), key=_version, reverse=True)
        chain += (minis[:1] + flagship[:1]) if fast else (flagship[:2] + minis[:1])
    else:
        chain += ["gpt-5-mini", "gpt-5"] if fast else ["gpt-5", "gpt-5-mini"]
    return chain


async def gemini_chain() -> list[str]:
    if not GEMINI_API_KEY:
        return []
    avail = await available_models()
    chain = [m for m in (WRITER_MODEL, BACKUP_WRITER_MODEL) if m]
    if avail:
        flash = [n for n in avail if re.fullmatch(r"gemini-[\d.]+-flash(-preview)?", n)]
        stable = sorted((n for n in flash if not n.endswith("preview")), key=_version, reverse=True)
        preview = sorted((n for n in flash if n.endswith("preview")), key=_version, reverse=True)
        chain += stable[:2] + preview[:1]
        chain = [m for m in chain if m in avail]
    else:
        chain += ["gemini-3-flash-preview"]
    chain.append(PLANNER_MODEL)  # last resort: the lite model
    return chain


def _dedupe(chain: list[str]) -> list[str]:
    out = []
    for m in chain:
        if m and m not in out and m not in DEAD_MODELS:
            out.append(m)
    return out


async def smart_models() -> list[str]:
    """Models for analysis / writing / checking, best first: OpenAI, then Gemini as backup."""
    chain = await openai_chain()
    if not chain or USE_GEMINI_BACKUP:
        chain += await gemini_chain()
    return _dedupe(chain)


def check_ai_keys() -> None:
    if not OPENAI_API_KEY and not GEMINI_API_KEY:
        raise WriterError("No AI key set. Add OPENAI_API_KEY to ai-writer/.env (or my-strapi/.env) and restart the AI writer.")


OPENAI_WRITER_MODEL = os.getenv("OPENAI_WRITER_MODEL", "").strip()  # optional: better model for writing only


async def writer_models() -> list[str]:
    """Writing + rewrite steps: OPENAI_WRITER_MODEL first (e.g. gpt-5-mini) when set, then the normal chain."""
    chain = await smart_models()
    return _dedupe([OPENAI_WRITER_MODEL] + chain) if OPENAI_WRITER_MODEL else chain


async def fast_models() -> list[str]:
    """Models for quick steps (search planning)."""
    chain = await openai_chain(fast=True)
    if not chain or USE_GEMINI_BACKUP:
        chain += ([PLANNER_MODEL] if GEMINI_API_KEY else []) + await gemini_chain()
    return _dedupe(chain)


async def call_openai(model: str, prompt: str, temperature: float, max_tokens: int,
                      effort: str, limit: float) -> tuple[str, str]:
    """One OpenAI Chat Completions call in JSON mode. Returns (text, finish_reason)."""
    reasoning = re.match(r"(gpt-5|o\d)", model) is not None
    payload: dict = {
        "model": model,
        "messages": [{"role": "user", "content": prompt}],
        "response_format": {"type": "json_object"},
        "max_completion_tokens": max_tokens,
    }
    if reasoning and model not in NO_THINKING_CFG:
        payload["reasoning_effort"] = OPENAI_REASONING_EFFORT or effort
    if not reasoning and model not in NO_TEMPERATURE:
        payload["temperature"] = temperature
    async with httpx.AsyncClient(timeout=limit + 10) as client:
        r = await client.post("https://api.openai.com/v1/chat/completions", json=payload,
                              headers={"Authorization": f"Bearer {OPENAI_API_KEY}"})
    if r.status_code != 200:
        try:
            err = r.json().get("error", {})
            detail = f"{err.get('code') or err.get('type') or ''}: {err.get('message') or r.text}"
        except Exception:  # noqa: BLE001
            detail = r.text
        raise Exception(f"OpenAI {r.status_code} {detail[:400]}")
    choice = r.json()["choices"][0]
    finish = choice.get("finish_reason") or ""
    return choice["message"].get("content") or "", ("MAX_TOKENS" if finish == "length" else finish)


async def call_gemini(model: str, prompt: str, temperature: float, max_tokens: int,
                      thinking: str | None, limit: float) -> tuple[str, str]:
    cfg = dict(
        temperature=temperature,
        max_output_tokens=max_tokens,
        response_mime_type="application/json",
        automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
    )
    if thinking and model.startswith("gemini-3") and model not in NO_THINKING_CFG:
        cfg["thinking_config"] = types.ThinkingConfig(thinking_level=thinking)
    resp = await gemini.aio.models.generate_content(
        model=model, contents=prompt, config=types.GenerateContentConfig(**cfg))
    finish = ""
    try:
        finish = str(resp.candidates[0].finish_reason or "")
    except Exception:  # noqa: BLE001
        pass
    return resp.text or "", finish


async def ask(label: str, prompt: str, *, models: list[str] | None = None, temperature: float,
              max_tokens: int, timeout: float, deadline: float, tries: int = 3,
              effort: str = "medium") -> dict:
    """Ask the AI for JSON (OpenAI first when configured, Gemini as backup).
    - tries each model in turn, skipping retired (404) and currently overloaded ones
    - overloaded (5xx): one retry after a pause, then the model is skipped for 5 minutes
    - broken / cut-off JSON: retried with lighter reasoning so the answer fits
    - `effort`: OpenAI reasoning effort for this step (low / medium / high)
    - never runs past `deadline`"""
    models = [m for m in (models or await smart_models()) if m not in DEAD_MODELS]
    now = time.monotonic()
    ready = [m for m in models if BUSY_UNTIL.get(m, 0) <= now]
    models = ready + [m for m in models if m not in ready]  # busy ones only as a last resort
    last_error: Exception | None = None
    for model in models:
        thinking = None
        for attempt in range(tries):
            remaining = deadline - time.monotonic()
            if remaining < 20:
                raise WriterError(f"Ran out of time during '{label}'. Try a lower word count.")
            limit = min(timeout, remaining)
            started = time.monotonic()
            try:
                if is_openai(model):
                    text, finish = await asyncio.wait_for(
                        call_openai(model, prompt, temperature, max_tokens, thinking or effort, limit), timeout=limit)
                else:
                    text, finish = await asyncio.wait_for(
                        call_gemini(model, prompt, temperature, max_tokens, thinking, limit), timeout=limit)
            except asyncio.TimeoutError:
                last_error = WriterError(f"AI model {model} timed out after {int(limit)}s during '{label}'")
                log.warning("[ai-writer] %s: %s timed out after %ds", label, model, limit)
                break
            except Exception as e:  # noqa: BLE001
                last_error = e
                msg = str(e)
                log.warning("[ai-writer] %s: %s attempt %d/%d failed: %s",
                            label, model, attempt + 1, tries, msg[:200])
                if re.search(r"invalid_api_key|Incorrect API key|OpenAI 401", msg):
                    raise WriterError("OpenAI API key is invalid. Check OPENAI_API_KEY in ai-writer/.env (or my-strapi/.env).")
                if re.search(r"404|NOT_FOUND|no longer available|model_not_found|does not exist", msg):
                    DEAD_MODELS.add(model)  # retired / not allowed for this key: never try it again
                    break
                if re.search(r"400|INVALID", msg) and re.search(r"thinking|reasoning", msg, re.I):
                    NO_THINKING_CFG.add(model)
                    continue
                if re.search(r"400", msg) and "temperature" in msg.lower():
                    NO_TEMPERATURE.add(model)
                    continue
                if re.search(r"insufficient_quota|429|RESOURCE_EXHAUSTED|quota|rate_limit", msg):
                    if "rate_limit" in msg and attempt == 0:
                        await asyncio.sleep(15)  # per-minute limit: wait and retry once
                        continue
                    BUSY_UNTIL[model] = time.monotonic() + 3600
                    break
                if re.search(r"50[0-4]|UNAVAILABLE|high demand|overloaded|server_error", msg):
                    if attempt >= 1:
                        BUSY_UNTIL[model] = time.monotonic() + 300  # skip it for 5 minutes
                        log.info("[ai-writer] %s is overloaded - using other models for now", model)
                        break
                    await asyncio.sleep(8)
                    continue
                await asyncio.sleep(3)
                continue

            try:
                result = parse_json_text(text)
            except Exception as e:  # noqa: BLE001
                last_error = WriterError(f"{model} returned broken JSON during '{label}': {e}")
                log.warning("[ai-writer] %s: %s returned broken JSON (%s, %d chars, finish=%s) - retrying with lighter reasoning",
                            label, model, str(e)[:80], len(text or ""), finish or "?")
                thinking = "low"
                continue
            log.info("[ai-writer] %s: %s answered in %.0fs", label, model, time.monotonic() - started)
            return result
    raise last_error or WriterError(f"'{label}' failed: no AI model available")


# --------------------------------------------------------------------------
# 2. Plan searches
# --------------------------------------------------------------------------

PLAN_PROMPT = """Today's date is $date. You are the Research Agent planning Google searches for an entertainment article.

KEYWORD: $keyword
EXACT TOPIC (from the H1 - every query must keep ALL its qualifiers, e.g. Indian / Hindi / Telugu / all time / 2026): $topic
AUDIENCE LOCATION: $location
LANGUAGE: $language
ADDITIONAL INSTRUCTIONS: $instructions

Do not rely only on the exact keyword. Write $n search queries that are VARIATIONS of the topic and together surface the most current, specific and authoritative evidence (official announcements, trade publications, established news and entertainment sites).
Cover, where relevant to this topic:
- how news sites would title the topic (with the current year if time-bound),
- the hard data behind it (budget, production cost, box office collection, release date, OTT platform, cast, director),
- each specific film / person / sequel the topic involves (e.g. "Dhurandhar Part 2 budget" separately from "Dhurandhar budget"),
- latest updates and changes ("postponed", "new release date", "official announcement", "latest update").
Keep the key names and every qualifier of the EXACT TOPIC in every query. Fix spelling. No site: operators.
Write queries the way a person types into Google: 3-9 words each. Never write long lists of data fields into one query.
Only ask for budget / box office / release-date data when the topic is about that; for a ratings or "best of all time" topic search for the ranked lists themselves (e.g. "highest rated Indian movies IMDb", "top rated Hindi films of all time list").

Example for "Dhurandhar movie budget": Dhurandhar budget, Dhurandhar Part 2 budget, Dhurandhar production budget, Dhurandhar budget reports, Dhurandhar latest update, Dhurandhar release date, Dhurandhar official announcement.

Freshness: "month" only for breaking news of the last few weeks; "year" for upcoming / latest / this-year / anything that changes; "any" for evergreen. When unsure, "year".

Return ONLY JSON: {"queries": ["...", "..."], "time_sensitive": true, "freshness": "year", "search_intent": "listicle / budget / box office / release date / news / biography / ..."}"""


async def plan_queries(inp: dict, deadline: float) -> tuple[list[dict], bool]:
    prompt = fill(PLAN_PROMPT, date=today_long(), n=SEARCH_VARIATIONS,
                  **{**inp, "instructions": inp["instructions"] or "(none)"})
    try:
        plan = await ask("plan searches", prompt, models=await fast_models(), effort="low",
                         temperature=0.3, max_tokens=4000, timeout=90, deadline=deadline, tries=1)
    except Exception:  # noqa: BLE001  planner failing is fine; fall back to the keyword only
        plan = {}

    freshness = plan.get("freshness")
    tbs = "qdr:m" if freshness == "month" else "qdr:y" if freshness == "year" else ""
    time_sensitive = bool(plan.get("time_sensitive", True))
    if is_evergreen(inp["topic"]):
        # "of all time" lists: recent news / last-year filters only find "best of 2026" articles
        tbs, time_sensitive = "", False

    seen = {inp["keyword"].lower(), inp["topic"].lower()}
    planned = []
    for q in plan.get("queries") or []:
        q = str(q or "").strip()
        if len(q.split()) > 12:  # rambling "dossier" queries return junk - skip them
            continue
        if q and q.lower() not in seen:
            seen.add(q.lower())
            planned.append(q)
    planned = planned[:SEARCH_VARIATIONS]

    queries = [{"q": inp["topic"], "tbs": "", "news": False}]
    for i, q in enumerate(planned):
        queries.append({"q": q, "tbs": tbs if i == 0 else "", "news": False})
    if time_sensitive and not is_evergreen(inp["topic"]):
        # Google News: dated, recent coverage - catches postponements and updates
        queries.append({"q": inp["topic"], "tbs": tbs or "qdr:y", "news": True})
    return queries, time_sensitive


# --------------------------------------------------------------------------
# 3. SerpAPI search
# --------------------------------------------------------------------------

SERP_LOG: list = []  # per-request search log (reset per request)
_serp_sem = asyncio.Semaphore(4)  # SerpAPI dislikes many parallel calls


SEARCH_STATE = {"used": 0}   # per request
_key_turn = {"i": 0}
KEY_BLOCKED_UNTIL: dict = {}  # key -> time until which it is skipped


def searches_left() -> int:
    return max(0, MAX_SEARCHES + SEARCH_STATE.get("bonus", 0) - SEARCH_STATE["used"])


def _key_failed(data: dict) -> bool:
    """Errors caused by the KEY (not by the query): switch to the other key."""
    err = str(data.get("error") or "")
    return bool(re.search(r"invalid api key|run out of searches|account|plan|limit|quota|unauthor|forbidden|"
                          r"HTTP 40[13]|HTTP 429|too many", err, re.I)) and "hasn't returned any results" not in err


async def serp_search(client: httpx.AsyncClient, query: dict, inp: dict) -> dict:
    if SEARCH_STATE["used"] >= MAX_SEARCHES + SEARCH_STATE.get("bonus", 0):
        log.info("[ai-writer] search limit (%d per article) reached - skipping %r", MAX_SEARCHES, query["q"][:60])
        return {"skipped": True}
    SEARCH_STATE["used"] += 1
    async with _serp_sem:
        data = await _serp_search(client, query, inp)
    count = len(serp_items(data))
    err = data.get("error")
    SERP_LOG.append({"q": query["q"], "news": bool(query.get("news")), "results": count,
                     "error": str(err)[:300] if err else ""})
    if err:
        log.warning("[ai-writer] SerpAPI error for %r: %s", query["q"], str(err)[:200])
    else:
        log.info("[ai-writer] search %r%s: %d results", query["q"][:70],
                 " (news)" if query.get("news") else "", count)
    return data


async def _serp_search(client: httpx.AsyncClient, query: dict, inp: dict) -> dict:
    params = {
        "engine": "google",
        "q": query["q"],
        "location": inp["location"],
        "hl": inp["hl"],
        "device": inp["device"],
        "num": "10",
    }
    if query.get("tbs"):
        params["tbs"] = query["tbs"]
    if query.get("news"):
        params["tbm"] = "nws"

    if not SERPAPI_KEYS:
        if SERPER_API_KEY:
            return await _serper_backup(client, query, inp, "no SerpAPI key set")
        return {"error": "No SerpAPI key set (SERPAPI_KEYS in ai-writer/.env (or my-strapi/.env))"}
    now = time.monotonic()
    if SERPER_API_KEY and all(KEY_BLOCKED_UNTIL.get(k, 0) > now for k in SERPAPI_KEYS):
        # every SerpAPI key failed in the last 30 minutes: go straight to Serper
        return await _serper_backup(client, query, inp, "every SerpAPI key failed in the last 30 minutes ("
                                    + (LAST_SERPAPI_ERROR["error"] or "see the earlier log") + ")")
    # take turns between the keys; on a key problem try the next key for the same query
    start = _key_turn["i"]
    _key_turn["i"] += 1
    order = [SERPAPI_KEYS[(start + j) % len(SERPAPI_KEYS)] for j in range(len(SERPAPI_KEYS))]
    now = time.monotonic()
    order = [k for k in order if KEY_BLOCKED_UNTIL.get(k, 0) <= now] + [k for k in order if KEY_BLOCKED_UNTIL.get(k, 0) > now]
    data: dict = {"error": "no response"}
    for n, key in enumerate(order, 1):
        data = {"error": "no response"}
        for _ in range(2):
            try:
                r = await client.get("https://serpapi.com/search.json", params={**params, "api_key": key}, timeout=60)
                data = r.json()
                if r.status_code >= 400 and "error" not in data:
                    data["error"] = f"HTTP {r.status_code}"
                break
            except Exception as e:  # noqa: BLE001
                data = {"error": str(e)}
        if not _key_failed(data):
            return data
        KEY_BLOCKED_UNTIL[key] = time.monotonic() + 1800  # skip this key for 30 minutes
        LAST_SERPAPI_ERROR["error"] = str(data.get("error"))[:200]
        log.warning("[ai-writer] SerpAPI key %d/%d failed (%s)%s", SERPAPI_KEYS.index(key) + 1, len(SERPAPI_KEYS),
                    str(data.get("error"))[:120], " - trying the other key" if n < len(order) else "")
    if SERPER_API_KEY and data.get("error"):
        log.warning("[ai-writer] SerpAPI could not search (%s) - using Serper instead", str(data.get("error"))[:120])
        return await _serper_backup(client, query, inp, "SerpAPI: " + str(data.get("error"))[:200])
    return data


LAST_SERPAPI_ERROR = {"error": ""}


async def _serper_backup(client: httpx.AsyncClient, query: dict, inp: dict, why: str) -> dict:
    """Serper after SerpAPI failed. If Serper fails too, the error shows BOTH reasons (not only Serper's)."""
    data = await _serper_search(client, query, inp)
    if data.get("error"):
        err = str(data["error"])
        if re.search(r"HTTP 40[13]|unauthori[sz]ed|invalid api key", err, re.I):
            err += " - SERPER_API_KEY is wrong or not active (check the key on serper.dev)"
        elif re.search(r"credit", err, re.I):
            err += " - the Serper account is out of credits"
        data["error"] = f"{why} · backup {err}"
    return data


GL_CODES = {"india": "in", "united states": "us", "usa": "us", "united kingdom": "gb", "uk": "gb", "canada": "ca",
            "australia": "au", "uae": "ae", "united arab emirates": "ae", "singapore": "sg", "pakistan": "pk"}
SERPER_TBS = {"qdr:h", "qdr:d", "qdr:w", "qdr:m", "qdr:y"}


async def _serper_search(client: httpx.AsyncClient, query: dict, inp: dict) -> dict:
    """serper.dev Google search, returned in the same shape as SerpAPI so the rest works unchanged."""
    loc = str(inp.get("location") or "").lower()
    gl = next((code for name, code in GL_CODES.items() if name in loc), "in")
    body = {"q": query["q"], "gl": gl, "hl": inp.get("hl") or "en", "num": 10}
    if query.get("tbs") in SERPER_TBS:
        body["tbs"] = query["tbs"]
    url = "https://google.serper.dev/news" if query.get("news") else "https://google.serper.dev/search"
    try:
        r = await client.post(url, json=body, timeout=40,
                              headers={"X-API-KEY": SERPER_API_KEY, "Content-Type": "application/json"})
        data = r.json() if r.content else {}
    except Exception as e:  # noqa: BLE001
        return {"error": f"Serper: {e}"}
    if r.status_code >= 400:
        return {"error": f"Serper HTTP {r.status_code}: {str(data.get('message') or data)[:200]}"}

    def row(x, i, news=False):
        return {"title": x.get("title") or "", "link": x.get("link") or "", "snippet": x.get("snippet") or "",
                "date": x.get("date") or "", "position": x.get("position") or i + 1,
                **({"source": x.get("source") or ""} if news else {})}
    out = {"organic_results": [row(x, i) for i, x in enumerate(data.get("organic") or [])],
           "news_results": [row(x, i, True) for i, x in enumerate(data.get("news") or [])],
           "top_stories": [row(x, i, True) for i, x in enumerate(data.get("topStories") or [])],
           # related searches + People also ask, same keys as SerpAPI (used as related keywords)
           "related_searches": [{"query": x.get("query")} for x in data.get("relatedSearches") or [] if isinstance(x, dict)],
           "related_questions": [{"question": x.get("question")} for x in data.get("peopleAlsoAsk") or [] if isinstance(x, dict)],
           "engine": "serper"}
    if data.get("knowledgeGraph"):
        out["knowledge_graph"] = data["knowledgeGraph"]
    log.info("[ai-writer] Serper search %r: %d results", query["q"][:70],
             len(out["organic_results"]) + len(out["news_results"]) + len(out["top_stories"]))
    return out


def related_terms(responses: list[dict], keyword: str, limit: int = 12) -> list[str]:
    """Google's "related searches" and "People also ask" for the searches made: real phrases readers type."""
    out, seen = [], {keyword.strip().lower()}
    for res in responses or []:
        if not isinstance(res, dict) or res.get("skipped"):
            continue
        items = [r.get("query") for r in res.get("related_searches") or [] if isinstance(r, dict)]
        items += [r.get("question") for r in res.get("related_questions") or [] if isinstance(r, dict)]
        for t in items:
            t = re.sub(r"\s+", " ", str(t or "")).strip()
            if 3 <= len(t) <= 90 and t.lower() not in seen:
                seen.add(t.lower())
                out.append(t)
    return out[:limit]


def serp_items(res: dict) -> list[dict]:
    if res.get("skipped"):
        return []
    return (
        [{**r, "_news": True} for r in res.get("top_stories") or []]
        + [{**r, "_news": True} for r in res.get("news_results") or []]
        + list(res.get("organic_results") or [])
    )


# --------------------------------------------------------------------------
# 4. Merge, filter and rank candidates
# --------------------------------------------------------------------------

BLOCKED = [
    "youtube.com", "youtu.be", "vimeo.com", "dailymotion.com", "facebook.com",
    "instagram.com", "twitter.com", "x.com", "threads.net", "threads.com", "tiktok.com",
    "pinterest.com", "pinterest.in", "quora.com", "reddit.com", "linkedin.com",
    "spotify.com", "merriam-webster.com", "dictionary.com", "cambridge.org",
]
STOP = {
    "the", "and", "for", "with", "from", "that", "this", "what", "which", "when", "where",
    "who", "how", "why", "are", "was", "were", "will", "top", "best", "new", "latest",
    "list", "upcoming", "movie", "movies", "film", "films", "day", "days", "full", "guide",
    "all", "about", "you", "your", "can", "get", "vs", "edition", "ranking", "ranked",
    "rankings", "update", "updates", "complete", "ultimate", "detailed", "most", "ever",
    "every", "here", "know", "need", "things",
}
WORD_SPLIT = re.compile(r"[^a-z0-9ऀ-ॿ]+")


def host_of(url: str) -> str:
    m = re.match(r"^https?://([^/?#:]+)", url, re.I)
    return re.sub(r"^www\.", "", m.group(1).lower()) if m else ""


def is_blocked(host: str) -> bool:
    return any(host == b or host.endswith("." + b) for b in BLOCKED)


def rank_candidates(search_responses: list[dict], keyword: str, limit: int) -> list[dict]:
    kw = keyword.lower()
    terms = list(dict.fromkeys(t for t in WORD_SPLIT.split(kw) if len(t) >= 3 and t not in STOP))

    def relevance(text: str) -> float:
        if not terms:
            return 1.0
        flat = WORD_SPLIT.sub("", text.lower())
        return sum(1 for t in terms if t in flat) / len(terms)

    errors, by_url = [], {}
    for res in search_responses:
        if res.get("error"):
            err = res["error"]
            errors.append(err if isinstance(err, str) else json.dumps(err))
        for idx, r in enumerate(serp_items(res)):
            url = str(r.get("link") or "").split("#")[0]
            host = host_of(url)
            if not host or is_blocked(host):
                continue
            rel = relevance(f"{r.get('title', '')} {r.get('snippet', '')} {url}")
            if rel < 0.25:
                continue
            position = r.get("position") or idx + 1
            score = rel * 10 + (6 if r.get("_news") else 0) + max(1, 12 - position)
            if url in by_url:
                by_url[url]["score"] += score + 5  # found by several searches = stronger
                continue
            by_url[url] = {
                "title": r.get("title") or url, "url": url, "host": host, "rel": rel,
                "snippet": r.get("snippet") or "", "date": r.get("date") or "", "score": score,
            }

    # strong matches first; weaker matches only fill the remaining slots
    ordered = sorted(by_url.values(), key=lambda x: (x["rel"] >= 0.5, x["score"]), reverse=True)
    per_host, ranked = {}, []
    for r in ordered:
        per_host[r["host"]] = per_host.get(r["host"], 0) + 1
        if per_host[r["host"]] <= 2:
            ranked.append(r)
    ranked = ranked[:limit]

    if not ranked:
        if errors:
            raise WriterError("SerpAPI search failed: " + errors[0])
        raise WriterError(
            f'Google found no pages that match "{keyword}". '
            "Try a more specific keyword (full title, year, language)."
        )
    return ranked


# --------------------------------------------------------------------------
# 5. Fetch pages: clean text + publish / update dates
# --------------------------------------------------------------------------

BROWSER_HEADERS = {
    "User-Agent": ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
                   "(KHTML, like Gecko) Chrome/126.0 Safari/537.36"),
    "Accept": "text/html,application/xhtml+xml",
    "Accept-Language": "en-IN,en;q=0.9",
}
PUB_KEYS = {"article:published_time", "og:published_time", "datepublished", "pubdate",
            "publishdate", "publish-date", "date", "dc.date", "dc.date.issued",
            "sailthru.date", "parsely-pub-date", "article.published", "publication_date"}
MOD_KEYS = {"article:modified_time", "og:updated_time", "datemodified", "last-modified",
            "dc.date.modified", "article.updated", "modified_time"}
NOISE = re.compile(r"related|recommend|trending|comment|sidebar|newsletter|advert|promo|"
                   r"also-read|read-more|more-from|popular|share-|social|breadcrumb|widget", re.I)


def norm_date(value) -> str:
    m = re.search(r"(\d{4})-(\d{2})-(\d{2})", str(value or ""))
    return f"{m.group(1)}-{m.group(2)}-{m.group(3)}" if m else ""


def ld_dates(obj, out: dict) -> None:
    if isinstance(obj, dict):
        for key in ("datePublished", "dateModified"):
            if isinstance(obj.get(key), str) and key not in out:
                out[key] = obj[key]
        for v in obj.values():
            ld_dates(v, out)
    elif isinstance(obj, list):
        for v in obj:
            ld_dates(v, out)


async def fetch_page(client: httpx.AsyncClient, url: str, sem: asyncio.Semaphore) -> str:
    async with sem:
        try:
            r = await client.get(url, headers=BROWSER_HEADERS, timeout=FETCH_TIMEOUT, follow_redirects=True)
            if "html" not in r.headers.get("content-type", "html"):
                return ""
            return r.text
        except Exception:  # noqa: BLE001
            return ""


def list_items_from_html(soup) -> list[str]:
    """Ranked lists that are not plain text: JSON-LD ItemList (IMDb charts, many list sites) and
    poster grids (Letterboxd: data-film-name / data-item-name). Returns "1. Name (rating 8.4)" lines."""
    out: list[str] = []

    def walk(obj):
        if isinstance(obj, list):
            for x in obj:
                walk(x)
        elif isinstance(obj, dict):
            if str(obj.get("@type", "")).lower() == "itemlist":
                for i, el in enumerate(obj.get("itemListElement") or [], 1):
                    item = el.get("item") if isinstance(el, dict) and isinstance(el.get("item"), dict) else el
                    if not isinstance(item, dict):
                        continue
                    name = item.get("name") or el.get("name")
                    if not name:
                        continue
                    line = f"{el.get('position') or i}. {name}"
                    rating = (item.get("aggregateRating") or {}).get("ratingValue") if isinstance(item.get("aggregateRating"), dict) else None
                    year = str(item.get("datePublished") or "")[:4]
                    if year.isdigit():
                        line += f" ({year})"
                    if rating:
                        line += f" - rating {rating}"
                    out.append(line)
            for v in obj.values():
                if isinstance(v, (dict, list)):
                    walk(v)

    for s in soup.find_all("script", type="application/ld+json"):
        try:
            walk(json.loads(s.string or ""))
        except Exception:  # noqa: BLE001
            continue
    if not out:
        names = []
        for el in soup.find_all(attrs={"data-film-name": True}) or soup.find_all(attrs={"data-item-name": True}):
            name = (el.get("data-film-name") or el.get("data-item-name") or "").strip()
            year = (el.get("data-film-release-year") or "").strip()
            if name:
                names.append(f"{name} ({year})" if year and year not in name else name)
        names = list(dict.fromkeys(names))
        out = [f"{i}. {n}" for i, n in enumerate(names, 1)] if len(names) >= 5 else []
    return out[:100]


def extract_page(html: str) -> dict:
    """Return {'text', 'published', 'updated'} from raw HTML."""
    if not html:
        return {"text": "", "published": "", "updated": ""}
    soup = BeautifulSoup(html, "html.parser")

    # dates first (before tags are removed)
    published, updated = "", ""
    for m in soup.find_all("meta"):
        key = (m.get("property") or m.get("name") or m.get("itemprop") or "").lower()
        content = m.get("content") or ""
        if key in PUB_KEYS and not published:
            published = norm_date(content)
        elif key in MOD_KEYS and not updated:
            updated = norm_date(content)
    found: dict = {}
    for s in soup.find_all("script", type="application/ld+json"):
        try:
            ld_dates(json.loads(s.string or ""), found)
        except Exception:  # noqa: BLE001
            continue
    published = published or norm_date(found.get("datePublished"))
    updated = updated or norm_date(found.get("dateModified"))
    if not published:
        t = soup.find("time", attrs={"datetime": True})
        if t:
            published = norm_date(t.get("datetime"))

    listed = list_items_from_html(soup)

    # main text
    root = soup.find("article") or soup.find("main")
    if not (root and len(root.get_text(" ", strip=True)) > 1200):
        root = soup.body or soup
    for tag in root.find_all(["script", "style", "noscript", "svg", "nav", "header",
                              "footer", "aside", "form", "iframe", "button"]):
        tag.decompose()
    for el in root.find_all(["div", "section", "ul", "ol"]):
        if getattr(el, "decomposed", False):
            continue
        attrs = " ".join(el.get("class") or []) + " " + (el.get("id") or "")
        if attrs.strip() and NOISE.search(attrs) and len(el.get_text(" ", strip=True)) < 2500:
            el.decompose()
    for h in root.find_all(["h1", "h2", "h3", "h4"]):
        h.insert_before("\n## ")
    text = root.get_text("\n")
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n\s*\n+", "\n", text).strip()
    if listed:
        text = "LIST ON THIS PAGE (in page order):\n" + "\n".join(listed) + "\n\n" + text
    return {"text": text, "published": published, "updated": updated}


async def read_pages(client: httpx.AsyncClient, candidates: list[dict], want: int,
                     prefix: str, max_chars: int) -> list[dict]:
    """Fetch candidates in parallel; keep the first `want` that are readable."""
    sem = asyncio.Semaphore(6)
    htmls = await asyncio.gather(*(fetch_page(client, c["url"], sem) for c in candidates))
    readable, unreadable = [], []
    for c, html in zip(candidates, htmls):
        page = extract_page(html)
        item = {**c, "text": page["text"][:max_chars],
                "published": page["published"], "updated": page["updated"]}
        (readable if len(page["text"]) > 800 else unreadable).append(item)
    chosen = (readable + unreadable)[:want]  # fall back to snippet-only pages if needed
    for i, item in enumerate(chosen):
        item["id"] = f"{prefix}{i + 1}"
        if len(item["text"]) <= 800:
            item["text"] = "(page could not be read - snippet only)"
    return chosen


def snippet_source(responses: list[dict], keyword: str) -> dict | None:
    """Google's own result titles + snippets as one extra source (social / video results included)."""
    lines, seen = [], set()
    for res in responses or []:
        for r in serp_items(res if isinstance(res, dict) else {}):
            snip = re.sub(r"\s+", " ", str(r.get("snippet") or "")).strip()
            title = re.sub(r"\s+", " ", str(r.get("title") or "")).strip()
            if not snip or snip in seen:
                continue
            seen.add(snip)
            host = urlparse(str(r.get("link") or "")).netloc.replace("www.", "")
            date = f" ({r['date']})" if r.get("date") else ""
            lines.append(f"- {title} [{host}]{date}: {snip}")
    if len(lines) < 4:
        return None
    return {"title": f"Google search results for \"{keyword}\" (titles and snippets)", "host": "google.com",
            "url": "https://www.google.com/search?q=" + re.sub(r"\s+", "+", keyword.strip()),
            "text": "Search result snippets (short extracts shown by Google; each line names its site):\n"
                    + "\n".join(lines[:25]), "published": None, "updated": None, "snippets": True,
            # every source needs the same keys as a read page (source_block reads snippet / date)
            "snippet": "Titles and snippets of the Google results (not a page that was read)", "date": ""}


async def too_few_pages_rescue(client: httpx.AsyncClient, inp: dict, searches: list[dict], sources: list[dict],
                          max_chars: int) -> tuple[list[dict], int, list[dict]]:
    """Fewer than 3 readable pages (often a bare name like "Yung DSA": results are YouTube / Instagram / X, or news
    sites block reading). Search again with context - Google's related searches first ("yung dsa bigg boss 20"),
    then "<keyword> news" / "who is <keyword>" - and read the new pages. If still short, Google's snippets become one
    extra source. Returns (sources, readable pages, new search responses)."""
    kw = inp["topic"]
    words = set(re.findall(r"[a-z0-9\u0900-\u097f]+", kw.lower()))
    related = [t for t in inp.get("related_searches") or []
               if words & set(re.findall(r"[a-z0-9\u0900-\u097f]+", t.lower())) and t.lower() != kw.lower()]
    queries = [{"q": related[0], "tbs": "", "news": False}] if related else []
    queries += [{"q": f"{kw} news", "tbs": "qdr:y", "news": True}, {"q": f"who is {kw}", "tbs": "", "news": False}]
    SEARCH_STATE["bonus"] = SEARCH_STATE.get("bonus", 0) + 2          # this rescue may go 2 over the normal limit
    new = list(await asyncio.gather(*(serp_search(client, q, inp) for q in queries[:3])))
    have = {s.get("url") for s in sources}
    cands = [c for c in rank_candidates(new, kw, limit=PAGES_TO_READ + 10) if c.get("url") not in have]
    more = await read_pages(client, cands, want=PAGES_TO_READ, prefix="R", max_chars=max_chars) if cands else []
    good = [x for x in sources + more if not x["text"].startswith("(page")]
    bad = [x for x in sources if x["text"].startswith("(page")]
    readable = len(good)
    if 1 <= readable < 3:
        snip = snippet_source(searches + new, kw)
        if snip:
            good.append(snip)
    merged = (good + bad)[:max(PAGES_TO_READ, len(good))]
    for i, item in enumerate(merged):
        item["id"] = f"S{i + 1}"
    log.info("[ai-writer] rescue research: %d searches, %d readable pages now (+%s snippets source)",
             len(queries[:3]), readable, "a" if any(x.get("snippets") for x in merged) else "no")
    return merged, readable, new


def source_block(s: dict) -> str:
    """One source for the AI prompts. Uses .get() so a source with a missing key never stops the article."""
    dates = f"published {s.get('published') or 'unknown'}"
    if s.get("updated"):
        dates += f", updated {s['updated']}"
    if s.get("date"):
        dates += f", Google shows: {s['date']}"
    return (f"[{s.get('id', '')}] {s.get('title', '')}\nSITE: {s.get('host', '')}\nURL: {s.get('url', '')}\nDATES: {dates}\n"
            f"SNIPPET: {s.get('snippet', '')}\nCONTENT:\n{s.get('text', '')}")


# --------------------------------------------------------------------------
# 6. ANALYZE sources + extract claims
# --------------------------------------------------------------------------

ANALYZE_PROMPT = """You are the RESEARCH AGENT (Stage 1) for Entertainment India. TODAY'S DATE (current_date): $date. Do NOT write the article. Understand the topic completely first.

RULEBOOK (follow every rule that applies to research):
$rules

KEYWORD: $keyword
OPTIONAL H1: $h1
EXACT TOPIC TO COVER (keep every qualifier, e.g. Indian / Hindi / all time): $topic
ADDITIONAL INSTRUCTIONS: $instructions
AUDIENCE LOCATION: $location

RESEARCH DATA - Google results that were fetched and read (each with site, URL and publish / update dates):
$sources

TASKS
1. search_intent: the dominant intent (rule 23) and topic: what the reader wants to know.
2. criteria: exact eligibility criteria every item must meet (category / industry / language, time period, the measure being ranked, anything implied). Rule C1/C2.
3. For EVERY source (rules 5, 6, 8): relevance, freshness, authority scores 0-10; tier 1/2/3; primary (official source?); original_reporting (true) or copies/cites another outlet (cites = that outlet's name); ignore=true for irrelevant, thin, scraped, duplicate, AI-spam or outdated pages (say why).
4. competitors (rule 20): for the 5 most relevant pages only: the H1, up to 6 main headings, what they miss (short).
5. content_gaps (rule 21): questions competitors fail to answer that this article should answer.
6. entities (rule 33/34): people, films, companies, platforms with official spellings.
7. claims: every specific fact from relevant sources - numbers, money, dates, status, cast, director, producer, production house, distributor, OTT, runtime, box office (with period and net/gross), budgets (what the figure covers), plus facts needed to check eligibility (original language / industry, release year).
   - One claim per subject + attribute + value; different values from different sites = separate claims.
   - "quote" copied VERBATIM (max 15 words); no quote = no claim. Never use memory.
   - At most $max_claims claims: the ones that matter for this article (ranking figures, dates, status, cast/crew, eligibility). Skip trivia.
   - "kind": how the source presents it - official / confirmed / reported / estimated / rumour.
   - "as_of": date the fact was true per the source; "cites": outlet the source attributes it to, if any.
8. candidates: every item that might belong, with each criterion pass / fail / unknown and the claim ids.
9. verify: up to $max_verify Google searches, priority: (a) eligibility unknown, (b) time-sensitive status that may have changed (rules 9, 10, 17), (c) important claims with fewer than 2 independent sources (rule 7), (d) conflicts (rule 11). Phrase like news headlines.

Return ONLY JSON:
{
 "search_intent": "listicle - budget",
 "topic": "...",
 "criteria": ["..."],
 "sources": [{"id": "S1", "relevance": 8, "freshness": 7, "authority": 6, "tier": 2, "primary": false, "original_reporting": true, "cites": "", "ignore": false, "why": "short"}],
 "competitors": [{"id": "S1", "h1": "...", "headings": ["..."], "covers": ["..."], "misses": ["..."]}],
 "content_gaps": ["..."],
 "entities": ["..."],
 "claims": [{"id": "C1", "subject": "Love & War", "attribute": "release date", "value": "14 August 2026", "kind": "reported", "as_of": "2026-03-02", "sources": ["S2"], "cites": "", "quote": "verbatim words"}],
 "candidates": [{"name": "Toxic", "checks": [{"criterion": "Hindi-language (Bollywood) film", "result": "unknown", "claims": ["C9"]}]}],
 "verify": [{"query": "Love and War release date postponed", "claim_ids": ["C1"], "reason": "release date may have changed"}]
}"""


async def analyze_sources(inp: dict, sources: list[dict], deadline: float) -> dict:
    prompt = fill(ANALYZE_PROMPT, date=today_long(), keyword=inp["keyword"], topic=inp["topic"], location=inp["location"],
                  h1=inp["h1"] or "(none)", instructions=inp["instructions"] or "(none)",
                  sources="\n\n---\n\n".join(source_block(s) for s in sources),
                  max_verify=MAX_VERIFY_SEARCHES, rules=load_rules(), max_claims=MAX_CLAIMS)
    result = await ask("analyze sources", prompt, temperature=0.1, effort="low",
                       max_tokens=24000, timeout=150, deadline=deadline, tries=2)
    for key in ("claims", "sources", "verify", "criteria", "candidates", "competitors",
                "content_gaps", "entities"):
        result.setdefault(key, [])
    return result


# --------------------------------------------------------------------------
# 7. VERIFY with extra searches
# --------------------------------------------------------------------------

async def run_verification(client: httpx.AsyncClient, inp: dict, plans: list[dict],
                           known_urls: set[str]) -> list[dict]:
    plans = [p for p in plans if str(p.get("query") or "").strip()][:min(MAX_VERIFY_SEARCHES, searches_left())]
    if not plans:
        return []
    responses = await asyncio.gather(*(
        serp_search(client, {"q": p["query"], "tbs": "", "news": False}, inp) for p in plans
    ))

    evidence, to_read = [], []
    for plan, res in zip(plans, responses):
        hits = []
        for r in serp_items(res):
            url = str(r.get("link") or "").split("#")[0]
            host = host_of(url)
            if not host or is_blocked(host):
                continue
            hits.append({"title": r.get("title") or url, "url": url, "host": host,
                         "snippet": r.get("snippet") or "", "date": r.get("date") or ""})
            if len(hits) >= 5:
                break
        evidence.append({"query": plan["query"], "reason": plan.get("reason", ""),
                         "claim_ids": plan.get("claim_ids", []), "hits": hits})
        # read the 2 best new pages for each query
        for h in [h for h in hits if h["url"] not in known_urls][:2]:
            known_urls.add(h["url"])
            to_read.append(h)

    pages = await read_pages(client, to_read, want=len(to_read), prefix="V", max_chars=3500)
    by_url = {p["url"]: p for p in pages}
    for ev in evidence:
        for h in ev["hits"]:
            if h["url"] in by_url:
                p = by_url[h["url"]]
                h.update(id=p["id"], text=p["text"], published=p["published"], updated=p["updated"])
    return evidence


def evidence_block(evidence: list[dict]) -> str:
    out = []
    for i, ev in enumerate(evidence, 1):
        lines = [f"VERIFICATION SEARCH {i}: \"{ev['query']}\" (checking {', '.join(ev['claim_ids']) or '-'}: {ev['reason']})"]
        for h in ev["hits"]:
            tag = f"[{h['id']}]" if h.get("id") else "[snippet only]"
            dates = f"published {h.get('published') or 'unknown'}"
            if h.get("date"):
                dates += f", Google shows: {h['date']}"
            lines.append(f"- {tag} {h.get('title', '')} | {h.get('host', '')} | {dates}\n  SNIPPET: {h.get('snippet', '')}")
            if h.get("id") and h.get("text") and not h["text"].startswith("(page"):
                lines.append(f"  PAGE EXCERPT: {h['text'][:3500]}")
        out.append("\n".join(lines))
    return "\n\n".join(out) or "(no verification searches were run)"


# --------------------------------------------------------------------------
# 8. RECONCILE into a fact sheet
# --------------------------------------------------------------------------

RECONCILE_PROMPT = """You are the FACT-CHECK DESK for Entertainment India. TODAY'S DATE (current_date): $date. Your training data is out of date - use ONLY the evidence below, never memory.

RULEBOOK (apply every research, verification, freshness, conflict, budget, number, date, box-office, OTT, confidence and eligibility rule):
$rules

KEYWORD: $keyword
SEARCH INTENT: $intent
TOPIC: $topic
ELIGIBILITY CRITERIA: $criteria

SOURCE ASSESSMENT (tier, primary, original reporting, who they cite):
$scores

CLAIMS EXTRACTED FROM THE SOURCES:
$claims

CANDIDATE ITEMS:
$candidates

VERIFICATION SEARCH RESULTS (newer checks run to confirm or correct claims):
$evidence

Build the VERIFIED FACT SHEET (rule 18) - the single source of truth for the writer.
1. Freshness (rules 9, 10, 16, 17, 47): newest reliable evidence wins. An old date overtaken by a postponement must not be used; record the previous value only as context.
2. Independence (rules 7, 8): count independent sources only - pages that copy or cite the same outlet count once. Important claims need 2+ independent reliable sources; controversial / fast-changing ones preferably 3+.
3. Conflicts (rule 11): for every disagreement build a comparison (values by source, latest, resolution) and resolve with the priority: official > latest reliable > multiple independent reliable > older reliable > unverified. Never pick a number just because it appears most often.
4. Status (rule 12) and confidence (rule 40) for every fact:
   status: confirmed (official / makers announced) | reported | estimated | disputed | unknown
   confidence: high (official or multiple strong independent) | medium (credible, not official) | low (single source, rumour, weak)
   Low-confidence facts must not be presented as fact (writer will label or omit).
5. Budgets (rules 13, 14): state what the figure covers (production only / incl. marketing / two-part / franchise) and which film it belongs to. Never combine numbers yourself. Box office (rule 46): always the category and period. Release dates (rule 47): announced / original / postponed / expected / tentative / confirmed. OTT (rule 48): platform, date, official or not.
6. Eligibility (rule C1/C2): decide every candidate against EVERY criterion with evidence; unknown = not eligible. Rank eligible items strictly by the requested measure; items without the ranking figure are not ranked.
7. Top sources (rule 19): select the $top_n+ strongest S# sources by accuracy, freshness, authority, primary status, original reporting, relevance, evidence quality, depth - not simply the first results.
8. Article plan (rules 20, 21, 23, 25): what a reader-first, search-intent-matching article should contain, which content gaps to answer, and whether a Quick Overview table helps.

Return ONLY JSON:
{
 "facts": [{"id": "F1", "subject": "Love & War", "attribute": "release date", "value": "postponed to 2027", "previous_value": "14 August 2026", "status": "reported", "confidence": "high", "independent_sources": 3, "support": ["V2", "S4", "S6"], "as_of": "2026-09-10", "note": "short reason"}],
 "conflicts": [{"claim": "Border 2 budget", "values": {"S1": "Rs 150 crore", "S3": "Rs 275 crore"}, "latest": "Rs 275 crore (S3, Sept 2026)", "resolution": "how it was resolved", "confidence": "medium"}],
 "items": [{"rank": 1, "name": "Ramayana: Part 1", "ranking_value": "Rs 900 crore (reported)", "checks": [{"criterion": "...", "result": "pass", "evidence": "F4"}], "facts": ["F1", "F2"]}],
 "also_notable": [{"name": "...", "why": "...", "facts": ["F9"]}],
 "excluded": [{"name": "Toxic", "reason": "Kannada-language film (Sandalwood), not Bollywood", "evidence": "F12"}],
 "primary_sources": ["S2"],
 "top_sources": ["S3", "S1", "S5", "S2", "S7"],
 "article_plan": {"angle": "one sentence", "quick_overview_table": true, "sections": ["Intro", "1. ...", "closing section (e.g. Final Verdict / What's Next)"], "gaps_to_answer": ["..."]},
 "caution": ["facts requiring caution, short"],
 "editor_warnings": ["short, specific things a human should double-check"]
}"""


async def reconcile(inp: dict, analysis: dict, sources: list[dict], evidence: list[dict],
                    deadline: float) -> dict:
    meta = {s["id"]: s for s in sources}
    scores = []
    for sc in analysis.get("sources", []):
        s = meta.get(sc.get("id"))
        if s:
            scores.append({**sc, "site": s["host"], "published": s.get("published") or s.get("date") or "unknown",
                           "updated": s.get("updated") or ""})
    prompt = fill(RECONCILE_PROMPT, date=today_long(), keyword=inp["keyword"], rules=load_rules(),
                  intent=analysis.get("search_intent") or "(decide)",
                  topic=analysis.get("topic") or inp["keyword"], criteria=dumps(analysis.get("criteria", [])),
                  scores=dumps(scores), claims=dumps(analysis.get("claims", [])),
                  candidates=dumps(analysis.get("candidates", [])), evidence=evidence_block(evidence),
                  top_n=TOP_SOURCES)
    sheet = await ask("fact sheet", prompt, temperature=0.1, effort="medium",
                      max_tokens=24000, timeout=120, deadline=deadline, tries=2)
    for key in ("facts", "excluded", "editor_warnings", "top_sources", "items", "also_notable",
                "conflicts", "primary_sources", "caution"):
        sheet.setdefault(key, [])
    sheet.setdefault("article_plan", {})
    return sheet


def sheet_from_analysis(analysis: dict) -> dict:
    """Fallback fact sheet when the fact-sheet step runs out of time: built directly from the
    analyst's claims (with their quotes and sources), so the article can still be written."""
    status_map = {"official": "confirmed", "confirmed": "confirmed", "reported": "reported",
                  "estimated": "estimated", "rumour": "reported", "rumor": "reported"}
    facts = []
    for i, c in enumerate(analysis.get("claims", []), 1):
        srcs = c.get("sources") or []
        facts.append({"id": f"F{i}", "subject": c.get("subject"), "attribute": c.get("attribute"),
                      "value": c.get("value"), "status": status_map.get(str(c.get("kind", "")).lower(), "reported"),
                      "confidence": "medium" if len(srcs) >= 2 else "low", "support": srcs})
    excluded = [{"name": c.get("name"), "reason": "; ".join(f"{x.get('criterion')}: {x.get('result')}"
                                                             for x in c.get("checks", []) if x.get("result") != "pass")}
                for c in analysis.get("candidates", [])
                if any(x.get("result") != "pass" for x in c.get("checks", []))]
    scored = sorted((x for x in analysis.get("sources", []) if not x.get("ignore")),
                    key=lambda x: (x.get("relevance", 0) + x.get("freshness", 0) + x.get("authority", 0)), reverse=True)
    return {"facts": facts, "excluded": excluded, "items": [], "also_notable": [], "conflicts": [],
            "primary_sources": [x["id"] for x in scored if x.get("primary")],
            "top_sources": [x["id"] for x in scored[:TOP_SOURCES]], "article_plan": {},
            "caution": ["Fact sheet was built quickly from the research notes - double-check key figures."],
            "editor_warnings": []}


def outlet_names(ids: list, lookup: dict) -> list[str]:
    names = []
    for i in ids or []:
        if isinstance(i, str) and i.startswith("snippet:"):
            names.append(i.split(":", 1)[1])
        elif i in lookup:
            names.append(lookup[i].get("host", ""))
    return [n for n in dict.fromkeys(names) if n]


def sheet_for_writer(sheet: dict, lookup: dict | None = None) -> dict:
    """What the writer / reviewer need: facts with status, confidence and outlet names
    (for natural attribution), the ranked items, exclusions and the plan."""
    lookup = lookup or {}
    facts = {}
    for f in sheet.get("facts", []):
        if STRICT_FACTS and str(f.get("confidence", "")).lower() == "low":
            continue  # rule 40: low-confidence information is not given to the writer at all
        facts[f.get("id")] = {
            **{k: (money_in_crore(f.get(k)) if k in ("value", "previous_value") and isinstance(f.get(k), str) else f.get(k))
               for k in ("subject", "attribute", "value", "previous_value", "status", "confidence")},
            # outlet names only where attribution matters; otherwise the writer cites sources in every sentence
            **({"reported_by": outlet_names(f.get("support"), lookup)}
               if str(f.get("status", "")).lower() in ("disputed", "estimated") else {}),
        }
    items = [{"rank": it.get("rank"), "name": it.get("name"), "ranking_value": it.get("ranking_value"),
              "facts": [facts[i] for i in it.get("facts") or [] if i in facts]}
             for it in sheet.get("items", [])]
    return {
        "ranked_items": items,
        "also_notable": sheet.get("also_notable", []),
        "excluded_do_not_include": [{"name": e.get("name"), "reason": e.get("reason")} for e in sheet.get("excluded", [])],
        "all_facts": list(facts.values()),
        "article_plan": sheet.get("article_plan", {}),
        "facts_requiring_caution": sheet.get("caution", []) + [
            f"Do NOT state: {f.get('subject')} - {f.get('attribute')} (low confidence, left out)"
            for f in sheet.get("facts", []) if STRICT_FACTS and str(f.get("confidence", "")).lower() == "low"][:10],
    }


# --------------------------------------------------------------------------
# FAST MODE: one combined research + fact-sheet call
# --------------------------------------------------------------------------

FAST_RESEARCH_PROMPT = """You are the RESEARCH AGENT and FACT-CHECK DESK for Entertainment India, working fast but carefully. TODAY'S DATE (current_date): $date. Your training data is out of date - use ONLY the sources below, never memory.

RULEBOOK (apply every research, verification, freshness, conflict, budget, number, date, box-office, OTT, confidence and eligibility rule):
$rules

KEYWORD: $keyword
OPTIONAL H1: $h1
EXACT TOPIC TO COVER (keep every qualifier, e.g. Indian / Hindi / all time): $topic
ADDITIONAL INSTRUCTIONS: $instructions
AUDIENCE LOCATION: $location

SOURCES - Google results (incl. Google News) that were fetched and read, with publish / update dates:
$sources

In ONE pass:
1. Decide the search intent, topic and exact eligibility criteria (category / industry / language, time period, ranking measure).
2. Judge every source (tier 1/2/3, primary or not, fresh or outdated, copies another outlet or original). Ignore irrelevant, thin, spam or outdated pages.
3. Build the VERIFIED FACT SHEET: max $max_facts facts, the ones the article needs. Newest reliable evidence wins; count independent sources only; resolve conflicts (official > latest reliable > multiple independent > older > unverified); give every fact a status (confirmed / reported / estimated / disputed / unknown) and confidence (high / medium / low). Budgets: which film and what the figure covers. Box office: category and period. Release dates: confirmed / tentative / postponed.
4. Check every candidate item against every eligibility criterion; unknown = not eligible. Rank eligible items by the requested measure.
5. Pick the $top_n strongest sources and plan a reader-first article.

Return ONLY compact JSON:
{
 "search_intent": "...", "topic": "...", "criteria": ["..."],
 "sources": [{"id": "S1", "tier": 2, "primary": false, "ignore": false}],
 "facts": [{"id": "F1", "subject": "...", "attribute": "...", "value": "...", "previous_value": "", "status": "reported", "confidence": "medium", "independent_sources": 2, "support": ["S1", "S4"]}],
 "conflicts": [{"claim": "...", "resolution": "...", "confidence": "medium"}],
 "items": [{"rank": 1, "name": "...", "ranking_value": "...", "facts": ["F1", "F2"]}],
 "also_notable": [{"name": "...", "why": "...", "facts": ["F9"]}],
 "excluded": [{"name": "...", "reason": "..."}],
 "primary_sources": ["S2"],
 "top_sources": ["S3", "S1", "S5", "S2", "S7"],
 "entities": ["..."], "content_gaps": ["..."],
 "article_plan": {"angle": "...", "quick_overview_table": true, "sections": ["Intro", "...", "closing section"]},
 "caution": ["..."], "editor_warnings": ["..."]
}
For a non-list topic, "items" can be empty: the facts and article_plan carry the article."""


def fast_queries(inp: dict) -> list[dict]:
    """3 searches without an AI planning step: the keyword, latest updates, and Google News."""
    kw = inp["topic"]
    if is_evergreen(kw):
        core = list_core(kw)
        return [
            {"q": kw, "tbs": "", "news": False},
            {"q": f"{core} list", "tbs": "", "news": False},
            {"q": f"{core} IMDb" if RATING_WORDS.search(kw) else f"{core} ranked", "tbs": "", "news": False},
        ]
    return [
        {"q": kw, "tbs": "", "news": False},
        {"q": f"{kw} latest update", "tbs": "qdr:y", "news": False},
        {"q": kw, "tbs": "qdr:y", "news": True},
    ]


async def fast_research(inp: dict, sources: list[dict], deadline: float, timeout: float = 60) -> tuple[dict, dict]:
    prompt = fill(FAST_RESEARCH_PROMPT, date=today_long(), rules=load_rules(), keyword=inp["keyword"], topic=inp["topic"],
                  h1=inp["h1"] or "(none)", instructions=inp["instructions"] or "(none)",
                  location=inp["location"], max_facts=40, top_n=TOP_SOURCES,
                  sources="\n\n---\n\n".join(source_block(s) for s in sources))
    r = await ask("research + fact sheet", prompt, models=await fast_models(), temperature=0.1,
                  effort="low", max_tokens=16000, timeout=timeout, deadline=deadline)
    for key in ("facts", "excluded", "editor_warnings", "top_sources", "items", "also_notable",
                "conflicts", "primary_sources", "caution", "sources", "criteria", "entities", "content_gaps"):
        r.setdefault(key, [])
    r.setdefault("article_plan", {})
    analysis = {k: r.get(k) for k in ("search_intent", "topic", "criteria", "sources", "entities", "content_gaps")}
    analysis.update(claims=[], candidates=[], verify=[], competitors=[])
    return analysis, r


# --------------------------------------------------------------------------
# 9. WRITE from the fact sheet
# --------------------------------------------------------------------------

WRITE_PROMPT = """You are the WRITER for Entertainment India: senior entertainment writer and SEO strategist. Write one completely original, accurate, reader-first $format ($page_type).

RULEBOOK (follow every writing, SEO, structure, attribution, uncertainty and style rule - it overrides everything else):
$rules

INPUT
Primary keyword: $keyword
Optional H1: $h1   (use it unless the research shows it is inaccurate, misleading or mismatched with search intent - rule 1)
Additional instructions: $instructions
Current date: $date (the current year is $year)
Secondary keywords (use naturally where they fit): $secondary
Related searches people make on Google (related searches + "People also ask"): $related
  -> use the ones the facts can answer, naturally: as a heading, inside the text or as an FAQ. Never force one in.
Audience location: $location | Language: write EVERYTHING (H1, titles, body, FAQs) in $language - even when the keyword or the optional H1 is in another language (then write a $language H1 with the same meaning) | Author: $author
Search intent: $intent
Content type: $content_type_guide
Length: between $word_min and $word_max words (BINDING - the app rejects shorter articles). Reach it with real depth - context, background, explanation, comparisons and reader takeaways - never filler or repetition.
Eligibility criteria: $criteria
Entities (official spellings): $entities
Content gaps competitors miss (answer the relevant ones): $gaps

KNOWLEDGE POLICY (rules.md C6):
- TIME-SENSITIVE or MEASURABLE facts - numbers, dates, years, rankings, box office, budgets, ratings, release status, OTT dates, anything recent or "latest" - ONLY from the verified fact sheet.
- STABLE BACKGROUND KNOWLEDGE you are sure of is ALLOWED and expected, to give context and depth: what a film/show/song is, who the artists are and what they are known for, genre, story premise, a person's well-known career, why a type of song/film tends to be popular, how a chart or platform works in general. Do not put numbers or dates in background sentences unless they are in the fact sheet or source excerpts. Never contradict the research. If unsure, leave it out.

VERIFIED FACT SHEET from the fact-check desk - the source of truth for every time-sensitive or measurable fact (rule 19):
$brief

SOURCE EXCERPTS (use them for context, details and depth; names, credits and background details from here are fine; take numbers/dates only if they agree with the fact sheet; never copy their sentences):
$excerpts

HOW TO USE THE FACT SHEET
- Cover ranked_items in rank order following article_plan. Do not add, drop or re-rank items. Never include excluded_do_not_include items (a one-line "why X is not on this list" is allowed only if readers would expect it).
- Uncertainty language by status (rule 12): confirmed -> "the makers announced..."; reported -> "according to reports..." / "according to <outlet>..."; estimated -> "estimated at..."; disputed -> "reports differ..."; unknown -> "has not been officially disclosed". Low-confidence facts: label clearly or omit (rule 40).
- NEVER name websites, newspapers, TV channels or news agencies (BBC, Indian Express, NDTV, Pinkvilla, PTI...) anywhere - not even for a disputed figure: write "according to reports" / "reports suggest". State facts directly ("Made on a reported ₹300 crore budget, the film...", "Critics called the screenplay..."). Never write "according to X's listing", "quoted in", "the table marks it" or similar.
- previous_value: mention only when the change itself matters to the reader (e.g. a postponement), in one sentence.
- No headings or sentences about the research / fact-checking process (rule C3).
- No unsupported superlatives (rule 45); keep Part 1 / Part 2 / franchise, net / gross, budget / collection distinct (rules 13, 14, 46).

$style

FORMAT
- content_markdown: NO H1 (it is a separate field), start with the introduction (rule 26: answer fast, keyword naturally, no generic openers).
- Then H2/H3 sections with engaging, varied headings (see HEADINGS), a key-details table inside the section where it fits best (when it helps), and a short closing section with a fitting heading (see CLOSING).
- NO FAQ section and NO sources section in the body - FAQs go in "faqs", sources are added by the system.
- Paragraphs of 2-4 sentences; bullets and tables where useful; not all bullets (rule 27).
- NO links of any kind (no source links, no internal links, no URLs), NO images, NO embeds (tweets, videos, iframes) and NO "Also Read" lines: our editors add all of those by hand. No HTML or source ids. Do not mention AI or this prompt.

HOUSE STYLE SAMPLES - real, published EntertainIndia articles chosen by our editors. Copy their voice, headline and heading style and pacing; NEVER copy their facts or sentences:
$samples

Return ONLY valid JSON:
{
  "h1": "the H1",
  "meta_title": "SEO title, ~50-60 chars, keyword included, accurate, no clickbait (rule 29)",
  "meta_description": "~140-160 chars, keyword included, says what the reader learns (rule 30)",
  "slug": "short-readable-slug (rule 31)",
  "keywords": ["primary keyword", "5-10 related terms actually used"],
  "search_intent": "the intent you wrote for",
  "content_markdown": "the full article body in markdown",
  "faqs": [{"question": "genuinely useful question", "answer": "direct 2-4 sentence answer from the fact sheet"}],  (PLAIN TEXT only - no **bold**, *italic*, headings, lists or links in questions and answers)
  "editor_notes": "1-3 short sentences on anything thin or needing a human check, or empty string"
}
Use 4-6 genuinely useful FAQs when appropriate (rule 25)."""


LIST_TOPIC = re.compile(r"\b(top|best|highest|lowest|most|biggest|greatest|worst|ranked|ranking|list)\b", re.I)
MIN_LIST_ITEMS = int(os.getenv("MIN_LIST_ITEMS", "3"))


def is_list_topic(inp: dict, analysis: dict) -> bool:
    return bool(LIST_TOPIC.search(inp["topic"])) or "list" in str(analysis.get("search_intent") or "").lower()


SYNONYM_PROMPT = """Write $n Google search queries that mean EXACTLY the same as this topic but use different words, the way Indian entertainment fans search: synonyms (costliest = highest budget = most expensive = big budget), common nicknames (Shah Rukh Khan = SRK), "list", "films"/"movies". Keep every qualifier (person, industry, language, year, platform). 3-8 words each. No site: operators.
TOPIC: $topic
Return ONLY JSON: {"queries": ["...", "..."]}"""


async def synonym_queries(inp: dict, n: int = 3) -> list[str]:
    """Alternative wordings of the topic for the rescue search (AI first, simple rules as backup)."""
    topic, core = inp["topic"], list_core(inp["topic"])
    out: list[str] = []
    try:
        r = await ask("synonyms", fill(SYNONYM_PROMPT, n=n, topic=topic), models=await fast_models(),
                      temperature=0.4, effort="low", max_tokens=1500, timeout=30,
                      deadline=time.monotonic() + 45, tries=1)
        out = [str(q).strip() for q in r.get("queries") or [] if 2 <= len(str(q).split()) <= 10]
    except Exception as e:  # noqa: BLE001
        log.warning("[ai-writer] synonym queries failed (%s) - using simple variations", str(e)[:120])
    out += [f"{core} list", f"best {core}"]
    done = {str(x.get("q") or "").lower() for x in SERP_LOG} | {topic.lower()}
    uniq = []
    for q in out:
        if q.lower() not in done and q.lower() not in {u.lower() for u in uniq}:
            uniq.append(q)
    return uniq[:n]


async def rescue_research(inp: dict, sources: list[dict], evidence: list[dict], deadline: float):
    """Second, focused research round on the exact topic: short searches + full pages of the
    verification hits. Returns (pages, analysis, sheet) or None."""
    try:
        topic = inp["topic"]
        SEARCH_STATE["bonus"] = SEARCH_STATE.get("bonus", 0) + RESCUE_SEARCHES  # only this rescue may search more
        qs = await synonym_queries(inp, RESCUE_SEARCHES)
        inp["_rescue_queries"] = qs
        log.info("[ai-writer] searching synonyms: %s", " | ".join(qs))
        queries = [{"q": q, "tbs": "", "news": False} for q in qs][:searches_left()]
        async with httpx.AsyncClient() as client:
            searches = await asyncio.gather(*(serp_search(client, q, inp) for q in queries))
            known = {s["url"] for s in sources}
            cands = [c for c in rank_candidates(list(searches), topic, limit=12) if c["url"] not in known]
            seen = {c["url"] for c in cands}
            for ev in evidence:
                for h in ev.get("hits", []):
                    if h["url"] not in known and h["url"] not in seen:
                        seen.add(h["url"])
                        cands.append({k: h.get(k) for k in ("title", "url", "host", "snippet", "date")})
            pages = await read_pages(client, cands[:16], want=8, prefix="R", max_chars=7000) if cands else []
        pages = [p for p in pages if not p["text"].startswith("(page")]
        log.info("[ai-writer] focused research read %d new pages", len(pages))
        # judge the new pages TOGETHER with the readable pages from the first round
        old = [s for s in sources if not s["text"].startswith("(page")]
        pool = pages + old[:max(0, 14 - len(pages))]
        if len(pool) < 2:
            return None
        relaxed = {**inp, "instructions": "\n".join(filter(None, [inp.get("instructions"), (
            "SECOND RESEARCH ROUND - the first round wrongly found no eligible items. Eligibility criteria come "
            "from the topic words only (e.g. Indian + feature film + of all time). Do NOT require one website's "
            "own method (e.g. Letterboxd member ratings or vote thresholds). " + measure_rule(inp["topic"]) + " "
            "An item is eligible when a reliable source lists it for this topic. Build the ranked items list.")]))}
        analysis, sheet = await fast_research(relaxed, pool, deadline, timeout=110)
        return pages, analysis, sheet
    except Exception as e:  # noqa: BLE001
        log.warning("[ai-writer] focused research failed: %s", str(e)[:200])
        return None


BOX_OFFICE_WORDS = re.compile(r"\b(flops?|hits?|blockbusters?|disasters?|super ?hits?|box[- ]office|grossing|grossers?|"
                              r"earn(ing|ers?)?|collections?|commercial|budget|costliest|expensive|losses|money)\b", re.I)
RATING_MEASURE = re.compile(r"rotten|imdb|critic|rating|rated|score|/10|%", re.I)


def measure_rule(topic: str) -> str:
    """The ranking measure comes from the topic WORDS (rule C8)."""
    if BOX_OFFICE_WORDS.search(topic or ""):
        if re.search(r"\b(flops?|disasters?|failures?|worst)\b", topic or "", re.I):
            return ("FLOP topic: a flop is a film that failed commercially (box-office verdict flop / disaster, gross "
                    "below budget, reported losses) OR was badly received by critics and audiences (weak story, "
                    "screenplay, length, performances). Mix both kinds; for each item say which kind of flop it was "
                    "and why. Commercial failures rank first (biggest losses first), then critically panned films.")
        return ("Rank by BOX OFFICE as the topic words ask: hit / blockbuster / highest grossing = collections; "
                "costliest = budget. NEVER replace this with critic scores, Rotten Tomatoes or IMDb ratings.")
    return ("Rank by the measure the topic words ask for; for best / highest rated / greatest use the most widely "
            "reported rating (prefer IMDb user rating; say which).")


def measure_mismatch(topic: str, sheet: dict) -> bool:
    """Box-office topic ranked by ratings = wrong intent."""
    vals = [str(it.get("ranking_value") or "") for it in sheet.get("items") or []]
    return bool(BOX_OFFICE_WORDS.search(topic or "")) and bool(vals) and \
        sum(1 for v in vals if RATING_MEASURE.search(v) and not re.search(r"crore|cr\b|\$|₹|rs\.?|million|gross|budget", v, re.I)) > len(vals) / 2


# --- ITEM DETAILS: for every ranked item, look up its own facts (release date, director, cast, budget,
# box office...) from its Wikipedia infobox. Free (no SerpAPI search), all items at the same time.
WIKI_API = "https://en.wikipedia.org/w/api.php"
WIKI_HEADERS = {"User-Agent": "EntertainIndiaAIWriter/1.0 (https://entertainindia.com; editorial research)"}
ENRICH_ITEMS = int(os.getenv("ENRICH_ITEMS", "10"))
INFOBOX_FIELDS = {   # label on Wikipedia -> attribute name in the fact sheet
    "directed by": "director", "written by": "writer", "screenplay by": "screenplay", "story by": "story",
    "produced by": "producer", "starring": "cast", "music by": "music", "production company": "production",
    "production companies": "production", "distributed by": "distributor", "release date": "release date",
    "release dates": "release date", "running time": "running time", "language": "language", "budget": "budget",
    "box office": "box office", "released": "release date", "genre": "genre", "length": "length", "label": "label",
    "songwriter(s)": "songwriters", "songwriters": "songwriters", "producer(s)": "producer", "composer(s)": "composer",
    "lyricist(s)": "lyricist", "singer(s)": "singer", "network": "network", "original network": "network",
    "original release": "original release", "no. of seasons": "seasons", "no. of episodes": "episodes",
    "created by": "creator", "based on": "based on", "cinematography": "cinematography",
}
GENERIC_WORDS = {"top", "best", "worst", "flop", "flops", "hit", "hits", "movie", "movies", "film", "films", "song",
                 "songs", "list", "of", "the", "all", "time", "ever", "highest", "lowest", "grossing", "rated",
                 "biggest", "most", "costliest", "budget", "box", "office", "in", "and", "a", "an", "to", "with",
                 "latest", "new", "upcoming", "series", "web", "shows", "show", "albums", "album", "by", "for", "on",
                 "ranked", "ranking", "blockbuster", "blockbusters", "disaster", "disasters", "superhit", "superhits",
                 "indian", "bollywood", "hindi", "tollywood", "telugu", "tamil", "south", "hollywood"}


def item_kind(topic: str) -> str:
    t = (topic or "").lower()
    if re.search(r"\bsongs?\b|\btracks?\b", t):
        return "song"
    if re.search(r"\balbums?\b", t):
        return "album"
    if re.search(r"\bseries\b|\bshows?\b|\bserials?\b|\bdramas?\b", t):
        return "series"
    if re.search(r"\b(movies?|films?|flops?|hits?|blockbusters?|box[- ]office|grossing)\b", t):
        return "film"
    return ""


def context_terms(topic: str) -> list[str]:
    """Names in the topic (e.g. 'aamir', 'khan') used to pick the right Wikipedia page."""
    words = [w for w in re.split(r"[^a-z0-9]+", (topic or "").lower()) if w]
    return [w for w in words if w not in GENERIC_WORDS and not w.isdigit() and len(w) > 2]


def _norm_title(t: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", re.sub(r"\s*\(.*?\)\s*", " ", (t or "").lower())).strip()


def _clean_cell(text: str) -> str:
    text = re.sub(r"\[\s*(\d+|[a-z]|note \d+|citation needed)\s*\]", "", text or "", flags=re.I)
    return re.sub(r"\s+", " ", text).strip(" ;,")


def parse_infobox(html: str) -> tuple[dict, str]:
    """(fields, lead) from a Wikipedia page section 0."""
    soup = BeautifulSoup(html or "", "html.parser")
    fields: dict = {}
    box = soup.select_one("table.infobox")
    if box:
        for row in box.select("tr"):
            th, td = row.find("th"), row.find("td")
            if not th or not td:
                continue
            label = _clean_cell(th.get_text(" ")).lower()
            key = INFOBOX_FIELDS.get(label)
            if not key or key in fields:
                continue
            for br in td.find_all("br"):
                br.replace_with(", ")
            for li in td.find_all("li"):
                li.append(", ")
            value = _clean_cell(re.sub(r"(,\s*)+", ", ", td.get_text(" ")))
            value = re.sub(r"\s+([,.)])", r"\1", value).replace("( ", "(")
            if value:
                fields[key] = value[:220]
    paras = [_clean_cell(x.get_text(" ")) for x in soup.select("p")]
    lead = " ".join(t for t in paras if len(t) > 80)[:1400]
    return fields, lead


def section_text(html: str, limit: int = 1200) -> str:
    soup = BeautifulSoup(html or "", "html.parser")
    return " ".join(t for t in (_clean_cell(x.get_text(" ")) for x in soup.select("p")) if len(t) > 40)[:limit]


SECTION_WANT = {"critical reception": re.compile(r"critical (reception|response)|^reception|^reviews?", re.I),
                "box office performance": re.compile(r"box[- ]office|commercial (performance|response)", re.I)}


async def _wiki_sections(client: httpx.AsyncClient, title: str) -> dict:
    """Text of the Reception and Box office sections: what critics disliked, how it performed."""
    out: dict = {}
    try:
        r = await client.get(WIKI_API, headers=WIKI_HEADERS, timeout=FETCH_TIMEOUT, params={
            "action": "parse", "page": title, "prop": "sections", "redirects": "1", "format": "json", "formatversion": "2"})
        secs = (r.json().get("parse") or {}).get("sections") or []
        wanted = {}
        for key, rx in SECTION_WANT.items():
            hit = next((x for x in secs if rx.search(str(x.get("line") or ""))), None)
            if hit and hit.get("index"):
                wanted[key] = hit["index"]

        async def one(key, idx):
            rr = await client.get(WIKI_API, headers=WIKI_HEADERS, timeout=FETCH_TIMEOUT, params={
                "action": "parse", "page": title, "prop": "text", "section": idx, "redirects": "1",
                "format": "json", "formatversion": "2"})
            return key, section_text((rr.json().get("parse") or {}).get("text") or "")
        for key, txt in await asyncio.gather(*(one(k, i) for k, i in wanted.items())):
            if txt:
                out[key] = txt
    except Exception as e:  # noqa: BLE001
        log.info("[ai-writer] sections lookup failed for %r: %s", title, str(e)[:100])
    return out


async def wiki_lookup(client: httpx.AsyncClient, name: str, kind: str, ctx: list[str]) -> dict | None:
    """Find the item's own Wikipedia page and read its infobox. None when not sure it is the right page."""
    try:
        q = " ".join([name, kind] + ctx[:3]).strip()
        r = await client.get(WIKI_API, headers=WIKI_HEADERS, timeout=FETCH_TIMEOUT, params={
            "action": "query", "list": "search", "srsearch": q, "srlimit": "5", "format": "json", "formatversion": "2"})
        hits = (r.json().get("query") or {}).get("search") or []
        want = _norm_title(name)
        picks = [h for h in hits if _norm_title(h.get("title")) == want] or \
                [h for h in hits if _norm_title(h.get("title")).startswith(want) and want] or \
                [h for h in hits if want and difflib.SequenceMatcher(None, _norm_title(h.get("title")), want).ratio() >= 0.88]
        if not picks:
            return None
        # same name, several pages (e.g. Ghajini 2005 Tamil / 2008 Hindi): prefer the one that mentions the topic names
        def score(h):
            snip = (h.get("snippet") or "").lower()
            return (sum(1 for w in ctx if w in snip), kind and kind in (h.get("title") or "").lower())
        title = max(picks, key=score)["title"]
        r = await client.get(WIKI_API, headers=WIKI_HEADERS, timeout=FETCH_TIMEOUT, params={
            "action": "parse", "page": title, "prop": "text", "section": "0", "redirects": "1",
            "format": "json", "formatversion": "2"})
        data = r.json().get("parse") or {}
        fields, lead = parse_infobox(data.get("text") or "")
        if not fields:
            return None
        blob = (lead + " " + " ".join(fields.values())).lower()
        if ctx and not any(w in blob for w in ctx):
            return None  # page does not mention the person / topic: probably a different work with the same name
        page = data.get("title") or title
        extra = await _wiki_sections(client, page)
        return {"title": page, "url": "https://en.wikipedia.org/wiki/" + page.replace(" ", "_"),
                "fields": fields, "lead": lead, "sections": extra}
    except Exception as e:  # noqa: BLE001
        log.info("[ai-writer] details lookup failed for %r: %s", name, str(e)[:120])
        return None


async def lookup_many(inp: dict, names: list[str], cache: dict) -> list[dict | None]:
    """Wikipedia details for many titles at the same time (cached per article)."""
    kind, ctx = item_kind(inp["topic"]), context_terms(inp.get("original_keyword") or inp["topic"])
    todo = [n for n in dict.fromkeys(names) if _norm_title(n) not in cache]
    if todo:
        async with httpx.AsyncClient(follow_redirects=True) as client:
            res = await asyncio.gather(*(wiki_lookup(client, n, kind, ctx) for n in todo))
        for n, info in zip(todo, res):
            cache[_norm_title(n)] = info
    return [cache.get(_norm_title(n)) for n in names]


async def enrich_items(inp: dict, sheet: dict, cache: dict | None = None) -> list[dict]:
    """Adds each ranked item's own details to the fact sheet. Returns the detail pages (W1, W2...) for
    the source list. Costs no SerpAPI searches; all items are looked up at the same time."""
    items = [it for it in sheet.get("items") or [] if it.get("name")][:ENRICH_ITEMS]
    if not items:
        return []
    found = await lookup_many(inp, [str(it["name"]) for it in items], cache if cache is not None else {})
    pages, n = [], len(sheet.get("facts") or [])
    for it, info in zip(items, found):
        if not info:
            continue
        wid = f"W{len(pages) + 1}"
        sections = info.get("sections") or {}
        text = f"{info['lead']}\n" + "\n".join(f"{k}: {v}" for k, v in list(info["fields"].items()) + list(sections.items()))
        pages.append({"id": wid, "title": f"{info['title']} - Wikipedia", "url": info["url"], "host": "en.wikipedia.org",
                      "text": text, "snippet": info["lead"][:200], "published": "", "updated": "", "date": ""})
        ids = []
        for attr, value in [("overview", info["lead"][:900])] + list(info["fields"].items()) + list(sections.items()):
            if not value:
                continue
            n += 1
            fid = f"E{n}"
            sheet.setdefault("facts", []).append({
                "id": fid, "subject": it["name"], "attribute": attr, "value": value, "status": "reported",
                "confidence": "medium", "independent_sources": 1, "support": [wid]})
            ids.append(fid)
        it["facts"] = list(it.get("facts") or []) + ids
    log.info("[ai-writer] item details found for %d of %d items (release date, budget, box office...)",
             len(pages), len(items))
    return pages


CANDIDATE_PROMPT = """You are a senior Indian entertainment journalist with deep film and music knowledge.
TOPIC: "$topic"
RANKING MEASURE: $measure
ALREADY ON THE LIST: $have
From your own knowledge, name up to $n MORE real items (exact official titles, with year) that best fit this topic. Only titles you are sure exist and clearly fit; no guesses, no duplicates of the list above.
Return ONLY JSON: {"candidates": [{"name": "exact title", "year": 2018, "why": "short reason"}]}"""

PICK_PROMPT = """You are the fact-check desk of Entertainment India. TODAY: $date.
TOPIC: "$topic"
RANKING MEASURE: $measure
Below is each candidate's own Wikipedia text (lead, infobox, reception, box office). Keep a candidate ONLY if this text shows it fits the topic (e.g. for flops: commercial failure / below expectations / losses, or negative / poor reviews; for hits: strong collections). Then rank the kept candidates TOGETHER with the already-verified items by the measure.
ALREADY VERIFIED ITEMS (always keep them): $have
CANDIDATES:
$cands
Return ONLY JSON, at most $want items:
{"items": [{"name": "exact title", "ranking_value": "short reason it ranks here, e.g. 'Commercial disaster: ₹335 crore gross on a ₹300 crore budget' or 'Critically panned for its weak screenplay'", "kind": "commercial | critical | both | other", "evidence": "one sentence taken from the text"}],
 "rejected": [{"name": "...", "reason": "..."}]}"""


async def knowledge_fill(inp: dict, sheet: dict, want: int, cache: dict, deadline: float) -> int:
    """Too few verified items for 'top N': the AI suggests more from its own knowledge, each one is
    checked against its own Wikipedia page, and only confirmed ones are added. Returns items added."""
    have = [str(it.get("name")) for it in sheet.get("items") or [] if it.get("name")]
    measure = measure_rule(inp.get("original_keyword") or inp["topic"])
    r = await ask("suggest list items", fill(CANDIDATE_PROMPT, topic=inp["topic"], measure=measure,
                                             have=", ".join(have) or "(none)", n=want - len(have) + 4),
                  models=await smart_models(), temperature=0.2, effort="low", max_tokens=2000, timeout=60,
                  deadline=deadline)
    excluded = {_norm_title(str(x.get("name"))) for x in sheet.get("excluded") or []}
    names = [str(c.get("name")).strip() for c in r.get("candidates") or [] if c.get("name")]
    names = [n for n in names if _norm_title(n) not in {_norm_title(h) for h in have}][:want + 4]
    if not names:
        return 0
    infos = await lookup_many(inp, names, cache)
    found = [(n, i) for n, i in zip(names, infos) if i]
    log.info("[ai-writer] AI suggested %d more items, %d confirmed on Wikipedia: %s", len(names), len(found),
             ", ".join(n for n, _ in found))
    if not found:
        return 0
    cands = "\n\n".join(f"### {n}\nLEAD: {i['lead'][:900]}\nINFOBOX: " + "; ".join(f"{k}: {v}" for k, v in i["fields"].items())
                        + "".join(f"\n{k.upper()}: {v[:700]}" for k, v in (i.get("sections") or {}).items())
                        for n, i in found)
    pick = await ask("check list items", fill(PICK_PROMPT, date=today_long(), topic=inp["topic"], measure=measure,
                                              have=dumps([{"name": it.get("name"), "ranking_value": it.get("ranking_value")}
                                                          for it in sheet.get("items") or []]),
                                              cands=cands, want=want),
                     models=await writer_models(), temperature=0.1, effort="low", max_tokens=4000, timeout=90,
                     deadline=deadline)
    old = {_norm_title(str(it.get("name"))): it for it in sheet.get("items") or []}
    allowed = old.keys() | {_norm_title(n) for n, _ in found}
    items, added, n_facts = [], 0, len(sheet.get("facts") or [])
    for x in pick.get("items") or []:
        key = _norm_title(str(x.get("name")))
        if key not in allowed or key in excluded or any(_norm_title(str(i.get("name"))) == key for i in items):
            continue
        it = old.get(key) or {"name": next(n for n, _ in found if _norm_title(n) == key), "facts": []}
        if key in old and x.get("ranking_value"):
            it = {**it, "ranking_value": x["ranking_value"]}   # plain reader wording, not source jargon
        if key not in old:
            added += 1
            n_facts += 1
            fid = f"K{n_facts}"
            sheet.setdefault("facts", []).append({
                "id": fid, "subject": it["name"], "attribute": "why it is on this list",
                "value": f"{x.get('ranking_value', '')}. {x.get('evidence', '')}".strip(" ."), "status": "reported",
                "confidence": "medium", "independent_sources": 1, "support": []})
            it["facts"] = [fid]
            it["ranking_value"] = x.get("ranking_value")
        items.append({**it, "rank": len(items) + 1})
        if len(items) >= want:
            break
    for key, it in old.items():   # verified items are never dropped
        if not any(_norm_title(str(i.get("name"))) == key for i in items):
            items.append({**it, "rank": len(items) + 1})
    if added:
        sheet["items"] = items
        sheet["excluded"] = (sheet.get("excluded") or []) + [
            {"name": x.get("name"), "reason": x.get("reason")} for x in pick.get("rejected") or []]
    return added


def pick_sources(sheet: dict, analysis: dict, sources: list[dict], lookup: dict, want: int = TOP_SOURCES) -> list[dict]:
    """Source list for the article: strongest first, then pages the facts use, then other relevant pages
    that were read; different websites first so the reader sees 3-5 real sources, not one."""
    order = [i for i in sheet.get("top_sources", []) if i in lookup]
    for f in sheet.get("facts", []):
        for i in f.get("support") or []:
            if i in lookup and i not in order:
                order.append(i)
    judged = {str(x.get("id")): x for x in analysis.get("sources", []) if x.get("id")}
    relevant = sorted((i for i, x in judged.items() if not x.get("ignore") and i in lookup and i not in order
                       and (x.get("relevance") is None or x.get("relevance", 0) >= 3)),
                      key=lambda i: -(judged[i].get("relevance") or 0))
    order += relevant
    rows, seen, hosts, later = [], set(), set(), []
    for i in order:
        src = lookup[i]
        url = str(src.get("url") or "").split("#")[0]
        if not url.startswith("http") or url in seen:
            continue
        seen.add(url)
        host = str(src.get("host") or "")
        (rows if host not in hosts else later).append({"title": src.get("title") or host, "url": url})
        hosts.add(host)
    return (rows + later)[:max(want, 12)]


# --------------------------------------------------------------------------
# RULE ENFORCEMENT IN CODE (rules.md Part B) - the AI is asked to follow every rule; the rules
# that can be measured are also checked here, and failures trigger a rewrite / editor warning.
# --------------------------------------------------------------------------

AI_PHRASES = re.compile(
    r"in today's world|when it comes to|are you curious|entertainment has always|ever[- ]evolving world|"
    r"let's take a closer look|in conclusion, it is clear|this comprehensive guide|it is worth noting|"
    r"\bdelve\b|whether you are a fan|whether you're a fan|in the world of|stay tuned|buckle up|"
    r"without further ado|look no further|a testament to|rich tapestry|game[- ]changer", re.I)


def enforce_independence(sheet: dict, lookup: dict) -> dict:
    """Rules 7, 8, 40: an important fact needs 2+ independent outlets. A 'confirmed' fact backed by
    only one outlet (and no primary/official source) is downgraded to 'reported' and flagged."""
    primary = set(sheet.get("primary_sources") or [])
    downgraded, single = [], []
    for f in sheet.get("facts", []):
        support = [i for i in (f.get("support") or []) if isinstance(i, str)]
        hosts = {lookup[i].get("host") for i in support if i in lookup and lookup[i].get("host")}
        hosts |= {i.split(":", 1)[1] for i in support if i.startswith("snippet:")}
        if len(hosts) >= 2 or any(i in primary for i in support):
            continue
        label = f"{f.get('subject')} - {f.get('attribute')}"
        single.append(label)
        f["single_source"] = True
        if str(f.get("status")).lower() == "confirmed":
            f["status"] = "reported"
            downgraded.append(label)
    if single:
        sheet.setdefault("caution", []).append(
            f"{len(single)} fact(s) rest on one outlet only (attribute them, e.g. 'according to ...'): "
            + "; ".join(single[:5]))
    return {"single_source": single, "downgraded": downgraded}


def _coverage(phrase: str, text: str) -> float:
    words = [w for w in re.findall(r"[a-z0-9\u0900-\u097f]+", phrase.lower()) if w not in TOPIC_STOP and len(w) > 1]
    if not words:
        return 1.0
    flat = (text or "").lower()
    return sum(1 for w in words if w in flat) / len(words)


STRICT_FACTS = os.getenv("STRICT_FACTS", "true").lower() != "false"
NUMBER = re.compile(r"(?<![\w.])(\d{1,3}(?:,\d{2,3})+|\d+(?:\.\d+)?)(?![\w])")


def _numbers(text: str) -> set[str]:
    out = set()
    for m in NUMBER.finditer(text or ""):
        n = m.group(1).replace(",", "")
        n = n.rstrip("0").rstrip(".") if "." in n else n
        out.add(n)
    return out


def unsupported_numbers(article: dict, sheet: dict, inp: dict, research_text: str = "") -> list[str]:
    """Strict mode: every number in the article (crore, dates, ratings, years...) must appear in the
    verified fact sheet, the topic or today's date. Small numbers (<= 12: ranks, months, 'Part 2') are ignored."""
    allowed = set()
    for f in sheet.get("facts", []):
        if STRICT_FACTS and str(f.get("confidence", "")).lower() == "low":
            continue
        allowed |= _numbers(" ".join(str(f.get(k) or "") for k in ("subject", "attribute", "value", "previous_value")))
    for it in sheet.get("items", []) + sheet.get("also_notable", []):
        allowed |= _numbers(" ".join(str(v) for v in it.values() if isinstance(v, (str, int, float))))
    allowed |= _numbers(research_text)  # figures that appear in the pages actually researched
    allowed |= _numbers(money_in_crore(research_text + " " + " ".join(str(f.get("value") or "") for f in sheet.get("facts", []))))
    allowed |= _numbers(" ".join([inp.get("keyword", ""), inp.get("topic", ""), inp.get("h1", ""), today_long(),
                                  str(today().year), str(inp.get("word_count", ""))]))
    text = " ".join([article.get("content_markdown") or "", article.get("h1") or "", article.get("meta_title") or "",
                     article.get("meta_description") or "", " ".join(str(f.get("answer", "")) for f in article.get("faqs") or [])])
    bad = []
    for m in NUMBER.finditer(text):
        n = m.group(1).replace(",", "")
        n = n.rstrip("0").rstrip(".") if "." in n else n
        try:
            small = float(n) <= 12
        except ValueError:
            small = True
        if small or n in allowed:
            continue
        start = max(0, m.start() - 60)
        snippet = re.sub(r"\s+", " ", text[start:m.end() + 40]).strip()
        bad.append(f"{m.group(1)} in \"...{snippet}...\"")
    return list(dict.fromkeys(bad))[:8]


STATUS_TAG = re.compile(r"\((?:as\s+)?(?:confirmed|reported|estimated|disputed|unconfirmed|tentative|official)\)", re.I)
PROCESS_HEADING = re.compile(r"\b(listings?|credits?-linked|verified|sources?|fact[- ]?check|vs\.?)\b", re.I)


def _sections(body: str) -> list[tuple[str, str]]:
    """(heading, text until the next heading) for every ## / ### / #### heading."""
    parts = re.split(r"(?m)^(#{2,4}\s+.+)$", body)
    return [(parts[i].lstrip("# ").strip(), parts[i + 1]) for i in range(1, len(parts) - 1, 2)]


def _blocks(text: str) -> list[str]:
    return [b.strip() for b in re.split(r"\n\s*\n", text or "") if b.strip()]


def _is_prose(block: str) -> bool:
    return not re.match(r"^(#|\||[-*+] |\d+[.)] |>|```)", block.lstrip())


def _words(text: str) -> int:
    return len(re.findall(r"\S+", re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", text)))


MAX_PARA_WORDS = int(os.getenv("MAX_PARAGRAPH_WORDS", "45"))   # rule 22.2 (about 4 rendered lines)
MIN_PARA_WORDS = 10                                            # shorter prose = fragment (rule 22.5)


META_SOURCE = re.compile(r"\b(recap|framing|framed|frames|as presented|as listed|this list|this ranking|the list order|lens)\b", re.I)


CLOSING_HEAD = r"(?i)(conclusion|final (take|word|verdict|thoughts)|what.?s next|the road ahead|bottom line|looking ahead|wrapping up|निष्कर्ष|आगे क्या)"
GENERIC_HEADING = re.compile(r"(?i)^(quick )?overview$|^background$|^details$|^introduction$|^more (information|details)$|"
                             r"^key (highlights|details|facts)$|^about( the (film|movie|show|series))?$|^summary$|^information$")
HEAD_STOP = {"the", "a", "an", "of", "in", "on", "for", "and", "to", "with", "is", "are", "what", "who", "how", "when", "why"}


def heading_problems(inp: dict, heads: list[str]) -> list[str]:
    """House style: each H2 its own angle - no generic labels, no name in every heading, no same openings."""
    probs = []
    generic = [h for h in heads if GENERIC_HEADING.match(re.sub(r"[^\w\s']", "", h).strip())]
    if generic:
        probs.append(f"Generic headings ({'; '.join(generic[:3])}) - give each section a heading with its own angle, "
                     "like 'Police Arrest Suspect in the Theft Case' or 'Who Is Directing Road House 2?'.")
    # the name / title may appear where natural (like "Road House 2" in our editors' article) - what must not
    # repeat is the REST of the heading: the same phrase or the same "Name: X" pattern again and again
    subject = set(re.findall(r"[a-z0-9\u0900-\u097f']+", (inp.get("topic") or inp.get("keyword") or "").lower()))
    rest = [[w for w in re.findall(r"[a-z0-9\u0900-\u097f']+", h.lower()) if w not in subject and w not in HEAD_STOP]
            for h in heads]
    bigrams: dict = {}
    for i, words in enumerate(rest):
        for bg in {" ".join(words[j:j + 2]) for j in range(len(words) - 1)}:
            bigrams.setdefault(bg, set()).add(i)
    repeated = sorted((bg for bg, idx in bigrams.items() if len(idx) >= 3), key=lambda b: -len(bigrams[b]))
    if repeated:
        probs.append(f"The phrase \"{repeated[0]}\" repeats in {len(bigrams[repeated[0]])} headings - every heading needs its own angle.")
    colon = [h for h in heads if re.match(r"^[^:]{2,40}:\s", h)]
    if len(colon) >= 3 and len({h.split(":")[0].strip().lower() for h in colon}) == 1:
        probs.append(f"{len(colon)} headings use the same \"{colon[0].split(':')[0].strip()}: ...\" pattern - vary them "
                     "(mix statements and questions).")
    openings: dict = {}
    for h, words in zip(heads, rest):
        if len(words) >= 2:
            openings.setdefault(" ".join(words[:2]), []).append(h)
    same = [v for v in openings.values() if len(v) >= 2]
    if same:
        probs.append(f"Headings say the same thing ({'; '.join(same[0][:2])}) - give each its own angle.")
    return probs


def copied_sentences(body: str, source_text: str, run: int = 9, limit: int = 3) -> list[str]:
    """Sentences that reuse a run of `run`+ words from a source page (names and titles aside, that is copying)."""
    if not source_text:
        return []
    tok = lambda t: re.findall(r"[a-z0-9\u0900-\u097f]+", t.lower())  # noqa: E731
    src = tok(source_text)
    grams = {" ".join(src[i:i + run]) for i in range(len(src) - run + 1)}
    out = []
    for sent in re.split(r"(?<=[.!?।])\s+", re.sub(r"(?m)^[#|>].*$", "", body)):
        w = tok(sent)
        if any(" ".join(w[i:i + run]) in grams for i in range(len(w) - run + 1)):
            out.append(sent.strip()[:120])
            if len(out) >= limit:
                break
    return out


def style_problems(inp: dict, article: dict, ctx: dict | None = None) -> list[str]:
    """Mandatory structure (rules.md sections 21-23, C7) checked in code. Each problem triggers the rewrite.
    ctx (optional): {"items": number of ranked items, "outlets": outlet name stems of the sources}"""
    ctx = ctx or {}
    body = (article.get("content_markdown") or "").strip()
    probs = []
    lo = int(inp.get("word_min") or int(int(inp.get("word_count") or 0) * 0.85))
    hi = int(inp.get("word_max") or 0)
    words = _words(re.sub(r"(?m)^\|.*$", "", body))  # tables do not count as written text
    if lo and words < 0.95 * lo:
        probs.append(f"Article has about {words} words of text; it must be {lo}-{hi or lo} words. "
                     "Add real depth: background, context, explanation and reader takeaways for every item/section - no filler.")
    elif hi and words > 1.25 * hi:
        probs.append(f"Article has about {words} words; the maximum is {hi}. Tighten it: remove repetition and side topics.")
    items = int(ctx.get("items") or 0)
    if items >= 3 and len(re.findall(r"(?m)^###\s", body)) < min(items, 10) * 0.8:
        probs.append(f"The topic has {items} ranked items - give EVERY item its own H3 with 2-3 short paragraphs.")
    if len(META_SOURCE.findall(body)) >= 3:
        probs.append("The article talks about the source (recap / framing / as listed / this list) instead of the topic - write about the subject itself.")
    mentions = {stem: len(re.findall(r"\b" + re.escape(stem), body, re.I)) for stem in ctx.get("outlets") or []}
    attribution = len(re.findall(r"\b(according to|quoted in|attributed to|cited by|citing|reported by|lists it|"
                                 r"marks it|labels? it|categori[sz]es it)\b", body, re.I))
    total = sum(mentions.values())
    named = pair_version.outlet_mentions(body + " " + " ".join(str(f.get("answer", "")) for f in article.get("faqs") or []),
                                         pair_version.outlets_for(ctx.get("hosts") or []))
    if named:
        probs.append(f"Websites / outlets are named ({', '.join(named)}) - never name other websites; write "
                     "'according to reports' and state the facts directly.")
    probs += pair_version.title_problems(article, inp.get("keyword") or "", pair_version.outlets_for(ctx.get("hosts") or []))
    if total > 4 or attribution > 4:
        top = max(mentions, key=mentions.get) if mentions else ""
        probs.append(f"Sources are named {max(total, attribution)} times (e.g. '{top}') - name outlets at most 2-3 "
                     "times in the whole article and state the other facts directly; talk about the films, not the sources.")
    head_idx = re.search(r"(?m)^#{2,4}\s", body)
    intro = _blocks(body[: head_idx.start()] if head_idx else body)
    if not intro or not _is_prose(intro[0]):
        probs.append("The article must start with a 2-3 paragraph introduction before any heading or table (rule 21C).")
    elif len([b for b in intro if _is_prose(b)]) < 2:
        probs.append("The introduction must have 2-3 short paragraphs (rule 21C).")

    tags = sorted({m.group(0).lower() for m in STATUS_TAG.finditer(body + " " + (article.get("h1") or ""))})
    if tags:
        probs.append(f"Status tags {', '.join(tags)} used - write certainty with natural attribution instead (rule 35).")

    empty, no_lead, fragments, long_paras, bare_tables = [], [], 0, 0, []
    for head, text in _sections(body):
        blocks = _blocks(text)
        prose = [b for b in blocks if _is_prose(b)]
        if not blocks:
            empty.append(head)
            continue
        if not _is_prose(blocks[0]) or _words(blocks[0]) < MIN_PARA_WORDS:
            no_lead.append(head)  # table/list/sub-heading or a fragment straight after the heading
        for i, blk in enumerate(blocks):
            if blk.lstrip().startswith("|") and (i == 0 or not _is_prose(blocks[i - 1])):
                bare_tables.append(head)
        for b in prose:
            n = _words(b)
            if n < MIN_PARA_WORDS:
                fragments += 1
            elif n > MAX_PARA_WORDS + 15:
                long_paras += 1
    # H2 directly followed by H3 (no lead paragraph) shows up as an empty section
    if empty:
        probs.append(f"Headings with no paragraph underneath: {'; '.join(empty[:4])} (rule 22.1).")
    if no_lead:
        probs.append(f"Sections that do not start with a meaningful paragraph: {'; '.join(no_lead[:4])} (rule 22.1).")
    if fragments >= 2:
        probs.append(f"{fragments} one-line fragment paragraphs - every paragraph needs a complete thought (rule 22.5).")
    if long_paras:
        probs.append(f"{long_paras} paragraph(s) longer than ~{MAX_PARA_WORDS} words - split them (rule 22.2).")
    if bare_tables:
        probs.append(f"Tables without an introducing sentence: {'; '.join(sorted(set(bare_tables))[:3])} (rule 22.7).")

    levels = [len(m.group(1)) for m in re.finditer(r"(?m)^(#{1,6})\s", body)]
    lang = str(inp.get("language") or "").strip().lower()
    if lang in {"english", "en"}:
        deva = len(re.findall(r"[\u0900-\u097f]+", body + " " + (article.get("h1") or "") + " " + (article.get("meta_title") or "")))
        latin = len(re.findall(r"[A-Za-z]+", body))
        if deva > max(3, 0.03 * latin):   # a Hindi song / film title or two is fine
            probs.append("The article must be in ENGLISH: the H1, titles and body contain Hindi (Devanagari) text - write "
                         "everything in English (a Hindi keyword or H1 is only the topic; translate it).")
    if any(l == 1 for l in levels):
        probs.append("There is an H1 inside the body - the H1 is a separate field (rule 23).")
    if any(b - a > 1 for a, b in zip([2] + levels, levels)):
        probs.append("Heading levels are skipped (e.g. H2 straight to H4) (rule 23).")

    starts: dict = {}
    for sent in re.split(r"(?<=[.!?])\s+", re.sub(r"[#*|>]", " ", body)):
        words = re.findall(r"[A-Za-z]+", sent.lower())
        if len(words) >= 4:
            key = " ".join(words[1:3])
            starts[key] = starts.get(key, 0) + 1
    pat = re.compile(r"\b(is|are|was|were)\s+(credited|listed|reported|cast)\s+as\b", re.I)
    if len(pat.findall(body)) >= 4 or any(n >= 4 for n in starts.values()):
        probs.append("Repetitive sentence pattern (e.g. 'X is credited as ...' again and again) - vary the writing (rule 34).")

    heads = [h for h, _ in _sections(body)]
    h2s = [m.group(1).strip() for m in re.finditer(r"(?m)^##\s+(.+)$", body)]
    probs += heading_problems(inp, h2s)
    copied = copied_sentences(body, ctx.get("source_text") or "")
    if copied:
        probs.append(f"{len(copied)} sentence(s) copy wording from a source page - rewrite them fully in your own words: "
                     + " | ".join(f'"{c}"' for c in copied))
    kw = inp.get("keyword", "").lower()
    if kw and sum(1 for h in heads if kw in h.lower()) > 1:
        probs.append("The exact keyword is used in more than one heading - keyword stuffing (rule 23).")
    bad_heads = [h for h in heads if PROCESS_HEADING.search(h)]
    if bad_heads:
        probs.append(f"Research/process words in headings: {'; '.join(bad_heads[:3])}.")
    secs = _sections(body)
    concl = next((t for h, t in secs if re.match(CLOSING_HEAD, h)), None)
    if concl is None and secs and secs[-1][0] and _words(secs[-1][1]) <= 110 and not secs[-1][0].startswith("#"):
        concl = secs[-1][1]            # a short last section with a story-specific heading also closes the article
    if concl is None:
        probs.append("No closing section: end with a short wrap-up H2 such as 'Final Verdict', 'What's Next for <name>?' or 'Conclusion' (rule 21F).")
    elif _words(concl) > 110:
        probs.append(f"Conclusion is {_words(concl)} words - keep it to a concise 2-4 sentence takeaway (rule 36).")

    faqs = [f for f in article.get("faqs") or [] if str(f.get("question", "")).strip()]
    if len(faqs) < 4:
        probs.append(f"Only {len(faqs)} FAQs - add 4-6 genuinely useful questions (rule 37).")
    long_answers = [f["question"] for f in faqs if any(_words(b) > MAX_PARA_WORDS + 15 for b in _blocks(str(f.get("answer", ""))))]
    if long_answers:
        probs.append(f"{len(long_answers)} FAQ answer(s) with a paragraph over ~{MAX_PARA_WORDS} words (rule 22.8).")
    return probs


def _split_paragraph(block: str) -> list[str]:
    """Split a long prose paragraph at sentence boundaries into parts of <= MAX_PARA_WORDS words."""
    sentences = re.split(r"(?<=[.!?])\s+(?=[A-Z0-9\"'*ऀ-ॿ])", block.strip())
    parts, cur = [], []
    for sent in sentences:
        if cur and _words(" ".join(cur + [sent])) > MAX_PARA_WORDS:
            parts.append(" ".join(cur))
            cur = []
        cur.append(sent)
    if cur:
        parts.append(" ".join(cur))
    # never leave a tiny tail paragraph
    if len(parts) > 1 and _words(parts[-1]) < MIN_PARA_WORDS:
        parts[-2] = parts[-2] + " " + parts.pop()
    return parts


LINK = re.compile(r"\[([^\]]+)\]\((https?://[^)\s]+)\)")


# Money the Indian way: ₹38,07,50,000 -> ₹38.08 crore, ₹45,00,000 -> ₹45 lakh (rule C9)
MONEY_FULL = re.compile(r"(₹|\bRs\.?|\bINR)\s?(\d[\d,]*)(\.\d+)?(?![\d,])(?!\s*(?:crore|cr\b|lakh|lac\b|million|billion|mn\b|bn\b))", re.I)
INDIAN_GROUPED = re.compile(r"(?<![\d,.₹])(\d{1,2}(?:,\d{2}){2,},\d{3})(?![\d,])(?!\s*(?:crore|cr\b|lakh))", re.I)


def _short_money(n: float) -> str | None:
    for size, word in ((1e7, "crore"), (1e5, "lakh")):
        if n >= size:
            v = f"{n / size:.2f}".rstrip("0").rstrip(".")
            return f"{v} {word}"
    return None


def money_in_crore(text: str) -> str:
    def full(m):
        try:
            short = _short_money(float(m.group(2).replace(",", "") + (m.group(3) or "")))
        except ValueError:
            short = None
        return f"₹{short}" if short else m.group(0)

    def grouped(m):
        return _short_money(float(m.group(1).replace(",", ""))) or m.group(0)
    return INDIAN_GROUPED.sub(grouped, MONEY_FULL.sub(full, text or ""))


def plain_text(text: str) -> str:
    """FAQ question / answer go into the Article's FAQ field as PLAIN text: no **bold**, *italic*, `code`, headings,
    list markers, links or HTML (editors' rule, Dec 2026). Paragraph breaks are kept."""
    t = str(text or "")
    t = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", t)                       # images
    t = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", t)                    # links -> anchor text
    t = re.sub(r"</?[a-zA-Z][^>]*>", "", t)                           # HTML tags
    t = re.sub(r"(\*\*|__)(.+?)\1", r"\2", t, flags=re.S)              # **bold** / __bold__
    t = re.sub(r"(?<![\w*])\*(?!\s)(.+?)(?<!\s)\*(?![\w*])", r"\1", t)    # *italic*
    t = re.sub(r"(?<![\w_])_(?!\s)(.+?)(?<!\s)_(?![\w_])", r"\1", t)      # _italic_
    t = re.sub(r"`([^`]*)`", r"\1", t)                                # `code`
    t = re.sub(r"(?m)^[ \t]{0,3}(#{1,6}\s+|>\s?|[-*+]\s+|\d+[.)]\s+)", "", t)  # headings, quotes, list markers
    t = t.replace("**", "").replace("__", "")
    t = re.sub(r"[ \t]+", " ", t)
    return re.sub(r"\n\s*\n+", "\n\n", t).strip()


def clean_style(article: dict, allowed_urls: set | None = None, list_count: int | None = None) -> None:
    """Safe automatic fixes: status tags out of headings/tables, long paragraphs split at sentence
    boundaries (rule 22.2), links that were not researched removed (rules 20/30), max 6 FAQs."""
    # Dec 2026: no links / images / embeds in the AI body at all - editors add internal links, images and embeds.
    def fix_links(text: str) -> str:
        text = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", text)                     # images
        text = re.sub(r"\[([^\]]+)\]\((?:https?://|/)[^)\s]*\)", r"\1", text)  # links -> plain anchor text
        text = re.sub(r"<(script|iframe|blockquote)\b.*?</\1>", "", text, flags=re.S | re.I)   # embeds
        text = re.sub(r"</?[a-z][^>]*>", "", text, flags=re.I)                      # any other HTML tag
        text = re.sub(r"(?im)^\s*\**also read\b.*$", "", text)                    # "Also Read" lines
        return re.sub(r"(?<![(\[])https?://\S+", "", text)  # bare URLs never belong in the body

    out = []
    for block in re.split(r"\n\s*\n", article.get("content_markdown") or ""):
        lines = [re.sub(r"\s*" + STATUS_TAG.pattern, "", l, flags=re.I) if l.lstrip().startswith(("#", "|")) else l
                 for l in block.split("\n")]
        block = fix_links("\n".join(lines))
        if _is_prose(block) and _words(block) > MAX_PARA_WORDS:
            out.extend(_split_paragraph(re.sub(r"\s*\n\s*", " ", block)))
        else:
            out.append(block)
    article["content_markdown"] = "\n\n".join(b for b in out if b.strip())
    if article.get("h1"):
        article["h1"] = STATUS_TAG.sub("", article["h1"]).strip()
    faqs = article.get("faqs") or []
    for f in faqs:
        f["answer"] = "\n\n".join(
            part for blk in _blocks(fix_links(str(f.get("answer", ""))))
            for part in (_split_paragraph(blk) if _words(blk) > MAX_PARA_WORDS else [blk]))
    article["faqs"] = faqs[:6]
    article["content_markdown"] = money_in_crore(article["content_markdown"])
    for key in ("h1", "meta_title", "meta_description"):
        if article.get(key):
            article[key] = money_in_crore(article[key])
    for f in article["faqs"]:
        f["question"] = plain_text(money_in_crore(str(f.get("question", ""))))
        f["answer"] = plain_text(money_in_crore(f["answer"]))
    if list_count:
        align_count(article, list_count)


def rule_audit(inp: dict, article: dict) -> dict:
    """Measurable checks from rules 5, 25-32, 43 and C3. Returns failures per group + a score."""
    body = article.get("content_markdown") or ""
    kw = inp["keyword"]
    paras = [p.strip() for p in re.split(r"\n\s*\n", body) if p.strip()]
    text_paras = [p for p in paras if not re.match(r"^(#|\||[-*+] |\d+[.)] |>)", p)]
    intro = text_paras[0] if text_paras else ""
    h2s = re.findall(r"(?m)^##\s+(.+)$", body)
    meta_t, meta_d = article.get("meta_title") or "", article.get("meta_description") or ""
    checks = {
        "Primary keyword in H1 (rule 32)": _coverage(kw, article.get("h1")) >= 0.75,
        "Primary keyword in introduction (rule 32)": _coverage(kw, intro) >= 0.75,
        "Primary keyword in at least one H2 (rule 32)": any(_coverage(kw, h) >= 0.6 for h in h2s),
        "Primary keyword in meta title (rule 32)": _coverage(kw, meta_t) >= 0.6,
        "Primary keyword in meta description (rule 32)": _coverage(kw, meta_d) >= 0.6,
        "Meta title 30-60 characters (rule 29)": 30 <= len(meta_t) <= 60,
        "Meta description 120-160 characters (rule 30)": 120 <= len(meta_d) <= 160,
        "No H1 inside the body (rule 25)": not re.search(r"(?m)^#\s", body),
        "Logical H2 structure (rule 25)": len(h2s) >= 2,
        "Conclusion section (rule 25)": any(re.search(CLOSING_HEAD, h) for h in h2s) or bool(h2s),
        "Paragraphs of max ~5 sentences (rule 27)": all(len(re.findall(r"[.!?](\s|$)", p)) <= 5 for p in text_paras),
    }
    seo = [name for name, ok in checks.items() if not ok]
    ai = [m.group(0).strip()[:160] for m in re.finditer(r"[^.!?\n]*(?:" + AI_PHRASES.pattern + r")[^.!?\n]*[.!?]?", body, re.I)]
    process = process_sentences(body)
    research = []
    analysed = inp.get("_pages_analysed")
    if analysed is not None and analysed < 10:
        research.append(f"Only {analysed} readable results analysed (rule 5 asks for 10)")
    total = len(checks) + 3
    passed = total - len(seo) - (1 if ai else 0) - (1 if process else 0) - (1 if research else 0)
    return {"seo": seo, "ai_phrases": ai[:5], "process": process[:5], "research": research,
            "passed": passed, "total": total}


def fit_length_to_facts(inp: dict, sheet: dict) -> None:
    """Few verified facts -> a shorter article (about 60-90 words per fact), never filler sections to reach the
    form's length. The editor notes say so."""
    n = len(sheet.get("facts") or [])
    if not n or n >= 16:
        return
    lo, hi = max(350, n * 60), max(500, n * 90)
    if lo < inp["word_min"]:
        inp["_short_note"] = (f"LENGTH: only {n} verified facts were found, so the article is {lo}-{min(hi, inp['word_max'])} "
                              f"words instead of {inp['word_min']}-{inp['word_max']} (no filler sections).")
        inp["word_min"], inp["word_max"] = lo, max(lo + 150, min(hi, inp["word_max"]))
        inp["word_count"] = (inp["word_min"] + inp["word_max"]) // 2


STYLE_RULES = """MANDATORY ARTICLE STRUCTURE - rules.md sections 21-23 and C7 (checked in code; an article that breaks them is rewritten):
1. INTRODUCTION: 2-3 short paragraphs BEFORE any heading. The first sentence gives the news / main answer with the key fact in **bold** (e.g. "Bollywood actress **Janhvi Kapoor's Mumbai residence has reportedly been targeted in a theft incident.**"). Use the primary keyword once naturally. Close the introduction with one line that leads into the article, in varied words, e.g. "Here's everything you need to know about the film's story, cast, director and release date." Never start with a heading or a table.
2. KEY DETAILS TABLE (when it helps - films, shows, releases, lists): introduce it with one sentence ("Here are the key details about the upcoming film:") and put it INSIDE the section where it fits best (e.g. the release / where-to-watch section), not under a heading called "Quick Overview". Columns that fit the topic - for one film/show "| Category | Details |"; for a ranked list "| Rank | Title | Artist/Cast | Film/Album |". Only verified cells; unknown = "Not officially confirmed".
3. MAIN SECTIONS: H2 for major topics, H3 for subtopics, H4 only under an H3. COVER EVERY KEY FACT in the fact sheet (who, what, when, where, numbers, quotes, reactions, what comes next) and give each H2 its own facts. NEVER add sections or paragraphs about how to read the numbers, what the evidence / coverage does or does not show, what is "not spelled out", or the "most reliable takeaway" - with few facts, write fewer sections. Every H2 starts with a paragraph BEFORE any H3, table or list. Every H3 has at least one meaningful paragraph. No empty headings, no headings just to insert a keyword.
4. PARAGRAPHS: one main idea each, 25-45 words (never more than 4 rendered lines), complete thoughts, no one-line fragments like "X is credited as Y." Split long explanations into several short paragraphs.
5. TABLES AND LISTS: introduce every table/list with a sentence. Group small items (cast, credits, dates, specs) in ONE table or list instead of one heading per item. Do not replace explanations with bullets.
6. NO status tags such as "(confirmed)", "(reported)", "(as reported)". Show certainty with natural language: "the makers have announced", "according to <outlet>", "has not been officially confirmed". Small differences between outlets: one sentence inside the relevant section, never a heading.
7. HEADINGS (house style - like our editors' best articles): every H2 has its OWN angle and tells the reader something new. Mix newsy statement headlines and the questions people search:
   - "Man Enters Janhvi Kapoor's House by Posing as a Film Writer" / "Police Arrest Suspect in Janhvi Kapoor House Theft Case"
   - "What Is the Story of Road House 2? Dalton Enters a Dangerous Underground Fighting World"
   - "Who Is Directing Road House 2?" / "Road House 2 Release Date: When and Where to Watch?"
   Rules: 5-14 words; the name / title may appear where natural, but the REST of every heading must be different - never repeat the same phrase or the same "Name: X" pattern across headings; no generic labels ("Overview", "Quick Overview", "Background", "Details", "Introduction", "More Information", "Key Highlights"); exact keyword in at most ONE H2; no research words (listings, verified, sources, vs); no H1 in the body.
15. BOLD: in each section put the 1-2 most important facts in **bold** (names, amounts, dates, platforms, the news itself) - never whole paragraphs.
16. ORIGINAL WORDING: write every sentence in your own words. Never reuse more than 6 consecutive words from a source excerpt (names and titles excepted) - copied wording is detected and sent back.
8. STYLE: professional entertainment journalism; vary sentence openings; no repetition of the same fact in every section; context and why it matters, using ONLY fact-sheet facts.
9. CLOSING: the last H2 is a short wrap-up (2-4 sentences: the main takeaway, what happens next or what is still unconfirmed) with a heading that fits the story - "Final Verdict" (trailers, reviews, films), "What's Next for <name>?", "The Road Ahead" - or "Conclusion" only when nothing else fits. No recap of every fact, no new claims.
10. FAQs: 4-6 genuinely useful questions (in "faqs", not in the body). Each answer 1-2 short paragraphs (max ~45 words each), not copied from the body, no repeated answers.
11. DEPTH: for list/ranking topics give EVERY item its own H3 with 2-3 short paragraphs (what it is, who is behind it, why it stood out / what readers should know). For other topics, cover every sub-question a reader would have. Reach the target length with substance.
12. TALK ABOUT THE TOPIC, NOT THE SOURCE: NEVER name websites, newspapers, channels or agencies (BBC, Indian Express, Pinkvilla, PTI...) - write "according to reports"; state facts directly. Never describe how a source "frames", "presents", "lists", "labels" or "marks" things, never write about "this recap/list/ranking" or "the evidence" as the subject. Never tell readers what could not be found or why the list is short.
17. TITLES THAT KEEP THEIR PROMISE: in the H1, meta title, meta description, keywords and slug use the words readers search (related searches) that THIS article answers - never words for things it does not have (video, photos, pics, watch, live, download, full episode) unless they are in the primary keyword.
14. MONEY: always in crore / lakh the Indian way - "₹38.08 crore", "₹45 lakh", "₹1,347.9 crore" - never full rupee figures like ₹38,07,50,000. Say net / gross and India / worldwide where it matters.
13. NO LINKS, IMAGES OR EMBEDS: no source links, no internal links, no bare URLs, no images, no tweet / video embeds and no "Also Read" lines. Our editors add internal links, images and embeds by hand."""


COUNT_PHRASE = re.compile(r"\b(top|best|worst|biggest|highest|lowest|costliest|most)\s+(\d{1,2})\b", re.I)


def set_count(text: str, k: int) -> str:
    """'Top 5 Costliest Movies' -> 'Top 3 Costliest Movies' (keeps the word and its case)."""
    return COUNT_PHRASE.sub(lambda m: f"{m.group(1)} {k}", text or "")


def align_count(article: dict, k: int) -> None:
    """Safety net: every 'top N' in H1, meta title, meta description, keywords, headings and text becomes 'top k'."""
    for key in ("h1", "meta_title", "meta_description", "slug"):
        if isinstance(article.get(key), str):
            article[key] = set_count(article[key], k)
    if isinstance(article.get("slug"), str):
        article["slug"] = re.sub(r"\b(top|best)-(\d{1,2})\b", lambda m: f"{m.group(1)}-{k}", article["slug"])
    kws = article.get("keywords")
    article["keywords"] = [set_count(str(x), k) for x in kws] if isinstance(kws, list) else set_count(str(kws or ""), k)
    article["content_markdown"] = set_count(article.get("content_markdown") or "", k)
    for f in article.get("faqs") or []:
        f["question"], f["answer"] = set_count(str(f.get("question", "")), k), set_count(str(f.get("answer", "")), k)


def type_guide(inp: dict) -> str:
    if inp.get("content_type") == "news":
        return ("NEWS - a news report on the latest development. First sentence = what happened, who, when "
                "(the news hook). Inverted pyramid: newest and most important facts first, then reactions, then "
                "background. Time-aware wording with dates. Headings for each key development or reader question. "
                "End with what happens next.")
    return ("ARTICLE - an evergreen feature / explainer / list article. Answer the reader's main question early, "
            "then explain fully: background, context, every item or sub-topic in depth, comparisons and takeaways.")


def house_samples(inp: dict) -> str:
    out = []
    for x in inp.get("style_samples") or []:
        title = str(x.get("title") or "").strip()
        text = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", str(x.get("excerpt") or "")).strip()[:1200]
        if title and text:
            out.append(f"### {title}\n{text}")
    return "\n\n---\n\n".join(out) or "(none available)"


def allowed_links(sheet: dict, sources: list[dict], lookup: dict | None) -> tuple[str, set]:
    """The real pages researched for this article (strongest first) - the only URLs the writer may link."""
    lookup = lookup or {s["id"]: s for s in sources}
    order = [i for i in sheet.get("top_sources", []) if i in lookup] + [s["id"] for s in sources if s["id"] not in sheet.get("top_sources", [])]
    rows, urls = [], set()
    for i in order[:10]:
        src = lookup[i]
        url = str(src.get("url") or "").split("#")[0]
        if url.startswith("http") and url not in urls:
            urls.add(url)
            rows.append(f"- {src.get('host', '')} | {str(src.get('title', ''))[:90]} | {url}")
    return ("\n".join(rows) or "(none - do not add links)"), urls


def style_block(sheet: dict, sources: list[dict], lookup: dict | None, language: str = "") -> str:
    # no links in the body any more (editors add internal links by hand); Hindi articles also get the house Hindi style
    hindi = str(language or "").strip().lower() in {"hindi", "hi", "हिंदी", "हिन्दी"}
    return STYLE_RULES + ("\n18. " + pair_version.HINDI_STYLE if hindi else "")


def top_excerpts(sheet: dict, sources: list[dict]) -> str:
    by_id = {s["id"]: s for s in sources}
    top = [by_id[i] for i in sheet.get("top_sources", []) if i in by_id][:TOP_SOURCES + 1] or sources[:TOP_SOURCES]
    return "\n\n---\n\n".join(
        f"[{s['title']} | {s['host']} | published {s.get('published') or 'unknown'}]\n{s['text'][:5000]}"
        for s in top
    )


async def write_article(inp: dict, analysis: dict, sheet: dict, sources: list[dict],
                        deadline: float, lookup: dict | None = None) -> dict:
    prompt = fill(
        WRITE_PROMPT, rules=load_rules(),
        format=inp["format"], page_type=inp["page_type"], date=today_long(), year=today().year,
        keyword=inp["keyword"], h1=inp["h1"] or "(none - create one from the keyword and search intent)",
        instructions=inp["instructions"] or "(none)",
        secondary=", ".join(inp["secondary_keywords"]) or "(none)", location=inp["location"],
        language=inp["language"], word_count=inp["word_count"], word_min=inp["word_min"], word_max=inp["word_max"], content_type_guide=type_guide(inp),
        author=inp["author_name"] or "the site editorial team",
        intent=analysis.get("search_intent") or "(decide from the keyword)",
        criteria=dumps(analysis.get("criteria", [])), entities=", ".join(map(str, analysis.get("entities", [])[:40])) or "(none)",
        gaps=dumps(analysis.get("content_gaps", [])[:10]),
        brief=dumps(sheet_for_writer(sheet, lookup)), excerpts=top_excerpts(sheet, sources),
        style=style_block(sheet, sources, lookup, inp["language"]),
        samples=house_samples(inp),
        related=", ".join(inp.get("related_searches") or []) or "(none)",
    )
    fast_mode = RESEARCH_MODE == "fast"
    article = await ask("write article", prompt, models=await writer_models(), temperature=0.6, effort="low" if fast_mode else "medium",
                        max_tokens=16000 if fast_mode else 24000,
                        timeout=75 if fast_mode else 120, deadline=deadline, tries=2)
    if not article.get("h1") or not article.get("content_markdown"):
        raise WriterError("Gemini JSON is missing h1 or content_markdown")
    return article


# --------------------------------------------------------------------------
# 10. FACT-CHECK the written article
# --------------------------------------------------------------------------

CHECK_PROMPT = """You are the FINAL EDITOR for Entertainment India. TODAY'S DATE (current_date): $date. Perform the final article fact-check (rule 37), the source consistency audit (rule 38) and the final SEO audit (rule 54) against the rulebook.

RULEBOOK:
$rules

PRIMARY KEYWORD: $keyword
SEARCH INTENT: $intent
ELIGIBILITY CRITERIA: $criteria

VERIFIED FACT SHEET (the only allowed facts, ranked items, exclusions):
$brief

ARTICLE
H1: $h1
SEO TITLE: $meta_title
META DESCRIPTION: $meta
SLUG: $slug
BODY:
$body

FAQS:
$faqs

BACKGROUND KNOWLEDGE: stable, well-known context (what a film/song is, who an artist is, genre, premise, career highlights without new numbers) is ALLOWED even if not in the fact sheet - only flag it if it is wrong, contradicts the research, or is time-sensitive.

PART A - sentence problems (rules 37, 38, 39, 44, 45): check every sentence with a specific fact - dates, numbers, budgets (right film? what it covers?), box office (category and period), cast, director, producer, release date (latest?), OTT, sequels (Part 1 vs 2), reports shown as reports, estimates labelled, superlatives supported, time-sensitive words ("upcoming", "currently", "will release"...) still true today. Report each problem: "text" = exact full sentence copied VERBATIM, "problem", "fix" = the corrected sentence itself (never advice), using fact-sheet facts (or "" to delete).

PART B - structural problems that need a rewrite: ineligible or excluded items in the list; wrong rank order; research-process headings or language (rule C3); off-topic or filler sections; search intent not satisfied; missing key-details table where the plan asked for one; repetitive or generic headings (house style); H1 / keyword placement failures; FAQ or sources section inside the body; generic AI phrases (rule 43) used repeatedly; any other clear rulebook violation. Each: "problem", "instruction".

PART C - SEO audit (rule 54): list failed checks by name (e.g. "Primary keyword in at least one H2", "Meta description 140-160 chars").

Return ONLY JSON:
{"issues": [{"text": "...", "problem": "...", "fix": "..."}],
 "structural": [{"problem": "...", "instruction": "..."}],
 "seo_failed": ["..."],
 "fact_check_status": "Passed" or "Needs Review",
 "seo_audit_status": "Passed" or "Needs Review",
 "needs_rewrite": false}"""


REVISE_PROMPT = """You are the senior editor for Entertainment India. Rewrite the article so it fixes EVERY problem listed, follows the rulebook and satisfies the search intent. Time-sensitive and measurable facts come ONLY from the verified fact sheet; stable background knowledge you are sure of is allowed for context (no numbers/dates in it). Keep what is good, keep it original. Length: between $word_min and $word_max words, reached with real depth (never filler). Content type: $content_type_guide

$style


RULEBOOK:
$rules

TODAY'S DATE: $date
PRIMARY KEYWORD: $keyword
SEARCH INTENT: $intent
LANGUAGE: $language
ADDITIONAL INSTRUCTIONS: $instructions

VERIFIED FACT SHEET (only allowed facts; ranked_items in this order; never include excluded items):
$brief

PROBLEMS TO FIX:
$problems

CURRENT ARTICLE (JSON):
$article

Return ONLY valid JSON with the same keys: h1, meta_title, meta_description, slug, keywords, search_intent, content_markdown (no H1 inside; key-details table where useful; varied ## / ### headings in the house style; no HTML, FAQ or sources sections; NO links, images or embeds), faqs, editor_notes."""


INSTRUCTION = re.compile(
    r"^(reword|rewrite|rephrase|remove|delete|drop|cut|either|replace|add|change|consider|ensure|make sure|"
    r"use|keep|move|align|clarify|attribute|cite|state|mention|convert|update|fix|edit|shorten|expand|"
    r"split|merge|avoid|do not|don't|should|must|tie|link)\b", re.I)


def is_instruction(fix: str) -> bool:
    """True when a reviewer 'fix' is advice to the editor rather than replacement text."""
    return bool(fix) and bool(INSTRUCTION.match(fix.strip(" \"'"))
                              or re.search(r"fact sheet|the article|this sentence|the table|rule \d", fix, re.I))


# Research-process language that must never reach readers (rulebook C3)
PROCESS_LANGUAGE = re.compile(r"one sentence introducing|this section explains|the (method|methodology) and limits|why it ranks here:|what readers should know:|the verified (reported )?(facts?|net|figures?)|trade (listings|trackers) (mark|classify|list)|the provided (net|figures?|data)|(?<!\w)verdict used for ranking|the excerpt|excerpt available|can be ranked without guessing|"
                              r"can(?:'|no)t be filled|remaining slots|ranks? \d\s*[-–]\s*\d|"
                              r"(?:only|just) (?:two|three|four|\d) (?:films?|movies?|songs?|titles?|items?) (?:can|could|have|meet)|"
    r"supplied (evidence|material|sources?|information|data|facts?)|(?:information|material|evidence|data) (?:provided|supplied)|"
    r"current (?:supplied )?(?:material|evidence)|in the (?:provided |supplied )?(?:material|coverage provided)|fact[- ]sheet|the (available |current )?evidence (does|do) not|"
    r"verified fact|the research (confirms|shows)|eligibility (rule|criteria)|sources? provided|"
    r"provided (sources|material|evidence)|(cannot|can't) be (safely )?(verified|built|published) (yet|from)|"
    r"available evidence|evidence[- ]set|evidence[- ]based|in the evidence|(not )?(provided|present|found) in the (available )?"
    r"(evidence|research|sources)|topic phrase|the way it'?s framed|why the (ranking|list) is limited|ranking is limited to", re.I)


def strip_process_sentences(markdown: str) -> tuple[str, int]:
    """Last safety net: sentences that still talk about the research ("in the supplied evidence", "fact sheet")
    are removed from the body; an emptied paragraph goes too. Headings and tables are left alone."""
    removed = 0
    out = []
    for block in re.split(r"\n\s*\n", markdown or ""):
        if block.lstrip().startswith(("#", "|", "```")):
            out.append(block)
            continue
        parts = re.split(r"(?<=[.!?])\s+", block)
        keep = [x for x in parts if not PROCESS_LANGUAGE.search(x)]
        removed += len(parts) - len(keep)
        if keep:
            out.append(" ".join(keep))
    return "\n\n".join(out), removed


def process_sentences(markdown: str) -> list[str]:
    return [m.group(0).strip()[:160] for m in
            re.finditer(r"[^.!?\n]*(?:" + PROCESS_LANGUAGE.pattern + r")[^.!?\n]*[.!?]?", markdown or "", re.I)]


def strip_faq_from_body(markdown: str) -> str:
    """FAQs live in their own field (and are added at publish); remove any FAQ block the AI put in the body."""
    body = re.sub(r"\n*FAQS?:\s*\[[\s\S]*?\n\s*\]\s*", "\n\n", markdown or "", flags=re.I)
    return re.sub(r"(?ims)^#{2,3}\s*(faqs?|frequently asked questions)\b.*?(?=^#{1,2}\s|\Z)", "", body)


def apply_fixes(article: dict, issues: list[dict]) -> tuple[int, list[str]]:
    fixed, unresolved = 0, []
    for issue in issues:
        text = str(issue.get("text") or "").strip()
        fix = str(issue.get("fix") or "").strip()
        if not text:
            continue
        if is_instruction(fix) or fix == text or len(text) > 600:
            # the reviewer wrote advice ("Reword to...", "Either remove...") or flagged a whole block:
            # keep the original and let the editor decide instead of pasting advice into the article
            unresolved.append(f"{text[:120]} -> {issue.get('problem', '')}")
            continue
        done = False
        for key in ("content_markdown", "h1", "meta_title", "meta_description"):
            if isinstance(article.get(key), str) and text in article[key]:
                article[key] = article[key].replace(text, fix)
                done = True
        for faq in article.get("faqs") or []:
            for key in ("question", "answer"):
                if isinstance(faq.get(key), str) and text in faq[key]:
                    faq[key] = faq[key].replace(text, fix)
                    done = True
        if done:
            fixed += 1
        else:
            unresolved.append(f"{text[:120]} -> {issue.get('problem', '')}")
    # tidy up after deletions
    body = strip_faq_from_body(article.get("content_markdown") or "")
    body = re.sub(r"[ \t]{2,}", " ", body)
    body = re.sub(r"\n{3,}", "\n\n", body)
    article["content_markdown"] = body.strip()
    article["faqs"] = [f for f in article.get("faqs") or [] if str(f.get("answer") or "").strip()]
    return fixed, unresolved


async def fact_check(inp: dict, article: dict, analysis: dict, sheet: dict, deadline: float,
                     lookup: dict | None = None, quick: bool = False) -> dict:
    prompt = fill(CHECK_PROMPT, date=today_long(), rules=load_rules(), keyword=inp["keyword"],
                  intent=article.get("search_intent") or analysis.get("search_intent") or "",
                  criteria=dumps(analysis.get("criteria", [])), brief=dumps(sheet_for_writer(sheet, lookup)),
                  h1=article.get("h1", ""), meta_title=article.get("meta_title", ""),
                  meta=article.get("meta_description", ""), slug=article.get("slug", ""),
                  body=article.get("content_markdown", ""), faqs=dumps(article.get("faqs") or []))
    fast_mode = RESEARCH_MODE == "fast" or quick
    result = await ask("final review", prompt, temperature=0.0, effort="low",
                       models=await fast_models() if fast_mode else None,
                       max_tokens=8000 if fast_mode else 12000,
                       timeout=max(10, min(45 if quick else 30, deadline - time.monotonic() - 3)) if fast_mode else 60,
                       deadline=deadline, tries=1 if fast_mode else 2)
    for key in ("issues", "structural", "seo_failed"):
        result.setdefault(key, [])
    result["needs_rewrite"] = bool(result.get("needs_rewrite") or result["structural"])
    return result


async def revise_article(inp: dict, article: dict, analysis: dict, sheet: dict, check: dict,
                         deadline: float, lookup: dict | None = None) -> dict:
    problems = [f"- STRUCTURE: {x.get('problem')} -> {x.get('instruction')}" for x in check.get("structural", [])]
    problems += [f"- SEO: {x}" for x in check.get("seo_failed", [])]
    problems += [f"- SENTENCE: \"{x.get('text')}\" -> {x.get('problem')}. Fix: {x.get('fix') or 'delete'}"
                 for x in check.get("issues", [])]
    prompt = fill(REVISE_PROMPT, rules=load_rules(), date=today_long(), keyword=inp["keyword"],
                  intent=article.get("search_intent") or analysis.get("search_intent") or "",
                  language=inp["language"], word_count=inp["word_count"], word_min=inp["word_min"], word_max=inp["word_max"], content_type_guide=type_guide(inp),
                  instructions=inp["instructions"] or "(none)",
                  brief=dumps(sheet_for_writer(sheet, lookup)), problems="\n".join(problems) or "(none)",
                  style=style_block(sheet, [], lookup, inp["language"]),
                  article=dumps({k: article.get(k) for k in ("h1", "meta_title", "meta_description", "slug", "keywords",
                                                             "search_intent", "content_markdown", "faqs", "editor_notes")}))
    revised = await ask("rewrite", prompt, models=await writer_models(), temperature=0.4, effort="low", max_tokens=24000,
                        timeout=100, deadline=deadline, tries=1)
    if not revised.get("h1") or not revised.get("content_markdown"):
        raise WriterError("rewrite is missing h1 or content_markdown")
    return revised


# --------------------------------------------------------------------------
# Error explainer: friendly messages shown in Strapi admin
# --------------------------------------------------------------------------

def explain_error(e: Exception) -> dict:
    message = str(e) or e.__class__.__name__
    friendly = message
    if re.search(r"invalid_api_key|OpenAI API key is invalid", message, re.I):
        friendly = "OpenAI API key is invalid. Check OPENAI_API_KEY in ai-writer/.env (or my-strapi/.env) and restart the AI writer."
    elif re.search(r"insufficient_quota", message, re.I):
        friendly = "OpenAI account has no credit left. Add credit at platform.openai.com (Billing), then Retry."
    elif re.search(r"quota|RESOURCE_EXHAUSTED|429|too many requests", message, re.I):
        friendly = ("Gemini API limit reached (the free tier allows only a few requests per "
                    "model per day). Try again later or tomorrow, or enable billing on the "
                    "Gemini API key in Google AI Studio.")
    elif re.search(r"ran out of time", message, re.I):
        friendly = message
    elif re.search(r"timed? ?out|ReadTimeout|deadline", message, re.I):
        friendly = "Gemini took too long to reply. Please click Retry, or try a lower word count."
    elif re.search(r"high demand|503|overloaded|unavailable", message, re.I):
        friendly = "Gemini is overloaded right now. Please click Retry in a few minutes."
    elif re.search(r"serpapi|run out of searches|account has", message, re.I) \
            and not message.startswith("SerpAPI search failed"):
        friendly = "SerpAPI search failed: " + message
    return {"error": friendly, "detail": message[:500]}


def save_report(report: dict) -> None:
    if not SAVE_RUN_REPORTS:
        return
    try:
        RUNS_DIR.mkdir(exist_ok=True)
        slug = re.sub(r"[^a-z0-9]+", "-", report.get("keyword", "run").lower()).strip("-")[:60]
        path = RUNS_DIR / f"{today():%Y%m%d-%H%M%S}-{slug}.json"
        path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        log.info("[ai-writer] research report saved: runs/%s", path.name)
    except Exception as e:  # noqa: BLE001
        log.warning("[ai-writer] could not save report: %s", e)


# --------------------------------------------------------------------------
# The endpoint Strapi calls
# --------------------------------------------------------------------------

# Code version = hash of the files that shape the writing. Strapi compares it with the files on disk and
# replaces an old writer that is still running (so a code / rules update always takes effect).
# Every module (tests aside) + the rule files, sorted - src/ai-writer-process.ts builds the SAME list.
CODE_FILES = sorted(p.name for p in Path(__file__).parent.glob("*.py") if not p.name.startswith("test_")) + ["rules.md", "brand.md"]


def code_version() -> str:
    data = b""
    for name in CODE_FILES:
        f = Path(__file__).parent / name
        data += f.read_bytes() if f.exists() else b""
    return hashlib.md5(data).hexdigest()


CODE_VERSION = code_version()
ACTIVE = {"n": 0}   # articles being written right now


@app.middleware("http")
async def count_active(request: Request, call_next):
    busy = request.url.path in ("/ai-article-writer", "/featured-image", "/learn")
    ACTIVE["n"] += busy
    try:
        return await call_next(request)
    finally:
        ACTIVE["n"] -= busy


@app.get("/health")
async def health():
    return {"ok": True, "version": CODE_VERSION, "busy": ACTIVE["n"], "pid": os.getpid()}


@app.post("/shutdown")
async def shutdown(x_ai_writer_secret: str = Header(default="")):
    """Strapi stops an outdated writer (only when no article is being written)."""
    if not AI_WRITER_SECRET or x_ai_writer_secret != AI_WRITER_SECRET:
        return JSONResponse({"error": "Unauthorized"}, status_code=403)
    if ACTIVE["n"]:
        return JSONResponse({"error": "busy", "busy": ACTIVE["n"]}, status_code=409)
    asyncio.get_running_loop().call_later(0.3, os._exit, 0)
    return {"ok": True, "stopping": os.getpid()}


@app.post("/ai-article-writer")
async def ai_article_writer(request: Request, x_ai_writer_secret: str = Header(default="")):
    if not AI_WRITER_SECRET or x_ai_writer_secret != AI_WRITER_SECRET:
        return JSONResponse({"error": "Unauthorized"}, status_code=403)

    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        body = {}

    started = time.monotonic()
    deadline = started + TOTAL_BUDGET_SECONDS
    report: dict = {"started": today().isoformat()}
    SERP_LOG.clear()
    SEARCH_STATE["used"] = 0
    SEARCH_STATE["bonus"] = 0
    report["search_log"] = SERP_LOG
    try:
        check_ai_keys()
        inp = normalize_input(body)
        LEARNED.set(learned_block(inp["lessons"]))
        if LIST_TOPIC.search(inp["topic"]):  # rule C8: the ranking measure comes from the topic words
            inp["instructions"] = ((inp.get("instructions") or "") + "\nRANKING MEASURE: " + measure_rule(inp["topic"])).strip()
        if inp["lessons"] or inp["style_samples"]:
            log.info("[ai-writer] learning memory: %d lessons, %d house-style samples",
                     len(inp["lessons"]), len(inp["style_samples"]))
        report.update(keyword=inp["keyword"], input=inp)
        log.info("[ai-writer] new %s request: %r (%s-%s words)", inp["content_type"], inp["keyword"], inp["word_min"], inp["word_max"])

        fast_mode = RESEARCH_MODE == "fast"
        research_by = started + (TOTAL_BUDGET_SECONDS if fast_mode else RESEARCH_BY)
        write_by = started + (TOTAL_BUDGET_SECONDS if fast_mode else WRITE_BY)

        async with httpx.AsyncClient() as client:
            if fast_mode:
                queries = fast_queries(inp)
                searches = await asyncio.gather(*(serp_search(client, q, inp) for q in queries))
            else:
                # the keyword + Google News searches run while the AI plans the other searches
                first = fast_queries(inp)
                first_task = asyncio.gather(*(serp_search(client, q, inp) for q in first))
                planned, _ = await plan_queries(inp, started + 40)
                seen_q = {(q["q"].lower(), bool(q.get("news"))) for q in first}
                planned = [q for q in planned if (q["q"].lower(), bool(q.get("news"))) not in seen_q
                           and q["q"].lower() != inp["keyword"].lower()]
                planned = planned[:max(0, FIRST_ROUND_SEARCHES - len(first))]  # rest is kept for verification
                searches = list(await first_task)
                searches += await asyncio.gather(*(serp_search(client, q, inp) for q in planned))
                queries = first + planned
            report["queries"] = queries
            inp["related_searches"] = related_terms(list(searches), inp["keyword"])
            report["related_searches"] = inp["related_searches"]
            log.info("[ai-writer] searched Google %d times (%.0fs)", len(queries), time.monotonic() - started)
            candidates = rank_candidates(list(searches), inp["topic"], limit=PAGES_TO_READ + 10)

            sources = await read_pages(client, candidates, want=PAGES_TO_READ, prefix="S",
                                       max_chars=4500 if fast_mode else 7000)
            readable = sum(1 for s in sources if not s["text"].startswith("(page"))
            inp["_pages_analysed"] = readable
            log.info("[ai-writer] read %d pages (%d fully readable) out of %d candidates",
                     len(sources), readable, len(candidates))
            if readable < 3:
                # rescue round: search with context (related searches, news, "who is") and read the new pages
                sources, readable, extra = await too_few_pages_rescue(client, inp, list(searches), sources,
                                                                 4500 if fast_mode else 7000)
                searches = list(searches) + extra
                report["rescue_search"] = {"readable_pages": readable, "snippets_source": any(s.get("snippets") for s in sources)}
                if 1 <= readable < 3:
                    inp["_thin_sources"] = readable
            if readable >= 1 and not any(s.get("snippets") for s in sources):
                # Google's titles + snippets (news, Instagram / X / YouTube results too) as one extra source, so
                # facts that only appear in results the writer cannot open are not lost
                snip = snippet_source(list(searches), inp["topic"])
                if snip:
                    good = [x for x in sources if not x["text"].startswith("(page")]
                    sources = good + [snip] + [x for x in sources if x["text"].startswith("(page")]
                    for i, item in enumerate(sources):
                        item["id"] = f"S{i + 1}"
            if readable < 1:
                failed = [x for x in SERP_LOG if x["error"]]
                if failed and len(failed) == len(SERP_LOG):
                    raise WriterError("SerpAPI search failed: " + failed[0]["error"])
                raise WriterError(
                    f"Only {readable} readable page(s) found for this keyword - not enough to write "
                    "an accurate article. Try a simpler keyword (e.g. 'highest budget Bollywood movies 2026')."
                    + (f" SerpAPI errors: {failed[0]['error']}" if failed else ""))
            report["sources"] = [{k: s.get(k) for k in ("id", "title", "url", "host", "published", "updated", "date")}
                                 for s in sources]

            sheet = None
            if fast_mode:
                analysis, sheet = await fast_research(inp, sources, deadline)
            else:
                try:
                    analysis = await analyze_sources(inp, sources, research_by - 45)
                except Exception as e:  # noqa: BLE001
                    # analysis too slow / failed: fall back to the one-call research on the quick model
                    log.warning("[ai-writer] deep analysis failed (%s) - using quick research instead", str(e)[:150])
                    analysis, sheet = await fast_research(inp, sources, write_by - 70)
            report["analysis"] = analysis
            log.info("[ai-writer] extracted %d claims; running %d verification searches",
                     len(analysis["claims"]), min(len(analysis["verify"]), MAX_VERIFY_SEARCHES))

            known = {s["url"] for s in sources}
            evidence = [] if (fast_mode or sheet is not None) else await run_verification(client, inp, analysis["verify"], known)
            report["verification"] = [{**ev, "hits": [{k: h.get(k) for k in ("id", "title", "url", "date", "published", "snippet")}
                                                      for h in ev["hits"]]} for ev in evidence]

        if sheet is None:
            try:
                sheet = await reconcile(inp, analysis, sources, evidence, research_by)
            except Exception as e:  # noqa: BLE001
                log.warning("[ai-writer] fact sheet step too slow / failed (%s) - building it from the research notes",
                            str(e)[:150])
                sheet = sheet_from_analysis(analysis)
        # A list topic ("top 10 ...") with no eligible items means the research found the wrong pages.
        # Do one focused round on the exact topic; if that also fails, stop instead of writing an
        # article about "why we can't make this list".
        if is_list_topic(inp, analysis) and len(sheet.get("items") or []) < MIN_LIST_ITEMS:
            log.info("[ai-writer] only %d eligible list items - focused research on %r",
                     len(sheet.get("items") or []), inp["topic"])
            t0 = time.monotonic()
            rescue = await rescue_research(inp, sources, evidence, time.monotonic() + 150)
            extra = time.monotonic() - t0
            deadline += extra
            write_by += extra
            if rescue and len(rescue[2].get("items") or []) >= MIN_LIST_ITEMS:
                pages, analysis, sheet = rescue
                sources = sources + pages
                inp["_pages_analysed"] = inp.get("_pages_analysed", 0) + len(pages)
                report["rescue_sources"] = [{k: s.get(k) for k in ("id", "title", "url", "host")} for s in pages]
                log.info("[ai-writer] focused research found %d items", len(sheet["items"]))
            else:
                # Not enough for the exact list: write the best possible article with what WAS verified
                # (never invent the missing items) and tell the editor clearly.
                if rescue and (len(rescue[2].get("items") or []), len(rescue[2].get("facts") or [])) > \
                        (len(sheet.get("items") or []), len(sheet.get("facts") or [])):
                    pages, analysis, sheet = rescue
                    sources = sources + pages
                    report["rescue_sources"] = [{k: s.get(k) for k in ("id", "title", "url", "host")} for s in pages]
                found_items = [str(it.get("name")) for it in sheet.get("items") or [] if it.get("name")]
                if not found_items and len(sheet.get("facts") or []) < 3:
                    report["fact_sheet"] = sheet
                    raise WriterError(
                        f"Could not find reliable information about \"{inp['topic']}\", even with similar searches "
                        f"({'; '.join(inp.get('_rescue_queries') or []) or 'none'}), so no article was written. "
                        "Try a different keyword.")
                inp["_partial_note"] = (
                    f"⚠ Partial: couldn't find reliable sources for the exact topic \"{inp['topic']}\". "
                    + (f"Verified {len(found_items)} item(s): {', '.join(found_items[:6])}. " if found_items else
                       "No ranked list could be verified; wrote an overview from the verified facts. ")
                    + "This is what could be written - check before publishing."
                    + (f" Also searched: {'; '.join(inp.get('_rescue_queries') or [])}." if inp.get("_rescue_queries") else ""))
                if not found_items:
                    inp["instructions"] = ((inp.get("instructions") or "") + "\nPARTIAL RESEARCH: no ranked list could "
                                           "be verified. Write an informative overview of the topic from the verified "
                                           "facts, with an H1 that matches what is actually covered. Do not explain the "
                                           "research or what is missing.").strip()
                log.warning("[ai-writer] %s", inp["_partial_note"])
        # "top 5 ..." but fewer items verified: the AI suggests more titles from its own knowledge and
        # each is checked on its own Wikipedia page (free, no SerpAPI search). Only confirmed ones are added.
        wanted = COUNT_PHRASE.search(inp["topic"]) or COUNT_PHRASE.search(inp["keyword"])
        wiki_cache: dict = {}
        target = int(wanted.group(2)) if wanted else (MIN_LIST_ITEMS if is_list_topic(inp, analysis) else 0)
        before = len(sheet.get("items") or [])
        if target and before < target:
            try:
                added = await knowledge_fill(inp, sheet, target, wiki_cache, time.monotonic() + 120)
                report["knowledge_fill"] = {"before": before, "added": added,
                                            "items": [it.get("name") for it in sheet.get("items") or []]}
                if added:
                    log.info("[ai-writer] list now has %d items (%d added from AI knowledge, checked on Wikipedia)",
                             len(sheet["items"]), added)
                    if len(sheet["items"]) >= target and inp.get("_partial_note"):
                        inp.pop("_partial_note", None)   # list is complete now
                    inp["instructions"] = "\n".join(l for l in (inp.get("instructions") or "").split("\n")
                                                    if not l.startswith("PARTIAL RESEARCH")).strip()
            except Exception as e:  # noqa: BLE001
                log.warning("[ai-writer] could not add items from AI knowledge: %s", str(e)[:150])
        have = [str(it.get("name")) for it in sheet.get("items") or [] if it.get("name")]
        if wanted and have and len(have) < int(wanted.group(2)):
            n, k = int(wanted.group(2)), len(have)
            if not inp.get("_partial_note"):
                inp["_partial_note"] = (f"⚠ Partial: the topic asks for {n} items, but only {k} could be verified "
                                        f"({', '.join(have[:6])}). Written as a complete Top {k}; check before publishing.")
            else:
                inp["_partial_note"] += f" Written as a complete Top {k}."
            # From here on the whole article IS a "top k" article: keyword, topic and H1 all say k
            inp["original_keyword"] = inp["keyword"]
            for key in ("keyword", "topic", "h1"):
                if inp.get(key):
                    inp[key] = set_count(inp[key], k)
            inp["_list_count"] = k
            inp["instructions"] = ((inp.get("instructions") or "") + f"\nLIST SIZE: this is a TOP {k} article about "
                                   f"{', '.join(have)}. Write it as a complete, confident Top {k}: use 'Top {k}' (never "
                                   f"'Top {n}') in the H1, title, meta description, headings and text. Do NOT mention that "
                                   f"{n} were searched, do NOT explain the research, missing data or why the list has {k} "
                                   "items, and never write 'not provided in the evidence' - use 'not officially "
                                   "disclosed' for an unknown value.").strip()
            log.warning("[ai-writer] %s", inp["_partial_note"])
        if measure_mismatch(inp.get("original_keyword") or inp["topic"], sheet):
            sheet.setdefault("editor_warnings", []).append(
                "The topic asks about box office (flop / hit / earnings), but the list was ranked by ratings - check the ranking.")
        # every ranked item gets its own details (release date, director, cast, budget, box office)
        detail_pages = []
        try:
            detail_pages = await enrich_items(inp, sheet, wiki_cache)
        except Exception as e:  # noqa: BLE001
            log.warning("[ai-writer] item details skipped: %s", str(e)[:150])
        report["detail_sources"] = [{k: p[k] for k in ("id", "title", "url")} for p in detail_pages]
        if detail_pages:
            inp["instructions"] = ((inp.get("instructions") or "") + "\nITEM DETAILS: the fact sheet has each item's "
                                   "own details (overview, release date, director, cast, budget, box office, music...). "
                                   "Every item's H3 section must give readers these key details in natural sentences "
                                   "(when it released, who directed and starred, budget and box office when known), "
                                   "then explain why it ranks here for this topic - e.g. for a flop: did it fail "
                                   "commercially, with critics, or both, and what went wrong (story, screenplay, length, "
                                   "performances, competition) from its critical reception. Talk about the film itself, "
                                   "not about who reported it. The key-details table should add "
                                   "useful columns such as Release year, Budget and Box office. Skip a detail that is "
                                   "not in the fact sheet - never guess it and never say it is missing.").strip()
        log.info("[ai-writer] research done in %.0fs", time.monotonic() - started)
        report["fact_sheet"] = sheet
        statuses: dict = {}
        for f in sheet["facts"]:
            statuses[f.get("status", "?")] = statuses.get(f.get("status", "?"), 0) + 1
        log.info("[ai-writer] fact sheet: %d facts %s, %d excluded", len(sheet["facts"]), statuses,
                 len(sheet["excluded"]))

        # id -> page (sources + verification pages), for outlet names and the source list
        lookup = {s["id"]: s for s in sources}
        for ev in evidence:
            for h in ev["hits"]:
                if h.get("id"):
                    lookup[h["id"]] = h
        for p in detail_pages:
            lookup[p["id"]] = p

        independence = enforce_independence(sheet, lookup)
        report["independence"] = independence
        if independence["downgraded"]:
            log.info("[ai-writer] %d single-source fact(s) downgraded from confirmed to reported",
                     len(independence["downgraded"]))

        fit_length_to_facts(inp, sheet)
        article = await write_article(inp, analysis, sheet, sources, write_by, lookup)
        _, link_urls = allowed_links(sheet, sources, lookup)
        research_text = " ".join(str(x.get("text") or "") for x in lookup.values())
        style_ctx = {"items": len(sheet.get("items") or []),
                     "hosts": sorted({str(x.get("host") or "") for x in lookup.values()}),
                     "source_text": " ".join(str(x.get("text") or "") for x in lookup.values())[:120000],
                     "outlets": sorted({h.split(".")[-2] for h in (str(x.get("host") or "") for x in lookup.values())
                                        if h.count(".") >= 1 and len(h.split(".")[-2]) >= 4})}
        clean_style(article, link_urls, inp.get("_list_count"))  # split long paragraphs, drop tags + invented links (rules 20, 22, 35)
        log.info("[ai-writer] article written at %.0fs", time.monotonic() - started)
        log.info("[ai-writer] draft written: %s", article.get("h1"))

        fixed, unresolved, check_note, rewrites = 0, [], "", 0
        check: dict = {}
        if deadline - time.monotonic() > 15:
            try:
                check = await fact_check(inp, article, analysis, sheet, deadline, lookup)
                audit = rule_audit(inp, article)
                for prob in style_problems(inp, article, style_ctx):
                    check["structural"].append({"problem": f"Style: {prob}",
                                                "instruction": "Follow the COMPULSORY STYLE RULES exactly."})
                if STRICT_FACTS:
                    for num in unsupported_numbers(article, sheet, inp, research_text)[:6]:
                        check["structural"].append({
                            "problem": f"Number not found in the verified fact sheet: {num}",
                            "instruction": "Use only numbers from the verified fact sheet. Remove this number or replace it with the verified figure."})
                for sentence in audit["ai_phrases"][:5]:
                    check["structural"].append({
                        "problem": f"Generic AI phrasing (rules 26 / 43): \"{sentence}\"",
                        "instruction": "Rewrite in a direct, professional editorial voice; get straight to the facts."})
                check["seo_failed"] += [x for x in audit["seo"] if x not in check["seo_failed"]]
                for sentence in process_sentences(article.get("content_markdown", ""))[:5]:
                    check["structural"].append({
                        "problem": f"Research-process language reaches readers: \"{sentence}\"",
                        "instruction": "Write for readers: state the facts directly, never mention evidence, sources supplied, fact sheets or eligibility rules."})
                report["review_1"] = check
                log.info("[ai-writer] review: %d sentence issues, %d structural problems",
                         len(check["issues"]), len(check["structural"]))
                # full rewrite only for real structural problems (wrong items, process language,
                # off-topic sections) or many SEO failures; small issues are fixed sentence by sentence
                serious = bool(check["structural"]) or len(check["seo_failed"]) >= 3
                if not fast_mode and serious and deadline - time.monotonic() > 60:
                    try:
                        article = await revise_article(inp, article, analysis, sheet, check, deadline, lookup)
                        clean_style(article, link_urls, inp.get("_list_count"))
                        rewrites = len(check["structural"]) or 1
                        log.info("[ai-writer] rewritten to fix %d problem(s)", rewrites)
                        if deadline - time.monotonic() > 25:
                            check = await fact_check(inp, article, analysis, sheet, deadline, lookup, quick=True)
                            report["review_2"] = check
                            log.info("[ai-writer] second review: %d sentence issues, %d structural problems",
                                     len(check["issues"]), len(check["structural"]))
                        else:
                            check = {"issues": [], "structural": [], "seo_failed": []}
                    except Exception as e:  # noqa: BLE001
                        # keep the draft; the first review's problems stay flagged for the editor
                        log.warning("[ai-writer] rewrite did not finish in time (%s) - keeping the draft", str(e)[:120])
                fixed, unresolved = apply_fixes(article, check["issues"])
                unresolved += [f"{x.get('problem')}" for x in check.get("structural", [])]
                log.info("[ai-writer] %d sentence(s) auto-corrected", fixed)
            except Exception as e:  # noqa: BLE001
                check_note = "Automatic review could not finish; please review the article manually."
                log.warning("[ai-writer] review skipped: %s", str(e)[:200])
        else:
            check_note = "Automatic review skipped (time limit); please review the article manually."

        final_check = check or {}

        # sources: the strongest sources first, then any other page the facts rely on
        order = [i for i in sheet["top_sources"] if i in lookup][:TOP_SOURCES + 3] or [s["id"] for s in sources[:TOP_SOURCES]]
        for f in sheet["facts"]:
            for i in f.get("support") or []:
                if i in lookup and i not in order:
                    order.append(i)
        final_sources = pick_sources(sheet, analysis, sources, lookup)

        # FACT-CHECK SUMMARY (rule 53) -> editor notes (internal, not in the article)
        ignored = [x for x in analysis.get("sources", []) if x.get("ignore")]
        analysed = len(sources) - len(ignored)
        primary = outlet_names(sheet.get("primary_sources"), lookup)
        low = [f for f in sheet["facts"] if f.get("confidence") == "low"]
        fc_status = final_check.get("fact_check_status") or ("Needs Review" if (unresolved or check_note) else "Passed")
        if unresolved or check_note or low:
            fc_status = "Needs Review"
        seo_status = final_check.get("seo_audit_status") or ("Needs Review" if final_check.get("seo_failed") else "Passed")
        clean_style(article, link_urls, inp.get("_list_count"))
        article["content_markdown"], dropped = strip_process_sentences(article.get("content_markdown", ""))
        # editors' rules: no website / outlet names anywhere, no promise words (video, photos...) in titles / slug
        outlets = pair_version.outlets_for(style_ctx["hosts"])
        article["content_markdown"] = pair_version.remove_outlets(article["content_markdown"], outlets)
        for f in article.get("faqs") or []:
            f["answer"] = plain_text(pair_version.remove_outlets(str(f.get("answer", "")), outlets))
        titles_fixed = pair_version.fix_titles(article, inp["keyword"], outlets)
        if titles_fixed:
            report["titles_fixed"] = titles_fixed
        if dropped:
            report["process_sentences_removed"] = dropped
        final_audit = rule_audit(inp, article)
        style_left = style_problems(inp, article, style_ctx)
        if style_left:
            final_audit["seo"] += [f"Style: {x}" for x in style_left[:3]]
            final_audit["passed"] -= 1
        final_audit["total"] += 1
        if STRICT_FACTS:
            bad_numbers = unsupported_numbers(article, sheet, inp, research_text)
            if bad_numbers:
                final_audit["research"].append(f"{len(bad_numbers)} number(s) not in the verified facts: " + "; ".join(bad_numbers[:3]))
                final_audit["passed"] -= 1
            final_audit["total"] += 1
        report["rule_audit"] = final_audit
        if final_audit["seo"]:
            seo_status = "Needs Review"
        if final_audit["ai_phrases"] or final_audit["process"] or final_audit["research"]:
            fc_status = "Needs Review"
        lines = [
            "FACT-CHECK SUMMARY",
            f"Search intent: {article.get('search_intent') or analysis.get('search_intent') or '-'}",
            f"Research results analysed: {analysed} pages (+{sum(1 for i in lookup if i.startswith('V'))} verification pages, "
            f"{len(SERP_LOG)} Google searches)",
            f"Strongest sources used: {', '.join(outlet_names(order[:TOP_SOURCES + 3], lookup)) or '-'}",
            f"Primary sources used: {', '.join(primary) or 'none found'}",
        ]
        if sheet.get("conflicts"):
            lines.append("Important conflicting claims / how resolved:")
            lines += [f"- {c.get('claim')}: {c.get('resolution') or c.get('latest')} (confidence {c.get('confidence', '?')})"
                      for c in sheet["conflicts"][:6]]
        caution = [str(c) for c in sheet.get("caution", [])[:6]] + [f"{f.get('subject')} - {f.get('attribute')}: low confidence" for f in low[:4]]
        if caution:
            lines.append("Facts requiring caution:")
            lines += [f"- {c}" for c in caution]
        if sheet.get("excluded"):
            lines.append("Left out (not eligible): " + "; ".join(
                f"{x.get('name')} ({x.get('reason')})" for x in sheet["excluded"][:8]))
        if sheet["editor_warnings"]:
            lines.append("Editor warnings: " + " | ".join(str(w) for w in sheet["editor_warnings"][:5]))
        if inp.get("_thin_sources"):
            lines.append(f"CHECK: only {inp['_thin_sources']} web page(s) could be read for this keyword (plus Google's "
                         "result snippets) - check every fact before publishing.")
        if article.get("editor_notes"):
            lines.append("Writer notes: " + str(article["editor_notes"]).strip())
        if rewrites:
            lines.append(f"Final editor rewrote the draft to fix {rewrites} problem(s).")
        if fixed:
            lines.append(f"{fixed} sentence(s) auto-corrected in the final fact-check.")
        if unresolved:
            lines.append("Please check manually: " + " | ".join(unresolved[:6]))
        if final_check.get("seo_failed"):
            lines.append("SEO checks still failing: " + "; ".join(map(str, final_check["seo_failed"][:6])))
        if check_note:
            lines.append(check_note)
        lines += [f"Last verified: {today_long()}", f"Fact-check status: {fc_status}", f"SEO audit status: {seo_status}"]

        # structured research metadata (rule 51) - kept in the run report, not in the article
        report["metadata"] = {
            "primary_keyword": inp["keyword"], "h1": article.get("h1"),
            "search_intent": article.get("search_intent") or analysis.get("search_intent"),
            "research_timestamp": report.get("started"), "last_verified": today().isoformat(),
            "sources_analysed": [lookup[i]["url"] for i in lookup],
            "sources_used": [x["url"] for x in final_sources],
            "primary_sources": [lookup[i]["url"] for i in sheet.get("primary_sources", []) if i in lookup],
            "competitor_urls": [lookup[c.get("id")]["url"] for c in analysis.get("competitors", []) if c.get("id") in lookup],
            "verified_facts": sheet["facts"], "conflicting_claims": sheet.get("conflicts", []),
            "content_gaps": analysis.get("content_gaps", []), "entities": analysis.get("entities", []),
            "seo_title": article.get("meta_title"), "meta_description": article.get("meta_description"),
            "slug": article.get("slug"), "fact_check_status": fc_status, "seo_audit_status": seo_status,
        }
        # Full summary stays in the run report; Strapi gets a 2-line note for the editor.
        report["fact_check_summary"] = lines
        verify_pages = sum(1 for i in lookup if i.startswith("V"))
        pages_txt = f"{analysed} pages" + (f" + {verify_pages} verification pages" if verify_pages else "")
        line1 = f"Fact-check: {fc_status} · SEO: {seo_status} · {pages_txt} · Verified {today():%d %b %Y}"
        to_check = unresolved or caution or [str(w) for w in sheet["editor_warnings"]]
        line2 = ("Check: " + str(to_check[0])) if to_check else "No issues flagged."
        if len(line2) > 160:
            line2 = line2[:157].rstrip() + "..."
        failing = final_audit["research"] + final_audit["seo"] + [f"AI phrase: {x}" for x in final_audit["ai_phrases"]] \
            + [f"Process language: {x}" for x in final_audit["process"]]
        line3 = (f"Rule audit: {final_audit['passed']}/{final_audit['total']} checks passed"
                 + (" · " + " · ".join(failing[:3]) if failing else ""))
        notes = [line1, line2, line3[:300]]
        if report.get("titles_fixed"):
            notes.append(f"TITLES: promise words / website names removed from {', '.join(report['titles_fixed'])} - check the wording.")
        if inp.get("_partial_note"):
            notes.insert(0, inp["_partial_note"][:500])
            lines.insert(0, inp["_partial_note"])
        lines.append(line3)

        # every field of the manual Article form (field guide rules)
        cms = await build_cms_fields(inp, article, analysis, sheet, lookup)
        report["cms"] = cms

        # ONE Instagram / X embed from an OFFICIAL account (Google knowledge panel / TMDB handle), HTML block in the body
        inp["_is_news"] = inp["content_type"] == "news" or cms.get("main_category") == "news"
        embed, why_embed, photos = await official_embed(inp, article, list(searches), cms.get("tags") or [])
        report["social_embed"] = {"embed": embed, "why": why_embed}
        report["news_images"] = photos
        if embed:
            who = embed['handle'] if str(embed['handle']).startswith('@') else '@' + str(embed['handle'])
            kind = embed['why'] if "popular" in embed['why'] else f"official, per {embed['why']}"
            notes.append(f"EMBED: {embed['platform']} post by {who} ({kind}): {embed['url']} - check that it fits before publishing.")
        else:
            notes.append(f"EMBED: none - {why_embed}.")
        if inp.get("_short_note"):
            notes.append(inp["_short_note"])

        elapsed = time.monotonic() - started
        log.info("[ai-writer] done in %.0fs: %s", elapsed, article.get("h1"))
        response = {
            "h1": article["h1"],
            "meta_title": article.get("meta_title"),
            "meta_description": article.get("meta_description"),
            "slug": article.get("slug"),
            "keywords": article.get("keywords") or [],
            "content_markdown": article["content_markdown"],
            "faqs": article["faqs"] if isinstance(article.get("faqs"), list) else [],
            "sources": final_sources,
            "editor_notes": "\n".join(notes)[:8000],
            "image_alt": cms["primary_image_alt"],
            "cms": cms,
            # visuals of THIS news only: 16:9 thumbnails of official YouTube videos about it (Strapi adds them)
            "news_images": photos,
        }
        # the other language's version (English <-> Hindi) from the same research - Strapi saves it as a second article
        if inp.get("pair"):
            target = pair_version.other_language(inp["language"])
            related = await related_in(inp, target)
            pair, pair_notes = await pair_version.make_pair(inp, analysis, sheet, lookup, article, cms, related,
                                                            style_ctx["hosts"])
            report["pair"] = {"language": target, "related_searches": related, "notes": pair_notes,
                              "result": pair and {k: pair.get(k) for k in ("h1", "slug", "meta_title")}}
            response["pair_notes"] = pair_notes
            if pair:
                pair.update(sources=final_sources, news_images=photos,
                            editor_notes="\n".join(pair_notes + notes)[:8000])
                response["pair"] = pair
            log.info("[ai-writer] %s version: %s", target, pair["h1"] if pair else "failed")
            elapsed = time.monotonic() - started
        report.update(result=response, seconds=round(elapsed))
        save_report(report)
        return response
    except Exception as e:  # noqa: BLE001
        log.error("[ai-writer] failed: %s", str(e)[:500])
        report["error"] = str(e)[:1000]
        save_report(report)
        return JSONResponse(explain_error(e), status_code=502)


async def related_in(inp: dict, language: str) -> list[str]:
    """Google related searches / People also ask in the other language (one extra search) - CTR keywords for the
    second-language version."""
    try:
        other = {**inp, "hl": HL_CODES.get(language.lower(), "en"), "language": language}
        SEARCH_STATE["bonus"] = SEARCH_STATE.get("bonus", 0) + 1
        async with httpx.AsyncClient() as client:
            res = await serp_search(client, {"q": inp["topic"], "tbs": "", "news": False}, other)
        return related_terms([res], inp["keyword"])
    except Exception as e:  # noqa: BLE001
        log.warning("[ai-writer] related searches in %s failed: %s", language, str(e)[:150])
        return []


async def official_embed(inp: dict, article: dict, searches: list[dict], tags: list[str]) -> tuple:
    """Never fails the article: any problem just means no embed. Returns (embed or None, reason, news images)."""
    try:
        async with httpx.AsyncClient(follow_redirects=True, headers={"User-Agent": "Mozilla/5.0"}) as client:
            async def search(query: dict) -> dict:
                SEARCH_STATE["bonus"] = SEARCH_STATE.get("bonus", 0) + 1   # one extra search, only for the embed
                return await serp_search(client, query, inp)

            return await social_embed.add_official_embed(
                client, article, searches, inp["keyword"], tags, search, os.getenv("TMDB_API_KEY", "").strip(),
                inp.get("official_handles"),
                45 if inp.get("_is_news") else 365)   # news: post at most 45 days old; other articles: 1 year
    except Exception as e:  # noqa: BLE001
        log.warning("[ai-writer] social embed skipped: %s", str(e)[:200])
        return None, f"error: {str(e)[:120]}", []


# --------------------------------------------------------------------------
# 11. CMS FIELDS: every field of the manual "Create an entry" Article form
#     (rules: article_field_guide.xlsx). Slug is NOT made here - Strapi makes it.
# --------------------------------------------------------------------------

MAIN_CATEGORIES = ["news", "article"]
INDUSTRIES = ["Tollywood", "Bollywood", "Hollywood", "Korean", "TV", "OTT"]
TYPECONTENT = ["LatestNews", "ViralNews", "CelebrityNews"]
RELATED_TO = ["Movie Reviews", "Music", "Fashion", "Awards"]
PLATFORMS = [
    "Amazon Prime", "Netflix", "SonyLIV", "JioHotstar", "Zee5", "Stage", "YouTube", "Amazon Prime Video",
    "Disney+", "Max", "Hulu", "Apple TV+", "Paramount+", "MX Player", "Crunchyroll", "BBC iPlayer", "Tubi",
    "Pluto TV", "Discovery+", "Viki", "Rakuten TV", "The Roku Channel", "Freevee", "ITVX", "MUBI", "Aha",
    "Hoichoi", "Sun NXT", "Lionsgate Play", "ALTBalaji", "Eros Now", "ShemarooMe", "ManoramaMAX", "Chaupal", "Ullu",
]
PLATFORM_ALIASES = {
    "prime video": "Amazon Prime Video", "amazon prime": "Amazon Prime Video", "prime": "Amazon Prime Video",
    "hotstar": "JioHotstar", "disney+ hotstar": "JioHotstar", "disney plus hotstar": "JioHotstar",
    "jiocinema": "JioHotstar", "jio cinema": "JioHotstar", "zee5": "Zee5", "zee 5": "Zee5",
    "sony liv": "SonyLIV", "hbo max": "Max", "apple tv": "Apple TV+", "apple tv plus": "Apple TV+",
    "disney plus": "Disney+", "paramount plus": "Paramount+", "amazon mx player": "MX Player",
    "alt balaji": "ALTBalaji", "sun nxt": "Sun NXT", "shemaroo me": "ShemarooMe",
}

CMS_PROMPT = """You fill the CMS fields of an Entertainment India article. TODAY'S DATE: $date.
Use ONLY the article and fact sheet below - never memory. If a value is not supported by them, use null.

FIELD RULES
- main_category: "news" if the content is news-type (something that just happened / was announced), "article" if it is an evergreen / feature / list / review / explainer.
- category: the industry, exactly one of $industries. (Telugu films = Tollywood, Hindi films = Bollywood, English-language films = Hollywood, K-dramas / K-pop = Korean, television shows = TV, streaming-first shows and OTT news = OTT.)
- typecontent: ONLY when main_category = "news": exactly one of $typecontent (CelebrityNews = about a celebrity's life/statements, ViralNews = social-media viral moments, LatestNews = everything else). Otherwise null.
- related_to: ONLY when main_category = "article": exactly one of $related_to if one clearly fits, else null. Otherwise null.
- title: SEO meta title, max 60 characters, primary keyword near the start, accurate, no clickbait.
- h1_title: the H1 shown on the frontend, max 80 characters.
- primary_image_alt: one sentence describing a fitting hero image for this article (no "image of").
- meta_description: max 160 characters, includes the keyword, says what the reader learns.
- summary: max 200 characters, one or two plain sentences summarising the content.
- meta_keywords: 5-10 popular search keywords for this content, comma-separated, most important first.
- tags: the celebrities and movies / shows the content is about (max 8, no generic words). Each tag = {"name": official ENGLISH spelling in English letters - ALWAYS English, even when the article is in Hindi (e.g. "Sayali Kamble Patil", "Dil Raju"), "hindi_name": the same name in Devanagari (e.g. "सायली कांबले पाटिल", "दिल राजू")}.
- about_title: true if the content is about a specific movie, web series, TV show or web show (or a list of them).
- what_to_watch: true if it is "what to watch" content (recommendations, where/when to stream, OTT release, reviews of a title).
- genres: ONLY when what_to_watch is true: genres such as Thriller, Drama, Comedy, Action, Romance, Horror (max 4). Else [].
- release_year: ONLY when about_title is true and the content is about ONE title: its release year (integer). Else null.
- rating: ONLY when about_title is true and the content is about ONE title AND the article gives a verdict or the fact sheet has a rating: rating out of 5 as a decimal (e.g. 3.5). Else null. Never invent one.
- pros_1, pros_2, cons_1, cons_2: ONLY when related_to = "Movie Reviews": two strengths and two weaknesses (short phrases from the article). Else null.
- watching_platform: ONLY when what_to_watch is true: platforms where it can be watched, from $platforms. Else [].

INPUT
Primary keyword: $keyword
Content language: $language
H1: $h1
Meta title: $meta_title
Meta description: $meta
Keywords: $keywords
Entities: $entities
Fact sheet (short): $brief
Article body:
$body

Return ONLY valid JSON with exactly these keys:
{"main_category": "", "category": "", "typecontent": null, "related_to": null, "title": "", "h1_title": "",
 "primary_image_alt": "", "meta_description": "", "summary": "", "meta_keywords": "", "tags": [{"name": "", "hindi_name": ""}],
 "about_title": false, "what_to_watch": false, "genres": [], "release_year": null, "rating": null,
 "pros_1": null, "pros_2": null, "cons_1": null, "cons_2": null, "watching_platform": []}"""


def _pick(value, allowed: list[str]):
    """Case-insensitive match against an allowed list; None if no match."""
    key = re.sub(r"[^a-z0-9+]", "", str(value or "").lower())
    for option in allowed:
        if re.sub(r"[^a-z0-9+]", "", option.lower()) == key:
            return option
    return None


def _cut(text, limit: int) -> str:
    """Shorten to `limit` characters at a word boundary."""
    text = re.sub(r"\s+", " ", str(text or "")).strip()
    if len(text) <= limit:
        return text
    head = text[:limit + 1]
    cut = head.rsplit(" ", 1)[0].rstrip(" ,;:-|") if " " in head else ""
    return cut if len(cut) >= limit * 0.6 else text[:limit].rstrip()


def _str_list(value, limit: int) -> list[str]:
    items = value if isinstance(value, list) else re.split(r"[,\n]", str(value or ""))
    out: list[str] = []
    for item in items:
        item = re.sub(r"\s+", " ", str(item or "")).strip(" .#")
        if item and item.lower() not in {x.lower() for x in out}:
            out.append(item[:100])
    return out[:limit]


def _platform(name) -> str | None:
    raw = str(name or "").strip()
    return _pick(raw, PLATFORMS) or PLATFORM_ALIASES.get(raw.lower())


def strip_html(markdown: str) -> str:
    """Body must be pure Markdown: drop raw HTML tags (keep their text)."""
    text = re.sub(r"<br\s*/?>", "\n", markdown or "", flags=re.I)
    return re.sub(r"</?[a-zA-Z][^>]*>", "", text)


def reading_minutes(markdown: str) -> int:
    words = len(re.findall(r"\S+", re.sub(r"[#*_>`|\-]", " ", markdown or "")))
    return max(1, -(-words // 200))  # 200 words per minute, rounded up


def language_code(language: str) -> str:
    return "hi" if str(language or "").strip().lower() in {"hindi", "hi", "हिंदी", "हिन्दी"} else "en"


DEVANAGARI_RX = re.compile(r"[\u0900-\u097f]")


def tag_names(value) -> dict:
    """Tags: English name (tag.name) + Hindi name (tag.hindi_name), like the movie / celebrity automation.
    Accepts [{"name", "hindi_name"}] or plain strings; a Hindi-only name stays but is flagged for the editor."""
    names, hindi, hindi_only = [], {}, []
    items = value if isinstance(value, list) else re.split(r"[,\n]", str(value or ""))
    for item in items:
        if isinstance(item, dict):
            en, hi = str(item.get("name") or "").strip(" .#"), str(item.get("hindi_name") or "").strip(" .#")
        else:
            en, hi = str(item or "").strip(" .#"), ""
        if DEVANAGARI_RX.search(en) and hi and not DEVANAGARI_RX.search(hi):
            en, hi = hi, en                     # the two were swapped
        if not en:
            continue
        if DEVANAGARI_RX.search(en):
            hindi_only.append(en)
        if en.lower() not in {x.lower() for x in names}:
            names.append(re.sub(r"\s+", " ", en)[:100])
            if hi and DEVANAGARI_RX.search(hi) and not DEVANAGARI_RX.search(en):
                hindi[names[-1]] = re.sub(r"\s+", " ", hi)[:100]
    return {"tags": names[:8], "tag_hindi": {k: v for k, v in hindi.items() if k in names[:8]}, "tags_hindi_only": hindi_only}


def normalize_cms(raw: dict, article: dict, inp: dict) -> dict:
    """Apply the field-guide rules so wrong combinations can never reach Strapi."""
    raw = raw if isinstance(raw, dict) else {}
    main = inp.get("content_type") or _pick(raw.get("main_category"), MAIN_CATEGORIES) or "article"
    related = _pick(raw.get("related_to"), RELATED_TO) if main == "article" else None
    typecontent = (_pick(raw.get("typecontent"), TYPECONTENT) or "LatestNews") if main == "news" else None
    about_title = bool(raw.get("about_title"))
    watch = bool(raw.get("what_to_watch"))
    review = related == "Movie Reviews"

    def year(v):
        try:
            y = int(str(v)[:4])
            return y if 1900 <= y <= today().year + 5 else None
        except (TypeError, ValueError):
            return None

    def rating(v):
        try:
            r = round(float(v), 1)
            return r if 0 < r <= 5 else None
        except (TypeError, ValueError):
            return None

    keywords = raw.get("meta_keywords") or article.get("keywords") or [inp["keyword"]]
    body = strip_html(article.get("content_markdown") or "")
    platforms: list[str] = []
    for p in (raw.get("watching_platform") or []) if watch else []:
        p = _platform(p)
        if p and p not in platforms:
            platforms.append(p)

    return {
        "main_category": main,
        "language": language_code(inp.get("language")),
        "title": _cut(raw.get("title") or article.get("meta_title") or article.get("h1"), 60),
        "h1_title": _cut(raw.get("h1_title") or article.get("h1"), 80),
        "category": _pick(raw.get("category"), INDUSTRIES),
        "typecontent": typecontent,
        "related_to": related,
        "primary_image_alt": _cut(raw.get("primary_image_alt") or article.get("h1"), 250),
        "meta_description": _cut(raw.get("meta_description") or article.get("meta_description"), 160),
        "summary": _cut(raw.get("summary") or article.get("meta_description"), 200),
        "meta_keywords": _cut(", ".join(_str_list(keywords, 12)), 255),
        **tag_names(raw.get("tags")),
        "genres": _str_list(raw.get("genres"), 4) if watch else [],
        "release_year": year(raw.get("release_year")) if about_title else None,
        "rating": rating(raw.get("rating")) if about_title else None,
        "pros_1": _cut(raw.get("pros_1"), 250) or None if review else None,
        "pros_2": _cut(raw.get("pros_2"), 250) or None if review else None,
        "cons_1": _cut(raw.get("cons_1"), 250) or None if review else None,
        "cons_2": _cut(raw.get("cons_2"), 250) or None if review else None,
        "watching_platform": platforms,
        "trending": False,              # set by hand only
        "moderation_status": "pending",  # only an admin publishes
        "reading_time": reading_minutes(body),
    }


async def build_cms_fields(inp: dict, article: dict, analysis: dict, sheet: dict, lookup: dict | None) -> dict:
    """One quick AI call for the classification fields, then the rules are enforced in code.
    Never fails the article: on error the fields fall back to safe defaults for the editor to fill."""
    brief = sheet_for_writer(sheet, lookup)
    prompt = fill(
        CMS_PROMPT, date=today_long(), industries=dumps(INDUSTRIES), typecontent=dumps(TYPECONTENT),
        related_to=dumps(RELATED_TO), platforms=dumps(PLATFORMS), keyword=inp["keyword"], language=inp["language"],
        h1=article.get("h1", ""), meta_title=article.get("meta_title", ""), meta=article.get("meta_description", ""),
        keywords=dumps(article.get("keywords") or []),
        entities=", ".join(map(str, analysis.get("entities", [])[:30])) or "(none)",
        brief=dumps({k: brief.get(k) for k in ("ranked_items", "facts") if k in brief})[:6000],
        body=(article.get("content_markdown") or "")[:9000],
    )
    raw: dict = {}
    try:
        raw = await ask("cms fields", prompt, models=await fast_models(), temperature=0.1, effort="low",
                        max_tokens=4000, timeout=45, deadline=time.monotonic() + 70, tries=2)
    except Exception as e:  # noqa: BLE001
        log.warning("[ai-writer] CMS fields step failed (%s) - using defaults", str(e)[:150])
    cms = normalize_cms(raw, article, inp)
    if inp.get("_list_count"):
        k = inp["_list_count"]
        for key in ("title", "h1_title", "meta_description", "summary", "meta_keywords", "primary_image_alt"):
            if isinstance(cms.get(key), str):
                cms[key] = set_count(cms[key], k)
    log.info("[ai-writer] CMS fields: %s / %s / %s", cms["main_category"], cms["category"],
             cms["typecontent"] or cms["related_to"] or "-")
    return cms


# --------------------------------------------------------------------------
# 12. FEATURED IMAGE (OpenAI) - made only when the editor clicks the button
# --------------------------------------------------------------------------

OPENAI_IMAGE_MODEL = os.getenv("OPENAI_IMAGE_MODEL", "gpt-image-1").strip() or "gpt-image-1"
OPENAI_IMAGE_QUALITY = os.getenv("OPENAI_IMAGE_QUALITY", "low" if CHEAPEST else "medium").strip() or "medium"

IMAGE_PROMPT = """Create a wide 16:9 editorial hero image for an entertainment news website.
Headline: $title
What the article is about: $summary
Industry: $category
$idea
Style: cinematic, photorealistic, rich colour, dramatic lighting, magazine quality. Keep the main subject in the centre so nothing important is lost when the image is cropped to 16:9.
Strict rules: no text, letters, numbers, captions, logos, watermarks or posters with writing. Do not show the face or exact likeness of any real, identifiable person; show the theme through scenery, silhouettes, props, film sets, stage lights, cameras, instruments, crowds seen from behind or symbolic objects."""


async def generate_featured_image(title: str, summary: str, category: str, idea: str) -> dict:
    if not OPENAI_API_KEY:
        raise WriterError("OPENAI_API_KEY is not set in ai-writer/.env (or my-strapi/.env) - it is needed for image generation.")
    prompt = fill(IMAGE_PROMPT, title=title or "(none)", summary=summary or "(none)",
                  category=category or "Indian entertainment",
                  idea=f"Image idea from the editor: {idea}" if idea else "")
    model = OPENAI_IMAGE_MODEL
    dalle = model.startswith("dall-e")
    payload: dict = {"model": model, "prompt": prompt, "n": 1, "size": "1792x1024" if dalle else "1536x1024"}
    if dalle:
        payload.update(response_format="b64_json", quality="hd" if OPENAI_IMAGE_QUALITY == "high" else "standard")
    else:
        payload.update(quality=OPENAI_IMAGE_QUALITY, output_format="jpeg", output_compression=90)
    headers = {"Authorization": f"Bearer {OPENAI_API_KEY}"}
    async with httpx.AsyncClient(timeout=240) as client:
        r = await client.post("https://api.openai.com/v1/images/generations", json=payload, headers=headers)
        if r.status_code == 400 and not dalle and re.search(r"output_format|output_compression|quality", r.text):
            for key in ("output_format", "output_compression", "quality"):
                payload.pop(key, None)  # older image model: plain request
            r = await client.post("https://api.openai.com/v1/images/generations", json=payload, headers=headers)
        if r.status_code != 200:
            text = r.text[:400]
            if "moderation" in text or "safety" in text:
                raise WriterError("OpenAI refused this image (safety filter). Add an 'Image idea' without real names and try again.")
            if "insufficient_quota" in text:
                raise WriterError("OpenAI account has no credit left. Add credit at platform.openai.com (Billing).")
            if "verif" in text.lower() and "organization" in text.lower():
                raise WriterError(f"OpenAI says your organization must be verified to use {model}. "
                                  "Verify it at platform.openai.com, or set OPENAI_IMAGE_MODEL=dall-e-3 in ai-writer/.env (or my-strapi/.env).")
            raise WriterError(f"OpenAI image error {r.status_code}: {text}")
        item = r.json()["data"][0]
        if item.get("b64_json"):
            data = item["b64_json"]
        else:
            img = await client.get(item["url"])
            data = base64.b64encode(img.content).decode()
    log.info("[ai-writer] featured image made with %s for %r", model, title[:60])
    return {"image_base64": data, "model": model, "prompt": prompt}


@app.post("/featured-image")
async def featured_image(request: Request, x_ai_writer_secret: str = Header(default="")):
    if not AI_WRITER_SECRET or x_ai_writer_secret != AI_WRITER_SECRET:
        return JSONResponse({"error": "Unauthorized"}, status_code=403)
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        body = {}
    try:
        return await generate_featured_image(
            str(body.get("title") or "").strip(), str(body.get("summary") or "").strip(),
            str(body.get("category") or "").strip(), str(body.get("idea") or "").strip()[:500])
    except Exception as e:  # noqa: BLE001
        log.error("[ai-writer] featured image failed: %s", str(e)[:300])
        return JSONResponse(explain_error(e), status_code=502)



# --------------------------------------------------------------------------
# 13. LEARNING: editors' changes and Rewrite notes -> general lessons (stored in Strapi "AI Lesson")
# --------------------------------------------------------------------------

LEARN_PROMPT = """You are the editor-in-chief of EntertainIndia, training the AI writer. Find what our human editors want, so future articles need fewer edits.

Article: $title
$what

EXISTING LESSONS (do NOT repeat or rephrase these):
$existing

Extract 0-3 NEW, GENERAL, reusable editorial lessons - about structure, style, tone, headline/heading style, what editors add, remove or rewrite, what readers need. Each lesson: one clear instruction of max 30 words, written for the AI writer, e.g. "For song articles, always name the film, singer and composer of each song."
Do NOT write lessons about this topic's facts (names, dates, numbers), about typos, or about one-off choices. If the changes are only small fixes, return no lessons.

Return ONLY JSON: {"lessons": ["...", "..."]}"""


def _diff_summary(draft: str, final: str, limit: int = 6000) -> str:
    """Compact view of what the editor changed: removed and added paragraphs."""
    import difflib
    a = [x.strip() for x in re.split(r"\n\s*\n", draft or "") if x.strip()]
    b = [x.strip() for x in re.split(r"\n\s*\n", final or "") if x.strip()]
    removed, added = [], []
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(a=a, b=b, autojunk=False).get_opcodes():
        if tag in ("replace", "delete"):
            removed += a[i1:i2]
        if tag in ("replace", "insert"):
            added += b[j1:j2]
    out = "REMOVED OR CHANGED BY THE EDITOR (AI version):\n" + "\n\n".join(removed)[: limit // 2]
    out += "\n\nWHAT THE EDITOR WROTE INSTEAD / ADDED:\n" + "\n\n".join(added)[: limit // 2]
    return out


def change_ratio(draft: str, final: str) -> float:
    import difflib
    return 1 - difflib.SequenceMatcher(a=draft or "", b=final or "", autojunk=False).ratio()


@app.post("/learn")
async def learn(request: Request, x_ai_writer_secret: str = Header(default="")):
    if not AI_WRITER_SECRET or x_ai_writer_secret != AI_WRITER_SECRET:
        return JSONResponse({"error": "Unauthorized"}, status_code=403)
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        body = {}
    draft, final = str(body.get("draft") or ""), str(body.get("final") or "")
    feedback = str(body.get("feedback") or "").strip()[:1500]
    existing = [str(x) for x in body.get("existing") or []][:60]
    if feedback:
        what = f"An editor asked for this rewrite:\n\"{feedback}\"\nTurn it into general lessons only if it applies to future articles too."
    else:
        ratio = change_ratio(draft, final)
        if ratio < 0.08:  # editor changed almost nothing: nothing to learn
            return {"lessons": [], "changed": round(ratio, 3)}
        what = f"The editor changed about {int(ratio * 100)}% of the AI draft before publishing.\n" + _diff_summary(draft, final)
    try:
        check_ai_keys()
        result = await ask("learn", fill(LEARN_PROMPT, title=str(body.get("title") or "")[:200], what=what,
                                         existing="\n".join(f"- {x}" for x in existing) or "(none yet)"),
                           models=await fast_models(), temperature=0.2, effort="low", max_tokens=3000,
                           timeout=60, deadline=time.monotonic() + 90, tries=2)
    except Exception as e:  # noqa: BLE001
        log.warning("[ai-writer] learn failed: %s", str(e)[:200])
        return JSONResponse(explain_error(e), status_code=502)
    seen = {re.sub(r"\W+", " ", x.lower()).strip() for x in existing}
    lessons = []
    for x in result.get("lessons") or []:
        x = re.sub(r"\s+", " ", str(x)).strip()[:300]
        key = re.sub(r"\W+", " ", x.lower()).strip()
        if len(x.split()) >= 5 and key not in seen:
            seen.add(key)
            lessons.append(x)
    log.info("[ai-writer] learned %d lesson(s) from %s", len(lessons), "rewrite note" if feedback else "editor changes")
    return {"lessons": lessons[:3]}
