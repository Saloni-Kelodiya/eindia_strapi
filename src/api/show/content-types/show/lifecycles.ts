import axios from 'axios';
import https from 'https';
import fs from 'fs';
import path from 'path';
import os from 'os';

console.log('🌟 TV Shows Lifecycle: TMDB ID SYNC | 2-STAGE BACKGROUND | GLOBAL IMAGE LIMIT | SCHEMA-ADAPTIVE');

// ==========================================
// 🔑 CONFIG
// ==========================================
const TMDB_API_KEY = process.env.TMDB_API_KEY?.trim() || null;
const GEMINI_KEY = process.env.GEMINI_API_KEY?.trim() || null;
const GEMINI_MODELS = (process.env.GEMINI_MODELS || 'gemini-3.8-flash,gemini-3.5-flash').split(',').map((m) => m.trim()).filter(Boolean);

const TMDB_BASE_URL = 'https://api.themoviedb.org/3';
const TMDB_ALT_BASE_URL = 'https://api.tmdb.org/3'; // main host block/slow ho to alternate host
const CELEB_UID = 'api::celebrities-profile.celebrities-profile';
const GENRE_UID = 'api::genre.genre'; // exist na ho to genre-matching khud skip ho jaati hai

const LIMITS = {
  cast: 100, crew: 50,          // ek list mein kitne log
  castImg: 15, crewImg: 5,      // unme se kitno ki image
  epImg: 15,                    // har season ke kitne episodes ki image
  epPerSeason: 200,             // lambe serials (1000+ episodes) mein ek season ke max episodes (save slow na ho)
  reviews: 10, reviewLen: 2000, awards: 10,
};
// TMDB reviews poori series ki hoti hain (season-wise nahi): 'all' | 'first' | 'last'
const REVIEWS_MODE: 'all' | 'first' | 'last' = 'all';
// Awards sirf season ke andar field ho tab: kis season mein daalne hain
const AWARDS_MODE: 'all' | 'first' | 'last' = 'all';
const SEASON_FETCH_CONCURRENCY = 5; // ek saath max itne seasons TMDB se fetch

// LIVE: images/Gemini background mein (admin ki save request atke nahi). Local par blocking chahiye: TMDB_SYNC_BACKGROUND=false
const RUN_IN_BACKGROUND = process.env.TMDB_SYNC_BACKGROUND !== 'false';
// 🔥 GLOBAL limiter: poore Strapi process mein ek time par max itni images upload/convert hoti hain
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
const norm = (s: string) => String(s).toLowerCase().replace(/[^a-z0-9]/g, '');
const blocks = (t?: string | null) => (t?.trim() ? [{ type: 'paragraph', children: [{ type: 'text', text: t }] }] : null);

/** Items par max `limit` kaam ek saath chalte hain, order preserve rehta hai. */
async function mapLimit<T, R>(items: T[], limit: number, fn: (x: T) => Promise<R>): Promise<R[]> {
  const out: R[] = new Array(items.length);
  let i = 0;
  await Promise.all(Array.from({ length: Math.min(limit, items.length) }, async () => {
    while (i < items.length) { const idx = i++; out[idx] = await fn(items[idx]); }
  }));
  return out;
}

/** TMDB GET: chhota timeout + alt host + retry. 4xx (429 chhodkar) par turant fail. */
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

// ---------- 🔒 GLOBAL image upload queue (poore process mein shared) ----------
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

/** TMDB image -> Strapi media id. Global-limited + retries. Chhoti `size` = tez download + conversion. */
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
const compAttrs = (compUid: string): Record<string, any> => (strapi as any).getModel(compUid)?.attributes ?? {};

/** Diye candidates mein se jo pehla exact / case-insensitive / normalized match kare, uski asli key. */
function findKey(attrs: Record<string, any>, candidates: string[]): string | null {
  for (const c of candidates) if (attrs[c]) return c;
  const keys = Object.keys(attrs);
  for (const c of candidates) { const hit = keys.find((k) => k.toLowerCase() === c.toLowerCase()); if (hit) return hit; }
  for (const c of candidates) { const hit = keys.find((k) => norm(k) === norm(c)); if (hit) return hit; }
  return null;
}

/** Candidates mein se jo pehla `type: 'component'` field mile: { key, compUid }. */
function findComponent(attrs: Record<string, any>, candidates: string[]): { key: string; compUid: string } | null {
  for (const c of candidates) {
    const key = findKey(attrs, [c]);
    if (key && attrs[key]?.type === 'component') return { key, compUid: attrs[key].component };
  }
  return null;
}

/** Component ke media field ka naam + multiple flag. */
function mediaField(attrs: Record<string, any> | null): { field: string; multiple: boolean } | null {
  if (!attrs) return null;
  const entries = Object.entries(attrs).filter(([, a]: any) => a?.type === 'media');
  if (!entries.length) return null;
  const preferred = entries.find(([n]) => /image|photo|poster|still|thumb/i.test(n)) ?? entries[0];
  return { field: preferred[0], multiple: !!(preferred[1] as any).multiple };
}

/** enum value ko schema ke exact option se match karta hai (case/underscore/space ignore). */
function matchEnum(value: any, attr: any): string | null {
  if (!attr?.enum?.length || value == null) return null;
  return attr.enum.find((opt: string) => norm(opt) === norm(value)) ?? null;
}

/** "string" (short text) ki Strapi mein hidden 255-char limit hoti hai chahe maxLength na likha ho. */
function maxLen(attr: any): number {
  if (!attr) return Infinity;
  if (attr.maxLength) return attr.maxLength;
  return attr.type === 'string' ? 255 : Infinity;
}

const isNumericAttr = (a: any) => ['integer', 'biginteger', 'decimal', 'float'].includes(a?.type);

/**
 * Value ko field ke ASLI type ke hisaab se fit karta hai: integer field mein 8.7 -> 9, string ki hidden 255 limit,
 * metadescription jaisi maxLength, blocks vs plain text, enum exact match. Galat type/length par Strapi poora
 * save reject kar deta hai, isliye har jagah yahi se guzarte hain.
 */
function fit(value: any, attr: any): any {
  if (value === null || value === undefined || !attr) return value ?? null;
  const t = attr.type;
  if (['media', 'relation', 'component', 'dynamiczone'].includes(t)) return value;
  if (isNumericAttr(attr)) {
    const n = Number(value);
    if (!Number.isFinite(n)) return null;
    return ['integer', 'biginteger'].includes(t) ? Math.round(n) : n;
  }
  if (t === 'boolean') return !!value;
  if (t === 'enumeration') return matchEnum(value, attr);
  if (t === 'blocks') return typeof value === 'string' ? blocks(value) : value;
  if (t === 'date' || t === 'datetime' || t === 'time') return value;
  const s = String(value);
  const max = maxLen(attr);
  return s.length > max ? s.slice(0, max - 1) + '…' : s;
}

// ==========================================
// 🤖 Gemini: translation + awards
// ==========================================
async function translateShort(strings: string[]): Promise<Map<string, string>> {
  const unique = [...new Set(strings.filter((s) => s?.trim()))];
  const map = new Map<string, string>();
  if (!unique.length) return map;
  const ai = await gemini(
    `Translate each TV character-name or crew job-title below into natural Hindi (Devanagari). ` +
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
For each, give: category (e.g. "Best Reality Series"), winnerName (person or show name), organization (e.g. "Emmy Awards"), year (YYYY), won (true/false).
Return ONLY JSON: {"awards":[{"category":"...","winnerName":"...","organization":"...","year":"...","won":true}]}. If none known for sure, return {"awards":[]}. Do not guess.
${isHindi ? 'Write category and organization in Hindi (Devanagari). Keep winnerName and year unchanged.' : 'Write everything in English.'}`
  );
  if (!Array.isArray(ai?.awards) || !ai.awards.length) return [];
  console.log(`🏆 Gemini awards found: ${ai.awards.length}`);
  return ai.awards.slice(0, LIMITS.awards);
}

/** Gemini award ko award component ke field-shape mein badalta hai. Teen common shapes handle hote hain. */
function mapAward(a: any, at: Record<string, any>): any {
  const e: any = {};
  const put = (cands: string[], value: any) => { const k = findKey(at, cands); if (k) e[k] = fit(value, at[k]); };
  if (findKey(at, ['award_category', 'award_name'])) {
    // shape A: award_category/award_winnerName/award_organization/award_year/won
    // shape B (tv_show_awards): award_name/award_organization/award_winnername/award_year/won
    put(['award_category', 'award_name'], a.category);
    put(['award_winnerName', 'award_winnername'], a.winnerName);
    put(['award_organization'], a.organization);
    put(['award_year'], a.year);
    put(['won'], !!a.won);
  } else {
    // shape C (movie-style): title(organization)/category/year/name(winner)/awardStatus/iconType
    put(['title'], a.organization || a.category);
    put(['category'], a.category);
    put(['year'], a.year);
    put(['name'], a.winnerName);
    put(['won'], !!a.won);
    const st = findKey(at, ['awardStatus']);
    if (st) { const m = matchEnum(a.won ? 'won' : 'nominated', at[st]); if (m) e[st] = m; }
    const ic = findKey(at, ['iconType']);
    if (ic) { const m = matchEnum('trophy', at[ic]) || matchEnum('star', at[ic]); if (m) e[ic] = m; }
  }
  return e;
}

// ==========================================
// 👤 Cast/crew mapping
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

/** Kai seasons ki lists mila kar dedupe: jo zyada seasons mein aaya wo pehle (lambe serials ka main cast upar aata hai). */
function mergePeople(lists: any[][]): any[] {
  const m = new Map<number, { p: any; count: number; first: number }>();
  let order = 0;
  for (const list of lists) for (const p of list ?? []) {
    const cur = m.get(p.id);
    if (cur) cur.count++; else m.set(p.id, { p, count: 1, first: order++ });
  }
  return [...m.values()].sort((a, b) => b.count - a.count || a.first - b.first).map((x) => x.p);
}

/** Cast entries. `characterName` free text -> Hindi mein translate ho sakta hai. `_img` sirf top N ko. */
function mapCast(list: any[] = [], attrs: Record<string, any>, limit: number, imgLimit: number, celebs: Map<string, string>) {
  return list.slice(0, limit).map((p, i) => {
    const docId = celebs.get(String(p.name).toLowerCase());
    const e: any = {};
    if (attrs.characterName) e.characterName = fit(p.character || 'Unknown', attrs.characterName);
    if (attrs.realName) e.realName = fit(p.name || 'Unknown', attrs.realName);
    if (docId && attrs.celebrities_profiles) e.celebrities_profiles = [docId];
    if (attrs.profile_not_exist) e.profile_not_exist = !docId;
    e._img = i < imgLimit ? p.profile_path : null;
    return e;
  });
}

/** Crew entries. `characterName` agar enum (dropdown) hai to exact match, warna free text. */
function mapCrew(list: any[] = [], attrs: Record<string, any>, limit: number, imgLimit: number, celebs: Map<string, string>) {
  return list.slice(0, limit).map((p, i) => {
    const docId = celebs.get(String(p.name).toLowerCase());
    const e: any = {};
    if (attrs.characterName) {
      if (attrs.characterName.type === 'enumeration') {
        const m = matchEnum(p.job, attrs.characterName);
        if (m) e.characterName = m;
        else console.warn(`⚠️ crew.characterName enum se match nahi hui: "${p.job}" (options: ${attrs.characterName.enum?.join(', ')})`);
      } else {
        e.characterName = fit(p.job || 'Crew', attrs.characterName);
      }
    }
    if (attrs.realName) e.realName = fit(p.name || 'Unknown', attrs.realName);
    if (docId && attrs.celebrities_profiles) e.celebrities_profiles = [docId];
    if (attrs.profile_not_exist) e.profile_not_exist = !docId;
    e._img = i < imgLimit ? p.profile_path : null;
    return e;
  });
}

// ==========================================
// 🚀 BEFORE: TMDB se poora data lao
// ==========================================
async function handleBefore(event: LifecycleEvent) {
  const { data } = event.params;
  const tmdbIdInput = String(data.tmdb_id ?? '').trim();
  const imdbIdInput = String(data.imdb_id ?? '').trim();
  if (!tmdbIdInput && !imdbIdInput) return; // ID khaali -> normal save

  if (!TMDB_API_KEY) { console.error('❌ TMDB_API_KEY .env mein set nahi hai -> sync skip'); return; }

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
      tmdbGet(`${TMDB_BASE_URL}/tv/${tmdbId}?api_key=${TMDB_API_KEY}&language=${lang}&append_to_response=videos,content_ratings,external_ids,credits`),
      lang !== 'en-US' ? tmdbGet(`${TMDB_BASE_URL}/tv/${tmdbId}?api_key=${TMDB_API_KEY}&language=en-US`) : Promise.resolve(null),
    ]);
    if (!d) { console.warn('⚠️ TMDB se TV show details nahi mile -> sync skip'); return; }

    // Title HAMESHA English mein: translation na ho to TMDB native script (Tamil/Telugu...) bhej deta hai
    const title = en?.name || (lang === 'en-US' ? d.name : null) || data.title || 'Unknown Title';
    const setF = (candidates: string[], value: any) => { const k = findKey(attrs, candidates); if (k && value != null) data[k] = fit(value, attrs[k]); };
    const overview = hindiSafe(d.overview, isHindi) || en?.overview || '';

    setF(['title'], title);
    if (!data.slug && attrs.slug) data.slug = createSlug(title);
    setF(['description'], overview);
    setF(['metadescription'], overview);
    setF(['releasedate', 'releaseDate', 'realeaseDate', 'release_date'], d.first_air_date || null);
    setF(['tagline'], d.tagline || en?.tagline || '');
    setF(['country'], d.origin_country?.[0] || '');
    setF(['trailer_id'], d.videos?.results?.find((v: any) => v.type === 'Trailer' && v.site === 'YouTube')?.key);
    setF(['rating'], d.vote_average ?? null);
    setF(['total_votes'], d.vote_count ?? 0);
    setF(['production_company'], d.production_companies?.[0]?.name || '');
    const rt = d.episode_run_time?.[0] || d.last_episode_to_air?.runtime;
    const rtKey = findKey(attrs, ['runtime']);
    if (rtKey && rt) data[rtKey] = isNumericAttr(attrs[rtKey]) ? rt : fit(`${rt} min`, attrs[rtKey]);
    setF(['running_status'], ['Ended', 'Canceled'].includes(d.status) ? 'Completed' : 'Ongoing');
    if (!String(data.imdb_id ?? '').trim()) setF(['imdb_id'], d.external_ids?.imdb_id || null);

    // age_rating (enum): TMDB content rating (India -> US -> pehla), enum se match hui tabhi
    const ageKey = findKey(attrs, ['age_rating']);
    if (ageKey && attrs[ageKey]?.enum?.length) {
      const list: any[] = d.content_ratings?.results ?? [];
      const rated = (list.find((r) => r.iso_3166_1 === 'IN') || list.find((r) => r.iso_3166_1 === 'US') || list[0])?.rating;
      const m = rated ? matchEnum(rated, attrs[ageKey]) : null;
      if (m) data[ageKey] = m; else if (rated) console.log(`ℹ️ age_rating "${rated}" enum se match nahi hui (options: ${attrs[ageKey].enum.join(', ')})`);
    }

    // genres (relation): ye seedha beforeCreate ke data mein set hoti hai -> documentId nahi, NUMERIC id chahiye
    const genresKey = findKey(attrs, ['genres']);
    if (genresKey && d.genres?.length) {
      try {
        const rows = await strapi.documents(GENRE_UID).findMany({ filters: { name: { $in: d.genres.map((g: any) => g.name) } } });
        if (rows.length) data[genresKey] = rows.map((r: any) => r.id);
      } catch { /* Genre content-type na ho to chup chaap skip */ }
    }

    // ---------- seasons ----------
    const seasonComp = findComponent(attrs, ['seasons', 'shows_seasons', 'series_seasons', 'tv_seasons']);
    const topCastComp = findComponent(attrs, ['cast']);
    const topCrewComp = findComponent(attrs, ['crew']);
    let seasons: any[] = [];
    let topCast: any[] = [];
    let topCrew: any[] = [];
    let reviews: any[] = [];

    const valid = (d.seasons ?? []).filter((s: any) => s.season_number > 0);
    setF(['total_seasons', 'seasonNumber', 'totalSeasons'], valid.length);

    const details = await mapLimit(valid, SEASON_FETCH_CONCURRENCY, async (s: any) => ({
      s,
      cur: await tmdbGet(`${TMDB_BASE_URL}/tv/${tmdbId}/season/${s.season_number}?api_key=${TMDB_API_KEY}&language=${lang}&append_to_response=credits`),
      en: lang !== 'en-US' ? await tmdbGet(`${TMDB_BASE_URL}/tv/${tmdbId}/season/${s.season_number}?api_key=${TMDB_API_KEY}&language=en-US`) : null,
    }));
    const failed = details.filter((x) => !x.cur).map((x) => x.s.season_number);
    if (failed.length) console.error(`❌ Ye seasons TMDB se nahi aaye (inka episodes/cast khaali rahega, dobara save karo): ${failed.join(', ')}`);

    const allCast = [d.credits?.cast ?? [], ...details.map((x) => x.cur?.credits?.cast ?? [])];
    const allCrew = [d.credits?.crew ?? [], ...details.map((x) => x.cur?.credits?.crew ?? [])];
    const celebs = await findCelebrities([...allCast, ...allCrew].flat().map((p: any) => p.name));

    if (topCastComp) topCast = mapCast(mergePeople(allCast), compAttrs(topCastComp.compUid), LIMITS.cast, LIMITS.castImg, celebs);
    if (topCrewComp) topCrew = mapCrew(mergePeople(allCrew), compAttrs(topCrewComp.compUid), LIMITS.crew, LIMITS.crewImg, celebs);

    if (seasonComp) {
      const sAttrs = compAttrs(seasonComp.compUid);
      const castAttrs = sAttrs.cast ? compAttrs(sAttrs.cast.component) : null;
      const crewAttrs = sAttrs.crew ? compAttrs(sAttrs.crew.component) : null;
      const epAttrs = sAttrs.episodes_list ? compAttrs(sAttrs.episodes_list.component) : null;

      seasons = details.map(({ s, cur, en: enS }) => {
        const season: any = {};
        const setS = (k: string, v: any) => { if (sAttrs[k] && v != null) season[k] = fit(v, sAttrs[k]); };
        setS('season_number', s.season_number);
        setS('season_title', s.name || `Season ${s.season_number}`);
        setS('season_releaseDate', s.air_date || null);
        setS('season_episodes', s.episode_count || 0);
        setS('season_rating', s.vote_average || 0);
        setS('season_votes', 0);
        if (sAttrs.season_description) setS('season_description', hindiSafe(s.overview, isHindi) || enS?.overview || '');

        if (castAttrs) season.cast = mapCast(cur?.credits?.cast, castAttrs, LIMITS.cast, LIMITS.castImg, celebs);
        if (crewAttrs) season.crew = mapCrew(cur?.credits?.crew, crewAttrs, LIMITS.crew, LIMITS.crewImg, celebs);
        if (epAttrs) {
          const numK = findKey(epAttrs, ['episodes_number', 'episode_number']);
          const titleK = findKey(epAttrs, ['title', 'name']);
          const descK = findKey(epAttrs, ['description', 'overview']);
          const durK = findKey(epAttrs, ['duration', 'runtime']);
          const relK = findKey(epAttrs, ['release_date', 'air_date']);
          const ratK = findKey(epAttrs, ['rating', 'vote_average']);
          season.episodes_list = (cur?.episodes ?? []).slice(0, LIMITS.epPerSeason).map((ep: any) => {
            const fb = enS?.episodes?.find((x: any) => x.episode_number === ep.episode_number);
            const e: any = {};
            if (numK) e[numK] = fit(ep.episode_number, epAttrs[numK]);
            if (titleK) e[titleK] = fit(ep.name || fb?.name || '', epAttrs[titleK]);
            if (descK) e[descK] = fit(ep.overview || fb?.overview || '', epAttrs[descK]);
            if (durK) e[durK] = ep.runtime ? (isNumericAttr(epAttrs[durK]) ? ep.runtime : fit(`${ep.runtime} min`, epAttrs[durK])) : null;
            if (relK) e[relK] = ep.air_date || null;
            if (ratK) e[ratK] = ep.vote_average ? fit(ep.vote_average, epAttrs[ratK]) : null;
            e._img = ep.still_path || null;
            return e;
          });
        }
        return season;
      });
    }

    // ---------- reviews (TMDB mein sirf series-level) ----------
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

    event.state = {
      ...event.state, seasons, topCast, topCrew, reviews, isHindi, title,
      poster: d.poster_path, backdrop: d.backdrop_path, slug: data.slug || 'show', year: (d.first_air_date || '').slice(0, 4),
    };
    console.log(`📦 TMDB ready: ${title} | seasons: ${seasons.length} | top cast: ${topCast.length} | top crew: ${topCrew.length} | reviews: ${reviews.length}`);
  } catch (e: any) {
    console.error('❌ handleBefore:', e.message);
  }
}

// ==========================================
// 🚀 AFTER: 2-stage (text turant, images + Gemini background)
// ==========================================
async function handleAfter(event: LifecycleEvent, textOnly = false) {
  const s = event.state || {};
  const documentId = event.result?.documentId;
  if (!documentId || !s.title) return;
  const uid = event.model.uid;

  try {
    console.log(`⚙️ [${textOnly ? 'Stage 1: text' : 'Stage 2: images+Gemini'}] ${s.title}`);
    const data: any = {};
    const jobs: (() => Promise<void>)[] = [];

    // Same image (jaise ek actor kai seasons mein) sirf ek baar upload hoti hai
    const cache = new Map<string, Promise<any>>();
    const up = (imgPath: string, name: string, size = 'w500', attempts = 3) => {
      const k = `${imgPath}|${size}`;
      if (!cache.has(k)) cache.set(k, uploadImage(imgPath, name, size, attempts));
      return cache.get(k)!;
    };
    const attach = (target: any, media: { field: string; multiple: boolean } | null, imgPath: string | null | undefined, name: string) => {
      if (textOnly || !imgPath || !media) return;
      jobs.push(async () => { const id = await up(imgPath, name); if (id) target[media.field] = media.multiple ? [id] : id; });
    };

    const attrs = getAttrs(uid);

    // poster/backdrop: Stage 1 mein bhi 1 attempt (save turant ho), Stage 2 mein retries ke saath
    const posterKey = findKey(attrs, ['poster']);
    const backdropKey = findKey(attrs, ['backdrop_poster', 'backdrop']);
    if (posterKey && s.poster && !s.posterDone) { const id = await up(s.poster, `${s.slug}-poster`, 'w780', textOnly ? 1 : 3); if (id) data[posterKey] = id; }
    if (backdropKey && s.backdrop && !s.backdropDone) { const id = await up(s.backdrop, `${s.slug}-backdrop`, 'w1280', textOnly ? 1 : 3); if (id) data[backdropKey] = id; }

    // ---------- destinations schema se ----------
    const seasonComp = findComponent(attrs, ['seasons', 'shows_seasons', 'series_seasons', 'tv_seasons']);
    const sAttrs = seasonComp ? compAttrs(seasonComp.compUid) : {};
    const topCastComp = findComponent(attrs, ['cast']);
    const topCrewComp = findComponent(attrs, ['crew']);
    const castAttrs = sAttrs.cast ? compAttrs(sAttrs.cast.component) : null;
    const crewAttrs = sAttrs.crew ? compAttrs(sAttrs.crew.component) : null;
    const topCastAttrs = topCastComp ? compAttrs(topCastComp.compUid) : null;
    const topCrewAttrs = topCrewComp ? compAttrs(topCrewComp.compUid) : null;
    const castMedia = mediaField(castAttrs), crewMedia = mediaField(crewAttrs);
    const topCastMedia = mediaField(topCastAttrs), topCrewMedia = mediaField(topCrewAttrs);
    const epMedia = sAttrs.episodes_list ? mediaField(compAttrs(sAttrs.episodes_list.component)) : null;

    // reviews: season ke andar ho to wahan, warna top-level component
    const seasonRevKey = findKey(sAttrs, ['season_reviews', 'reviews']);
    const seasonRevAttrs = seasonRevKey && sAttrs[seasonRevKey]?.type === 'component' ? compAttrs(sAttrs[seasonRevKey].component) : null;
    const topRevComp = seasonRevAttrs ? null : findComponent(attrs, ['season_reviews', 'show_reviews', 'tv_reviews']);
    const reviewAttrs = seasonRevAttrs ?? (topRevComp ? compAttrs(topRevComp.compUid) : null);

    // awards: top-level component ho to wahan, warna season ke andar
    const topAwardComp = findComponent(attrs, ['tv_show_awards', 'awards', 'award']);
    const seasonAwardKey = !topAwardComp ? findKey(sAttrs, ['awards', 'award']) : null;
    const seasonAwardAttrs = seasonAwardKey && sAttrs[seasonAwardKey]?.type === 'component' ? compAttrs(sAttrs[seasonAwardKey].component) : null;
    const awardAttrs = topAwardComp ? compAttrs(topAwardComp.compUid) : seasonAwardAttrs;

    // ---------- Gemini: sirf Stage 2 (background) mein -> Stage 1 kabhi Gemini ki speed par nahi atakta ----------
    const isHindi = !!s.isHindi;
    const freeTextCrew = (a: Record<string, any> | null) => a?.characterName && a.characterName.type !== 'enumeration';
    const translationsP = (isHindi && !textOnly)
      ? translateShort([
          ...(s.seasons ?? []).flatMap((sn: any) => (sn.cast ?? []).map((p: any) => p.characterName)),
          ...(s.seasons ?? []).flatMap((sn: any) => (freeTextCrew(crewAttrs) ? (sn.crew ?? []).map((p: any) => p.characterName) : [])),
          ...(s.topCast ?? []).map((p: any) => p.characterName),
          ...(freeTextCrew(topCrewAttrs) ? (s.topCrew ?? []).map((p: any) => p.characterName) : []),
        ])
      : Promise.resolve(new Map<string, string>());
    const awardsP = (!textOnly && awardAttrs) ? buildAwards(s.title, s.year, isHindi) : Promise.resolve([] as any[]);
    const reviewsP = (async () => {
      if (!reviewAttrs || !s.reviews?.length) return [] as any[];
      const comments = (isHindi && GEMINI_KEY && !textOnly) ? await translateReviews(s.reviews.map((r: any) => r.comment)) : s.reviews.map((r: any) => r.comment);
      return s.reviews.map((r: any, i: number) => {
        const e: any = {};
        if (reviewAttrs.username) e.username = fit(r.username, reviewAttrs.username);
        if (reviewAttrs.rating) e.rating = r.rating != null ? fit(r.rating, reviewAttrs.rating) : null;
        if (reviewAttrs.comment) e.comment = fit(comments[i], reviewAttrs.comment);
        return e;
      });
    })();

    const [translations, awards, reviewEntries] = await Promise.all([translationsP, awardsP, reviewsP]);
    const tr = (str: string) => translations.get(str) ?? str;

    // ---------- top-level cast / crew ----------
    const finishPerson = (p: any, media: { field: string; multiple: boolean } | null, prefix: string, translate: boolean) => {
      const { _img, ...rest } = p;
      const person = translate && rest.characterName ? { ...rest, characterName: tr(rest.characterName) } : { ...rest };
      attach(person, media, _img, `${prefix}-${createSlug(rest.realName || 'x')}`);
      return person;
    };
    if (topCastComp && s.topCast?.length) data[topCastComp.key] = s.topCast.map((p: any) => finishPerson(p, topCastMedia, 'cast', true));
    if (topCrewComp && s.topCrew?.length) data[topCrewComp.key] = s.topCrew.map((p: any) => finishPerson(p, topCrewMedia, 'crew', !!freeTextCrew(topCrewAttrs)));

    // ---------- top-level awards / reviews ----------
    if (topAwardComp && awards.length) data[topAwardComp.key] = awards.map((a: any) => mapAward(a, awardAttrs!));
    if (topRevComp && reviewEntries.length) data[topRevComp.key] = reviewEntries;

    // ---------- seasons ----------
    if (seasonComp && s.seasons?.length) {
      const pickSeason = (mode: string, i: number, n: number) => mode === 'all' || (mode === 'first' && i === 0) || (mode === 'last' && i === n - 1);
      data[seasonComp.key] = s.seasons.map((season: any, i: number, all: any[]) => {
        const out: any = { ...season };
        if (castAttrs && season.cast) out.cast = season.cast.map((p: any) => finishPerson(p, castMedia, 'cast', true));
        if (crewAttrs && season.crew) out.crew = season.crew.map((p: any) => finishPerson(p, crewMedia, 'crew', !!freeTextCrew(crewAttrs)));
        if (season.episodes_list) {
          let epImgs = 0;
          out.episodes_list = season.episodes_list.map(({ _img, ...ep }: any) => {
            if (_img && epImgs++ < LIMITS.epImg) attach(ep, epMedia, _img, `ep-s${season.season_number}-e${ep.episodes_number ?? ep.episode_number ?? ''}`);
            return ep;
          });
        }
        if (seasonRevKey && seasonRevAttrs && reviewEntries.length && pickSeason(REVIEWS_MODE, i, all.length)) out[seasonRevKey] = reviewEntries.map((r: any) => ({ ...r }));
        if (seasonAwardKey && seasonAwardAttrs && awards.length && pickSeason(AWARDS_MODE, i, all.length)) out[seasonAwardKey] = awards.map((a: any) => mapAward(a, seasonAwardAttrs));
        return out;
      });
    }

    if (jobs.length) {
      console.log(`⏳ Uploading ${jobs.length} images (global concurrency: ${IMAGE_CONCURRENCY})...`);
      await Promise.all(jobs.map((j) => j()));
    }

    await strapi.documents(uid as any).update({ documentId, data, status: 'draft' });

    if (textOnly) {
      event.state.posterDone = !!(posterKey && data[posterKey]);
      event.state.backdropDone = !!(backdropKey && data[backdropKey]);
      console.log('✅ Stage 1 done (text saved, images/Gemini background mein aa rahe hain)');
      return;
    }
    const failed = (await Promise.all([...cache.values()])).filter((r) => !r).length;
    console.log(`✅✅ Stage 2 complete: ${s.title} | unique images: ${cache.size - failed}/${cache.size}${failed ? ' (⚠️ ' + failed + ' fail -> dobara save karke retry kar sakte ho)' : ''}`);
  } catch (e: any) {
    console.error(`❌ ERROR in ${textOnly ? 'Stage 1' : 'Stage 2'}:`, e.message);
  }
}

// ==========================================
// 🚀 HOOKS
// ==========================================
const syncing = new Set<string>(); // overlap roko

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