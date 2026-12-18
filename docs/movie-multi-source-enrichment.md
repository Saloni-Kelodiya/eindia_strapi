# Movie multi-source enrichment

Movie enrichment runs after create and after edits to the movie identity fields. It runs in the background so the Strapi Admin save is not blocked.

## Movie matching

1. Existing `tmdb_id` is used directly.
2. Otherwise an exact IMDb ID (`tt...`) is resolved through TMDB Find.
3. Otherwise the service searches TMDB using the movie title and release year.
4. Title matching is deliberately strict. If there is no unique exact-title/year candidate, enrichment stops and records the reason in `enrichment_sources.tmdb`; it does not guess between remakes or same-name movies.

## Providers and fields

- **TMDB**: synopsis, release date/year, runtime, production countries, spoken languages, genres, poster, backdrop, cast, crew, trailer, certification, watch providers, user-submitted reviews, budget and revenue where present.
- **OMDb** (requires `OMDB_API_KEY` and IMDb ID): IMDb rating/votes, Metascore, Rotten Tomatoes rating, plot/runtime/country/certification and domestic box-office text when available.
- **Wikidata**: received awards (P166) matched by exact IMDb ID. These statements are saved as wins only; nominations are never inferred.
- **Wikipedia**: the accolades table on the movie article or its "List of accolades" page, parsed deterministically.
- **AI awards** (requires `OPENAI_API_KEY`; `GEMINI_API_KEY` is an optional backup): same model handling as the ai-writer service. OpenAI Chat Completions in JSON mode is tried first (`OPENAI_MODEL` if set, otherwise the newest GPT models the key can use, read from `/v1/models`); Gemini is used only if every OpenAI model fails and `USE_GEMINI_BACKUP` is not `false`. Rows are saved with `sourceName` `OpenAI` or `Gemini AI` so editors can review them. Controlled by `MOVIE_AWARDS_AI`: `fallback` (default, only when Wikipedia found no rows), `always`, or `off`. Outcome is logged in `enrichment_sources.ai_awards`.
- **Gemini SEO** (requires `GEMINI_API_KEY`): SEO meta description and FAQs from collected provider facts. It is not used to invent cast, ratings, release dates or OTT availability.

TMDB poster/backdrop and selected cast/crew images are downloaded and uploaded into the Strapi Media Library using the legacy upload-service approach. Image uploads are concurrency-limited. Cast is capped at 50, crew at 30, cast photos at 10, and reviews at 10.

## Configuration

```env
TMDB_API_KEY=your_tmdb_api_key
OMDB_API_KEY=your_omdb_api_key
GEMINI_API_KEY=your_gemini_api_key
GEMINI_MODELS=gemini-3.8-flash,gemini-3.5-flash
IMAGE_CONCURRENCY=4
OPENAI_API_KEY=your_openai_api_key
OPENAI_MODEL=                  # optional, e.g. gpt-5-mini; empty = newest GPT on the key
MOVIE_AWARDS_AI=fallback       # fallback | always | off
MOVIE_AI_MAX_AWARDS=25
```

TMDB is required for title-based search and the primary movie metadata. OMDb and Gemini are optional. Wikidata requires no API key. No SERP provider has been wired into this branch yet; a SERP API key/provider must be selected and configured before search-engine discovery can run.

## Existing fields and safety

- The current Movie schema is reused; this change does not add duplicate fields.
- Only empty fields are filled. Existing editorial values and manually selected relations/components are preserved.
- Genre, language, release-year and age-rating records are matched or created and connected when missing.
- Cast entries store actor and character names; an existing celebrity profile is connected only when an exact case-insensitive name match exists. The service does not create incomplete celebrity profiles.
- Box-office verdict is never guessed. Values are saved only when the provider supplies them.
- OTT rows are saved only when TMDB returns providers that match the existing `where_to_watch.platform` enum. TMDB watch-provider availability is regional and can be incomplete.
- TMDB user reviews are external user-submitted reviews, not EntertainIndia editorial reviews.
- The Movie `language` field is the site's content language (`en`/`hi`); the `languages` relation stores the movie's spoken languages.
- The existing `rating` relation is not automatically populated because the rating collection's intended editorial meaning is not established by its schema. Numeric provider ratings are stored in the dedicated rating fields instead.

## Run enrichment again for an existing movie

A manual enrichment route already exists:

```http
POST /api/movies/:documentId/enrich
Authorization: Bearer YOUR_STRAPI_TOKEN
```

Use the Movie `documentId` (not the numeric database ID). The request returns the matched TMDB ID, status and fields updated. Make sure the authenticated role/token has permission to call the custom route.

## Status and diagnostics

Provider outcomes and field provenance are stored in `enrichment_sources`. The service also updates `last_enriched_at` and `enrichment_status`. An ambiguous title match is recorded as partial and requires adding the IMDb/TMDB ID or correcting the title/year. A field may remain empty when no provider publishes reliable data for that movie.

## Cost and usage

TMDB and OMDb usage is subject to their current API plans and terms. Gemini is called only when SEO fields are missing. Enrichment is event-driven, not a daily polling job. Review each provider's current terms before commercial production use.
