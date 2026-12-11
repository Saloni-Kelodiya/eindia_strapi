const UID = 'api::movie.movie';

type MovieRecord = Record<string, any>;

function clean(value: unknown): string | null {
  if (typeof value !== 'string') return null;
  const result = value.trim();
  return !result || result === 'N/A' ? null : result;
}

function numberOrNull(value: unknown): number | null {
  if (typeof value !== 'string' && typeof value !== 'number') return null;
  const parsed = Number(String(value).replace(/,/g, '').replace(/%/g, '').trim());
  return Number.isFinite(parsed) ? parsed : null;
}

function parseReleasedDate(value: unknown): string | null {
  const text = clean(value);
  if (!text) return null;
  const date = new Date(text);
  return Number.isNaN(date.getTime()) ? null : date.toISOString().slice(0, 10);
}

async function getJson(url: string, headers: Record<string, string> = {}) {
  const response = await fetch(url, {
    headers,
    signal: AbortSignal.timeout(12000),
  });
  if (!response.ok) throw new Error(`Provider returned HTTP ${response.status}`);
  return response.json();
}

/** OMDb supplies IMDb-linked ratings and supplementary metadata. */
async function fetchOmdb(imdbId: string) {
  const key = process.env.OMDB_API_KEY?.trim();
  if (!key) return { status: 'not_configured', data: null };
  try {
    const url = new URL('https://www.omdbapi.com/');
    url.searchParams.set('i', imdbId);
    url.searchParams.set('plot', 'full');
    url.searchParams.set('apikey', key);
    const data: any = await getJson(url.toString());
    if (data?.Response !== 'True') {
      return { status: 'not_found', data: null, message: clean(data?.Error) };
    }
    return { status: 'success', data };
  } catch (error: any) {
    strapi.log.warn(`[Movie Enrichment] OMDb failed: ${error.message}`);
    return { status: 'error', data: null, message: error.message };
  }
}

/** Wikidata is queried by exact IMDb identifier (P345), never by title matching. */
async function fetchWikidata(imdbId: string) {
  const query = `
    SELECT ?item ?itemLabel (SAMPLE(?inception) AS ?inception)
      (GROUP_CONCAT(DISTINCT ?countryLabel; separator=" | ") AS ?countries)
      (GROUP_CONCAT(DISTINCT ?languageLabel; separator=" | ") AS ?languages)
      (GROUP_CONCAT(DISTINCT ?genreLabel; separator=" | ") AS ?genres)
      (GROUP_CONCAT(DISTINCT ?directorLabel; separator=" | ") AS ?directors)
      (GROUP_CONCAT(DISTINCT ?castMemberLabel; separator=" | ") AS ?cast)
    WHERE {
      ?item wdt:P345 "${imdbId}".
      OPTIONAL { ?item wdt:P577 ?inception. }
      OPTIONAL { ?item wdt:P495 ?country. }
      OPTIONAL { ?item wdt:P364 ?language. }
      OPTIONAL { ?item wdt:P136 ?genre. }
      OPTIONAL { ?item wdt:P57 ?director. }
      OPTIONAL { ?item wdt:P161 ?castMember. }
      SERVICE wikibase:label { bd:serviceParam wikibase:language "en". }
    }
    GROUP BY ?item ?itemLabel
    LIMIT 1
  `;
  try {
    const url = new URL('https://query.wikidata.org/sparql');
    url.searchParams.set('query', query);
    url.searchParams.set('format', 'json');
    const result: any = await getJson(url.toString(), {
      Accept: 'application/sparql-results+json',
      'User-Agent': 'EntertainIndia-MovieEnrichment/1.0 (movie metadata integration)',
    });
    const binding = result?.results?.bindings?.[0];
    if (!binding) return { status: 'not_found', data: null };
    const value = (key: string) => clean(binding[key]?.value);
    const itemUri = value('item');
    return {
      status: 'success',
      data: {
        wikidata_id: itemUri?.split('/').pop() || null,
        title: value('itemLabel'),
        inception: value('inception'),
        country: value('countries'),
        original_language: value('languages'),
        genres: value('genres'),
        directors: value('directors'),
        cast: value('cast'),
      },
    };
  } catch (error: any) {
    strapi.log.warn(`[Movie Enrichment] Wikidata failed: ${error.message}`);
    return { status: 'error', data: null, message: error.message };
  }
}

export async function enrichMovieByDocumentId(documentId: string) {
  const strapiInstance = strapi as any;
  const movie = await strapiInstance.documents(UID).findOne({ documentId }) as MovieRecord | null;
  if (!movie) throw new Error('Movie document was not found.');

  const imdbId = clean(movie.imdb_id);
  if (!imdbId || !/^tt\\d+$/.test(imdbId)) {
    throw new Error('A valid IMDb ID (for example tt0133093) is required. Title-based matching is intentionally disabled to avoid duplicate movies.');
  }

  const [omdb, wikidata] = await Promise.all([
    fetchOmdb(imdbId),
    fetchWikidata(imdbId),
  ]);

  const data: MovieRecord = {};
  const omdbData: any = omdb.data;
  const wikidataData: any = wikidata.data;

  // Fill missing fields only. Existing editor-verified values are never overwritten.
  if (omdbData) {
    if (!clean(movie.title)) data.title = clean(omdbData.Title);
    if (!clean(movie.description)) data.description = clean(omdbData.Plot);
    if (!clean(movie.releaseDate)) data.releaseDate = parseReleasedDate(omdbData.Released);
    if (!clean(movie.duration)) data.duration = clean(omdbData.Runtime);
    if (!clean(movie.country)) data.country = clean(omdbData.Country);
    if (!clean(movie.certification)) data.certification = clean(omdbData.Rated);

    const imdbRating = numberOrNull(omdbData.imdbRating);
    const imdbVotes = numberOrNull(omdbData.imdbVotes);
    const metascore = numberOrNull(omdbData.Metascore);
    if (imdbRating !== null) data.imdb_rating = imdbRating;
    if (imdbVotes !== null) data.imdb_votes = imdbVotes;
    if (metascore !== null) data.metascore = metascore;

    const rottenTomatoes = Array.isArray(omdbData.Ratings)
      ? omdbData.Ratings.find((item: any) => item.Source === 'Rotten Tomatoes')
      : null;
    if (!clean(movie.rotten_tomatoes_rating) && clean(rottenTomatoes?.Value)) {
      data.rotten_tomatoes_rating = clean(rottenTomatoes.Value);
    }
  }

  if (wikidataData) {
    if (!clean(movie.wikidata_id) && wikidataData.wikidata_id) data.wikidata_id = wikidataData.wikidata_id;
    if (!clean(movie.country) && wikidataData.country) data.country = wikidataData.country;
    data.wikidata_facts = {
      ...(movie.wikidata_facts || {}),
      ...wikidataData,
      fetched_at: new Date().toISOString(),
    };
  }

  const fieldSources: Record<string, string> = {};
  if (omdbData) {
    ['title', 'imdb_rating', 'imdb_votes', 'metascore', 'rotten_tomatoes_rating', 'certification', 'duration', 'description', 'country'].forEach((field) => {
      if (data[field] !== undefined) fieldSources[field] = 'omdb';
    });
  }
  if (wikidataData) {
    if (data.wikidata_id !== undefined) fieldSources.wikidata_id = 'wikidata';
    if (data.wikidata_facts !== undefined) fieldSources.wikidata_facts = 'wikidata';
    if (data.country !== undefined && !fieldSources.country) fieldSources.country = 'wikidata';
  }
  const sourceResults = {
    ...(movie.enrichment_sources || {}),
    imdb_id: imdbId,
    field_sources: { ...((movie.enrichment_sources || {}).field_sources || {}), ...fieldSources },
    omdb: { status: omdb.status, fetched_at: new Date().toISOString(), message: omdb.message || null },
    wikidata: { status: wikidata.status, fetched_at: new Date().toISOString(), message: wikidata.message || null },
  };
  const successfulSources = [omdb.status, wikidata.status].filter((status) => status === 'success').length;
  const status = successfulSources === 2 ? 'completed' : successfulSources === 1 ? 'partial' : 'failed';

  data.enrichment_sources = sourceResults;
  data.last_enriched_at = new Date().toISOString();
  data.enrichment_status = status;

  await strapiInstance.documents(UID).update({ documentId, data });

  return {
    documentId,
    imdbId,
    status,
    sources: { omdb: omdb.status, wikidata: wikidata.status },
    updatedFields: Object.keys(data).filter((field) => !['enrichment_sources', 'last_enriched_at', 'enrichment_status'].includes(field)),
    note: 'Only empty fields were filled. Existing values and relation fields were left unchanged.',
  };
}
