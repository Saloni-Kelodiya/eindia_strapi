# Movie multi-source enrichment

The Movie content type no longer performs synchronous TMDB-only enrichment during creation.

## Identity and providers

- **IMDb ID (`imdb_id`) is the matching key.** It must be an exact ID such as `tt0133093`. We intentionally do not match by title because titles can repeat.
- **OMDb** supplies IMDb rating, vote count, Metascore, Rotten Tomatoes rating (when listed), plot, runtime, country and certification.
- **Wikidata** is queried by the exact IMDb identifier (property P345) for structured facts such as country, original language, genres, directors, cast and received awards (P166), including award year when the statement has a date qualifier.
- **TMDB** is optional supplemental coverage for cast, crew, trailer ID and available budget/box-office fields. It is no longer the sole or primary source; the workflow also enriches IMDb-linked ratings and Wikidata facts.

No provider is treated as complete or authoritative for every field. The service records provider status and field-level provenance in `enrichment_sources`.

## Configuration

Add provider keys to the Strapi environment. OMDb, TMDB and Gemini are optional; Wikidata needs no key:

```env
OMDB_API_KEY=your_omdb_api_key
TMDB_API_KEY=your_tmdb_api_key
GEMINI_API_KEY=your_gemini_api_key
```

Wikidata does not require an API key. If OMDb or TMDB is not configured or unavailable, the remaining providers still run. When `GEMINI_API_KEY` is configured, Gemini generates an SEO meta description and FAQs from the facts collected by the providers. The status is `completed` when at least two providers succeed, `partial` when one succeeds, and `failed` when none succeed.

Check OMDb's current API plan and usage terms before using it in a commercial production workflow.

## How it runs

1. When a Movie is created with a valid `imdb_id`, enrichment starts in the background so the Admin save request is not held open.
2. Existing Movie records can be enriched or refreshed through the custom endpoint:

```http
POST /api/movies/:documentId/enrich
```

3. The service only fills empty editorial fields. It does not overwrite existing title, description, runtime, country, certification, meta description, FAQs or relation values.
4. Gemini SEO generation is optional and recorded separately as `enrichment_sources.seo_generation`; generated fields are attributed to `gemini_ai` in `field_sources`. The AI is instructed to use only collected facts and omit unsupported questions. Editorial review is still recommended before publication.
5. Ratings and source-specific fields are stored separately. `enrichment_sources` records each provider status, fetch time and the source used for fields populated by the service.
6. The result is reflected in `enrichment_status`: `completed`, `partial` or `failed`.

## Added Movie fields

- `imdb_id`, `wikidata_id`
- `imdb_rating`, `imdb_votes`, `metascore`, `rotten_tomatoes_rating`, `certification`
- `wikidata_facts`, `enrichment_sources`
- `last_enriched_at`, `enrichment_status`
- Existing `metadescription` and `faqs` fields are populated by Gemini when empty; the schema is reused, not duplicated.

The existing `tmdb_id` field is retained for compatibility and is resolved from IMDb ID when TMDB is configured.

## Important limitations

Movie awards are mapped into the existing repeatable `award` component only when it is empty. Wikidata's received-award statements are treated as wins; nominations are not inferred. Award year is included only when Wikidata supplies a date qualifier. This is a structured metadata enrichment workflow, not a guarantee that every Movie will have every field. OMDb coverage varies by title and plan; Wikidata is community-maintained and can be incomplete. It does not currently download poster/backdrop assets, create Strapi genre/language/celebrity relations, or invent missing awards or streaming-platform data. TMDB's available budget/revenue fields are mapped only when the existing box-office component is empty. Those should be added only with suitable licensed/official sources and verified matching rules.
