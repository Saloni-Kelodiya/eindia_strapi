import axios from 'axios';
import https from 'https';
import fs from 'fs';
import path from 'path';
import os from 'os';

console.log('🌟 Web Show Lifecycle: TMDB SYNC | 2-STAGE BACKGROUND | GLOBAL IMAGE LIMIT | SCHEMA-SAFE');

// ==========================================
const TMDB_API_KEY = process.env.TMDB_API_KEY?.trim() || null;
const GEMINI_KEY = process.env.GEMINI_API_KEY?.trim() || null;
const GEMINI_MODELS = (process.env.GEMINI_MODELS || 'gemini-3.8-flash,gemini-3.5-flash').split(',').map((m) => m.trim()).filter(Boolean);

const TMDB_BASE_URL = 'https://api.themoviedb.org/3';
const TMDB_ALT_BASE_URL = 'https://api.tmdb.org/3'; // main host block/slow ho to alternate host
const CELEB_UID = 'api::celebrities-profile.celebrities-profile';
const GENRE_UID = 'api::genre.genre'; // agar exist na ho to genre-matching khud skip ho jaata hai

const LIMITS = { cast: 100, crew: 50, castImg: 15, crewImg: 5, epImg: 15, reviews: 10, reviewLen: 2000, awards: 10 };
// TMDB reviews poori series ke hoti hain (season-wise nahi milti): 'all' | 'first' | 'last'
const REVIEWS_MODE: 'all' | 'first' | 'last' = 'all';

// LIVE: images background mein upload hoti hain (admin ki save request atke nahi).
// Local par sab kuch ek saath chahiye to .env: TMDB_SYNC_BACKGROUND=false
const RUN_IN_BACKGROUND = process.env.TMDB_SYNC_BACKGROUND !== 'false';
// 🔥 GLOBAL limiter: is poore Strapi process mein, chahe kitni bhi shows/movies ek saath save ho rahi hon,
// ek time par max itni hi images upload/convert hoti hain. Isse bulk-save mein poora server slow nahi hota.
const IMAGE_CONCURRENCY = Number(process.env.IMAGE_CONCURRENCY) || 4;

console.log(`🔑 TMDB_API_KEY: ${TMDB_API_KEY ? 'set' : '❌ MISSING'} | GEMINI_API_KEY: ${GEMINI_KEY ? 'set' : 'missing'} | background: ${RUN_IN_BACKGROUND} | global image concurrency: ${IMAGE_CONCURRENCY}`);

const http = axios.create({
  timeout: 12000,
  headers: { 'User-Agent': 'Mozilla/5.0', Accept: 'application/json' },
  httpsAgent: new https.Agent({ keepAlive: true, family: 4 }),
});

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

interface LifecycleEvent {
  params: { data: Record<string, any> };
  state: Record<string, any>;
  result?: Record<string, any>;
  model: { uid: string };
}

// ==========================================
// 🛠️ GENERIC HELPERS
// ==========================================
const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms));
const createSlug = (t: string) => t.toLowerCase().replace(/[^a-z0-9अ-ह]+/g, '-').replace(/(^-|-$)+/g, '');
const isDevanagari = (t: string) => /[\u0900-\u097F]/.test(t);
/** Hindi select hai lekin text Devanagari mein nahi (TMDB ne translation na hone par galat language de di) -> khaali. */
const hindiSafe = (t: string | undefined | null, isHindi: boolean) => (!t ? '' : isHindi && !isDevanagari(t) ? '' : t);

/** TMDB GET: chhota timeout + alt host + retry. 4xx (429 chhodkar) par turant fail, retry ka fayda nahi. */
async function tmdbGet(url: string, retries = 2): Promise<any> {
  const urls = [url, url.replace(TMDB_BASE_URL, TMDB_ALT_BASE_URL)];
  for (let round = 0; round < retries; round++) {
    for (const u of urls) {
      try {
        return (await http.get(u)).data;
      } catch (err: any) {
        const status = err.response?.status;
        if (status && status < 500 && status !== 429) return null;
      }
    }
    if (round < retries - 1) await sleep(1000);
  }
  console.error(`❌ TMDB unreachable -> ${url.replace(/api_key=[^&]+/, 'api_key=***')}`);
  return null;
}

/** Gemini JSON call: models ko order mein try karta hai (pehla fail -> agla). */
async function gemini(prompt: string): Promise<any | null> {
  if (!GEMINI_KEY) return null;
  for (const model of GEMINI_MODELS) {
    try {
      const res = await axios.post(
        `https://generativelanguage.googleapis.com/v1beta/models/${model}:generateContent`,
        { contents: [{ parts: [{ text: prompt }] }], generationConfig: { responseMimeType: 'application/json' } },
        { headers: { 'Content-Type': 'application/json', 'x-goog-api-key': GEMINI_KEY }, timeout: 60000 }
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

// ---------- 🔒 GLOBAL image upload queue (poore process mein shared, per-document nahi) ----------
let globalActive = 0;
const globalQueue: (() => void)[] = [];
async function withGlobalLimit<T>(fn: () => Promise<T>): Promise<T> {
  if (globalActive >= IMAGE_CONCURRENCY) await new Promise<void>((resolve) => globalQueue.push(resolve));
  globalActive++;
  try { return await fn(); }
  finally { globalActive--; globalQueue.shift()?.(); }
}

async function uploadOnce(imagePath: string, fileName: string, size: string): Promise<any> {
  let tmp = '';
  try {
    const { data } = await axios.get(`https://image.tmdb.org/t/p/${size}${imagePath}`, {
      responseType: 'arraybuffer', timeout: 25000,
      httpsAgent: new https.Agent({ keepAlive: true, family: 4 }),
    });
    tmp = path.join(os.tmpdir(), `${fileName}-${Date.now()}-${Math.random().toString(36).slice(2)}.jpg`);
    await fs.promises.writeFile(tmp, Buffer.from(data));
    const [file] = await strapi.plugin('upload').service('upload').upload({
      data: {},
      files: { path: tmp, filepath: tmp, name: `${fileName}.jpg`, originalFilename: `${fileName}.jpg`, type: 'image/jpeg', mimetype: 'image/jpeg', size: data.byteLength },
    });
    return file?.id ?? null;
  } catch (e: any) {
    console.error(`❌ Image upload failed [${fileName}]: ${e.message}`);
    return null;
  } finally {
    if (tmp) await fs.promises.unlink(tmp).catch(() => {});
  }
}

/** TMDB image -> Strapi media id. Global-limited + retries. `size` chhota rakhne se download+conversion tez hote hain. */
async function uploadImage(imagePath: string | null | undefined, fileName: string, size = 'w500', attempts = 3): Promise<any> {
  if (!imagePath) return null;
  return withGlobalLimit(async () => {
    for (let a = 1; a <= attempts; a++) {
      const id = await uploadOnce(imagePath, fileName, size);
      if (id) return id;
      if (a < attempts) await sleep(1200 * a);
    }
    return null;
  });
}

// ---------- schema introspection (naming variance ke against resilient) ----------
const getAttrs = (uid: string): Record<string, any> => (strapi as any).getModel(uid)?.attributes ?? {};
const norm = (s: string) => s.toLowerCase().replace(/[^a-z0-9]/g, '');

/** Root attrs mein diye candidates mein se jo pehla exact/case-insensitive/normalized match kare, uski asli key. */
function findKey(attrs: Record<string, any>, candidates: string[]): string | null {
  for (const c of candidates) if (attrs[c]) return c;
  const keys = Object.keys(attrs);
  for (const c of candidates) {
    const hit = keys.find((k) => k.toLowerCase() === c.toLowerCase());
    if (hit) return hit;
  }
  for (const c of candidates) {
    const hit = keys.find((k) => norm(k) === norm(c));
    if (hit) return hit;
  }
  return null;
}

/** Root mein diye candidates mein se jo pehla `type: 'component'` field mile, uski key + component uid. */
function findComponent(attrs: Record<string, any>, candidates: string[]): { key: string; compUid: string } | null {
  const key = findKey(attrs, candidates);
  if (key && attrs[key]?.type === 'component') return { key, compUid: attrs[key].component };
  return null;
}

/** Component ke schema attributes deta hai. */
const compAttrs = (compUid: string): Record<string, any> => (strapi as any).getModel(compUid)?.attributes ?? {};

/** Component ke media field ka naam + multiple flag. */
function mediaField(attrs: Record<string, any>): { field: string; multiple: boolean } | null {
  const entries = Object.entries(attrs).filter(([, a]: any) => a?.type === 'media');
  if (!entries.length) return null;
  const preferred = entries.find(([n]) => /image|photo|poster|still|thumb/i.test(n)) ?? entries[0];
  return { field: preferred[0], multiple: !!(preferred[1] as any).multiple };
}

/** enum value ko schema ke exact option se match karta hai (case/underscore/space ignore karke). */
function matchEnum(value: any, attr: any): string | null {
  if (!attr?.enum?.length || value == null) return null;
  return attr.enum.find((opt: string) => norm(opt) === norm(value)) ?? null;
}

/** "string" (short text) fields ki Strapi mein hidden 255-char limit hoti hai chahe maxLength na likha ho. */
function safeMaxLength(attr: any, longTextDefault: number): number {
  if (!attr) return longTextDefault;
  if (attr.maxLength) return attr.maxLength;
  return attr.type === 'string' ? 255 : longTextDefault;
}
const fitStr = (v: any, attr: any, longDefault = 200) => (attr ? String(v ?? '').substring(0, safeMaxLength(attr, longDefault)) : undefined);
const blocks = (t?: string | null) => (t?.trim() ? [{ type: 'paragraph', children: [{ type: 'text', text: t }] }] : null);

// ==========================================
// 🤖 Gemini: character/job translation + review translation + awards
// ==========================================
async function translateShort(strings: string[]): Promise<Map<string, string>> {
  const unique = [...new Set(strings.filter((s) => s?.trim()))];
  const map = new Map<string, string>();
  if (!unique.length) return map;
  const ai = await gemini(
    `Translate each movie/TV character-name or crew job-title below into natural Hindi (Devanagari). ` +
    `Do not translate real people's proper names if any appear mixed in. Return ONLY JSON {"items":[...]} ` +
    `with exactly ${unique.length} items, same order.\n\n${JSON.stringify(unique)}`
  );
  if (Array.isArray(ai?.items) && ai.items.length === unique.length) unique.forEach((s, i) => map.set(s, ai.items[i] ? String(ai.items[i]) : s));
  else console.warn('⚠️ Cast/crew Hindi translation fail -> English text hi rahega');
  return map;
}

async function translateReviews(comments: string[]): Promise<string[]> {
  if (!comments.length) return comments;
  const ai = await gemini(
    `Translate each review below into natural Hindi (Devanagari), preserving meaning and tone; keep names unchanged. ` +
    `Return ONLY JSON {"comments":[...]} with exactly ${comments.length} items, same order.\n\n${JSON.stringify(comments)}`
  );
  if (Array.isArray(ai?.comments) && ai.comments.length === comments.length) return ai.comments.map((c: any, i: number) => (c ? String(c) : comments[i]));
  console.warn('⚠️ Review Hindi translation fail -> English comments hi rahenge');
  return comments;
}

async function buildAwards(title: string, year: string, isHindi: boolean): Promise<any[]> {
  const ai = await gemini(
    `List up to ${LIMITS.awards} major real-world awards or nominations for the TV show "${title}" (${year || 'unknown year'}).
For each, give: category (e.g. "Best Drama Series"), winnerName (person or show name), organization (e.g. "Emmy Awards"), year (YYYY), won (true/false).
Return ONLY JSON: {"awards":[{"category":"...","winnerName":"...","organization":"...","year":"...","won":true}]}. If none known for sure, return {"awards":[]}. Do not guess.
${isHindi ? 'Write category and organization in Hindi (Devanagari). Keep winnerName and year unchanged.' : 'Write everything in English.'}`
  );
  if (!Array.isArray(ai?.awards) || !ai.awards.length) return [];
  return ai.awards.slice(0, LIMITS.awards);
}

// ==========================================
// 👤 Cast/crew mapping (season component ke andar)
// ==========================================
async function findCelebrities(names: string[]): Promise<Map<string, string>> {
  const map = new Map<string, string>();
  const unique = [...new Set(names.filter(Boolean))];
  for (let i = 0; i < unique.length; i += 100) {
    try {
      const rows = await strapi.documents(CELEB_UID).findMany({ filters: { name: { $in: unique.slice(i, i + 100) } }, limit: 1000 });
      rows.forEach((r: any) => { const k = String(r.name).toLowerCase(); if (!map.has(k)) map.set(k, r.documentId); });
    } catch (e: any) { console.error('❌ Celebrity lookup:', e.message); }
  }
  return map;
}

/** Cast entries. `characterName` free text hai -> Hindi mein translate hota hai. `_img` sirf top N ko. */
function mapCast(list: any[] = [], attrs: Record<string, any>, limit: number, imgLimit: number, celebs: Map<string, string>) {
  return list.slice(0, limit).map((p, i) => {
    const docId = celebs.get(String(p.name).toLowerCase());
    const entry: any = {};
    if (attrs.characterName) entry.characterName = fitStr(p.character || 'Unknown', attrs.characterName);
    if (attrs.realName) entry.realName = fitStr(p.name || 'Unknown', attrs.realName);
    if (docId && attrs.celebrities_profiles) entry.celebrities_profiles = [docId];
    entry._img = i < imgLimit ? p.profile_path : null;
    return entry;
  });
}

/** Crew entries. `characterName` yahan ENUM (dropdown) hai -> free translation nahi, exact enum match. */
function mapCrew(list: any[] = [], attrs: Record<string, any>, limit: number, imgLimit: number, celebs: Map<string, string>) {
  return list.slice(0, limit).map((p, i) => {
    const docId = celebs.get(String(p.name).toLowerCase());
    const entry: any = {};
    if (attrs.characterName) {
      if (attrs.characterName.type === 'enumeration') {
        const m = matchEnum(p.job, attrs.characterName);
        if (m) entry.characterName = m;
        else console.warn(`⚠️ crew.characterName enum se match nahi hui: "${p.job}" (options: ${attrs.characterName.enum?.join(', ')})`);
      } else {
        entry.characterName = fitStr(p.job || 'Crew', attrs.characterName);
      }
    }
    if (attrs.realName) entry.realName = fitStr(p.name || 'Unknown', attrs.realName);
    if (docId && attrs.celebrities_profiles) entry.celebrities_profiles = [docId];
    entry._img = i < imgLimit ? p.profile_path : null;
    return entry;
  });
}

// ==========================================
// 🚀 BEFORE: TMDB se poora data lao
// ==========================================
async function handleBefore(event: LifecycleEvent) {
  const { data } = event.params;
  const tmdbIdInput = String(data.tmdb_id ?? '').trim();
  const imdbIdInput = String(data.imdb_id ?? '').trim();
  if (!tmdbIdInput && !imdbIdInput) return; // ID field khaali -> normal save, kuch mat karo

  if (!TMDB_API_KEY) { console.error('❌ TMDB_API_KEY .env mein set nahi hai -> sync skip'); return; }

  // Relation objects [object Object] crash se bachne ke liye (agar UI se kuch garbage aaya ho)
  ['category', 'genres', 'languages', 'tag', 'author'].forEach((k) => { if (data[k] && typeof data[k] !== 'string') delete data[k]; });

  try {
    const uid = event.model.uid;
    const attrs = getAttrs(uid);
    const code = String(data.language || 'en').toLowerCase().trim();
    const isHindi = code === 'hi';
    const lang = isHindi ? 'hi-IN' : 'en-US';

    let tmdbId: number | null = null;
    if (/^\d+$/.test(tmdbIdInput)) tmdbId = Number(tmdbIdInput);
    else if (imdbIdInput) {
      const found = await tmdbGet(`${TMDB_BASE_URL}/find/${imdbIdInput}?api_key=${TMDB_API_KEY}&external_source=imdb_id&language=${lang}`);
      tmdbId = found?.tv_results?.[0]?.id ?? null;
    }
    if (!tmdbId) { console.warn('⚠️ TMDB par ye TV show nahi mila (ID check karo) -> sync skip'); return; }

    console.log(`🔍 TMDB fetch [${lang}] tv/${tmdbId}`);
    const [d, en] = await Promise.all([
      tmdbGet(`${TMDB_BASE_URL}/tv/${tmdbId}?api_key=${TMDB_API_KEY}&language=${lang}&append_to_response=videos,content_ratings`),
      lang !== 'en-US' ? tmdbGet(`${TMDB_BASE_URL}/tv/${tmdbId}?api_key=${TMDB_API_KEY}&language=en-US`) : Promise.resolve(null),
    ]);
    if (!d) { console.warn('⚠️ TMDB se TV show details nahi mile -> sync skip'); return; }

    // Title HAMESHA English mein: koi bhi Hindi (ya kisi bhi non-English) show ka naam agar TMDB ke paas
    // translation na ho to native script (jaise Tamil/Telugu) mein aa sakta hai -> isliye English fetch se hi lo.
    const title = en?.name || (lang === 'en-US' ? d.name : null) || data.title || 'Unknown Title';
    const setF = (candidates: string[], value: any) => { const k = findKey(attrs, candidates); if (k && value != null) data[k] = value; };

    setF(['title'], title);
    if (!data.slug && attrs.slug) data.slug = createSlug(title);
    setF(['description'], attrs.description?.type === 'blocks' ? blocks(hindiSafe(d.overview, isHindi) || en?.overview) : (hindiSafe(d.overview, isHindi) || ''));
    setF(['metadescription'], (hindiSafe(d.overview, isHindi) || en?.overview || '').slice(0, 155));
    setF(['releasedate', 'releaseDate', 'realeaseDate', 'release_date'], d.first_air_date || null);
    setF(['tagline'], d.tagline || en?.tagline || '');
    setF(['country'], d.origin_country?.[0] || '');
    setF(['trailer_id'], d.videos?.results?.find((v: any) => v.type === 'Trailer' && v.site === 'YouTube')?.key);
    setF(['rating'], d.vote_average ?? null);
    setF(['total_votes'], d.vote_count != null ? String(d.vote_count) : '0');
    setF(['production_company'], d.production_companies?.[0]?.name || '');
    setF(['runtime'], d.episode_run_time?.[0] ? `${d.episode_run_time[0]} min` : null);

    // age_rating (enum): TMDB content rating (India -> US -> pehla), enum se match hui tabhi
    const ageKey = findKey(attrs, ['age_rating']);
    if (ageKey && attrs[ageKey]?.enum?.length) {
      const list: any[] = d.content_ratings?.results ?? [];
      const rated = (list.find((r) => r.iso_3166_1 === 'IN') || list.find((r) => r.iso_3166_1 === 'US') || list[0])?.rating;
      const m = rated ? matchEnum(rated, attrs[ageKey]) : null;
      if (m) data[ageKey] = m; else if (rated) console.log(`ℹ️ age_rating "${rated}" enum se match nahi hui (options: ${attrs[ageKey].enum.join(', ')})`);
    }

    // genres (relation): TMDB genre naam se Genre collection mein match (best-effort, na ho to skip)
    // 🔥 FIX: ye relation seedha beforeCreate ke `data` mein set ho rahi hai (Document Service `.update()` se
    // nahi), isliye yahan documentId nahi, DB ki NUMERIC id chahiye — warna "foreign key constraint fails"
    // error aata hai aur poora show create hona hi fail ho jaata hai.
    const genresKey = findKey(attrs, ['genres']);
    if (genresKey && d.genres?.length) {
      try {
        const rows = await strapi.documents(GENRE_UID).findMany({ filters: { name: { $in: d.genres.map((g: any) => g.name) } } });
        if (rows.length) data[genresKey] = rows.map((r: any) => r.id);
      } catch { /* Genre content-type na ho to chup chaap skip */ }
    }

    // seasons
    const seasonComp = findComponent(attrs, ['seasons', 'shows_seasons', 'series_seasons']);
    let seasons: any[] = [];
    let reviews: any[] = [];

    if (seasonComp && d.seasons) {
      const sAttrs = compAttrs(seasonComp.compUid);
      const valid = d.seasons.filter((s: any) => s.season_number > 0);
      setF(['total_seasons', 'seasonNumber'], valid.length);

      const details = await Promise.all(
        valid.map(async (s: any) => ({
          s,
          cur: await tmdbGet(`${TMDB_BASE_URL}/tv/${tmdbId}/season/${s.season_number}?api_key=${TMDB_API_KEY}&language=${lang}&append_to_response=credits`),
          en: lang !== 'en-US' ? await tmdbGet(`${TMDB_BASE_URL}/tv/${tmdbId}/season/${s.season_number}?api_key=${TMDB_API_KEY}&language=en-US`) : null,
        }))
      );

      const castComp = sAttrs.cast ? { attrs: compAttrs(sAttrs.cast.component) } : null;
      const crewComp = sAttrs.crew ? { attrs: compAttrs(sAttrs.crew.component) } : null;
      const epComp = sAttrs.episodes_list ? { attrs: compAttrs(sAttrs.episodes_list.component) } : null;

      const names = details.flatMap(({ cur }) => [...(cur?.credits?.cast ?? []), ...(cur?.credits?.crew ?? [])].map((p: any) => p.name));
      const celebs = await findCelebrities(names);

      seasons = details.map(({ s, cur, en: enS }) => {
        const season: any = {};
        const setS = (k: string, v: any) => { if (sAttrs[k] && v != null) season[k] = v; };
        setS('season_number', s.season_number);
        setS('season_releaseDate', s.air_date || null);
        setS('season_episodes', s.episode_count || 0);
        setS('season_rating', s.vote_average || 0);
        setS('season_votes', '0');
        if (sAttrs.season_description) {
          const overview = hindiSafe(s.overview, code === 'hi') || enS?.overview;
          season.season_description = sAttrs.season_description.type === 'blocks' ? blocks(overview) : overview || '';
        }

        if (castComp) season.cast = mapCast(cur?.credits?.cast, castComp.attrs, LIMITS.cast, LIMITS.castImg, celebs);
        if (crewComp) season.crew = mapCrew(cur?.credits?.crew, crewComp.attrs, LIMITS.crew, LIMITS.crewImg, celebs);
        if (epComp) {
          const ea = epComp.attrs;
          const numK = findKey(ea, ['episodes_number', 'episode_number']);
          const titleK = findKey(ea, ['title', 'name']);
          const descK = findKey(ea, ['description', 'overview']);
          const durK = findKey(ea, ['duration']);
          const relK = findKey(ea, ['release_date', 'air_date']);
          const ratK = findKey(ea, ['rating', 'vote_average']);
          season.episodes_list = (cur?.episodes ?? []).map((ep: any) => {
            const fb = enS?.episodes?.find((e: any) => e.episode_number === ep.episode_number);
            const e: any = {};
            if (numK) e[numK] = Number(ep.episode_number);
            if (titleK) e[titleK] = ep.name || fb?.name || '';
            if (descK) e[descK] = ep.overview || fb?.overview || '';
            if (durK) e[durK] = ep.runtime ? `${ep.runtime} min` : null;
            if (relK) e[relK] = ep.air_date || null;
            if (ratK) e[ratK] = ep.vote_average ? Number(ep.vote_average) : null;
            e._img = ep.still_path || null;
            return e;
          });
        }
        return season;
      });

      // Reviews (TMDB mein sirf series-level milte hain)
      let rv = await tmdbGet(`${TMDB_BASE_URL}/tv/${tmdbId}/reviews?api_key=${TMDB_API_KEY}&language=${lang}`);
      if (!rv?.results?.length && lang !== 'en-US') rv = await tmdbGet(`${TMDB_BASE_URL}/tv/${tmdbId}/reviews?api_key=${TMDB_API_KEY}&language=en-US`);
      reviews = (rv?.results ?? [])
        .filter((r: any) => r.content?.trim())
        .slice(0, LIMITS.reviews)
        .map((r: any) => ({
          username: r.author_details?.username || r.author || 'Anonymous',
          rating: r.author_details?.rating ?? null,
          comment: String(r.content).replace(/\r\n/g, '\n').trim().slice(0, LIMITS.reviewLen),
        }));
    }

    event.state = { ...event.state, seasons, reviews, isHindi, title, poster: d.poster_path, backdrop: d.backdrop_path, slug: data.slug || 'show', year: (d.first_air_date || '').slice(0, 4), seasonAttrKey: seasonComp?.key };
    console.log(`📦 TMDB ready: ${title} | seasons: ${seasons.length} | reviews: ${reviews.length}`);
  } catch (e: any) {
    console.error('❌ handleBefore:', e.message);
  }
}

// ==========================================
// 🚀 AFTER: 2-stage (text turant, images background)
// textOnly=true  -> Stage 1: seasons ka TEXT (cast/crew naam, episodes text, reviews raw, poster) — koi Gemini/image nahi
// textOnly=false -> Stage 2 (background): images + Hindi translation + awards + review translation
// ==========================================
async function handleAfter(event: LifecycleEvent, textOnly = false) {
  const s = event.state || {};
  const documentId = event.result?.documentId;
  if (!documentId || !s.seasonAttrKey && !s.seasons?.length && !s.poster && !s.backdrop) return;
  if (!documentId) return;
  const uid = event.model.uid;

  try {
    console.log(`⚙️ [${textOnly ? 'Stage 1: text' : 'Stage 2: images+Gemini'}] ${s.title}`);
    const data: any = {};
    const jobs: (() => Promise<void>)[] = [];
    const attach = (target: any, key: string, imgPath: string | null | undefined, name: string, size = 'w500') => {
      if (textOnly || !imgPath) return;
      jobs.push(async () => { const id = await uploadImage(imgPath, name, size); if (id) target[key] = id; });
    };

    // poster/backdrop: Stage 1 mein bhi 1 attempt taaki save turant ho, Stage 2 mein retries ke saath
    if (s.poster && !s.posterDone) { const id = await uploadImage(s.poster, `${s.slug}-poster`, 'w780', textOnly ? 1 : 3); if (id) data.poster = id; }
    if (s.backdrop && !s.backdropDone) { const id = await uploadImage(s.backdrop, `${s.slug}-backdrop`, 'w1280', textOnly ? 1 : 3); if (id) data.backdrop_poster = id; }

    const attrs = getAttrs(uid);
    const seasonKey = s.seasonAttrKey || findKey(attrs, ['seasons', 'shows_seasons', 'series_seasons']);
    const sAttrs = seasonKey ? compAttrs(attrs[seasonKey].component) : {};
    const castMedia = sAttrs.cast ? mediaField(compAttrs(sAttrs.cast.component)) : null;
    const crewMedia = sAttrs.crew ? mediaField(compAttrs(sAttrs.crew.component)) : null;
    const epMedia = sAttrs.episodes_list ? mediaField(compAttrs(sAttrs.episodes_list.component)) : null;
    const castAttrs = sAttrs.cast ? compAttrs(sAttrs.cast.component) : null;
    const crewAttrs = sAttrs.crew ? compAttrs(sAttrs.crew.component) : null;
    const reviewAttrs = sAttrs.season_reviews ? compAttrs(sAttrs.season_reviews.component) : null;
    const awardAttrs = sAttrs.awards ? compAttrs(sAttrs.awards.component) : null;

    // Gemini (translation + awards + review-translation) sirf Stage 2 (background) mein -> Stage 1 kabhi Gemini
    // ki speed par nahi atakti, poore is design ka yahi poora point hai.
    const isHindi = !!s.isHindi;
    const translationsP = (isHindi && !textOnly)
      ? translateShort([
          ...(s.seasons ?? []).flatMap((sn: any) => (sn.cast ?? []).map((p: any) => p.characterName)),
          ...(s.seasons ?? []).flatMap((sn: any) => (sn.crew ?? []).filter((p: any) => crewAttrs?.characterName?.type !== 'enumeration').map((p: any) => p.characterName)),
        ])
      : Promise.resolve(new Map<string, string>());

    const awardsP = (!textOnly && awardAttrs) ? buildAwards(s.title, s.year, isHindi) : Promise.resolve([] as any[]);

    const reviewsP = (async () => {
      if (!reviewAttrs || !s.reviews?.length) return [] as any[];
      const comments = (isHindi && GEMINI_KEY && !textOnly) ? await translateReviews(s.reviews.map((r: any) => r.comment)) : s.reviews.map((r: any) => r.comment);
      return s.reviews.map((r: any, i: number) => {
        const e: any = {};
        if (reviewAttrs.username) e.username = fitStr(r.username, reviewAttrs.username);
        if (reviewAttrs.rating) e.rating = r.rating != null ? Number(r.rating) : null;
        if (reviewAttrs.comment) e.comment = fitStr(comments[i], reviewAttrs.comment, LIMITS.reviewLen);
        return e;
      });
    })();

    const [translations, awards, reviewEntries] = await Promise.all([translationsP, awardsP, reviewsP]);
    const tr = (str: string) => translations.get(str) ?? str;

    if (seasonKey && s.seasons?.length) {
      data[seasonKey] = s.seasons.map((season: any, i: number, all: any[]) => {
        const out: any = { ...season };

        if (castAttrs && season.cast) {
          out.cast = season.cast.map(({ _img, ...p }: any) => {
            const person = { ...p, characterName: p.characterName ? tr(p.characterName) : p.characterName };
            attach(person, castMedia?.field || 'image', _img, `cast-${createSlug(p.realName || 'x')}`);
            return person;
          });
        }
        if (crewAttrs && season.crew) {
          out.crew = season.crew.map(({ _img, ...p }: any) => {
            // enum wale characterName translate nahi hote (fixed dropdown options), sirf free-text wale hote hain
            const person = crewAttrs.characterName?.type === 'enumeration' ? { ...p } : { ...p, characterName: p.characterName ? tr(p.characterName) : p.characterName };
            attach(person, crewMedia?.field || 'image', _img, `crew-${createSlug(p.realName || 'x')}`);
            return person;
          });
        }
        if (season.episodes_list) {
          let epImgs = 0;
          out.episodes_list = season.episodes_list.map(({ _img, ...ep }: any) => {
            if (_img && epImgs++ < LIMITS.epImg) attach(ep, epMedia?.field || 'image', _img, `ep-s${season.season_number}-e${ep.episodes_number ?? ''}`);
            return ep;
          });
        }
        if (reviewAttrs && reviewEntries.length) {
          const put = REVIEWS_MODE === 'all' || (REVIEWS_MODE === 'first' && i === 0) || (REVIEWS_MODE === 'last' && i === all.length - 1);
          if (put) out.season_reviews = reviewEntries.map((r: any) => ({ ...r }));
        }
        if (awardAttrs && awards.length) {
          out.awards = awards.map((a: any) => {
            const e: any = {};
            if (awardAttrs.award_category) e.award_category = fitStr(a.category, awardAttrs.award_category);
            if (awardAttrs.award_winnerName) e.award_winnerName = fitStr(a.winnerName, awardAttrs.award_winnerName);
            if (awardAttrs.award_organization) e.award_organization = fitStr(a.organization, awardAttrs.award_organization);
            if (awardAttrs.award_year) e.award_year = String(a.year || '');
            if (awardAttrs.won) e.won = !!a.won;
            return e;
          });
        }
        return out;
      });
    }

    if (jobs.length) { console.log(`⏳ Uploading ${jobs.length} images (global concurrency: ${IMAGE_CONCURRENCY})...`); await Promise.all(jobs.map((j) => j())); }

    await strapi.documents(uid as any).update({ documentId, data, status: 'draft' });

    if (textOnly) { event.state.posterDone = !!data.poster; event.state.backdropDone = !!data.backdrop_poster; console.log('✅ Stage 1 done (text saved, images/Gemini background mein aa rahe hain)'); return; }
    console.log(`✅✅ Stage 2 complete: ${s.title}`);
  } catch (e: any) {
    console.error(`❌ ERROR in ${textOnly ? 'Stage 1' : 'Stage 2'}:`, e.message);
  }
}

// ==========================================
// 🚀 HOOKS
// ==========================================
const syncing = new Set<string>();

async function afterHook(event: LifecycleEvent) {
  const docId = event.result?.documentId;
  if (!docId || !event.state?.title) return;

  if (!RUN_IN_BACKGROUND) { await handleAfter(event); return; }
  if (syncing.has(docId)) { console.warn(`⏳ [${docId}] pichla sync chal raha hai -> skip`); return; }
  syncing.add(docId);

  try { await handleAfter(event, true); } catch (e: any) { console.error('❌ Stage 1 error:', e.message); }

  console.log(`🚀 [${docId}] Stage 2 background mein shuru`);
  setImmediate(() => {
    const t0 = Date.now();
    handleAfter(event, false)
      .catch((e: any) => console.error('❌ Background sync error:', e.message))
      .finally(() => { syncing.delete(docId); console.log(`⏱️ [${docId}] Stage 2 complete: ${Math.round((Date.now() - t0) / 1000)}s`); });
  });
}

export default {
  async beforeCreate(event: LifecycleEvent) { await handleBefore(event); },
  async beforeUpdate(event: LifecycleEvent) { await handleBefore(event); },
  async afterCreate(event: LifecycleEvent) { await afterHook(event); },
  async afterUpdate(event: LifecycleEvent) { await afterHook(event); },
};