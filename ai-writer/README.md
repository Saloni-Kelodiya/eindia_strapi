> **Location:** this folder is `my-strapi/ai-writer/`. Strapi starts it automatically
> (`src/ai-writer-process.ts`); you never run it by hand. Keys go in `ai-writer/.env` or `my-strapi/.env`.

# Strapi AI Article Writer (Python)

Called by the AI Writer page in Strapi admin. Strapi POSTs to
`/ai-article-writer` with the `x-ai-writer-secret` header and gets the article back as JSON.

## 1. Install Python (Mac, one time)

Check first — you may already have it:

    python3 --version

If you see 3.10 or higher, skip ahead. Otherwise install it with Homebrew:

    /bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)"
    brew install python

(Or download the macOS installer from https://www.python.org/downloads/.)

## 2. Set up this project

Put the `ai-writer` folder next to your Strapi project, then:

    cd path/to/ai-writer
    python3 -m venv venv
    source venv/bin/activate
    pip install -r requirements.txt
    cp .env.example .env

Open `.env` and fill in:
- `AI_WRITER_SECRET` — same value as `AI_WRITER_SECRET` in `my-strapi/.env`
- `SERPAPI_KEY` — from serpapi.com → Dashboard
- `GEMINI_API_KEY` — from Google AI Studio

## 3. Run it

    uvicorn main:app --reload --port 8000

Check http://localhost:8000/health shows `{"ok": true}`.

## 4. Test it

    curl -X POST http://localhost:8000/ai-article-writer \
      -H "Content-Type: application/json" \
      -H "x-ai-writer-secret: YOUR_SECRET" \
      -d '{"keyword": "upcoming hindi web series 2026", "word_count": 800}'

## 5. Point Strapi at it

In `my-strapi/.env`: `AI_WRITER_URL=http://localhost:8000/ai-article-writer`
(already set). Restart Strapi after changing it.

## 6. Deploy

Deploy on Railway (new service → this folder), with start command:

    uvicorn main:app --host 0.0.0.0 --port $PORT

Add the `.env` values as Railway variables, then set `AI_WRITER_URL` on your live Strapi to
`https://<your-service>.up.railway.app/ai-article-writer`.

## Notes
- Gemini models are picked automatically (newest "flash" models your key can use). To force one, set `WRITER_MODEL` in `.env`.
- Never commit `.env` to git.

## How an article is researched
1. Gemini plans 3 extra searches; SerpAPI runs them + the keyword + a Google News search.
2. The 10 most relevant pages are read, with their publish/update dates.
3. Gemini scores every source and extracts every fact with a verbatim quote.
4. Up to 6 extra "verification" searches check time-sensitive, single-source or
   conflicting facts (release dates, postponements, budgets, box office).
5. A fact sheet is built: newest reliable evidence wins; each fact is marked
   confirmed / reported / conflicting / corrected. Off-topic items are excluded.
6. Every candidate item is checked against the eligibility criteria (industry /
   language, time period, ranking figure). Items that fail are left out, with the
   reason shown in the editor notes.
7. The article is written only from the fact sheet, following `rules.md`.
8. A final review checks every fact AND the rulebook (wrong items, process language
   like "Corrected Budget", off-topic sections). Structural problems trigger a rewrite.

## Editorial rules
`rules.md` is the rulebook the AI follows at every step. It contains the Entertainment
India Master AI Content Engine prompt word for word, plus extra rules in Part C. Edit it in plain English
(e.g. add "Always give India net and worldwide gross separately"). It is re-read for
every article, no restart needed.
9. A full research report is saved in `runs/` (open it to see why a fact was used).

Each article uses about 12-13 SerpAPI searches and 5-7 Gemini calls.

The editor notes in Strapi contain the FACT-CHECK SUMMARY (sources analysed, strongest and
primary sources, conflicts and how they were resolved, facts requiring caution, last
verified, fact-check and SEO audit status). The full research metadata is in `runs/`.

## Article form fields and featured image
- After writing, one quick AI call fills the fields of the manual Strapi Article form (MainCategory,
  category, typecontent / related_to, summary, tags, genres, releaseYear, rating, pros/cons,
  watching platforms...). The rules from the article field guide are enforced in code (`normalize_cms`),
  e.g. typecontent only for news, pros/cons only for Movie Reviews, trending always false.
- `POST /featured-image` (same secret header) makes a 16:9 hero image with OpenAI. Strapi calls it only
  when you click "Generate with AI" in the editor and saves it as a JPG. Set `OPENAI_IMAGE_MODEL`
  (default gpt-image-1; use dall-e-3 if OpenAI asks you to verify your organization) and
  `OPENAI_IMAGE_QUALITY` (low / medium / high) in `.env`.

## Safety checks for list articles (added Oct 2026)
- If the H1 is narrower than the keyword ("top 10 highest rated movies" + H1 "... Indian movies of
  all time"), the research uses the H1 as the topic, so every search keeps "Indian / all time".
- Planned searches are short (3-9 words); rambling multi-field queries are dropped.
- A "top N / best / highest" topic with fewer than 3 eligible items gets one focused research round
  (full pages of the topic searches + verification hits). If it still has no list, the article FAILS
  with a clear message instead of writing an essay about why the list can't be made.
- The auto-corrector never pastes reviewer advice ("Reword to...", "Either remove...") into the
  article; those go to "Please check manually" instead.
- Research-process language ("supplied evidence", "fact sheet", "eligibility rule") triggers a rewrite,
  and FAQ blocks are removed from the body (FAQs are added once, at publish).
- "Of all time / ever / greatest" topics are treated as evergreen: no Google News, no last-year filter,
  searches like "<topic> list" and "<topic> IMDb".
- Ranked lists shown as structured data or poster grids (IMDb charts, Letterboxd lists) are read as
  "LIST ON THIS PAGE" so the AI sees the film names and ratings.
- The second research round judges new + old pages together with topic-only eligibility
  (rules.md C5: never require one website's own rating method).
- Rule audit in code (see rules.md Part A): independence check before writing (single-outlet
  "confirmed" facts become "reported"), AI-phrase / SEO / structure checks after writing (failures
  trigger the rewrite), and a "Rule audit: X/14" line in the editor notes.

## Song automation (`song.py`, Strapi admin → Song Automation)
- `POST /song-writer` (same secret header), body `{ "name", "language", "instructions" }`. It researches the
  song once and returns an English and a Hindi version (`language: "en"` or `"hi"` returns only that one). `name` is a title,
  `Title - Film`, `Title - Singer` or a YouTube link.
- Sources: iTunes Search API (no key), the Wikipedia song / film page (track listing), YouTube oEmbed, and at most 4 web
  searches (credits, video, then Spotify / JioSaavn / Gaana links; Apple Music comes from iTunes). AI fills only gaps; a name that no source contains is dropped. Lyrics are never quoted.
- Body = the format of the live song pages: 70-130 words, plain paragraphs, no headings, song and film / album in bold.
  `house_body` enforces it in both languages, so asking for headings in the instructions has no effect.
- Uses the keys the other automations already use: `OPENAI_API_KEY`, `SERPER_API_KEY` / `SERPAPI_KEYS`, `AI_WRITER_SECRET`.
- `song_singer` = who sings; `song_artists` = composer, then lyricist. The category is linked only when clear (Bollywood...);
  trending and author are left to the editor. Genres come from the ones Strapi already has.
- Tests: `python test_song.py` here; `node tests/song-e2e/run.cjs` from the Strapi folder.

## Series & Shows automation (`series.py`, Strapi admin → Series & Shows Automation)
- `POST /series-writer` (same secret header), body `{ "kind": "web-series" | "show" | "web-show", "name", "language", "instructions", "write_text" }`.
  `name` is a TMDB TV ID, an IMDb ID (tt…), a link or a title (`Panchayat (2020)`). One research run returns an English and a
  Hindi version (`language: "en"` or `"hi"` returns only that one).
- Sources: TMDB (`TMDB_API_KEY`), TVmaze (no key; facts only), OMDb (`OMDB_API_KEY`, optional: IMDb rating, 1,000 requests a day).
  TMDB and TVmaze are compared: differences are `CHECK` notes, what no source has is `MISSING`. Without TMDB, TVmaze is used alone.
- Hindi text: TMDB's Hindi first, the rest is translated by OpenAI (`OPENAI_API_KEY`). Without the key it stays empty.
- `write_text: true`: OpenAI writes a longer description from the same facts, in both languages.
- Strapi saves drafts only (`src/utils/series-automation.ts`): existing values are kept unless "overwrite" is on.
- Awards (`series_awards.py`) come from the award tables of the series' own Wikipedia article (no key, no AI). The article must link to the
  same IMDb ID. Without a table the awards stay empty and the notes say `MISSING awards`. Strapi keeps awards per season: a row without a
  season goes to the newest season released before the ceremony, with a `CHECK` note.
- Credit needed on the public site: TMDB (logo and "This product uses the TMDB API but is not endorsed or certified by TMDB."),
  JustWatch (source of TMDB's streaming data) TVmaze (CC BY-SA) and Wikipedia (CC BY-SA, awards).
- Tests: `python test_series.py` here; `node tests/series-e2e/run.cjs web-series` (`show`, `web-show`) from the Strapi folder.
