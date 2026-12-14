import { generateMovieSeo } from './movieSeo';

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


/** TMDB is retained as an optional credits/trailer fallback, not the primary source. */
async function fetchTmdb(movie: MovieRecord, imdbId: string) {
  const key = process.env.TMDB_API_KEY?.trim();
  if (!key) return { status: 'not_configured', data: null };
  try {
    let tmdbId = clean(movie.tmdb_id);
    if (!tmdbId) {
      const findUrl = new URL(`https://api.themoviedb.org/3/find/${encodeURIComponent(imdbId)}`);
      findUrl.searchParams.set('external_source', 'imdb_id');
      findUrl.searchParams.set('api_key', key);
      const found: any = await getJson(findUrl.toString());
      tmdbId = found?.movie_results?.[0]?.id ? String(found.movie_results[0].id) : null;
    }
    if (!tmdbId) return { status: 'not_found', data: null };

    const detailsUrl = new URL(`https://api.themoviedb.org/3/movie/${encodeURIComponent(tmdbId)}`);
    detailsUrl.searchParams.set('append_to_response', 'credits,videos');
    detailsUrl.searchParams.set('language', movie.language === 'hi' ? 'hi-IN' : 'en-US');
    detailsUrl.searchParams.set('api_key', key);
    const data: any = await getJson(detailsUrl.toString());
    return { status: 'success', data: { ...data, resolved_tmdb_id: tmdbId } };
  } catch (error: any) {
    strapi.log.warn(`[Movie Enrichment] TMDB supplemental lookup failed: ${error.message}`);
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
      (GROUP_CONCAT(DISTINCT ?awardInfo; separator=" | ") AS ?awards)
    WHERE {
      ?item wdt:P345 "${imdbId}".
      OPTIONAL { ?item wdt:P577 ?inception. }
      OPTIONAL { ?item wdt:P495 ?country. }
      OPTIONAL { ?item wdt:P364 ?language. }
      OPTIONAL { ?item wdt:P136 ?genre. }
      OPTIONAL { ?item wdt:P57 ?director. }
      OPTIONAL { ?item wdt:P161 ?castMember. }
      OPTIONAL {
        ?item p:P166 ?awardStatement.
        ?awardStatement ps:P166 ?award.
        OPTIONAL { ?awardStatement pq:P585 ?awardDate. }
      }
      SERVICE wikibase:label { bd:serviceParam wikibase:language "en". }
      BIND(CONCAT(IF(BOUND(?awardDate), STR(YEAR(?awardDate)), ""), "::", STR(?awardLabel)) AS ?awardInfo)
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
        awards: value('awards'),
      },
    };
  } catch (error: any) {
    strapi.log.warn(`[Movie Enrichment] Wikidata failed: ${error.message}`);
    return { status: 'error', data: null, message: error.message };
  }
}


/**
 * Fetch awards received by the exact Wikidata item linked to this IMDb ID.
 * P166 represents awards received; it does not establish nominations.
 */
async function fetchWikidataAwards(imdbId: string) {
  const query = `
    SELECT DISTINCT ?award ?awardLabel ?awardDate WHERE {
      ?item wdt:P345 "${imdbId}".
      ?item p:P166 ?awardStatement.
      ?awardStatement ps:P166 ?award.
      OPTIONAL { ?awardStatement pq:P585 ?awardDate. }
      SERVICE wikibase:label { bd:serviceParam wikibase:language "en". }
    }
    ORDER BY ?awardDate ?awardLabel
    LIMIT 100
  `;
  try {
    const url = new URL('https://query.wikidata.org/sparql');
    url.searchParams.set('query', query);
    url.searchParams.set('format', 'json');
    const result: any = await getJson(url.toString(), {
      Accept: 'application/sparql-results+json',
      'User-Agent': 'EntertainIndia-MovieEnrichment/1.0 (movie metadata integration)',
    });
    const bindings = result?.results?.bindings || [];
    const awards = bindings.map((row: any) => {
      const awardUri = clean(row.award?.value);
      const awardName = clean(row.awardLabel?.value);
      const dateValue = clean(row.awardDate?.value);
      const yearMatch = dateValue?.match(/\d{4}/);
      if (!awardName) return null;
      return {
        title: awardName.slice(0, 255),
        name: awardName.slice(0, 255),
        category: 'Award',
        ...(yearMatch ? { year: Number(yearMatch[0]) } : {}),
        awardStatus: 'Won',
        iconType: 'gold',
        sourceName: 'Wikidata',
        ...(awardUri ? { sourceUrl: awardUri } : {}),
      };
    }).filter(Boolean);
    return { status: awards.length ? 'success' : 'not_found', data: awards };
  } catch (error: any) {
    strapi.log.warn(`[Movie Enrichment] Wikidata awards failed: ${error.message}`);
    return { status: 'error', data: null, message: error.message };
  }
}

export async function enrichMovieByDocumentId(documentId: string) {
  const strapiInstance = strapi as any;
  const movie = await strapiInstance.documents(UID).findOne({ documentId }) as MovieRecord | null;
  if (!movie) throw new Error('Movie document was not found.');

  const imdbId = clean(movie.imdb_id);
  if (!imdbId || !/^tt\d+$/.test(imdbId)) {
    throw new Error('A valid IMDb ID (for example tt0133093) is required. Title-based matching is intentionally disabled to avoid duplicate movies.');
  }

  const [omdb, wikidata, wikidataAwards, tmdb] = await Promise.all([
    fetchOmdb(imdbId),
    fetchWikidata(imdbId),
    fetchWikidataAwards(imdbId),
    fetchTmdb(movie, imdbId),
  ]);

  const data: MovieRecord = {};
  const omdbData: any = omdb.data;
  const wikidataData: any = wikidata.data;
  const tmdbData: any = tmdb.data;

  // Fill missing fields only. Existing editor-verified values are never overwritten.
  if (omdbData) {
    if (!clean(movie.title)) data.title = clean(omdbData.Title);
    if (movie.language !== 'hi' && !clean(movie.description)) data.description = clean(omdbData.Plot);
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
    if (!clean(movie.country) && !data.country && wikidataData.country) data.country = wikidataData.country;
    // Merge Wikidata-reported wins without replacing existing editorial awards.
    // Wikidata P166 means "award received"; nominations are never inferred.
    if (Array.isArray(wikidataAwards.data) && wikidataAwards.data.length) {
      const existingAwards = Array.isArray(movie.award) ? movie.award : [];
      const awardKey = (item: any) =>
        `${String(item.name || item.title || '').trim().toLowerCase()}|${item.year || ''}`;
      const knownKeys = new Set(existingAwards.map(awardKey));
      const newAwards = wikidataAwards.data.filter((item: any) => {
        const key = awardKey(item);
        if (knownKeys.has(key)) return false;
        knownKeys.add(key);
        return true;
      });
      if (newAwards.length) data.award = [...existingAwards, ...newAwards];
    }
    data.wikidata_facts = {
      ...(movie.wikidata_facts || {}),
      ...wikidataData,
      fetched_at: new Date().toISOString(),
    };
  }

  if (tmdbData) {
    if (!clean(movie.tmdb_id) && tmdbData.resolved_tmdb_id) data.tmdb_id = tmdbData.resolved_tmdb_id;
    if (!clean(movie.description) && !data.description && clean(tmdbData.overview)) data.description = clean(tmdbData.overview);
    if (!clean(movie.duration) && !data.duration && tmdbData.runtime) data.duration = `${tmdbData.runtime} min`;
    if (!clean(movie.country) && !data.country && Array.isArray(tmdbData.origin_country)) data.country = tmdbData.origin_country.join(', ');
    if (!clean(movie.trailer_id)) {
      const trailer = tmdbData.videos?.results?.find((video: any) => video.site === 'YouTube' && video.type === 'Trailer');
      if (trailer?.key) data.trailer_id = trailer.key;
    }
    if (!Array.isArray(movie.cast) || movie.cast.length === 0) {
      const cast = Array.isArray(tmdbData.credits?.cast) ? tmdbData.credits.cast : [];
      if (cast.length) data.cast = cast.slice(0, 50).map((person: any) => ({
        actor_name: String(person.name || 'Unknown').slice(0, 200),
        characterName: String(person.character || 'Unknown').slice(0, 200),
      }));
    }
    if (!Array.isArray(movie.crewMembers) || movie.crewMembers.length === 0) {
      const crew = Array.isArray(tmdbData.credits?.crew) ? tmdbData.credits.crew : [];
      const roleMap: Record<string, string> = {
        Director: 'Director',
        Producer: 'Producer',
        Writer: 'Writer',
        'Music Director': 'Music Director',
        Cinematographer: 'Cinematographer',
        Editor: 'Editor',
      };
      const selected = crew
        .map((person: any) => {
          const job = String(person.job || '');
          const role = roleMap[job] || (job === 'Original Music Composer' ? 'Music Director' : null);
          return role ? { name: String(person.name || 'Unknown').slice(0, 200), role } : null;
        })
        .filter(Boolean);
      if (selected.length) data.crewMembers = selected.slice(0, 30);
    }
    if ((!Array.isArray(movie.boxOffice) || movie.boxOffice.length === 0) && (tmdbData.budget || tmdbData.revenue)) {
      data.boxOffice = [{
        ...(tmdbData.budget ? { budget: String(tmdbData.budget) } : {}),
        ...(tmdbData.revenue ? { worldwideCollection: String(tmdbData.revenue) } : {}),
      }];
    }
  }


  // Generate SEO metadata from collected facts; never overwrite editor-authored SEO fields.
  const hasExistingFaqs = Array.isArray(movie.faqs) && movie.faqs.length > 0;
  const needsSeoGeneration = !clean(movie.metadescription) || !hasExistingFaqs;
  const seoContext = {
    title: clean(movie.title) || clean(data.title),
    synopsis: clean(movie.description) || clean(data.description) || clean(omdbData?.Plot) || clean(tmdbData?.overview),
    releaseDate: clean(movie.releaseDate) || clean(data.releaseDate) || clean(omdbData?.Released) || clean(tmdbData?.release_date),
    releaseYear: clean(movie.releaseDate)?.slice(0, 4) || clean(tmdbData?.release_date)?.slice(0, 4),
    genres: Array.isArray(tmdbData?.genres) ? tmdbData.genres.map((item: any) => item?.name).filter(Boolean) : (wikidataData?.genres || null),
    cast: Array.isArray(tmdbData?.credits?.cast) ? tmdbData.credits.cast.slice(0, 8).map((person: any) => person?.name).filter(Boolean) : [],
    directors: Array.isArray(tmdbData?.credits?.crew) ? tmdbData.credits.crew.filter((person: any) => person?.job === 'Director').map((person: any) => person?.name).filter(Boolean) : (wikidataData?.directors || null),
    runtime: clean(movie.duration) || clean(data.duration) || (tmdbData?.runtime ? `${tmdbData.runtime} min` : null),
    country: clean(movie.country) || clean(data.country) || clean(wikidataData?.country),
    language: movie.language === 'hi' ? 'Hindi' : (wikidataData?.original_language || 'English'),
    certification: clean(movie.certification) || clean(data.certification),
    imdbRating: movie.imdb_rating ?? data.imdb_rating ?? null,
    ottAvailability: Array.isArray(movie.where_to_watch)
      ? movie.where_to_watch.map((item: any) => ({ platform: item?.platform, status: item?.watch_status })).filter((item: any) => item.platform)
      : [],
  };
  const seoResult = needsSeoGeneration
    ? await generateMovieSeo(seoContext, movie.language === 'hi' ? 'Hindi' : 'English')
    : { status: 'skipped', data: null, message: 'SEO fields already contain editorial content.' };

  if (seoResult.status === 'success' && seoResult.data) {
    if (!clean(movie.metadescription) && seoResult.data.metaDescription) {
      data.metadescription = seoResult.data.metaDescription;
    }
    if (!hasExistingFaqs && seoResult.data.faqs.length) {
      data.faqs = seoResult.data.faqs;
    }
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
    if (data.award !== undefined) fieldSources.award = 'wikidata';
    if (data.country !== undefined && !fieldSources.country) fieldSources.country = 'wikidata';
  }
  if (tmdbData) {
    ['tmdb_id', 'trailer_id', 'cast', 'crewMembers', 'boxOffice', 'duration', 'description', 'country'].forEach((field) => {
      if (data[field] !== undefined && !fieldSources[field]) fieldSources[field] = 'tmdb';
    });
  }
  if (data.metadescription !== undefined) fieldSources.metadescription = 'gemini_ai';
  if (data.faqs !== undefined) fieldSources.faqs = 'gemini_ai';

  const sourceResults = {
    ...(movie.enrichment_sources || {}),
    imdb_id: imdbId,
    field_sources: { ...((movie.enrichment_sources || {}).field_sources || {}), ...fieldSources },
    omdb: { status: omdb.status, fetched_at: new Date().toISOString(), message: omdb.message || null },
    wikidata: { status: wikidata.status, fetched_at: new Date().toISOString(), message: wikidata.message || null },
    wikidata_awards: { status: wikidataAwards.status, fetched_at: new Date().toISOString(), message: wikidataAwards.message || null },
    tmdb: { status: tmdb.status, fetched_at: new Date().toISOString(), message: tmdb.message || null },
    seo_generation: { status: seoResult.status, fetched_at: new Date().toISOString(), message: seoResult.message || null },
  };
  const successfulSources = [omdb.status, wikidata.status, wikidataAwards.status, tmdb.status].filter((status) => status === 'success').length;
  const status = successfulSources >= 2 ? 'completed' : successfulSources === 1 ? 'partial' : 'failed';

  data.enrichment_sources = sourceResults;
  data.last_enriched_at = new Date().toISOString();
  data.enrichment_status = status;

  await strapiInstance.documents(UID).update({ documentId, data });

  return {
    documentId,
    imdbId,
    status,
    sources: { omdb: omdb.status, wikidata: wikidata.status, wikidata_awards: wikidataAwards.status, tmdb: tmdb.status },
    updatedFields: Object.keys(data).filter((field) => !['enrichment_sources', 'last_enriched_at', 'enrichment_status'].includes(field)),
    note: 'Only empty fields were filled. Existing values and relation fields were left unchanged.',
  };
}
