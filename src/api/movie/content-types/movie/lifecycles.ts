import axios from 'axios';
import https from 'https';
import fs from 'fs';
import path from 'path';
import os from 'os';

console.log("🚀 Movie Lifecycle TS: FINAL MODE (Parallel Images | 2-Stage Background | Safe Save)");

const MAX_CAST_LIMIT = 50;   // total kitne cast members save honge (pehle 100 tak jaate the)
const MAX_CAST_IMAGES = 10;  // in 50 mein se top 10 ki image
const MAX_CREW_LIMIT = 10;   // total kitne crew members save honge (pehle 100 tak jaate the)
const MAX_CREW_IMAGES = 10;  // in 10 mein se sabki image (top 10 = sab)
const MAX_AWARDS = 10;       // Gemini se max kitne awards
const MAX_REVIEWS = 10;      // TMDB se max kitne reviews
const MAX_REVIEW_LENGTH = 2000;

// LIVE ke liye: images background mein upload hoti hain (admin ki save request nginx/Cloudflare ke
// timeout se atke nahi). Local par sab kuch ek saath chahiye to .env: TMDB_SYNC_BACKGROUND=false
const RUN_IN_BACKGROUND = process.env.TMDB_SYNC_BACKGROUND !== 'false';
const IMAGE_CONCURRENCY = Number(process.env.IMAGE_CONCURRENCY) || 4; // ek saath kitni images upload hon

interface LifecycleEvent { 
  params: { data: Record<string, any> }; 
  state: Record<string, any>; 
  result?: Record<string, any>; 
  model: { uid: string }; 
}

const TMDB_BASE_URL = 'https://api.themoviedb.org/3';

const GEMINI_KEY = process.env.GEMINI_API_KEY?.trim() || null;
// Models order mein try hote hain (pehla fail -> agla). .env: GEMINI_MODELS="a,b"
const GEMINI_MODELS = (process.env.GEMINI_MODELS || 'gemini-3.8-flash,gemini-3.5-flash').split(',').map((m) => m.trim()).filter(Boolean);

const TMDB_BASE_URL_ALT = 'https://api.tmdb.org/3'; // main host block/slow ho to alternate host

const tmdbApi = axios.create({
  timeout: 12000, // 🔥 pehle 30000 tha: TMDB slow/down ho to admin ki save request bahut der atki rehti thi
  httpsAgent: new https.Agent({ keepAlive: true, family: 4 })
});

/** TMDB GET: chhota timeout + max 2 retries + alt host. Non-retryable errors (404 etc.) turant fail ho jaate hain. */
async function tmdbGetWithRetry(url: string, retries = 2): Promise<any> {
  const urls = [url, url.replace(TMDB_BASE_URL, TMDB_BASE_URL_ALT)];
  for (let round = 0; round < retries; round++) {
    for (const u of urls) {
      try {
        return (await tmdbApi.get(u)).data;
      } catch (err: any) {
        const status = err.response?.status;
        if (status && status < 500 && status !== 429) return null; // 401/404 -> retry se fayda nahi
      }
    }
    if (round < retries - 1) await new Promise((r) => setTimeout(r, 1000));
  }
  console.error(`❌ TMDB unreachable/timeout -> ${url.replace(/api_key=[^&]+/, 'api_key=***')}`);
  return null;
}

async function uploadOnce(imagePath: string, fileName: string, size: string): Promise<any> {
  let tmpPath = '';
  try {
    const imageUrl = `https://image.tmdb.org/t/p/${size}${imagePath}`;
    const response = await axios.get(imageUrl, { 
      responseType: 'arraybuffer', 
      timeout: 25000,
      httpsAgent: new https.Agent({ keepAlive: true, family: 4 }) 
    });
    
    const buffer = Buffer.from(response.data);
    tmpPath = path.join(os.tmpdir(), `${fileName}-${Date.now()}-${Math.random().toString(36).slice(2)}.jpg`);
    await fs.promises.writeFile(tmpPath, buffer);

    const file = {
      path: tmpPath, filepath: tmpPath, 
      name: `${fileName}.jpg`, originalFilename: `${fileName}.jpg`,   
      type: 'image/jpeg', mimetype: 'image/jpeg', size: buffer.byteLength,
    };

    const uploadService = strapi.plugin('upload').service('upload');
    const uploadedFiles = await uploadService.upload({ data: {}, files: file });
    
    return uploadedFiles?.[0]?.id || null;
  } catch (error: any) {
    console.error(`❌ Image upload failed [${fileName}]: ${error.message}`);
    return null;
  } finally {
    if (tmpPath && fs.existsSync(tmpPath)) await fs.promises.unlink(tmpPath).catch(() => {});
  }
}

/**
 * TMDB image -> Strapi media, retries ke saath. `size` chhota rakhne se download + AVIF conversion
 * dono tez hote hain — pehle hamesha "original" (2-5 MB) use hota tha, jo save ko bahut slow karta tha.
 */
async function uploadTMDBImageToStrapi(imagePath: string, fileName: string, size = 'w500', attempts = 3): Promise<any> {
  if (!imagePath) return null;
  for (let attempt = 1; attempt <= attempts; attempt++) {
    const id = await uploadOnce(imagePath, fileName, size);
    if (id) return id;
    if (attempt < attempts) await new Promise((r) => setTimeout(r, 1500 * attempt));
  }
  return null;
}

/** Ek saath max `max` async kaam chalte hain (baaki queue mein) — images sequential ki jagah parallel. */
function makeLimiter(max: number) {
  let active = 0;
  const queue: (() => void)[] = [];
  return async <T>(fn: () => Promise<T>): Promise<T> => {
    if (active >= max) await new Promise<void>((resolve) => queue.push(resolve));
    active++;
    try { return await fn(); }
    finally { active--; queue.shift()?.(); }
  };
}

const createSlug = (title: string): string => title.toLowerCase().replace(/[^a-z0-9अ-ह]+/g, '-').replace(/(^-|-$)+/g, '');

// 🔥 FIX: Hindi select hone par TMDB kabhi kabhi translation na hone par kisi teesri language
// (jaise Tamil/Telugu) ka text bhej deta hai. Aisa text Devanagari script mein nahi hota,
// isliye use dikhane ki jagah khaali chhod dete hain (koi galat/mix language screen par nahi aata).
const isDevanagari = (text: string): boolean => /[\u0900-\u097F]/.test(text);
const hindiSafe = (text: string | undefined | null, isHindi: boolean): string =>
  !text ? '' : (isHindi && !isDevanagari(text) ? '' : text);

// 🤖 Gemini JSON call: models ko order mein try karta hai (pehla fail -> agla), errors log hote hain
async function callGemini(prompt: string): Promise<any | null> {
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

/**
 * Cast ke characterName aur crew ke job title Hindi mein translate karta hai (batch mein, ek hi Gemini
 * call). Actor/crew ke asli naam (proper nouns) translate nahi hote, sirf role/job ka text.
 * Duplicate strings ek hi baar bheji jaati hain taaki prompt chhota rahe.
 */
async function translateToHindi(strings: string[]): Promise<Map<string, string>> {
  const unique = [...new Set(strings.filter((s) => s && s.trim()))];
  const map = new Map<string, string>();
  if (!unique.length) return map;

  const ai = await callGemini(
    `Translate each movie character-name / crew job-title below into natural Hindi (Devanagari script). ` +
    `Do NOT translate real people's proper names if any appear mixed in; only translate role/job/character words. ` +
    `Return ONLY valid JSON: {"items": ["...", "..."]} with exactly ${unique.length} items, same order as input.\n\n` +
    JSON.stringify(unique)
  );

  if (Array.isArray(ai?.items) && ai.items.length === unique.length) {
    unique.forEach((orig, i) => map.set(orig, ai.items[i] ? String(ai.items[i]) : orig));
  } else {
    console.warn('⚠️ Cast/crew Hindi translation fail -> English text hi rahega');
  }
  return map;
}

/**
 * Poore review comments (lambe vakya) Hindi mein translate karta hai — role/job wale short-string
 * translator se alag prompt, kyunki yahan meaning preserve karna zaroori hai, word-for-word nahi.
 */
async function translateReviewsToHindi(comments: string[]): Promise<string[]> {
  if (!comments.length) return comments;
  const ai = await callGemini(
    `Translate each movie review below into natural Hindi (Devanagari script). Preserve the meaning and tone; ` +
    `keep movie/person names unchanged. Return ONLY valid JSON: {"comments": ["...", "..."]} with exactly ` +
    `${comments.length} items, same order as input.\n\n` + JSON.stringify(comments)
  );
  if (Array.isArray(ai?.comments) && ai.comments.length === comments.length) {
    return ai.comments.map((c: any, i: number) => (c ? String(c) : comments[i]));
  }
  console.warn('⚠️ Review Hindi translation fail -> English comments hi rahenge');
  return comments;
}

// Component ke schema attributes (award ke enum fields ke liye) deta hai, path na mile to null
function getComponentAttributes(uid: string, attrPath: string[]): Record<string, any> | null {
  try {
    let model: any = (strapi as any).getModel(uid);
    for (const a of attrPath) {
      const compUid = model?.attributes?.[a]?.component;
      if (!compUid) return null;
      model = (strapi as any).getModel(compUid);
    }
    return model?.attributes ?? null;
  } catch {
    return null;
  }
}

/**
 * Field ke schema type ke hisaab se safe max length deta hai. Strapi ke "string" (short text) fields
 * ki hard limit 255 characters hoti hai chahe schema mein maxLength na likha ho — isse zyada bhejne par
 * save reject ho jaata hai. "text"/"richtext"/"blocks" (long text) mein ye limit nahi hoti.
 */
function safeMaxLength(attr: any, longTextDefault: number): number {
  if (!attr) return longTextDefault;
  if (attr.maxLength) return attr.maxLength; // schema mein explicit limit di ho to wahi sahi hai
  return attr.type === 'string' ? 255 : longTextDefault;
}

// enum ki value schema ke exact option se match karta hai (case/spacing ignore karke)
function matchEnum(value: any, attr: any): string | null {
  if (!attr?.enum?.length || value == null) return null;
  const norm = (v: any) => String(v).toLowerCase().replace(/[^a-z0-9]/g, '');
  return attr.enum.find((opt: string) => norm(opt) === norm(value)) ?? null;
}

/**
 * Gemini se movie ke real-world awards banata hai, `award` component ke schema (title/category/year/
 * name/awardStatus/iconType) ke hisaab se. Hindi select ho to title/category/name Hindi mein aate hain;
 * awardStatus/iconType hamesha schema ke enum options mein se hi (translate nahi hote, wo option-keys hain).
 */
async function buildAwards(uid: string, title: string, year: string, isHindi: boolean): Promise<any[]> {
  const attrs = getComponentAttributes(uid, ['award']);
  if (!attrs) { console.log('ℹ️ [award] schema mein nahi hai -> awards skip'); return []; }

  const statusOptions = attrs.awardStatus?.enum ?? [];
  const iconOptions = attrs.iconType?.enum ?? [];

  const ai = await callGemini(
    `List up to ${MAX_AWARDS} major real-world awards or nominations for the movie "${title}" (${year || 'unknown year'}).
For each award, give:
- title: the award's name (e.g. "Filmfare Award")
- category: the specific category (e.g. "Best Actor")
- year: the award year (YYYY)
- name: the winner/nominee (actor or movie name)
- awardStatus: exactly one of these values, unchanged: [${statusOptions.join(', ') || 'Won, Nominated'}]
- iconType: exactly one of these values, unchanged: [${iconOptions.join(', ') || 'trophy, star, medal'}]
Return ONLY JSON: {"awards":[{"title":"...","category":"...","year":"...","name":"...","awardStatus":"...","iconType":"..."}]}.
If none are known for sure, return {"awards":[]}. Do not guess.
${isHindi ? 'Write title, category and name in Hindi (Devanagari script). Keep awardStatus and iconType exactly as given (do not translate those two).' : 'Write everything in English.'}`
  );

  if (!Array.isArray(ai?.awards) || !ai.awards.length) { console.log('🏆 Gemini: koi awards nahi mile'); return []; }

  const mapped = ai.awards.slice(0, MAX_AWARDS).map((a: any) => {
    const entry: any = {};
    if (attrs.title) entry.title = String(a.title || '').substring(0, attrs.title.maxLength ?? 200);
    if (attrs.category) entry.category = String(a.category || '').substring(0, attrs.category.maxLength ?? 200);
    if (attrs.year) entry.year = String(a.year || '');
    if (attrs.name) entry.name = String(a.name || '').substring(0, attrs.name.maxLength ?? 200);
    if (attrs.awardStatus) {
      const m = matchEnum(a.awardStatus, attrs.awardStatus);
      if (m) entry.awardStatus = m; else console.warn(`⚠️ awardStatus "${a.awardStatus}" enum se match nahi hui (options: ${statusOptions.join(', ')})`);
    }
    if (attrs.iconType) {
      const m = matchEnum(a.iconType, attrs.iconType);
      if (m) entry.iconType = m; else console.warn(`⚠️ iconType "${a.iconType}" enum se match nahi hui (options: ${iconOptions.join(', ')})`);
    }
    return entry;
  });

  console.log(`🏆 Gemini awards found: ${mapped.length}`);
  return mapped;
}

async function handleBefore(event: LifecycleEvent) {
    const { data } = event.params;
    event.state = event.state || {};

    const inputId = data.tmdb_id || data.imdb_id;
    if (!inputId) return;

    if (data.duration || data.description) {
      console.log(`⚡ [Publish Bypass] Existing movie detected. Skipping TMDB fetch for fast publish!`);
      return; 
    }

    const fieldsToStrip = [
      'category', 'release_year', 'languages', 'genres', 'age_rating', 
      'rating', 'movie_reviews', 'celebrities_profiles', 'similarMovies', 
      'video', 'articles', 'author', 'poll_votes', 'where_to_watch', 
      'boxOffice', 'cast', 'crewMembers', 'award', 'movie_review'
    ];
    fieldsToStrip.forEach(field => {
      if (data[field] !== undefined) delete data[field];
    });

    const TMDB_API_KEY = process.env.TMDB_API_KEY;
    if (!TMDB_API_KEY) return;

    try {
      console.log(`🎬 1. Fetching Data for ID: ${inputId}`);
      const isHindi = data.language === 'hi';
      const langCode = isHindi ? 'hi-IN' : 'en-US';
      let tmdbId: number | null = null;

      const inputStr = String(inputId).trim();
      if (inputStr.startsWith('tt')) {
        const findUrl = `${TMDB_BASE_URL}/find/${inputStr}?api_key=${TMDB_API_KEY}&external_source=imdb_id&language=${langCode}`;
        const res = await tmdbGetWithRetry(findUrl).catch(() => null);
        if (res && res.movie_results?.length) tmdbId = res.movie_results[0].id;
      } else {
        tmdbId = Number(inputStr);
      }

      if (!tmdbId) return;

      // 🔥 FIX: Jab language Hindi (ya koi bhi non-English) ho, ek English fetch bhi parallel mein.
      // WAJAH: South Indian (ya kisi bhi) movie ka Hindi translation TMDB ke paas na ho to `title`
      // field mein wo original language (Tamil/Telugu/etc.) ka naam bhej deta hai, English nahi.
      // Title hamesha English mein chahiye -> isliye title HAMESHA is English fetch se hi aayega.
      const needsEnglishFallback = langCode !== 'en-US';

      const [details, enDetails, reviewsLang, reviewsEn] = await Promise.all([
        tmdbGetWithRetry(`${TMDB_BASE_URL}/movie/${tmdbId}?api_key=${TMDB_API_KEY}&language=${langCode}&append_to_response=credits,videos`).catch(() => null),
        needsEnglishFallback
          ? tmdbGetWithRetry(`${TMDB_BASE_URL}/movie/${tmdbId}?api_key=${TMDB_API_KEY}&language=en-US&append_to_response=credits,videos`).catch(() => null)
          : Promise.resolve(null),
        tmdbGetWithRetry(`${TMDB_BASE_URL}/movie/${tmdbId}/reviews?api_key=${TMDB_API_KEY}&language=${langCode}&page=1`).catch(() => null),
        needsEnglishFallback
          ? tmdbGetWithRetry(`${TMDB_BASE_URL}/movie/${tmdbId}/reviews?api_key=${TMDB_API_KEY}&language=en-US&page=1`).catch(() => null)
          : Promise.resolve(null),
      ]);
      
      if (!details) return;

      // TMDB reviews sirf English mein milte hain (Hindi mein lagbhag kabhi nahi) -> Hindi select hone par
      // English reviews hi lete hain, aur baad mein afterCreate mein Gemini se translate karte hain
      const reviewSource = reviewsLang?.results?.length ? reviewsLang : reviewsEn;
      const tmdbReviews = (reviewSource?.results ?? [])
        .filter((r: any) => r?.content && String(r.content).trim())
        .slice(0, MAX_REVIEWS)
        .map((r: any) => ({
          username: String(r.author_details?.username || r.author || 'Anonymous'),
          rating: r.author_details?.rating ?? null,
          comment: String(r.content).replace(/\r\n/g, '\n').trim().slice(0, MAX_REVIEW_LENGTH),
        }));
      console.log(`📝 TMDB reviews fetched: ${tmdbReviews.length}`);

      console.log(`📝 2. Setting Simple Data...`);
      data.imdb_id = details.imdb_id || data.imdb_id;
      // Title HAMESHA English mein: pehle English fetch, warna details (agar English hi thi), warna purana data
      data.title = enDetails?.title || (langCode === 'en-US' ? details.title : null) || data.title || "Unknown Title";
      if (!data.slug) data.slug = createSlug(data.title);
      data.releaseDate = details.release_date || data.releaseDate || new Date().toISOString().split('T')[0];
      // Description sirf select ki hui language mein; koi teesri/mix language nahi. Khaali ho to khaali hi rahegi.
      data.description = hindiSafe(details.overview, isHindi);
      data.duration = details.runtime ? `${details.runtime} min` : null;
      data.country = details.origin_country?.[0] || "";
      
      const trailer = details.videos?.results?.find((v: any) => v.type === 'Trailer' && v.site === 'YouTube');
      if (trailer) data.trailer_id = trailer.key;

      console.log(`🖼️ 3. Uploading Poster & Backdrop...`);
      if (details.poster_path) {
        data.poster = await uploadTMDBImageToStrapi(details.poster_path, `${data.slug}-poster`, 'w780');
      }
      if (details.backdrop_path) {
        data.backdrop = await uploadTMDBImageToStrapi(details.backdrop_path, `${data.slug}-backdrop`, 'w1280');
      }

      event.state.tmdbDetails = details;
      event.state.isHindi = isHindi;
      event.state.movieTitle = data.title;
      event.state.movieYear = (details.release_date || '').substring(0, 4);
      event.state.tmdbReviews = tmdbReviews;
      event.state.documentUid = event.model.uid;

      console.log(`✅ 4. Basic Data Ready for DB Save!`);

    } catch (error: any) {
      console.error(`❌ ERROR IN beforeCreate:`, error.message);
    }
}

// =========================================================
// STEP 2: AFTER CREATE (2-stage: text turant, images background mein)
// textOnly=true  -> Stage 1: cast/crew ka TEXT + reviews + awards + translations (koi image nahi, tez)
// textOnly=false -> Stage 2: cast/crew/poster* ki images (background)
// =========================================================
async function handleAfter(event: LifecycleEvent, textOnly = false) {
    const { tmdbDetails, isHindi, movieTitle, movieYear, tmdbReviews } = event.state || {};
    const { documentId } = event.result || {};
    const uid = event.model.uid;

    // Agar bypass hua hai (Publish ke time), toh kuch mat karo
    if (!documentId || !tmdbDetails) return;

    try {
      console.log(`⚙️ 5. [${textOnly ? "Stage 1: text" : "Stage 2: images"}] Building Components for ${movieTitle}...`);
      const updateData: any = {};

      if (tmdbDetails.budget != null || tmdbDetails.revenue != null) {
        updateData.boxOffice = [{
          budget: String(tmdbDetails.budget || 0),
          worldwideCollection: String(tmdbDetails.revenue || 0)
        }];
      }

      // Cast top 50, crew top 10 (pehle cast/crew 100 tak jaate the)
      const castRaw = (tmdbDetails.credits?.cast ?? []).slice(0, MAX_CAST_LIMIT);
      const crewRaw = (tmdbDetails.credits?.crew ?? []).slice(0, MAX_CREW_LIMIT);

      // 🔥 Gemini (translation + awards) sirf Stage 2 (background) mein chalta hai.
      // WAJAH: Gemini kabhi slow hota hai (har model ~60s tak try hota hai) — Stage 1 mein rakhne se
      // admin ki save request Gemini ki speed par atak sakti thi, jo poore is fix ka matlab hi khatam kar deta.
      // Stage 1 mein cast/crew English text ke saath turant save hote hain; Stage 2 unhe Hindi text +
      // images ke saath update kar deta hai.
      const translationsP = (isHindi && !textOnly)
        ? translateToHindi([
            ...castRaw.map((p: any) => p.character || 'Unknown'),
            ...crewRaw.map((p: any) => p.job || 'Crew'),
          ])
        : Promise.resolve(new Map<string, string>());

      // Awards Gemini se, translations ke saath parallel
      const rawReviews: any[] = tmdbReviews ?? [];
      const reviewAttrs = getComponentAttributes(uid, ['movie_review']);
      if (!reviewAttrs && rawReviews.length) console.log('ℹ️ [movie_review] schema mein nahi hai -> reviews skip');

      const reviewsP = (async () => {
        if (!reviewAttrs || !rawReviews.length) return [] as any[];
        const comments = (isHindi && GEMINI_KEY && !textOnly)
          ? await translateReviewsToHindi(rawReviews.map((r) => r.comment))
          : rawReviews.map((r) => r.comment);

        return rawReviews.map((r, i) => {
          const entry: any = {};
          if (reviewAttrs.username) entry.username = String(r.username || 'Anonymous').substring(0, safeMaxLength(reviewAttrs.username, 200));
          if (reviewAttrs.rating) entry.rating = r.rating != null ? Number(r.rating) : null;
          if (reviewAttrs.comment) entry.comment = String(comments[i] || '').substring(0, safeMaxLength(reviewAttrs.comment, MAX_REVIEW_LENGTH));
          // "movie" field: agar isi content-type se relation hai to us movie se link karo; text field hai to naam bhar do
          if (reviewAttrs.movie?.type === 'relation') {
            if (reviewAttrs.movie.target === uid) {
              const multiple = ['oneToMany', 'manyToMany'].includes(reviewAttrs.movie.relation);
              entry.movie = multiple ? [documentId] : documentId;
            } else {
              console.log(`ℹ️ [movie_review.movie] relation target "${reviewAttrs.movie.target}" is movie ki content-type se match nahi hui -> skip`);
            }
          } else if (reviewAttrs.movie && reviewAttrs.movie.type !== 'relation') {
            entry.movie = String(movieTitle || tmdbDetails.title || '').substring(0, reviewAttrs.movie.maxLength ?? 200);
          }
          return entry;
        });
      })();

      const [translations, awards, movieReviews] = await Promise.all([
        translationsP,
        textOnly ? Promise.resolve([] as any[]) : buildAwards(uid, movieTitle || tmdbDetails.title, movieYear, !!isHindi),
        reviewsP,
      ]);
      const tr = (s: string) => translations.get(s) ?? s;

      if (awards.length) updateData.award = awards;
      if (movieReviews.length) { updateData.movie_review = movieReviews; console.log(`📝 Reviews ready: ${movieReviews.length}`); }

      // Ek saath max IMAGE_CONCURRENCY images upload hoti hain (pehle ek-ek karke hoti thi, bahut slow tha)
      const limit = makeLimiter(IMAGE_CONCURRENCY);
      const uploadJobs: (() => Promise<void>)[] = [];

      if (castRaw.length) {
        console.log(`📸 Cast text: ${castRaw.length}${textOnly ? '' : ` | uploading top ${MAX_CAST_IMAGES} images`}`);
        updateData.cast = castRaw.map((p: any, i: number) => {
          const castObj: any = {
            characterName: tr(String(p.character || 'Unknown')).substring(0, 200),
            actor_name: String(p.name || 'Unknown').substring(0, 200)
          };
          if (!textOnly && i < MAX_CAST_IMAGES && p.profile_path) {
            uploadJobs.push(async () => {
              const imgId = await limit(() => uploadTMDBImageToStrapi(p.profile_path, `cast-${createSlug(p.name)}`));
              if (imgId) castObj.photo = imgId;
            });
          }
          return castObj;
        });
      }

      if (crewRaw.length) {
        console.log(`📸 Crew text: ${crewRaw.length}${textOnly ? '' : ` | uploading top ${MAX_CREW_IMAGES} images`}`);
        updateData.crewMembers = crewRaw.map((p: any, i: number) => {
          const crewObj: any = { name: `${p.name} (${tr(p.job || 'Crew')})`.substring(0, 200) };
          if (!textOnly && i < MAX_CREW_IMAGES && p.profile_path) {
            uploadJobs.push(async () => {
              const imgId = await limit(() => uploadTMDBImageToStrapi(p.profile_path, `crew-${createSlug(p.name)}`));
              if (imgId) crewObj.photo = imgId;
            });
          }
          return crewObj;
        });
      }

      if (uploadJobs.length) {
        console.log(`⏳ Uploading ${uploadJobs.length} images (concurrency: ${IMAGE_CONCURRENCY})...`);
        await Promise.all(uploadJobs.map((j) => j()));
      }

      console.log(`🔄 6. Saving Final Data to Strapi...`);
      
      await strapi.documents(uid as any).update({
        documentId: documentId,
        data: updateData,
        status: 'draft' // Safe lock
      });

      if (textOnly) {
        console.log(`✅ Stage 1 done: text/reviews/awards saved (images background mein aa rahi hain)`);
        return;
      }
      console.log(`✅✅ SUCCESS: All Required Fields, Full Text Data, and Selected Images Saved!`);

    } catch (err: any) {
      console.error(`❌ ERROR in ${textOnly ? 'Stage 1' : 'Stage 2'}:`, err.message);
    }
}

// 🚀 HOOK: Stage 1 request ke andar (tez), Stage 2 background mein (images)
async function afterHook(event: LifecycleEvent) {
  const docId = event.result?.documentId;
  if (!docId || !event.state?.tmdbDetails) return;

  if (!RUN_IN_BACKGROUND) { await handleAfter(event); return; }

  try {
    await handleAfter(event, true); // Stage 1
  } catch (e: any) {
    console.error('❌ Stage 1 error:', e.message);
  }

  console.log(`🚀 [${docId}] Stage 2 background mein shuru (images kuch der baad aayengi)`);
  setImmediate(() => {
    const t0 = Date.now();
    handleAfter(event, false)
      .catch((e: any) => console.error('❌ Background sync error:', e.message))
      .finally(() => console.log(`⏱️ [${docId}] Stage 2 complete: ${Math.round((Date.now() - t0) / 1000)}s`));
  });
}

export default {
  async beforeCreate(event: LifecycleEvent) { await handleBefore(event); },
  async afterCreate(event: LifecycleEvent) { await afterHook(event); },
};