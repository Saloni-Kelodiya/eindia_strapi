# Movie multi-source enrichment

The Movie content type no longer performs synchronous TMDB-only enrichment during creation.

## Identity and providers

- **IMDb ID (`imdb_id`) is the matching key.** It must be an exact ID such as `tt0133093`. We intentionally do not match by title because titles can repeat.
- **OMDb** supplies IMDb rating, vote count, Metascore, Rotten Tomatoes rating (when listed), plot, runtime, country and certification.
- **Wikidata** is queried by the exact IMDb identifier (property P345) for structured facts such as country, original language, genres, directors and cast where those facts exist.
- TMDB is not called by this workflow.

No provider is treated as complete or authoritative for every field. The service records provider status and field-level provenance in `enrichment_sources`.

## Configuration

Add an OMDb API key to the Strapi environment:

```env
OMDB_API_KEY=your_omdb_api_key
```

Wikidata does not require an API key. If OMDb is not configured or unavailable, Wikidata enrichment can still run and the movie is marked `partial` when at least one source succeeds.

Check OMDb's current API plan and usage terms before using it in a commercial production workflow.

## How it runs

1. When a Movie is created with a valid `imdb_id`, enrichment starts in the background so the Admin save request is not held open.
2. Existing Movie records can be enriched or refreshed through the custom endpoint:

```http
POST /api/movies/:documentId/enrich
```

3. The service only fills empty editorial fields. It does not overwrite existing title, description, runtime, country, certification or relation values.
4. Ratings and source-specific fields are stored separately. `enrichment_sources` records each provider status, fetch time and the source used for fields populated by the service.
5. The result is reflected in `enrichment_status`: `completed`, `partial` or `failed`.

## Added Movie fields

- `imdb_id`, `wikidata_id`
- `imdb_rating`, `imdb_votes`, `metascore`, `rotten_tomatoes_rating`, `certification`
- `wikidata_facts`, `enrichment_sources`
- `last_enriched_at`, `enrichment_status`

The existing `tmdb_id` field is retained for backward compatibility; this enrichment workflow does not depend on it.

## Important limitations

This is a structured metadata enrichment workflow, not a guarantee that every Movie will have every field. OMDb coverage varies by title and plan; Wikidata is community-maintained and can be incomplete. It does not currently download poster/backdrop assets, create Strapi genre/language/celebrity relations, or invent missing box-office, awards or streaming-platform data. Those should be added only with suitable licensed/official sources and verified matching rules.
