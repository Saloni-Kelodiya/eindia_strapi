import fs from 'fs';
import os from 'os';
import path from 'path';
import https from 'https';
import axios from 'axios';
import { generateMovieSeo } from './movieSeo';
import { aiAwardsMode, fetchAiAwards, fetchSerpAwardsFallback, fetchWikipediaAwardsFallback } from './movieAwards';

const UID = 'api::movie.movie';
type AnyRecord = Record<string, any>;
const TMDB = 'https://api.themoviedb.org/3';
const MAX_CAST = 50;
const MAX_CREW = 30;
const MAX_REVIEWS = 10;
const IMAGE_CONCURRENCY = Math.max(1, Number(process.env.IMAGE_CONCURRENCY) || 4);
const agent = new https.Agent({ keepAlive: true, family: 4 });

/** Movies this service is writing right now; the lifecycle ignores these updates (no loops). */
export const selfWrites = new Set<string>();
async function writeMovie(documents: any, documentId: string, data: AnyRecord) {
  selfWrites.add(documentId);
  try { await documents.update({ documentId, data }); } finally { selfWrites.delete(documentId); }
}

function clean(value: unknown): string | null {
  if (value === null || value === undefined) return null;
  const s = String(value).trim();
  return !s || s === 'N/A' || s === 'null' ? null : s;
}
function num(value: unknown): number | null {
  if (value === null || value === undefined || value === '' || value === 'N/A') return null;
  const n = Number(String(value).replace(/[, %]/g, ''));
  return Number.isFinite(n) ? n : null;
}
function dateOnly(value: unknown): string | null {
  const s = clean(value);
  return s && /^\d{4}-\d{2}-\d{2}/.test(s) ? s.slice(0, 10) : null;
}
function slug(value: string): string {
  return value.toLowerCase().normalize('NFKD').replace(/[^a-z0-9]+/g, '-').replace(/^-|-$/g, '');
}
function normalize(value: unknown): string {
  return String(value || '').toLowerCase().normalize('NFKD').replace(/[^a-z0-9]/g, '');
}
async function json(url: string, headers: Record<string, string> = {}, timeout = 15000): Promise<any> {
  const endpoint = new URL(url);
  const endpointLabel = `${endpoint.hostname}${endpoint.pathname}`;
  let lastError: any;

  // Retry transient network failures. Do not retry HTTP errors such as 401/404.
  for (let attempt = 1; attempt <= 3; attempt++) {
    try {
      const response = await fetch(url, { headers, signal: AbortSignal.timeout(timeout) });
      if (!response.ok) throw new Error(`HTTP ${response.status} from ${endpoint.hostname}`);
      return await response.json();
    } catch (error: any) {
      lastError = error;
      const cause = error?.cause;
      const isNetworkFailure =
        error?.name === 'TypeError' ||
        Boolean(cause?.code) ||
        /fetch failed|network|socket|timeout/i.test(String(error?.message || ''));

      if (!isNetworkFailure || attempt === 3) {
        const detail = cause?.code
          ? `${cause.code}: ${cause.message || error.message}`
          : (error?.message || 'Unknown request error');
        throw new Error(`Request failed for ${endpointLabel} after ${attempt} attempt(s): ${detail}`);
      }

      const detail = cause?.code || error?.message || 'network error';
      strapi.log.warn(`[Movie Enrichment] Temporary request failure for ${endpointLabel} (attempt ${attempt}/3): ${detail}`);
      await new Promise((resolve) => setTimeout(resolve, 500 * attempt));
    }
  }

  throw lastError;
}
async function tmdbGet(pathname: string, params: Record<string, string> = {}): Promise<any> {
  const key = process.env.TMDB_API_KEY?.trim();
  if (!key) throw new Error('TMDB_API_KEY is not configured.');
  const url = new URL(`${TMDB}${pathname}`);
  url.searchParams.set('api_key', key);
  Object.entries(params).forEach(([k, v]) => url.searchParams.set(k, v));
  return json(url.toString(), {}, 18000);
}
async function uploadTmdbImage(imagePath: string | null, fileName: string, size: string): Promise<number | null> {
  if (!imagePath) return null;
  let temp = '';
  try {
    const response = await axios.get(`https://image.tmdb.org/t/p/${size}${imagePath}`, {
      responseType: 'arraybuffer', timeout: 25000, httpsAgent: agent,
    });
    const buffer = Buffer.from(response.data);
    temp = path.join(os.tmpdir(), `ei-${Date.now()}-${Math.random().toString(36).slice(2)}.jpg`);
    await fs.promises.writeFile(temp, buffer);
    const file = {
      path: temp, filepath: temp, name: `${slug(fileName)}.jpg`,
      originalFilename: `${slug(fileName)}.jpg`, type: 'image/jpeg',
      mimetype: 'image/jpeg', size: buffer.byteLength,
    };
    const uploaded = await (strapi as any).plugin('upload').service('upload').upload({ data: {}, files: file });
    return uploaded?.[0]?.id ?? null;
  } catch (error: any) {
    strapi.log.warn(`[Movie Enrichment] Image upload failed for ${fileName}: ${error.message}`);
    return null;
  } finally {
    if (temp) await fs.promises.unlink(temp).catch(() => {});
  }
}
function limiter(max: number) {
  let active = 0;
  const waiting: Array<() => void> = [];
  return async <T>(fn: () => Promise<T>): Promise<T> => {
    if (active >= max) await new Promise<void>((resolve) => waiting.push(resolve));
    active++;
    try { return await fn(); } finally { active--; waiting.shift()?.(); }
  };
}
async function findOrCreate(uid: string, field: string, value: string): Promise<string | null> {
  const api = (strapi as any).documents(uid);
  const existing = await api.findMany({ filters: { [field]: { $eqi: value } }, limit: 1 });
  if (existing?.[0]?.documentId) return existing[0].documentId;
  try {
    const created = await api.create({ data: { [field]: value }, status: 'published' });
    return created?.documentId ?? null;
  } catch (error: any) {
    strapi.log.warn(`[Movie Enrichment] Could not create ${uid}(${value}): ${error.message}`);
    return null;
  }
}
async function resolveGenreRelations(genres: any[]): Promise<string[]> {
  const ids: string[] = [];
  for (const genre of genres || []) {
    const name = clean(genre?.name);
    if (!name) continue;
    const id = await findOrCreate('api::genre.genre', 'name', name);
    if (id) ids.push(id);
  }
  return [...new Set(ids)];
}
async function resolveLanguageRelations(languages: any[]): Promise<string[]> {
  const ids: string[] = [];
  for (const language of languages || []) {
    const name = clean(language?.english_name || language?.name);
    if (!name) continue;
    const id = await findOrCreate('api::language.language', 'language', name);
    if (id) ids.push(id);
  }
  return [...new Set(ids)];
}
async function resolveSingleRelation(uid: string, field: string, value: string): Promise<string | null> {
  return findOrCreate(uid, field, value);
}
async function findCelebrity(name: string): Promise<string | null> {
  try {
    const result = await (strapi as any).documents('api::celebrities-profile.celebrities-profile')
      .findMany({ filters: { name: { $eqi: name } }, limit: 1 });
    return result?.[0]?.documentId ?? null;
  } catch { return null; }
}

/** Slug must be unique across movies (publish fails otherwise): add the year, then a number. */
async function freeSlug(base: string, year: string | undefined, documentId: string): Promise<string> {
  const taken = async (value: string) => {
    const rows = await (strapi as any).documents(UID).findMany({ filters: { slug: value, documentId: { $ne: documentId } }, fields: ['slug'], limit: 1 });
    return rows.length > 0;
  };
  if (!base || !(await taken(base))) return base;
  const withYear = year ? `${base}-${year}` : base;
  if (year && !(await taken(withYear))) return withYear;
  for (let i = 2; i < 50; i++) if (!(await taken(`${withYear}-${i}`))) return `${withYear}-${i}`;
  return `${withYear}-${documentId.slice(0, 6)}`;
}

async function identifyTmdb(movie: AnyRecord): Promise<{ id: string | null; data: AnyRecord | null; status: string; message?: string }> {
  const existingTmdb = clean(movie.tmdb_id);
  if (existingTmdb) {
    const data = await tmdbGet(`/movie/${encodeURIComponent(existingTmdb)}`, {
      append_to_response: 'credits,videos,release_dates,external_ids',
      language: 'en-US',
    });
    return { id: String(data.id), data, status: 'success' };
  }
  const imdbId = clean(movie.imdb_id);
  if (imdbId && /^tt\d+$/.test(imdbId)) {
    const found = await tmdbGet(`/find/${encodeURIComponent(imdbId)}`, { external_source: 'imdb_id' });
    const candidate = found?.movie_results?.[0];
    if (candidate?.id) {
      const data = await tmdbGet(`/movie/${candidate.id}`, {
        append_to_response: 'credits,videos,release_dates,external_ids', language: 'en-US',
      });
      return { id: String(candidate.id), data, status: 'success' };
    }
  }
  const title = clean(movie.title);
  if (!title) return { id: null, data: null, status: 'insufficient_data', message: 'Movie title is missing.' };
  const year = clean(movie.releaseDate)?.slice(0, 4) || undefined;
  const search = await tmdbGet('/search/movie', { query: title, ...(year ? { year } : {}), include_adult: 'true' });
  const candidates = (search?.results || []).filter((item: any) =>
    normalize(item.title) === normalize(title) || normalize(item.original_title) === normalize(title)
  );
  const yearMatches = year ? candidates.filter((item: any) => String(item.release_date || '').startsWith(year)) : candidates;
  const eligible = yearMatches.length ? yearMatches : (!year ? candidates : []);
  if (eligible.length !== 1) {
    return {
      id: null, data: null, status: eligible.length ? 'ambiguous' : 'not_found',
      message: eligible.length
        ? `Found ${eligible.length} exact-title matches. Add IMDb/TMDB ID or refine title/year; no record was guessed.`
        : 'No unique exact title/year match was found on TMDB.',
    };
  }
  const data = await tmdbGet(`/movie/${eligible[0].id}`, {
    append_to_response: 'credits,videos,release_dates,external_ids', language: 'en-US',
  });
  return { id: String(data.id), data, status: 'success' };
}

async function fetchOmdb(imdbId: string | null): Promise<any> {
  const key = process.env.OMDB_API_KEY?.trim();
  if (!key) return { status: 'not_configured', data: null };
  if (!imdbId) return { status: 'skipped_no_imdb_id', data: null };
  try {
    const url = new URL('https://www.omdbapi.com/');
    url.searchParams.set('i', imdbId); url.searchParams.set('plot', 'full'); url.searchParams.set('apikey', key);
    const data = await json(url.toString());
    return data?.Response === 'True' ? { status: 'success', data } : { status: 'not_found', data: null, message: data?.Error };
  } catch (e: any) { return { status: 'error', data: null, message: e.message }; }
}
async function fetchWikidataAwards(imdbId: string | null, movieTitle: string): Promise<any> {
  if (!imdbId) return { status: 'skipped_no_imdb_id', data: [] };
  const query = `SELECT DISTINCT ?award ?awardLabel ?awardDate WHERE { ?item wdt:P345 "${imdbId}". ?item p:P166 ?s. ?s ps:P166 ?award. OPTIONAL { ?s pq:P585 ?awardDate. } SERVICE wikibase:label { bd:serviceParam wikibase:language "en". } } ORDER BY ?awardDate LIMIT 100`;
  try {
    const url = new URL('https://query.wikidata.org/sparql');
    url.searchParams.set('query', query); url.searchParams.set('format', 'json');
    const result = await json(url.toString(), { Accept: 'application/sparql-results+json', 'User-Agent': 'EntertainIndia-MovieEnrichment/1.0' });
    const awards = (result?.results?.bindings || []).map((row: any) => {
      const title = clean(row.awardLabel?.value);
      if (!title) return null;
      const year = clean(row.awardDate?.value)?.match(/\d{4}/)?.[0];
      return { title, name: movieTitle, category: 'Award', ...(year ? { year: Number(year) } : {}), awardStatus: 'Won', iconType: 'gold', sourceName: 'Wikidata', ...(clean(row.award?.value) ? { sourceUrl: clean(row.award.value) } : {}) };
    }).filter(Boolean);
    return { status: awards.length ? 'success' : 'not_found', data: awards };
  } catch (e: any) { return { status: 'error', data: [], message: e.message }; }
}

function certificationFor(details: AnyRecord, countryCode: string): string | null {
  const releases = details.release_dates?.results || [];
  const country = releases.find((x: any) => x.iso_3166_1 === countryCode) || releases.find((x: any) => x.iso_3166_1 === 'US');
  const release = country?.release_dates?.find((x: any) => clean(x.certification));
  return clean(release?.certification);
}
function mapCrewRole(job: string): string | null {
  const value = job.toLowerCase();
  if (value === 'director') return 'Director';
  if (value.includes('producer')) return 'Producer';
  if (['writer', 'screenplay', 'story', 'author'].includes(value)) return 'Writer';
  if (['original music composer', 'composer', 'music'].includes(value)) return 'Music Director';
  if (['director of photography', 'cinematography', 'cinematographer'].includes(value)) return 'Cinematographer';
  if (value === 'editor' || value === 'film editor') return 'Editor';
  return null;
}
function mergeUnique(existing: any[], incoming: any[], keyFn: (x: any) => string): any[] {
  const map = new Map<string, any>();
  [...existing, ...incoming].forEach((item) => { const key = keyFn(item); if (key) map.set(key, item); });
  return [...map.values()];
}

/** Runs the AI awards step (OpenAI first, Gemini backup) when the mode allows it. */
async function maybeAiAwards(
  wikipediaRows: number,
  movie: Parameters<typeof fetchAiAwards>[0],
): Promise<{ status: string; data: any[]; message?: string }> {
  const mode = aiAwardsMode();
  if (mode === 'off') return { status: 'disabled', data: [], message: 'MOVIE_AWARDS_AI=off' };
  if (mode === 'fallback' && wikipediaRows > 0) {
    return { status: 'skipped', data: [], message: 'Wikipedia table already returned awards.' };
  }
  return fetchAiAwards(movie);
}

/**
 * Awards are independent of TMDB. If TMDB is unavailable, still try the
 * IMDb-linked Wikidata records and the dedicated Wikipedia accolades table.
 */
async function enrichAwardsWithoutTmdb(
  documents: any,
  movie: AnyRecord,
  documentId: string,
  tmdbStatus: string,
  tmdbMessage?: string,
) {
  const movieTitle = clean(movie.title) || 'Unknown movie';
  const [wikidataAwards, wikipediaAwards] = await Promise.all([
    fetchWikidataAwards(clean(movie.imdb_id), movieTitle),
    fetchWikipediaAwardsFallback({ title: clean(movie.title), releaseDate: clean(movie.releaseDate) }),
  ]);
  const aiAwards = await maybeAiAwards(wikipediaAwards.data?.length || 0, {
    title: clean(movie.title),
    releaseDate: clean(movie.releaseDate),
    imdbId: clean(movie.imdb_id),
    language: movie.language === 'hi' ? 'Hindi' : 'English',
  });

  const existing = Array.isArray(movie.award) ? movie.award : [];
  const incoming = [...(wikidataAwards.data || []), ...(wikipediaAwards.data || []), ...(aiAwards.data || [])];
  const merged = mergeUnique(existing, incoming, (award) =>
    `${normalize(award.title)}|${normalize(award.category)}|${award.year || ''}|${normalize(award.awardStatus)}|${normalize(award.name)}`,
  );
  const awardChanged = merged.length > existing.length;
  const fieldSources = { ...((movie.enrichment_sources || {}).field_sources || {}) };
  if (awardChanged) {
    fieldSources.award = [
      wikidataAwards.data?.length ? 'wikidata_p166' : '',
      wikipediaAwards.data?.length ? 'wikipedia_table' : '',
      (aiAwards.data?.length ? (aiAwards.data[0]?.sourceName === 'OpenAI' ? 'openai' : 'gemini_ai') : ''),
    ].filter(Boolean).join('+');
  }

  const diagnostics = {
    ...(movie.enrichment_sources || {}),
    field_sources: fieldSources,
    tmdb: { status: tmdbStatus, fetched_at: new Date().toISOString(), message: tmdbMessage || null },
    wikidata_awards: {
      status: wikidataAwards.status, fetched_at: new Date().toISOString(),
      message: wikidataAwards.message || null,
    },
    wikipedia_awards: {
      status: wikipediaAwards.status, fetched_at: new Date().toISOString(),
      page_title: wikipediaAwards.pageTitle || null,
      source_url: wikipediaAwards.sourceUrl || null,
      records: wikipediaAwards.data?.length || 0,
      message: wikipediaAwards.message || null,
    },
    ai_awards: {
      status: aiAwards.status, fetched_at: new Date().toISOString(),
      records: aiAwards.data?.length || 0,
      message: aiAwards.message || null,
    },
  };

  await writeMovie(documents, documentId,
    { ...(awardChanged ? { award: merged } : {}), enrichment_sources: diagnostics, last_enriched_at: new Date().toISOString(), enrichment_status: 'partial' });

  return {
    documentId,
    status: 'partial',
    sources: { tmdb: tmdbStatus, wikidataAwards: wikidataAwards.status, wikipediaAwards: wikipediaAwards.status, aiAwards: aiAwards.status },
    updatedFields: awardChanged ? ['award'] : [],
    message: tmdbMessage || 'TMDB details were unavailable; independent awards sources were checked.',
  };
}

export async function enrichMovieByDocumentId(documentId: string) {
  const documents = (strapi as any).documents(UID);
  const movie = await documents.findOne({
    documentId,
    populate: ['poster', 'backdrop', 'genres', 'languages', 'release_year', 'age_rating', 'cast', 'crewMembers', 'boxOffice', 'movie_review', 'award', 'where_to_watch'],
  }) as AnyRecord | null;
  if (!movie) throw new Error('Movie document was not found.');

  let tmdb: { id: string | null; data: AnyRecord | null; status: string; message?: string };
  try {
    tmdb = await identifyTmdb(movie);
  } catch (error: any) {
    const message = error?.message || 'Unknown TMDB identification error.';
    strapi.log.error(`[Movie Enrichment] TMDB identification failed for ${documentId}: ${message}`);
    return enrichAwardsWithoutTmdb(documents, movie, documentId, 'error', message);
  }

  if (!tmdb.data || !tmdb.id) {
    return enrichAwardsWithoutTmdb(documents, movie, documentId, tmdb.status, tmdb.message);
  }

  const details = tmdb.data;
  const localizedDetails = movie.language === 'hi'
    ? await tmdbGet(`/movie/${tmdb.id}`, { language: 'hi-IN' }).catch(() => null)
    : null;
  const imdbId = clean(movie.imdb_id) || clean(details.external_ids?.imdb_id);
  const [omdb, wikidataAwards, reviews, providers] = await Promise.all([
    fetchOmdb(imdbId),
    fetchWikidataAwards(imdbId, clean(movie.title) || clean(details.title) || 'Unknown movie'),
    tmdbGet(`/movie/${tmdb.id}/reviews`, { page: '1', language: 'en-US' }).catch((e) => ({ results: [], error: e.message })),
    tmdbGet(`/movie/${tmdb.id}/watch/providers`).catch((e) => ({ results: {}, error: e.message })),
  ]);
  // Awards: collect Wikidata + deterministic Wikipedia-table records and merge/dedupe verified rows.
  // Existing editorial rows are preserved; all configured external sources are checked.
  const awardMovie = { title: clean(movie.title) || clean(details.title), releaseDate: clean(movie.releaseDate) || clean(details.release_date) };
  const [serpAwards, wikipediaAwards] = await Promise.all([
    fetchSerpAwardsFallback(awardMovie),
    fetchWikipediaAwardsFallback(awardMovie),
  ]);
  const aiAwards = await maybeAiAwards(wikipediaAwards.data?.length || 0, {
    ...awardMovie,
    imdbId,
    directors: (details.credits?.crew || []).filter((p: any) => p.job === 'Director').map((p: any) => p.name),
    cast: (details.credits?.cast || []).slice(0, 6).map((p: any) => p.name),
    language: movie.language === 'hi' ? 'Hindi' : 'English',
  });
  const omdbData = omdb.data || {};
  const data: AnyRecord = {};
  const sources: Record<string, string> = {};
  const fill = (field: string, value: any, source: string) => {
    const current = movie[field];
    const empty = current === null || current === undefined || current === '' || (Array.isArray(current) && current.length === 0);
    if (empty && value !== undefined && value !== null && value !== '') { data[field] = value; sources[field] = source; }
  };

  fill('tmdb_id', tmdb.id, 'tmdb');
  fill('imdb_id', imdbId, 'tmdb_external_ids');
  fill('title', clean(details.title) || clean(details.original_title), 'tmdb');
  if (!clean(movie.slug)) fill('slug', await freeSlug(slug(clean(details.title) || clean(details.original_title) || movie.title), clean(details.release_date)?.slice(0, 4), documentId), 'tmdb');
  fill('releaseDate', dateOnly(details.release_date) || dateOnly(omdbData.Released), 'tmdb/omdb');
  fill('duration', details.runtime ? `${details.runtime} min` : clean(omdbData.Runtime), 'tmdb/omdb');
  fill('country', (details.production_countries || []).map((x: any) => x.name).filter(Boolean).join(', ') || clean(omdbData.Country), 'tmdb/omdb');
  fill('certification', certificationFor(details, 'US') || clean(omdbData.Rated), 'tmdb/omdb');
  const trailer = details.videos?.results?.find((v: any) => v.site === 'YouTube' && v.type === 'Trailer' && v.official !== false)
    || details.videos?.results?.find((v: any) => v.site === 'YouTube' && v.type === 'Trailer');
  fill('trailer_id', trailer?.key, 'tmdb');

  // Ratings from OMDb are actual provider ratings, not synthetic editorial scores.
  fill('imdb_rating', num(omdbData.imdbRating), 'omdb');
  fill('imdb_votes', num(omdbData.imdbVotes), 'omdb');
  fill('metascore', num(omdbData.Metascore), 'omdb');
  const rt = (omdbData.Ratings || []).find((x: any) => x.Source === 'Rotten Tomatoes');
  fill('rotten_tomatoes_rating', clean(rt?.Value), 'omdb');

  // Images are uploaded into Strapi Media Library using the legacy uploader behaviour.
  if (!movie.poster && details.poster_path) {
    const id = await uploadTmdbImage(details.poster_path, `${slug(details.title)}-poster`, 'w780');
    if (id) { data.poster = id; sources.poster = 'tmdb_image_upload'; }
  }
  if (!movie.backdrop && details.backdrop_path) {
    const id = await uploadTmdbImage(details.backdrop_path, `${slug(details.title)}-backdrop`, 'w1280');
    if (id) { data.backdrop = id; sources.backdrop = 'tmdb_image_upload'; }
  }

  // Cast: preserve current editorial list and append unique TMDB people; attach an existing celebrity profile when found.
  const castExisting = Array.isArray(movie.cast) ? movie.cast : [];
  const castIncoming = (details.credits?.cast || []).slice(0, MAX_CAST).map((p: any) => ({
    actor_name: clean(p.name) || 'Unknown',
    characterName: clean(p.character) || 'Unknown',
  }));
  if (!castExisting.length && castIncoming.length) {
    const cast: AnyRecord[] = castIncoming;
    const imageLimit = limiter(IMAGE_CONCURRENCY);
    await Promise.all((details.credits?.cast || []).slice(0, Math.min(MAX_CAST, 10)).map(async (p: any, i: number) => {
      if (!p.profile_path) return;
      const id = await imageLimit(() => uploadTmdbImage(p.profile_path, `cast-${slug(p.name || String(i))}`, 'w185'));
      if (id) cast[i].photo = id;
    }));
    for (let i = 0; i < cast.length; i++) {
      const profileId = await findCelebrity(cast[i].actor_name);
      if (profileId) cast[i].celebrities_profile = { connect: [profileId] };
    }
    data.cast = cast; sources.cast = 'tmdb_credits';
  }

  // Crew: only roles supported by the current component enum are saved.
  if (!Array.isArray(movie.crewMembers) || movie.crewMembers.length === 0) {
    const crewRaw = (details.credits?.crew || []).filter((p: any) => mapCrewRole(p.job)).slice(0, MAX_CREW);
    const crew: AnyRecord[] = crewRaw.map((p: any) => ({ name: clean(p.name) || 'Unknown', role: mapCrewRole(p.job) }));
    const imageLimit = limiter(IMAGE_CONCURRENCY);
    await Promise.all(crewRaw.map(async (p: any, i: number) => {
      if (!p.profile_path) return;
      const id = await imageLimit(() => uploadTmdbImage(p.profile_path, `crew-${slug(p.name || String(i))}`, 'w185'));
      if (id) crew[i].photo = [id];
    }));
    if (crew.length) { data.crewMembers = crew; sources.crewMembers = 'tmdb_credits'; }
  }

  // Genres/languages and lookup relations are created only when absent; no duplicate taxonomy rows.
  if (!movie.genres?.length && details.genres?.length) {
    const ids = await resolveGenreRelations(details.genres);
    if (ids.length) { data.genres = { connect: ids }; sources.genres = 'tmdb'; }
  }
  if (!movie.languages?.length && details.spoken_languages?.length) {
    const ids = await resolveLanguageRelations(details.spoken_languages);
    if (ids.length) { data.languages = { connect: ids }; sources.languages = 'tmdb'; }
  }
  const year = clean(details.release_date)?.slice(0, 4);
  if (!movie.release_year && year) {
    const id = await resolveSingleRelation('api::release-year.release-year', 'title', year);
    if (id) { data.release_year = { connect: [id] }; sources.release_year = 'tmdb'; }
  }
  const certification = certificationFor(details, 'IN') || certificationFor(details, 'US') || clean(omdbData.Rated);
  if (!movie.age_rating && certification) {
    const id = await resolveSingleRelation('api::age-rating.age-rating', 'title', certification);
    if (id) { data.age_rating = { connect: [id] }; sources.age_rating = 'tmdb_release_dates/omdb'; }
  }

  // OTT availability from TMDB watch-provider feed. Provider names are matched to the
  // existing Strapi component enum; unsupported names are skipped instead of forcing invalid values.
  const watchRegion = providers?.results?.IN;
  if ((!movie.where_to_watch || movie.where_to_watch.length === 0) && watchRegion) {
    const allowedPlatforms = new Set([
      'Theaters', 'Netflix', 'Amazon Prime', 'JioHotstar', 'Zee5', 'SonyLiv', 'YouTube',
      'Amazon Prime Video', 'Disney+', 'Max', 'Hulu', 'Apple TV+', 'Paramount+', 'Peacock',
      'MX Player', 'Crunchyroll', 'BBC iPlayer', 'Tubi', 'Pluto TV', 'Discovery+', 'Viki',
      'Rakuten TV', 'The Roku Channel', 'Freevee', 'ITVX', 'MUBI', 'Aha', 'Hoichoi',
      'Sun NXT', 'Lionsgate Play', 'ALTBalaji', 'Eros Now', 'ShemarooMe', 'ManoramaMAX',
      'Chaupal', 'Stage', 'Ullu'
    ]);
    const platformAliases: Record<string, string> = {
      'amazon prime video': 'Amazon Prime Video',
      'amazon video': 'Amazon Prime Video',
      'prime video': 'Amazon Prime Video',
      'jiohotstar': 'JioHotstar',
      'hotstar': 'JioHotstar',
      'zee5': 'Zee5',
      'sonyliv': 'SonyLiv',
      'mx player': 'MX Player',
      'aha': 'Aha',
      'hoichoi': 'Hoichoi',
      'sun nxt': 'Sun NXT',
      'lionsgate play': 'Lionsgate Play',
    };
    const rows: AnyRecord[] = [];
    const groups = [
      ...(watchRegion.flatrate || []).map((p: any) => ({ p, status: 'subscription' })),
      ...(watchRegion.free || []).map((p: any) => ({ p, status: 'free' })),
      ...(watchRegion.rent || []).map((p: any) => ({ p, status: 'rent' })),
      ...(watchRegion.buy || []).map((p: any) => ({ p, status: 'rent' })),
    ];
    for (const { p, status } of groups) {
      const rawName = clean(p.provider_name) || '';
      const platform = platformAliases[rawName.toLowerCase()] || rawName;
      if (allowedPlatforms.has(platform) && !rows.some((x) => x.platform === platform)) {
        rows.push({ platform, watch_status: status, ...(clean(watchRegion.link) ? { url: watchRegion.link } : {}) });
      }
    }
    if (rows.length) { data.where_to_watch = rows; sources.where_to_watch = 'tmdb_watch_providers'; }
  }

  // Box office values are only filled when reported by a source; no fabricated verdict.
  const boxOfficeExisting = Array.isArray(movie.boxOffice) ? movie.boxOffice : [];
  if (!boxOfficeExisting.length) {
    const box: AnyRecord = {};
    if (num(details.budget)) box.budget = String(details.budget);
    if (num(details.revenue)) box.worldwideCollection = String(details.revenue);
    if (clean(omdbData.BoxOffice)) box.domestic = clean(omdbData.BoxOffice);
    if (Object.keys(box).length) { data.boxOffice = [box]; sources.boxOffice = 'tmdb/omdb'; }
  }

  // TMDB user-submitted reviews are kept clearly as source reviews, not presented as staff/editorial reviews.
  if (!movie.movie_review?.length && Array.isArray(reviews?.results) && reviews.results.length) {
    data.movie_review = reviews.results.filter((r: any) => clean(r.content)).slice(0, MAX_REVIEWS).map((r: any) => ({
      username: (clean(r.author_details?.username) || clean(r.author) || 'TMDB User').slice(0, 255),
      comment: String(r.content).slice(0, 2000),
      ...(num(r.author_details?.rating) !== null ? { rating: num(r.author_details.rating) } : {}),
    }));
    if (data.movie_review.length) sources.movie_review = 'tmdb_user_reviews';
  }

  // Merge verified Wikidata and deterministic Wikipedia-table records. Existing editorial awards are preserved.
  const awardRows = [...(wikidataAwards.data || []), ...(serpAwards.data || []), ...(wikipediaAwards.data || []), ...(aiAwards.data || [])];
  if (awardRows.length) {
    const existing = Array.isArray(movie.award) ? movie.award : [];
    const merged = mergeUnique(existing, awardRows, (a) => `${normalize(a.title)}|${normalize(a.category)}|${a.year || ''}|${normalize(a.awardStatus)}|${normalize(a.name)}`);
    if (merged.length > existing.length) {
      data.award = merged;
      sources.award = [wikidataAwards.data?.length ? 'wikidata_p166' : '', serpAwards.data?.length ? 'serpapi_gemini' : '', wikipediaAwards.data?.length ? 'wikipedia_table' : '', (aiAwards.data?.length ? (aiAwards.data[0]?.sourceName === 'OpenAI' ? 'openai' : 'gemini_ai') : '')].filter(Boolean).join('+');
    }
  }

  // Gemini description + SEO: generated only from verified source facts gathered above.
  const previousDescriptionSource = (movie.enrichment_sources || {}).field_sources?.description;
  const descriptionIsAutoGenerated = !clean(movie.description) || ['tmdb', 'tmdb/omdb', 'tmdb_hi', 'gemini_ai'].includes(previousDescriptionSource);
  const seoContext = {
    title: clean(movie.title) || clean(details.title),
    synopsis: clean(movie.description) || clean(details.overview) || clean(omdbData.Plot),
    releaseDate: clean(movie.releaseDate) || clean(details.release_date),
    releaseYear: year,
    genres: (details.genres || []).map((g: any) => g.name),
    cast: (details.credits?.cast || []).slice(0, 8).map((p: any) => p.name),
    directors: (details.credits?.crew || []).filter((p: any) => p.job === 'Director').map((p: any) => p.name),
    runtime: details.runtime ? `${details.runtime} min` : clean(omdbData.Runtime),
    country: (details.production_countries || []).map((x: any) => x.name),
    language: (details.spoken_languages || []).map((x: any) => x.english_name || x.name),
    certification,
    imdbRating: num(omdbData.imdbRating),
  };
  if (descriptionIsAutoGenerated || !clean(movie.metadescription) || !movie.faqs?.length) {
    const seo = await generateMovieSeo(seoContext, movie.language === 'hi' ? 'Hindi' : 'English');
    if (seo.status === 'success' && seo.data) {
      if (descriptionIsAutoGenerated && seo.data.descriptionMarkdown) {
        data.description = seo.data.descriptionMarkdown;
        sources.description = 'gemini_ai';
      }
      fill('metadescription', seo.data.metaDescription, 'gemini_ai');
      if (!movie.faqs?.length && seo.data.faqs?.length) { data.faqs = seo.data.faqs; sources.faqs = 'gemini_ai'; }
    }
  }

  const fieldSources = { ...((movie.enrichment_sources || {}).field_sources || {}), ...sources };
  const providerResults = {
    ...(movie.enrichment_sources || {}),
    field_sources: fieldSources,
    tmdb: { status: 'success', tmdb_id: tmdb.id, fetched_at: new Date().toISOString() },
    omdb: { status: omdb.status, fetched_at: new Date().toISOString(), message: omdb.message || null },
    wikidata_awards: { status: wikidataAwards.status, fetched_at: new Date().toISOString(), message: wikidataAwards.message || null },
    serpapi_awards: { status: serpAwards.status, fetched_at: new Date().toISOString(), records: serpAwards.data?.length || 0, message: serpAwards.message || null },
    wikipedia_awards: { status: wikipediaAwards.status, fetched_at: new Date().toISOString(), page_title: wikipediaAwards.pageTitle || null, source_url: wikipediaAwards.sourceUrl || null, records: wikipediaAwards.data?.length || 0, message: wikipediaAwards.message || null },
    ai_awards: { status: aiAwards.status, fetched_at: new Date().toISOString(), records: aiAwards.data?.length || 0, message: aiAwards.message || null },
    tmdb_reviews: { status: reviews?.error ? 'error' : (reviews?.results?.length ? 'success' : 'not_found'), fetched_at: new Date().toISOString() },
    tmdb_watch_providers: { status: providers?.error ? 'error' : 'fetched', fetched_at: new Date().toISOString() },
  };
  data.enrichment_sources = providerResults;
  data.last_enriched_at = new Date().toISOString();
  // TMDB matched = completed. (Counting newly filled fields made every re-run "partial".)
  data.enrichment_status = 'completed';

  await writeMovie(documents, documentId, data);
  return {
    documentId, status: data.enrichment_status, tmdbId: tmdb.id, imdbId,
    updatedFields: Object.keys(data).filter((k) => !['enrichment_sources', 'last_enriched_at', 'enrichment_status'].includes(k)),
    unavailableFields: ['rating relation', 'OTT availability', 'Wikidata ID'].filter((field) => !sources[field]),
    note: 'Only empty fields were filled. Existing editorial values were preserved.',
  };
}

export default { enrichMovieByDocumentId };
