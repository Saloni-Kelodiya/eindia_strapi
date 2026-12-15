import axios from 'axios';
import https from 'https';
import fs from 'fs';
import path from 'path';
import os from 'os';

console.log("🌟 TMDB Lifecycle (web series + web shows): ID SYNC | IMAGES | REVIEWS | AWARDS");

// ==========================================
// 🔑 CONFIGURATION & TYPES
// ==========================================
type MediaType = 'movie' | 'tv';

interface LifecycleEvent { 
  params: { data: Record<string, any>; where?: Record<string, any> }; 
  state: Record<string, any>; 
  result: Record<string, any>; 
  model: { uid: string }; 
}

const TMDB_API_KEY = process.env.TMDB_API_KEY ? process.env.TMDB_API_KEY.trim() : null;
const GEMINI_API_KEY = process.env.GEMINI_API_KEY ? process.env.GEMINI_API_KEY.trim() : null;
// Models order mein try honge: pehla fail ho to agla. .env mein GEMINI_MODELS="a,b,c" se badal sakte ho
const GEMINI_MODELS = (process.env.GEMINI_MODELS || 'gemini-3.8-flash,gemini-3.5-flash')
  .split(',').map((m) => m.trim()).filter(Boolean);

const TMDB_BASE_URL = 'https://api.themoviedb.org/3';
const TMDB_ALT_BASE_URL = 'https://api.tmdb.org/3'; // main host block/slow ho to alternate host
const CELEBRITY_UID = 'api::celebrities-profile.celebrities-profile';

const TOP_CAST_LIMIT = 100; 
const TOP_CREW_LIMIT = 50;  
const MAX_CAST_IMAGES = 15;   // har season ke top 15 cast ki image
const MAX_CREW_IMAGES = 5;    // har season ke top 5 crew ki image
const MAX_EPISODE_IMAGES_PER_SEASON = 15; 
const CELEBRITY_LOOKUP_CHUNK = 100;

const MAX_REVIEWS = 10;           // TMDB se max kitne reviews lene hain
const MAX_REVIEW_LENGTH = 2000;   // ek review ka max length (characters)
// TMDB mein reviews sirf POORI SERIES ke hote hain (season-wise nahi). Ye kahan daalne hain:
//   'all'   = har season ke season_reviews mein
//   'first' = sirf season 1 mein
//   'last'  = sirf latest season mein
const SEASON_REVIEWS_MODE: 'all' | 'first' | 'last' = 'all';
// Awards: agar top-level awards field na ho aur sirf season ke andar ho (web series), to kis season mein daalne hain
const SEASON_AWARDS_MODE: 'all' | 'first' | 'last' = 'last';

// LIVE/PRODUCTION: images upload + Gemini jaisa bhaari kaam background mein chalta hai, taaki admin ki save request
// 60s+ na atke (nginx/Cloudflare timeout ho jaata hai). Local par blocking chahiye to .env: TMDB_SYNC_BACKGROUND=false
const RUN_IN_BACKGROUND = process.env.TMDB_SYNC_BACKGROUND !== 'false';
const IMAGE_CONCURRENCY = Number(process.env.IMAGE_CONCURRENCY) || 5; // ek saath kitni images upload hon (server weak ho to kam karo)

console.log(`🔑 TMDB_API_KEY: ${TMDB_API_KEY ? 'set' : '❌ MISSING'} | GEMINI_API_KEY: ${GEMINI_API_KEY ? 'set' : 'missing (awards/translation off)'} | background sync: ${RUN_IN_BACKGROUND}`);

const tmdbApi = axios.create({
  timeout: 15000,
  headers: {
    'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/120.0.0.0 Safari/537.36',
    'Accept': 'application/json'
  },
  httpsAgent: new https.Agent({ keepAlive: true, family: 4 })
});

// ==========================================
// 🛠️ HELPER FUNCTIONS
// ==========================================
// Lightweight startup connectivity check using Node's built-in fetch.
// This avoids Axios' short 10s timeout causing false ECONNABORTED warnings.
if (TMDB_API_KEY) {
  void fetch(`${TMDB_BASE_URL}/configuration?api_key=${TMDB_API_KEY}`, {
    signal: AbortSignal.timeout(20000),
    headers: { Accept: 'application/json' },
  })
    .then((response) => {
      if (!response.ok) throw new Error(`TMDB HTTP ${response.status}`);
      console.log('✅ TMDB API reachable');
    })
    .catch((e: any) => console.error(`❌ TMDB connectivity check failed (${e.code || e.message})`));
}

const hideKey = (u: string) => u.replace(/api_key=[^&]+/, 'api_key=***');

/** TMDB GET: main host + alternate host (api.tmdb.org), retry. Fail par error log karke null deta hai (silent nahi). */
async function tmdbGetWithRetry(url: string, retries = 2): Promise<any> {
  const urls = [url, url.replace(TMDB_BASE_URL, TMDB_ALT_BASE_URL)];
  let lastErr: any = null;
  for (let round = 0; round < retries; round++) {
    let allTimeouts = true;
    for (const u of urls) {
      try {
        const res = await tmdbApi.get(u);
        return res.data;
      } catch (err: any) {
        lastErr = err;
        const status = err.response?.status;
        if (status && status < 500 && status !== 429) {
          console.error(`❌ TMDB HTTP ${status} -> ${hideKey(u)}`);
          return null; // 401/404 jaise errors mein retry ka fayda nahi
        }
        if (!['ECONNABORTED', 'ETIMEDOUT'].includes(err.code || '')) allTimeouts = false;
      }
    }
    if (allTimeouts) break; // dono host timeout = network block/slow, dobara try karne se time hi barbaad hoga
    await new Promise((r) => setTimeout(r, 1500));
  }
  console.error(`❌ TMDB unreachable (${lastErr?.code || lastErr?.message}) -> ${hideKey(url)}`);
  return null;
}

async function uploadTMDBImageOnce(imagePath: string, fileName: string): Promise<any> {
  if (!imagePath) return null;
  let tmpPath = '';
  try {
    const imageUrl = 'https://image.tmdb.org/t/p/w500' + imagePath; 
    const response = await axios.get(imageUrl, { 
      responseType: 'arraybuffer', timeout: 25000,
      headers: { 'User-Agent': 'Mozilla/5.0' },
      httpsAgent: new https.Agent({ keepAlive: true, family: 4 }) 
    });
    
    const buffer = Buffer.from(response.data);
    tmpPath = path.join(os.tmpdir(), `${fileName}-${Date.now()}-${Math.floor(Math.random()*1000)}.jpg`);
    await fs.promises.writeFile(tmpPath, buffer);

    const file = {
      path: tmpPath, filepath: tmpPath, name: `${fileName}.jpg`,               
      originalFilename: `${fileName}.jpg`, type: 'image/jpeg', mimetype: 'image/jpeg',                
      size: buffer.byteLength,
    };

    const uploadService = strapi.plugin('upload').service('upload');
    const uploadedFiles = await uploadService.upload({ data: {}, files: file });
    
    if (uploadedFiles && uploadedFiles.length > 0) {
        return uploadedFiles[0].id; 
    }
    return null;
  } catch (error: any) {
    console.error(`❌ Image Upload Failed for [${fileName}]:`, error.message);
    return null;
  } finally {
    if (tmpPath && fs.existsSync(tmpPath)) await fs.promises.unlink(tmpPath).catch(() => {});
  }
}

/** Image upload with retries: network hiccup ya TMDB image server slow ho to bhi image nahi chhootegi. */
async function uploadTMDBImageToStrapi(imagePath: string, fileName: string, attempts = 3): Promise<any> {
  if (!imagePath) return null;
  for (let attempt = 1; attempt <= attempts; attempt++) {
    const id = await uploadTMDBImageOnce(imagePath, fileName);
    if (id) return id;
    if (attempt < attempts) await new Promise((r) => setTimeout(r, 1500 * attempt));
  }
  console.error(`❌ Image ${attempts} attempt ke baad bhi fail: ${fileName}`);
  return null;
}

// 🔎 Component schema se media field ka naam + multiple flag nikalta hai.
// Path na mile (ya component mein media field na ho) to null deta hai.
// Example: resolveMediaField(uid, [SEASONS, 'cast']) -> { field: 'image', multiple: false }
function resolveMediaField(
  rootUid: string,
  pathToComponent: string[]
): { field: string; multiple: boolean } | null {
  const label = pathToComponent.join('.');
  try {
    let model: any = (strapi as any).getModel(rootUid);
    for (const attrName of pathToComponent) {
      const compUid = model?.attributes?.[attrName]?.component;
      if (!compUid) {
        console.log(`ℹ️ [${label}] schema mein nahi hai ("${attrName}" component nahi mila) -> skip`);
        return null;
      }
      model = (strapi as any).getModel(compUid);
    }

    const mediaAttrs = Object.entries(model?.attributes ?? {}).filter(([, a]: any) => a?.type === 'media');
    if (mediaAttrs.length === 0) {
      console.warn(`⚠️ [${label}] component mein koi media field nahi hai -> images skip`);
      return null;
    }

    const preferred =
      mediaAttrs.find(([name]) => /image|photo|pic|avatar|profile|poster|still|thumb/i.test(name)) ?? mediaAttrs[0];

    const result = { field: preferred[0], multiple: !!(preferred[1] as any).multiple };
    console.log(`🧩 Media field [${label}] -> "${result.field}" (multiple: ${result.multiple})`);
    return result;
  } catch (e: any) {
    console.warn(`⚠️ Media field detect fail [${label}]: ${e.message}`);
    return null;
  }
}

// 🤖 Gemini call: models ko order mein try karta hai, jo pehla chale uska JSON return karta hai
async function callGemini(prompt: string): Promise<any | null> {
  if (!GEMINI_API_KEY) return null;
  for (const model of GEMINI_MODELS) {
    try {
      const url = `https://generativelanguage.googleapis.com/v1beta/models/${model}:generateContent`;
      const res = await axios.post(
        url,
        { contents: [{ parts: [{ text: prompt }] }], generationConfig: { responseMimeType: 'application/json' } },
        { headers: { 'Content-Type': 'application/json', 'x-goog-api-key': GEMINI_API_KEY }, timeout: 60000 }
      );
      let text: string = (res.data?.candidates?.[0]?.content?.parts ?? []).map((p: any) => p.text ?? '').join('');
      text = text.replace(/```json/gi, '').replace(/```/g, '').trim();
      const parsed = JSON.parse(text);
      console.log(`🤖 Gemini OK -> ${model}`);
      return parsed;
    } catch (err: any) {
      console.warn(`⚠️ Gemini [${model}] fail: ${err?.response?.data?.error?.message || err.message}`);
    }
  }
  return null;
}

// Component ke saare attributes (schema) deta hai, path na mile to null
function getComponentAttributes(rootUid: string, pathToComponent: string[]): Record<string, any> | null {
  try {
    let model: any = (strapi as any).getModel(rootUid);
    for (const attrName of pathToComponent) {
      const compUid = model?.attributes?.[attrName]?.component;
      if (!compUid) return null;
      model = (strapi as any).getModel(compUid);
    }
    return model?.attributes ?? null;
  } catch {
    return null;
  }
}

// Value ko schema ke field type ke hisaab se convert karta hai (string / text / blocks / integer / decimal)
function coerceToAttr(value: any, attr: any): any {
  if (value === null || value === undefined) return null;
  switch (attr?.type) {
    case 'blocks':
      return formatToBlocks(String(value));
    case 'integer':
    case 'biginteger': {
      const n = Math.round(Number(value));
      return Number.isFinite(n) ? n : null;
    }
    case 'decimal':
    case 'float': {
      const n = Number(value);
      return Number.isFinite(n) ? n : null;
    }
    case 'enumeration': {
      // enum values mein space/hyphen nahi hote (TV-MA -> TV_MA), isliye normalize karke match
      const norm = (v: any) => String(v ?? '').toLowerCase().replace(/[^a-z0-9]/g, '');
      const hit = (attr.enum ?? []).find((v: string) => norm(v) === norm(value));
      return hit ?? attr.default ?? null;
    }
    case 'string': {
      const s = String(value);
      const max = attr.maxLength ?? 255; // Strapi string field default limit 255
      return s.length > max ? s.slice(0, max - 1) + '…' : s;
    }
    default: {
      const s = String(value);
      return attr?.maxLength && s.length > attr.maxLength ? s.slice(0, attr.maxLength - 1) + '…' : s;
    }
  }
}

const formatToBlocks = (text?: string) => {
  if (!text || text.trim() === '') return null;
  return [{ type: 'paragraph', children: [{ type: 'text', text }] }];
};

const createSlug = (title: string): string => title.toLowerCase().replace(/[^a-z0-9अ-ह]+/g, '-').replace(/(^-|-$)+/g, '');

// Chunks + explicit limit: warna Strapi default pagination ki wajah se zyadatar profiles miss ho jaate hain
async function findCelebritiesByName(names: string[]): Promise<Map<string, string[]>> {
  const map = new Map<string, string[]>();
  const uniqueNames = [...new Set(names.filter(Boolean))];
  if (uniqueNames.length === 0) return map;

  for (let i = 0; i < uniqueNames.length; i += CELEBRITY_LOOKUP_CHUNK) {
    const chunk = uniqueNames.slice(i, i + CELEBRITY_LOOKUP_CHUNK);
    try {
      const profiles = await strapi.documents(CELEBRITY_UID).findMany({
        filters: { name: { $in: chunk } },
        limit: 1000,
      });
      for (const profile of profiles) {
        const key = String(profile.name).toLowerCase();
        const existing = map.get(key) ?? [];
        existing.push(profile.documentId);
        map.set(key, existing);
      }
    } catch (err: any) {
      console.error('❌ celebrity lookup failed:', err.message);
    }
  }
  return map;
}

function mapPeople(people: any[] | undefined, celebrityMap: Map<string, string[]>, limit: number, allowImages: boolean = false) {
  if (!people?.length) return [];

  return people.slice(0, limit).map((person) => {
    const profileIds = celebrityMap.get(person.name?.toLowerCase()) ?? [];

    const entry: any = { 
      characterName: String(person.character || person.job || 'Unknown').substring(0, 200),
      realName: String(person.name || 'Unknown'),
      profile_not_exist: profileIds.length === 0
    };

    if (profileIds.length > 0) { entry.celebrities_profiles = [profileIds[0]]; }
    if (allowImages && person.profile_path) { entry.tmdb_profile_path = person.profile_path; }

    return entry;
  });
}

function mapEpisodes(episodes: any[] | undefined, fallbackEpisodes?: any[]) {
  if (!episodes?.length) return [];
  const fbOf = (n: number) => fallbackEpisodes?.find((e: any) => e.episode_number === n);
  return episodes.map((ep) => ({
    episodes_number: Number(ep.episode_number),
    title: String(ep.name || fbOf(ep.episode_number)?.name || ''),
    description: String(ep.overview || fbOf(ep.episode_number)?.overview || ''),
    duration: ep.runtime ? `${ep.runtime} min` : null,
    release_date: ep.air_date || null,
    rating: ep.vote_average ? Number(ep.vote_average) : null,
    tmdb_still_path: ep.still_path || null 
  }));
}

async function processInBatches(tasks: (() => Promise<void>)[], batchSize = 5) {
    for (let i = 0; i < tasks.length; i += batchSize) {
        const batch = tasks.slice(i, i + batchSize);
        await Promise.all(batch.map(t => t())); 
    }
}

// ==========================================
// 🚀 LIFECYCLE: BEFORE (Fetch TMDB Data)
// ==========================================
async function handleBefore(event: LifecycleEvent) {
  const { data } = event.params;
  // 🔑 Trigger: TMDB ID (tmdb_id field) ya IMDb ID (imdb_id field) mein se koi ek bhara ho
  const tmdbIdInput = String(data.tmdb_id ?? '').trim();
  const imdbIdInput = String(data.imdb_id ?? '').trim();
  if (!tmdbIdInput && !imdbIdInput) return;

  // 🔥 Strip relation objects to prevent [object Object] crash completely
  delete data.genres;
  delete data.categories;
  delete data.languages;
  delete data.tag;

  if (!TMDB_API_KEY) { console.error('❌ TMDB_API_KEY .env mein set nahi hai -> sync skip'); return; }

  try {
    let currentLocale = data.language || 'en';
    const safeLang = String(currentLocale).toLowerCase().trim();
    const tmdbLang = safeLang === 'hi' ? 'hi-IN' : 'en-US';

    console.log(`🔍 TMDB fetch [${tmdbLang}] -> ${tmdbIdInput ? 'TMDB ID ' + tmdbIdInput : 'IMDb ID ' + imdbIdInput}`);

    // Web shows = TV. TMDB ID mili to seedha use hogi, warna IMDb ID se dhundhenge.
    const mediaType = 'tv' as MediaType;
    let tmdbId: number | null = null;
    if (/^\d+$/.test(tmdbIdInput)) {
      tmdbId = Number(tmdbIdInput);
    } else if (imdbIdInput) {
      const found = await tmdbGetWithRetry(`${TMDB_BASE_URL}/find/${imdbIdInput}?api_key=${TMDB_API_KEY}&external_source=imdb_id&language=${tmdbLang}`).catch(() => null);
      tmdbId = found?.tv_results?.[0]?.id ?? null;
      if (!tmdbId && found?.movie_results?.length) console.warn('⚠️ Ye IMDb ID movie ki hai, TV show ki nahi');
    }
    if (!tmdbId) { console.warn('⚠️ TMDB se TV show nahi mila (upar ka ❌ error ya ID check karo) -> sync skip'); return; }

    const details = await tmdbGetWithRetry(`${TMDB_BASE_URL}/${mediaType}/${tmdbId}?api_key=${TMDB_API_KEY}&language=${tmdbLang}&append_to_response=credits,videos,content_ratings`).catch(() => null);
    if (!details) { console.warn('⚠️ TMDB details nahi mile -> sync skip'); return; }

        // 🇮🇳 Hindi (ya non-English) mode: jahan TMDB mein translation nahi hai wahan English fallback use hoga
    const enDetails = tmdbLang !== 'en-US'
      ? await tmdbGetWithRetry(`${TMDB_BASE_URL}/${mediaType}/${tmdbId}?api_key=${TMDB_API_KEY}&language=en-US`).catch(() => null)
      : null;

    // Sirf wahi fields set hongi jo is content type ke schema mein hain (value type ke hisaab se convert hoti hai)
    const modelAttrs: Record<string, any> = (strapi as any).getModel(event.model.uid)?.attributes ?? {};
    const setField = (key: string, value: any) => { if (modelAttrs[key]) data[key] = coerceToAttr(value, modelAttrs[key]); };

    const releaseDate = details.release_date || details.first_air_date || null;
    setField('title', details.title || details.name || enDetails?.title || enDetails?.name || data.title);
    setField('description', details.overview || enDetails?.overview || '');
    setField('realeaseDate', releaseDate);   // web shows schema mein field ka naam "realeaseDate" (typo) hai
    setField('releaseDate', releaseDate);    // agar kabhi sahi spelling wala field ho
    setField('rating', details.vote_average ?? null);
    setField('tagline', details.tagline || enDetails?.tagline || '');
    setField('total_votes', details.vote_count != null ? String(details.vote_count) : '0');
    setField('production_company', details.production_companies?.[0]?.name || '');
    setField('country', details.origin_country?.[0] || '');
    setField('runtime', details.episode_run_time?.[0] ? `${details.episode_run_time[0]} min` : (details.last_episode_to_air?.runtime ? `${details.last_episode_to_air.runtime} min` : null));
    setField('running_status', (details.status === 'Ended' || details.status === 'Canceled') ? 'Completed' : 'Ongoing');
    if (data.title && !data.slug) data.slug = createSlug(data.title);

    const trailer = details.videos?.results?.find((v: any) => v.type === 'Trailer' && v.site === 'YouTube');
    if (trailer) setField('trailer_id', trailer.key);

    // age_rating (enum): TMDB content rating (India -> US -> pehla) schema ke enum se match ho tabhi set hoga
    if (modelAttrs.age_rating?.enum?.length) {
      const list: any[] = details.content_ratings?.results ?? [];
      const rated = (list.find((r) => r.iso_3166_1 === 'IN') || list.find((r) => r.iso_3166_1 === 'US') || list[0])?.rating;
      const norm = (v: any) => String(v ?? '').toLowerCase().replace(/[^a-z0-9]/g, '');
      const match = rated ? modelAttrs.age_rating.enum.find((v: string) => norm(v) === norm(rated)) : null;
      if (match) data.age_rating = match;
      else console.log(`ℹ️ age_rating: TMDB="${rated ?? 'none'}" enum se match nahi hua (enum: ${modelAttrs.age_rating.enum.join(', ')}) -> skip`);
    }

    // MAIN CAST + ALL SEASONS CAST merge (celebrity lookup + (agar top-level cast/crew field ho to) uske liye)
    let allCastRaw = [...(details.credits?.cast || [])];
    let allCrewRaw = [...(details.credits?.crew || [])];
    const seasonDetailsByNumber = new Map<number, any>();
    const seasonEnByNumber = new Map<number, any>(); // English fallback (Hindi mode ke liye)
    
    if (mediaType === 'tv' && details.seasons) {
      const validSeasons = details.seasons.filter((s: any) => s.season_number > 0);
      setField('seasonNumber', validSeasons.length);
      // Saare seasons parallel mein fetch (pehle ek-ek karke hota tha, bahut time lagta tha)
      await Promise.all(validSeasons.map(async (season: any) => {
        const sDetails = await tmdbGetWithRetry(`${TMDB_BASE_URL}/tv/${tmdbId}/season/${season.season_number}?api_key=${TMDB_API_KEY}&language=${tmdbLang}&append_to_response=credits`).catch(() => null);
        seasonDetailsByNumber.set(season.season_number, sDetails);
        if (tmdbLang !== 'en-US') {
          const enSeason = await tmdbGetWithRetry(`${TMDB_BASE_URL}/tv/${tmdbId}/season/${season.season_number}?api_key=${TMDB_API_KEY}&language=en-US`).catch(() => null);
          seasonEnByNumber.set(season.season_number, enSeason);
        }
      }));
      // Jo seasons fetch nahi ho paye unhe ek baar aur try karo (rate-limit / network hiccup)
      for (const season of validSeasons) {
        if (!seasonDetailsByNumber.get(season.season_number)) {
          console.warn(`⚠️ Season ${season.season_number} fetch fail -> dobara try`);
          seasonDetailsByNumber.set(season.season_number, await tmdbGetWithRetry(`${TMDB_BASE_URL}/tv/${tmdbId}/season/${season.season_number}?api_key=${TMDB_API_KEY}&language=${tmdbLang}&append_to_response=credits`).catch(() => null));
        }
      }
      const failedSeasons = validSeasons.filter((sn: any) => !seasonDetailsByNumber.get(sn.season_number)).map((sn: any) => sn.season_number);
      if (failedSeasons.length) console.error(`❌ Ye seasons TMDB se nahi aaye (inka episodes/cast khaali rahega, dobara save karo): ${failedSeasons.join(', ')}`);

      for (const season of validSeasons) {
        const sDetails = seasonDetailsByNumber.get(season.season_number);
        if (sDetails?.credits?.cast) allCastRaw.push(...sDetails.credits.cast);
        if (sDetails?.credits?.crew) allCrewRaw.push(...sDetails.credits.crew);
      }
    }

    const uniqueCast = Array.from(new Map(allCastRaw.map(p => [p.id, p])).values());
    const uniqueCrew = Array.from(new Map(allCrewRaw.map(p => [p.id, p])).values());

    const allActorNames = [...uniqueCast.map(a => a.name), ...uniqueCrew.map(a => a.name)];
    const celebrityMap = await findCelebritiesByName(allActorNames);

    const complexDataToUpdate: any = {};

    if (uniqueCast.length) complexDataToUpdate.cast = mapPeople(uniqueCast, celebrityMap, TOP_CAST_LIMIT, true);
    if (uniqueCrew.length) complexDataToUpdate.crew = mapPeople(uniqueCrew, celebrityMap, TOP_CREW_LIMIT, true);

    if (mediaType === 'tv' && details.seasons) {
      const validSeasons = details.seasons.filter((s: any) => s.season_number > 0);
      complexDataToUpdate.seasons = validSeasons.map((season: any) => {
        const sDetails = seasonDetailsByNumber.get(season.season_number) ?? null;
        return {
          season_number: season.season_number,
          season_title: season.name || `Season ${season.season_number}`,
          season_description: (season.overview || seasonEnByNumber.get(season.season_number)?.overview)
            ? formatToBlocks(season.overview || seasonEnByNumber.get(season.season_number)?.overview)
            : null,
          season_releaseDate: season.air_date || null,
          season_episodes: season.episode_count || 0,
          season_rating: season.vote_average || 0,
          season_votes: '0',
          // 🔥 FIX: season ke cast/crew mein ab images bhi aayengi (allowImages = true)
          cast: mapPeople(sDetails?.credits?.cast, celebrityMap, TOP_CAST_LIMIT, true),
          crew: mapPeople(sDetails?.credits?.crew, celebrityMap, TOP_CREW_LIMIT, true),
          episodes_list: mapEpisodes(sDetails?.episodes, seasonEnByNumber.get(season.season_number)?.episodes)
        };
      });
    }

    // 📝 TMDB reviews (sirf poori series ke hote hain; season-wise reviews TMDB mein nahi hain)
    let tmdbReviews: any[] = [];
    if (mediaType === 'tv') {
      let rv = await tmdbGetWithRetry(`${TMDB_BASE_URL}/tv/${tmdbId}/reviews?api_key=${TMDB_API_KEY}&language=${tmdbLang}&page=1`).catch(() => null);
      if (!rv?.results?.length && tmdbLang !== 'en-US') {
        // Hindi reviews TMDB pe lagbhag hote hi nahi -> English reviews lo (baad mein Gemini Hindi mein translate karega)
        rv = await tmdbGetWithRetry(`${TMDB_BASE_URL}/tv/${tmdbId}/reviews?api_key=${TMDB_API_KEY}&language=en-US&page=1`).catch(() => null);
      }
      tmdbReviews = (rv?.results ?? [])
        .filter((r: any) => r?.content && String(r.content).trim())
        .slice(0, MAX_REVIEWS)
        .map((r: any) => ({
          username: String(r.author_details?.username || r.author || 'Anonymous'),
          rating: r.author_details?.rating ?? null,
          comment: String(r.content).replace(/\r\n/g, '\n').trim().slice(0, MAX_REVIEW_LENGTH),
        }));
      console.log(`📝 TMDB reviews fetched: ${tmdbReviews.length}`);
    }

    event.state = event.state || {};
    event.state.lang = safeLang;
    event.state.tmdbReviews = tmdbReviews;
    event.state.tmdbComplexData = complexDataToUpdate;
    console.log(`📦 TMDB data ready -> seasons: ${complexDataToUpdate.seasons?.length ?? 0} | top cast: ${complexDataToUpdate.cast?.length ?? 0} | top crew: ${complexDataToUpdate.crew?.length ?? 0}`);
    event.state.tmdbImages = {
      posterPath: details.poster_path,
      backdropPath: details.backdrop_path,
      slug: data.slug || 'show',
      title: data.title
    };

  } catch (error: any) {
    console.error("❌ ERROR IN handleBefore:", error.message);
  }
}


// ==========================================
// 2️⃣ handleAfter
// ==========================================
// textOnly=true  -> Stage 1: sirf text data (seasons/cast/crew/episodes/reviews) + poster/backdrop, tez (request ke andar)
// textOnly=false -> Stage 2 (ya blocking mode): images upload + awards + Hindi review translation
async function handleAfter(event: LifecycleEvent, textOnly = false) {
  const { tmdbComplexData, tmdbImages } = event.state || {};
  const { documentId } = event.result || {}; 
  const uid = event.model.uid;
  // Seasons component ka naam schema se: web shows = shows_seasons, web series = series_seasons
  const SEASONS = ['shows_seasons', 'series_seasons'].find((a) => (strapi as any).getModel(uid)?.attributes?.[a]) ?? 'series_seasons';

  if (!documentId || !tmdbComplexData) return;

  try {
    console.log(`⚙️ 2. Component Image Uploading Started...`);
    const uploadTasks: (() => Promise<void>)[] = [];
    const updatePayload: any = {};

    // 🔥 Schema se detect: cast/crew kahan hain aur unka media field kaunsa hai
    // (web shows mein cast/crew top-level par bhi hain aur har season ke andar bhi: shows_seasons.cast / shows_seasons.crew)
    const topCastMedia = resolveMediaField(uid, ['cast']);
    const topCrewMedia = resolveMediaField(uid, ['crew']);
    const seasonCastMedia = resolveMediaField(uid, [SEASONS, 'cast']);
    const seasonCrewMedia = resolveMediaField(uid, [SEASONS, 'crew']);
    const epMedia = resolveMediaField(uid, [SEASONS, 'episodes_list']);

    // ==========================================
    // 📝 Reviews + 🏆 Awards (Gemini) — dono parallel mein
    // ==========================================
    const lang: string = event.state?.lang || 'en';
    const isHindi = lang === 'hi';
    const seriesTitle: string | undefined = tmdbImages?.title;
    const rawReviews: any[] = event.state?.tmdbReviews ?? [];
    // season_reviews season ke andar ho to wahan, warna top-level field mein (jo mile)
    const seasonReviewAttrs = getComponentAttributes(uid, [SEASONS, 'season_reviews']);
    const topReviewAttrs = seasonReviewAttrs ? null : getComponentAttributes(uid, ['season_reviews']);
    const reviewAttrs = seasonReviewAttrs ?? topReviewAttrs;
    if (!reviewAttrs) console.log('ℹ️ season_reviews schema mein nahi hai -> reviews skip');

    const prepareReviews = async (): Promise<any[]> => {
      if (!reviewAttrs || rawReviews.length === 0) return [];
      let comments: string[] = rawReviews.map((r) => r.comment);

      // Hindi select hai to Gemini se comments ka Hindi translation (TMDB reviews mostly English hote hain)
      if (isHindi && GEMINI_API_KEY && !textOnly) {
        const ai = await callGemini(
          `Translate each review comment below into natural Hindi (Devanagari script). Keep the meaning, and keep names of shows and people unchanged. ` +
          `Return ONLY valid JSON: {"comments": ["...", "..."]} with exactly ${comments.length} items in the same order.\n\n` +
          JSON.stringify(comments)
        );
        if (Array.isArray(ai?.comments) && ai.comments.length === comments.length) {
          comments = ai.comments.map((c: any, i: number) => (c ? String(c) : comments[i]));
          console.log(`🇮🇳 Reviews Hindi mein translate hue: ${comments.length}`);
        } else {
          console.warn('⚠️ Review translation fail -> original (English) comments use ho rahe hain');
        }
      }

      return rawReviews.map((r, i) => {
        const entry: any = {};
        if (reviewAttrs.username) entry.username = coerceToAttr(r.username, reviewAttrs.username);
        if (reviewAttrs.rating) entry.rating = coerceToAttr(r.rating, reviewAttrs.rating);
        if (reviewAttrs.comment) entry.comment = coerceToAttr(comments[i], reviewAttrs.comment);
        return entry;
      });
    };

    const prepareAwards = async (): Promise<any[] | null> => {
      if (!GEMINI_API_KEY || !seriesTitle || textOnly) return null;
      const langNote = isHindi
        ? 'Write award_category and award_organization in Hindi (Devanagari script). Keep award_winnerName and award_year unchanged.'
        : 'Write everything in English.';
      const ai = await callGemini(
        `Find the major real-world awards won by the web series/movie "${seriesTitle}".
Return ONLY a valid JSON object matching this exact structure:
{ "awards": [ { "award_category": "Best Drama Series", "award_winnerName": "${seriesTitle}", "award_organization": "Emmy Awards", "award_year": "2019", "won": true } ] }
Return up to 10 top awards. If none won, return {"awards": []}. Only include awards you are sure about. ${langNote} No markdown.`
      );
      if (ai && Array.isArray(ai.awards) && ai.awards.length > 0) {
        console.log(`🏆 Gemini awards found: ${ai.awards.length}`);
        return ai.awards;
      }
      console.log('🏆 Gemini: koi awards nahi mile');
      return null;
    };

    const [awardsResult, reviewEntries] = await Promise.all([prepareAwards(), prepareReviews()]);
    if (topReviewAttrs && reviewEntries.length > 0) updatePayload.season_reviews = reviewEntries;

    // Awards: web shows = top-level "tv_show_awards"; web series = season ke andar "awards"
    let seasonAwardEntries: any[] = [];
    if (awardsResult) {
      const showAwardAttrs = getComponentAttributes(uid, ['tv_show_awards']);
      if (showAwardAttrs) {
        updatePayload.tv_show_awards = awardsResult.map((a: any) => {
          const e: any = {};
          if (showAwardAttrs.award_name) e.award_name = coerceToAttr(a.award_category, showAwardAttrs.award_name);
          if (showAwardAttrs.award_organization) e.award_organization = coerceToAttr(a.award_organization, showAwardAttrs.award_organization);
          if (showAwardAttrs.award_winnername) e.award_winnername = coerceToAttr(a.award_winnerName, showAwardAttrs.award_winnername);
          if (showAwardAttrs.award_year) e.award_year = coerceToAttr(a.award_year, showAwardAttrs.award_year);
          if (showAwardAttrs.won) e.won = !!a.won;
          return e;
        });
      } else if (getComponentAttributes(uid, ['awards'])) {
        updatePayload.awards = awardsResult;
      } else {
        // top-level awards field nahi -> season ke andar "awards" component (award_category / award_winnerName ...)
        const seasonAwardAttrs = getComponentAttributes(uid, [SEASONS, 'awards']);
        if (seasonAwardAttrs) {
          seasonAwardEntries = awardsResult.map((a: any) => {
            const e: any = {};
            for (const k of ['award_category', 'award_winnerName', 'award_organization', 'award_year']) {
              if (seasonAwardAttrs[k]) e[k] = coerceToAttr(a[k], seasonAwardAttrs[k]);
            }
            if (seasonAwardAttrs.won) e.won = !!a.won;
            return e;
          });
        } else {
          console.log('ℹ️ awards ke liye koi field nahi mili -> skip');
        }
      }
    }
    console.log(`📝 Reviews ready: ${reviewEntries.length} (mode: ${SEASON_REVIEWS_MODE}, language: ${lang})`);

    // Same actor kai seasons mein aata hai -> ek image sirf ek baar upload hogi, baaki jagah wahi id reuse
    const imageCache = new Map<string, Promise<any>>();
    const uploadCached = (imgPath: string, name: string): Promise<any> => {
      if (!imageCache.has(imgPath)) imageCache.set(imgPath, uploadTMDBImageToStrapi(imgPath, name));
      return imageCache.get(imgPath)!;
    };

    // characterName kabhi enum hota hai (jaise crew mein) -> schema ke hisaab se value match karte hain
    const unmatchedEnum = new Set<string>();

    // people list ki copy banata hai, characterName ko schema type mein fit karta hai, tmdb_profile_path hatata hai,
    // aur top `maxImages` ki image upload queue mein daalta hai
    const attachPeopleImages = (
      list: any[] | undefined,
      media: { field: string; multiple: boolean } | null,
      maxImages: number,
      prefix: string,
      attrs: Record<string, any> | null
    ) => {
      if (!list) return [];
      return list.map((p: any, i: number) => {
        const person = { ...p };
        if (attrs?.characterName) {
          const v = coerceToAttr(person.characterName, attrs.characterName);
          if (v === null) { unmatchedEnum.add(String(person.characterName)); delete person.characterName; }
          else person.characterName = v;
        }
        const imgPath = person.tmdb_profile_path;
        delete person.tmdb_profile_path;
        if (!textOnly && media && imgPath && i < maxImages) {
          const realName = person.realName;
          uploadTasks.push(async () => {
            const id = await uploadCached(imgPath, `${prefix}-${createSlug(realName)}`);
            if (id) person[media.field] = media.multiple ? [id] : id;
          });
        }
        return person;
      });
    };

    if (tmdbImages?.posterPath && !event.state?.posterDone) {
        uploadTasks.push(async () => {
             const id = await uploadTMDBImageToStrapi(tmdbImages.posterPath, `${tmdbImages.slug}-poster`, textOnly ? 1 : 3);
             if (id) updatePayload.poster = id;
        });
    }
    if (tmdbImages?.backdropPath && !event.state?.backdropDone) {
        uploadTasks.push(async () => {
             const id = await uploadTMDBImageToStrapi(tmdbImages.backdropPath, `${tmdbImages.slug}-backdrop`, textOnly ? 1 : 3);
             if (id) updatePayload.backdrop_poster = id;
        });
    }

    // Top-level cast/crew (sirf tab jab content type mein ye fields hon)
    if (topCastMedia && tmdbComplexData.cast) {
      updatePayload.cast = attachPeopleImages(tmdbComplexData.cast, topCastMedia, MAX_CAST_IMAGES, 'cast', getComponentAttributes(uid, ['cast']));
    }
    if (topCrewMedia && tmdbComplexData.crew) {
      updatePayload.crew = attachPeopleImages(tmdbComplexData.crew, topCrewMedia, MAX_CREW_IMAGES, 'crew', getComponentAttributes(uid, ['crew']));
    }

    // Seasons: season cast + season crew + episodes
    if (tmdbComplexData.seasons) {
        updatePayload[SEASONS] = tmdbComplexData.seasons.map((season: any) => {
            const updatedSeason = { ...season };

            updatedSeason.cast = attachPeopleImages(season.cast, seasonCastMedia, MAX_CAST_IMAGES, 'cast', getComponentAttributes(uid, [SEASONS, 'cast']));
            updatedSeason.crew = attachPeopleImages(season.crew, seasonCrewMedia, MAX_CREW_IMAGES, 'crew', getComponentAttributes(uid, [SEASONS, 'crew']));

            // 📝 Season reviews (TMDB reviews poori series ke hote hain -> SEASON_REVIEWS_MODE ke hisaab se daalte hain)
            if (seasonReviewAttrs && reviewEntries.length > 0) {
              const allSeasons = tmdbComplexData.seasons;
              const isFirst = season === allSeasons[0];
              const isLast = season === allSeasons[allSeasons.length - 1];
              const putHere =
                SEASON_REVIEWS_MODE === 'all' ||
                (SEASON_REVIEWS_MODE === 'first' && isFirst) ||
                (SEASON_REVIEWS_MODE === 'last' && isLast);
              if (putHere) updatedSeason.season_reviews = reviewEntries.map((r: any) => ({ ...r }));
            }

            // 🏆 Season-level awards (jab top-level awards field na ho)
            if (seasonAwardEntries.length > 0) {
              const allS = tmdbComplexData.seasons;
              const putAwards =
                SEASON_AWARDS_MODE === 'all' ||
                (SEASON_AWARDS_MODE === 'first' && season === allS[0]) ||
                (SEASON_AWARDS_MODE === 'last' && season === allS[allS.length - 1]);
              if (putAwards) updatedSeason.awards = seasonAwardEntries.map((a: any) => ({ ...a }));
            }

            if (updatedSeason.episodes_list) {
                let epImageCount = 0;
                updatedSeason.episodes_list = updatedSeason.episodes_list.map((ep: any) => {
                    const updatedEp = { ...ep };
                    if (updatedEp.tmdb_still_path) {
                        if (!textOnly && epMedia && epImageCount < MAX_EPISODE_IMAGES_PER_SEASON) {
                            const imgPath = updatedEp.tmdb_still_path;
                            const epNum = updatedEp.episodes_number;
                            const sNum = updatedSeason.season_number;
                            uploadTasks.push(async () => {
                                const id = await uploadTMDBImageToStrapi(imgPath, `ep-s${sNum}-e${epNum}`);
                                if (id) updatedEp[epMedia.field] = epMedia.multiple ? [id] : id;
                            });
                            epImageCount++;
                        }
                        delete updatedEp.tmdb_still_path;
                    }
                    return updatedEp;
                });
            }
            return updatedSeason;
        });
    }

    if (unmatchedEnum.size) console.warn(`⚠️ characterName enum mein ye values nahi mili (Content-Type Builder mein add kar do): ${[...unmatchedEnum].join(', ')}`);
    console.log(`⏳ Parallel Uploading ${uploadTasks.length} Image tasks (unique images will upload once)...`);
    await processInBatches(uploadTasks, IMAGE_CONCURRENCY);
    if (!textOnly) {
      const results = await Promise.all([...imageCache.values()]);
      const failed = results.filter((r) => !r).length;
      console.log(`📸 Unique images uploaded: ${imageCache.size - failed}/${imageCache.size}${failed ? ' (⚠️ ' + failed + ' fail -> dobara save karke retry kar sakte ho)' : ''}`);
    }

    // 🔎 Debug: update se pehle payload ka hisaab
    const hasMedia = (v: any) => (Array.isArray(v) ? v.length > 0 : !!v);
    const countWithImage = (key: 'cast' | 'crew' | 'episodes_list', media: { field: string } | null) => {
      if (!media) return 0;
      return (updatePayload[SEASONS] ?? []).reduce(
        (sum: number, s: any) => sum + (s[key] ?? []).filter((p: any) => hasMedia(p[media.field])).length,
        0
      );
    };
    const expCast = countWithImage('cast', seasonCastMedia);
    const expCrew = countWithImage('crew', seasonCrewMedia);
    const expEps = countWithImage('episodes_list', epMedia);
    console.log(`🔎 Payload -> seasons: ${updatePayload[SEASONS]?.length ?? 0} | season cast with image: ${expCast} | season crew with image: ${expCrew} | episodes with image: ${expEps}`);

    // Update document with the mapped components and images
    await strapi.documents(uid as any).update({
      documentId: documentId,
      data: updatePayload,
      status: 'draft'
    });

    if (textOnly) {
      // poster/backdrop stage 1 mein ho gaye -> stage 2 mein dobara upload nahi honge
      event.state.posterDone = !!updatePayload.poster;
      event.state.backdropDone = !!updatePayload.backdrop_poster;
      console.log('✅ Stage 1 done: text data + poster save ho gaya (images/awards background mein aa rahe hain)');
      return;
    }

    // 🔍 Verify: DB se wapas padh ke dekho ki images actually link hui ya nahi
    try {
      const seasonPopulate: any = {};
      if (seasonCastMedia) seasonPopulate.cast = { populate: [seasonCastMedia.field] };
      if (seasonCrewMedia) seasonPopulate.crew = { populate: [seasonCrewMedia.field] };
      if (epMedia) seasonPopulate.episodes_list = { populate: [epMedia.field] };

      const saved: any = await strapi.documents(uid as any).findOne({
        documentId,
        status: 'draft',
        populate: { [SEASONS]: { populate: seasonPopulate } },
      } as any);

      const savedCount = (key: string, media: { field: string } | null) => {
        if (!media) return 0;
        return (saved?.[SEASONS] ?? []).reduce(
          (sum: number, s: any) => sum + (s[key] ?? []).filter((p: any) => hasMedia(p?.[media.field])).length,
          0
        );
      };
      console.log(
        `🔍 VERIFY (DB) -> season cast with image: ${savedCount('cast', seasonCastMedia)}/${expCast} | crew: ${savedCount('crew', seasonCrewMedia)}/${expCrew} | episodes: ${savedCount('episodes_list', epMedia)}/${expEps}`
      );
    } catch (vErr: any) {
      console.error('🔍 VERIFY failed:', vErr.message);
    }

    console.log(`✅✅ SUCCESS: Cast, Crew & Episode Images Successfully Linked!`);

  } catch (err: any) {
    console.error("❌ ERROR in handleAfter:", err.message);
  }
}

// ==========================================
// 🚀 EXPORT HOOKS
// ==========================================
const syncing = new Set<string>(); // jin documents ka sync abhi chal raha hai (overlap roko)

async function afterHook(event: LifecycleEvent) {
  const docId = event.result?.documentId;
  // handleBefore ne kuch nahi kiya (ya ye handleAfter ka apna nested update hai) -> kuch nahi karna
  if (!docId || !event.state?.tmdbComplexData) return;

  if (!RUN_IN_BACKGROUND) { await handleAfter(event); return; }

  if (syncing.has(docId)) {
    console.warn(`⏳ [${docId}] pichla sync abhi chal raha hai -> is baar skip`);
    return;
  }
  syncing.add(docId);

  try {
    // Stage 1 (request ke andar, tez): saara text data + poster turant save -> admin ko pehle hi sab dikh jaata hai
    await handleAfter(event, true);
  } catch (e: any) {
    console.error('❌ Stage 1 error:', e.message);
  }

  // Stage 2 (background): cast/crew/episode images, awards, Hindi review translation
  console.log(`🚀 [${docId}] Stage 2 background mein shuru (images/awards kuch der baad aayenge)`);
  setImmediate(() => {
    const t0 = Date.now();
    handleAfter(event, false)
      .catch((e: any) => console.error('❌ Background sync error:', e.message))
      .finally(() => {
        syncing.delete(docId);
        console.log(`⏱️ [${docId}] Stage 2 complete: ${Math.round((Date.now() - t0) / 1000)}s`);
      });
  });
}

export default {
  async beforeCreate(event: LifecycleEvent) { await handleBefore(event); },
  async beforeUpdate(event: LifecycleEvent) { await handleBefore(event); },
  async afterCreate(event: LifecycleEvent) { await afterHook(event); },
  async afterUpdate(event: LifecycleEvent) { await afterHook(event); }
};