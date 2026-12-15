import axios from 'axios';
import https from 'https';
import fs from 'fs';
import path from 'path';
import os from 'os';

// ==========================================
// 🔑 CONFIG (.env se)
// ==========================================
const TMDB_API_KEY = process.env.TMDB_API_KEY?.trim() || null;
const RAPIDAPI_KEY = process.env.RAPIDAPI_KEY?.trim() || null;
const GEMINI_KEY = process.env.GEMINI_API_KEY?.trim() || null;
// Models order mein try hote hain (pehla fail -> agla). .env: GEMINI_MODELS="a,b,c"
const GEMINI_MODELS = (process.env.GEMINI_MODELS || 'gemini-3.5-flash-lite,gemini-3.6-flash,gemini-3.8-flash,gemini-3.1-pro')
  .split(',').map((m) => m.trim()).filter(Boolean);

const RAPIDAPI_HOST = 'imdb236.p.rapidapi.com';
const TMDB_BASE_URL = 'https://api.themoviedb.org/3';
const TMDB_ALT_BASE_URL = 'https://api.tmdb.org/3'; // main host block/slow ho to alternate host

const MAX_TIMELINE_ITEMS = 50;
const MAX_OTHER_WORKS = 20;
const MAX_UPCOMING_ITEMS = 15;
const MAX_AWARDS = 15;

// LIVE: images/Gemini ka bhaari kaam background mein (admin request nginx timeout se kate nahi).
// Local par sab kuch ek saath chahiye to .env: TMDB_SYNC_BACKGROUND=false
const RUN_IN_BACKGROUND = process.env.TMDB_SYNC_BACKGROUND !== 'false';
// Ek saath kitni images upload hon. Pehle ~85 ek saath jaati thi -> live DB pool / RAM / CPU khatam ho jaate the.
const IMAGE_CONCURRENCY = Number(process.env.IMAGE_CONCURRENCY) || 4;

console.log('🌟 Celebrity Lifecycle: LIVE-SAFE (limited concurrency | 2-stage | schema-fit | no silent errors)');
console.log(`🔑 TMDB_API_KEY: ${TMDB_API_KEY ? 'set' : '❌ MISSING'} | GEMINI_API_KEY: ${GEMINI_KEY ? 'set' : 'missing'} | RAPIDAPI_KEY: ${RAPIDAPI_KEY ? 'set' : 'missing'} | background: ${RUN_IN_BACKGROUND} | image concurrency: ${IMAGE_CONCURRENCY}`);

const tmdbApi = axios.create({
  timeout: 15000,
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

// ==========================================
// 🛠️ HELPER FUNCTIONS
// ==========================================
const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms));
const hideKey = (u: string) => u.replace(/api_key=[^&]+/, 'api_key=***');
const createSlug = (title: string): string => title.toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/(^-|-$)+/g, '');

/** TMDB GET: main host + alternate host, retry. Fail par error log karke null deta hai (silent nahi). */
async function tmdbGetWithRetry(url: string, retries = 2): Promise<any> {
  const urls = [url, url.replace(TMDB_BASE_URL, TMDB_ALT_BASE_URL)];
  let lastErr: any = null;
  for (let round = 0; round < retries; round++) {
    let allTimeouts = true;
    for (const u of urls) {
      try {
        return (await tmdbApi.get(u)).data;
      } catch (err: any) {
        lastErr = err;
        const status = err.response?.status;
        if (status && status < 500 && status !== 429) {
          console.error(`❌ TMDB HTTP ${status} -> ${hideKey(u)}`);
          return null;
        }
        if (!['ECONNABORTED', 'ETIMEDOUT'].includes(err.code || '')) allTimeouts = false;
      }
    }
    if (allTimeouts) break;
    await sleep(1500);
  }
  console.error(`❌ TMDB unreachable (${lastErr?.code || lastErr?.message}) -> ${hideKey(url)}`);
  return null;
}

/** Ek saath max `max` async kaam chalte hain (baaki queue mein). */
function makeLimiter(max: number) {
  let active = 0;
  const queue: (() => void)[] = [];
  return async <T>(fn: () => Promise<T>): Promise<T> => {
    if (active >= max) await new Promise<void>((resolve) => queue.push(resolve));
    active++;
    try {
      return await fn();
    } finally {
      active--;
      queue.shift()?.();
    }
  };
}

async function uploadOnce(imagePath: string, fileName: string, size: string): Promise<any> {
  let tmpPath = '';
  try {
    const response = await axios.get(`https://image.tmdb.org/t/p/${size}${imagePath}`, {
      responseType: 'arraybuffer',
      timeout: 25000,
      headers: { 'User-Agent': 'Mozilla/5.0' },
      httpsAgent: new https.Agent({ keepAlive: true, family: 4 }),
    });
    const buffer = Buffer.from(response.data);
    tmpPath = path.join(os.tmpdir(), `${fileName}-${Date.now()}-${Math.random().toString(36).slice(2)}.jpg`);
    await fs.promises.writeFile(tmpPath, buffer);

    const file = {
      path: tmpPath, filepath: tmpPath,
      name: `${fileName}.jpg`, originalFilename: `${fileName}.jpg`,
      type: 'image/jpeg', mimetype: 'image/jpeg', size: buffer.byteLength,
    };
    const uploaded = await strapi.plugin('upload').service('upload').upload({ data: {}, files: file });
    return uploaded && uploaded.length > 0 ? uploaded[0].id : null;
  } catch (error: any) {
    // Pehle yahan error chup tha -> live par pata hi nahi chalta tha (sharp / DB pool / disk...)
    console.error(`❌ Image upload failed [${fileName}]: ${error.message}`);
    return null;
  } finally {
    if (tmpPath && fs.existsSync(tmpPath)) await fs.promises.unlink(tmpPath).catch(() => {});
  }
}

/** TMDB image -> Strapi media (numeric id), retries ke saath. */
async function uploadTMDBImageToStrapi(imagePath: string, fileName: string, size = 'w500', attempts = 3): Promise<any> {
  if (!imagePath) return null;
  for (let attempt = 1; attempt <= attempts; attempt++) {
    const id = await uploadOnce(imagePath, fileName, size);
    if (id) return id;
    if (attempt < attempts) await sleep(1500 * attempt);
  }
  return null;
}

/**
 * Data ko schema ke hisaab se fit karta hai: `string` fields (varchar 255) se lambi value kaat deta hai.
 * Local SQLite length enforce nahi karta, lekin live (Postgres/MySQL) mein "value too long" error se poora save fail ho jaata hai.
 */
function fitToSchema(uid: string, data: any): any {
  const walk = (attrs: Record<string, any>, obj: any, where: string): any => {
    if (Array.isArray(obj)) return obj.map((o) => walk(attrs, o, where));
    if (!obj || typeof obj !== 'object') return obj;
    const out: any = {};
    for (const [k, v] of Object.entries(obj)) {
      const a = attrs?.[k];
      if (a?.type === 'component' && v && typeof v === 'object') {
        out[k] = walk((strapi as any).getModel(a.component)?.attributes ?? {}, v, `${where}.${k}`);
      } else if (a?.type === 'string' && typeof v === 'string') {
        const max = a.maxLength ?? 255;
        if (v.length > max) {
          console.warn(`✂️ [${where}.${k}] ${v.length} chars > ${max} -> kaat diya (lambi value chahiye to field ko Long text banao)`);
          out[k] = v.slice(0, max - 1) + '…';
        } else out[k] = v;
      } else out[k] = v;
    }
    return out;
  };
  try {
    return walk((strapi as any).getModel(uid)?.attributes ?? {}, data, 'root');
  } catch {
    return data;
  }
}

/** Gemini JSON call: models ko order mein try karta hai, errors log hote hain. */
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

// ==========================================
// 🚀 LIFECYCLE: BEFORE
// ==========================================
async function handleBefore(event: any) {
  const { data, where } = event.params;

  // Field ka exact naam 'language' hai
  let currentLocale = 'en';
  if (data && data.language) {
    currentLocale = data.language;
  } else if (where && where.language) {
    currentLocale = where.language;
  } else {
    try {
      const ctx = (strapi as any).requestContext?.get?.();
      if (ctx?.request?.body?.language) currentLocale = ctx.request.body.language;
    } catch (e) {}
  }

  const safeLang = String(currentLocale).toLowerCase().trim();
  const isHindi = safeLang === 'hi';
  const tmdbLang = isHindi ? 'hi-IN' : 'en-US';
  event.state = { ...event.state, isHindi, tmdbLang, currentLocale: safeLang };

  const inputId = data?.tmdb_id || where?.tmdb_id;
  if (!inputId) return; // normal: tmdb_id ke bina koi sync nahi (ya ye handleAfter ka apna nested update hai)

  if (data.Bio) {
    console.log('ℹ️ Bio pehle se bhari hai -> TMDB sync skip (naya sync chahiye to Bio khaali karo)');
    return;
  }

  console.log(`🚀 BEFORE: language='${safeLang}' -> TMDB [${tmdbLang}] | ID: ${inputId}`);

  const fieldsToStrip = [
    'professions', 'industry', 'movies', 'articles', 'galleries',
    'familyDetails', 'personalLife', 'social_account', 'upcomingprojects',
    'carrerTimeline', 'otherWorks', 'awards', 'relatedCelebrity', 'category', 'author',
    'Avatar', 'profile_bg_poster',
  ];
  fieldsToStrip.forEach((field) => { if (data[field] !== undefined) delete data[field]; });

  if (!TMDB_API_KEY) { console.error('❌ TMDB_API_KEY .env mein set nahi hai (PM2 ko .env wali directory se start kiya?) -> sync skip'); return; }

  try {
    const inputStr = String(inputId).trim();
    let tmdbId: number | null = null;
    let rapidApiBio = '';
    let rapidApiName = '';
    let rapidApiBirth: any = null;

    if (inputStr.startsWith('nm')) {
      if (RAPIDAPI_KEY) {
        try {
          const rapidResponse = await axios.get(`https://${RAPIDAPI_HOST}/actors/${inputStr}`, {
            headers: { 'x-rapidapi-host': RAPIDAPI_HOST, 'x-rapidapi-key': RAPIDAPI_KEY },
            timeout: 15000, // pehle timeout nahi tha -> live par request atak sakti thi
          });
          if (rapidResponse.data) {
            rapidApiBio = rapidResponse.data.biography || '';
            rapidApiName = rapidResponse.data.name || '';
            rapidApiBirth = rapidResponse.data.birthDate || null;
          }
        } catch (err: any) {
          console.warn(`⚠️ RapidAPI fail (${err.response?.status || err.code || err.message}) -> sirf TMDB use hoga`);
        }
      }

      const res = await tmdbGetWithRetry(`${TMDB_BASE_URL}/find/${inputStr}?api_key=${TMDB_API_KEY}&external_source=imdb_id`);
      if (res?.person_results?.length > 0) {
        tmdbId = res.person_results[0].id;
      } else {
        console.warn(`⚠️ TMDB par ${inputStr} ka koi person nahi mila (upar ka ❌ error ya ID check karo) -> sync skip`);
        return;
      }
    } else {
      tmdbId = Number(inputStr);
    }

    if (!tmdbId) { console.warn('⚠️ tmdb_id valid number nahi hai -> sync skip'); return; }

    // TMDB usi language mein data dega jo select hui hai
    const details = await tmdbGetWithRetry(
      `${TMDB_BASE_URL}/person/${tmdbId}?api_key=${TMDB_API_KEY}&language=${tmdbLang}&append_to_response=external_ids,combined_credits,images`
    );
    if (!details) { console.warn('⚠️ TMDB person details nahi mile -> sync skip'); return; }

    const name = details.name || rapidApiName || data.name || 'Unknown Celebrity';
    const basic: any = {
      tmdb_id: String(tmdbId),
      name,
      Bio: details.biography || rapidApiBio || '',
      Birthdate: details.birthday || rapidApiBirth || null,
      deathDate: details.deathday || null,
      popularname: details.also_known_as?.length > 0 ? details.also_known_as[0] : '',
      tagline: details.known_for_department || '',
    };
    if (!data.Slug) basic.Slug = createSlug(name);
    Object.assign(data, fitToSchema(event.model.uid, basic)); // lambi values live DB par fail na hon

    event.state.tmdbDetails = details;
    console.log(`📦 TMDB person ready: ${name}`);
  } catch (error: any) {
    console.error('❌ ERROR IN handleBefore:', error.message);
  }
}

// ==========================================
// 🖼️ LIFECYCLE: AFTER
// textOnly=true  -> Stage 1: text data + avatar (tez, request ke andar)
// textOnly=false -> Stage 2 (ya blocking mode): saari posters + Gemini
// ==========================================
async function handleAfter(event: any, textOnly = false) {
  const { tmdbDetails, isHindi, currentLocale } = event.state || {};
  const documentId = event.result?.documentId;
  const uid = event.model.uid;

  if (!documentId || !tmdbDetails) return;

  try {
    const label = String(currentLocale || 'en').toUpperCase();
    console.log(`⚙️ ${textOnly ? 'Stage 1 (text + avatar)' : 'Stage 2 (posters + Gemini)'} [${label}] ${tmdbDetails.name}`);

    const updateData: any = {};
    const slug = tmdbDetails.name ? createSlug(tmdbDetails.name) : 'celebrity';

    // Poster uploads: concurrency limited + same poster dobara upload nahi hota
    const limit = makeLimiter(IMAGE_CONCURRENCY);
    const posterCache = new Map<string, Promise<any>>();
    const poster = (imgPath: string | null | undefined, name: string): Promise<any> => {
      if (textOnly || !imgPath) return Promise.resolve(null);
      if (!posterCache.has(imgPath)) posterCache.set(imgPath, limit(() => uploadTMDBImageToStrapi(imgPath, name, 'w500')));
      return posterCache.get(imgPath)!;
    };

    // Avatar: stage 1 mein 1 attempt (request na atke); na ho paye to stage 2 mein 3 attempts
    if (tmdbDetails.profile_path && !event.state.avatarDone) {
      const id = await uploadTMDBImageToStrapi(tmdbDetails.profile_path, `${slug}-avatar`, 'original', textOnly ? 1 : 3);
      if (id) updateData.Avatar = id;
    }
    if (!textOnly && tmdbDetails.images?.profiles?.length > 1) {
      const id = await uploadTMDBImageToStrapi(tmdbDetails.images.profiles[1].file_path, `${slug}-bg`, 'original');
      if (id) updateData.profile_bg_poster = id;
    }

    // ---------- Acting credits ----------
    const credits = tmdbDetails.combined_credits?.cast || [];
    const unwantedRoles = ['narrator', 'voice', 'cameo', 'special appearance', 'guest', 'himself', 'herself', 'uncredited', 'self', 'judge', 'host'];

    const validActingCredits = credits.filter((item: any) => {
      if (item.media_type !== 'movie' && item.media_type !== 'tv') return false;
      if (item.vote_count !== undefined && item.vote_count < 15) return false;
      if (item.character) {
        const charName = item.character.toLowerCase();
        if (unwantedRoles.some((role) => charName.includes(role) || charName === role)) return false;
      }
      if (item.order !== undefined && item.order > 4) return false;
      return true;
    });

    const today = new Date().getTime();

    const pastMovies = validActingCredits.filter((item: any) => {
      if (!item.release_date && !item.first_air_date) return false;
      return new Date(item.release_date || item.first_air_date).getTime() <= today;
    });
    pastMovies.sort((a: any, b: any) => (b.popularity || 0) - (a.popularity || 0));

    updateData.carrerTimeline = await Promise.all(
      pastMovies.slice(0, MAX_TIMELINE_ITEMS).map(async (item: any) => ({
        year: (item.release_date || item.first_air_date || '').split('-')[0],
        title: item.title || item.name,
        poster: await poster(item.poster_path, `${slug}-movie-${item.id}`),
      }))
    );

    const upcomingMovies = validActingCredits.filter((item: any) => {
      const releaseStr = item.release_date || item.first_air_date;
      if (!releaseStr) return true;
      return new Date(releaseStr).getTime() > today;
    });

    updateData.upcomingprojects = await Promise.all(
      upcomingMovies.slice(0, MAX_UPCOMING_ITEMS).map(async (item: any) => {
        const rawDate = item.release_date || item.first_air_date || '';
        return {
          title: item.title || item.name,
          role: item.character || 'Lead Actor',
          releaseDate: /^\d{4}-\d{2}-\d{2}$/.test(rawDate) ? rawDate : null,
          discription: item.overview || '',
          poster: await poster(item.poster_path, `${slug}-upcoming-${item.id}`),
        };
      })
    );

    // ---------- Crew credits ----------
    const crewCredits = tmdbDetails.combined_credits?.crew || [];
    const allowedJobs = ['Producer', 'Executive Producer', 'Director', 'Writer', 'Original Music Composer', 'Playback Singer', 'Singer', 'Music Director', 'Choreographer'];

    const validCrew = crewCredits.filter((item: any) => {
      if (item.media_type !== 'movie' && item.media_type !== 'tv') return false;
      if (item.vote_count !== undefined && item.vote_count < 10) return false;
      return allowedJobs.includes(item.job);
    });
    validCrew.sort((a: any, b: any) => new Date(b.release_date || b.first_air_date || '2099').getTime() - new Date(a.release_date || a.first_air_date || '2099').getTime());

    updateData.otherWorks = await Promise.all(
      validCrew.slice(0, MAX_OTHER_WORKS).map(async (item: any) => ({
        year: (item.release_date || item.first_air_date || '').split('-')[0],
        title: item.title || item.name,
        role: item.job,
        poster: await poster(item.poster_path, `${slug}-crew-${item.id}`),
      }))
    );

    updateData.total_movies = pastMovies.filter((i: any) => i.media_type === 'movie').length;
    updateData.total_tvshows = pastMovies.filter((i: any) => i.media_type === 'tv').length;
    updateData.personalLife = { hometown: tmdbDetails.place_of_birth || '', real_name: tmdbDetails.name || '' };

    const socials = tmdbDetails.external_ids || {};
    const socialAccounts: any[] = [];
    if (socials.instagram_id) socialAccounts.push({ platform: 'Instagram', username: socials.instagram_id, verified: true, profileurl: 'https://instagram.com/' + socials.instagram_id });
    if (socials.twitter_id) socialAccounts.push({ platform: 'Twitter', username: socials.twitter_id, verified: true, profileurl: 'https://twitter.com/' + socials.twitter_id });
    if (socials.facebook_id) socialAccounts.push({ platform: 'Facebook', username: socials.facebook_id, verified: true, profileurl: 'https://facebook.com/' + socials.facebook_id });
    if (socialAccounts.length > 0) updateData.social_account = socialAccounts;

    // ---------- 🧠 Gemini (sirf Stage 2) ----------
    if (!textOnly && GEMINI_KEY) {
      console.log(`🤖 Gemini se ${tmdbDetails.name} ki details [${isHindi ? 'HINDI' : 'ENGLISH'}]...`);

      const languageInstruction = isHindi
        ? 'IMPORTANT: You MUST provide all text values (education, religion, hobbies, award names, movie descriptions) strictly in Hindi language (Devanagari script). However, KEEP all JSON keys exactly in English.'
        : 'You MUST provide all text values strictly in English language.';

      const promptText = `Provide the following personal details for the celebrity "${tmdbDetails.name}".
Return ONLY a valid JSON object. Do not include markdown tags.
${languageInstruction}
Structure:
{
  "hindiBio": "If the language instruction says Hindi, write a 150-word detailed biography of this actor in Hindi. If English, leave blank.",
  "netWorth": "e.g., $50 Million", "religion": "e.g., Hinduism", "education": "e.g., College Name",
  "hobbies": "e.g., Reading", "nationality": "e.g., Indian",
  "height": "e.g., 5 ft 8 in", "father": "Father's name", "mother": "Mother's name",
  "spouse": "Spouse's name", "brother": "Brother's name", "sister": "Sister's name", "children": "Children's names",
  "awards": [{"name": "Award", "category": "Cat", "year": "YYYY", "project": "Movie", "won": true}]
}`;

      const aiData = await callGemini(promptText);

      if (aiData) {
        updateData.personalLife = {
          ...updateData.personalLife,
          netWorth: aiData.netWorth || '',
          religion: aiData.religion || '',
          education: aiData.education || '',
          hobbies: aiData.hobbies || '',
          nationality: aiData.nationality || '',
          height: aiData.height || '',
        };
        updateData.familyDetails = {
          father: aiData.father || '', mother: aiData.mother || '', spouse: aiData.spouse || '',
          brother: aiData.brother || '', sister: aiData.sister || '', children: aiData.children || '',
        };
        if (aiData.awards && Array.isArray(aiData.awards)) updateData.awards = aiData.awards.slice(0, MAX_AWARDS);
        if (isHindi && aiData.hindiBio && aiData.hindiBio.length > 20) updateData.Bio = aiData.hindiBio;
      }
    }

    await strapi.documents(uid as any).update({
      documentId,
      data: fitToSchema(uid, updateData),
      status: 'draft',
    });

    if (textOnly) {
      event.state.avatarDone = !!updateData.Avatar; // stage 2 mein dobara upload nahi hoga
      console.log('✅ Stage 1 done: text data + avatar save (posters/Gemini background mein aa rahe hain)');
      return;
    }

    const failedPosters = (await Promise.all([...posterCache.values()])).filter((r) => !r).length;
    console.log(`✅✅ SUCCESS: Mega Update Complete for [${label}] | posters: ${posterCache.size - failedPosters}/${posterCache.size}`);
  } catch (err: any) {
    console.error('❌ ERROR in handleAfter:', err.message);
  }
}

// ==========================================
// 🚀 HOOKS
// ==========================================
const syncing = new Set<string>(); // jin documents ka sync abhi chal raha hai (overlap roko)

async function afterHook(event: any) {
  const docId = event.result?.documentId;
  if (!docId || !event.state?.tmdbDetails) return; // handleBefore ne kuch nahi kiya (ya nested update)

  if (!RUN_IN_BACKGROUND) { await handleAfter(event); return; }

  if (syncing.has(docId)) {
    console.warn(`⏳ [${docId}] pichla sync abhi chal raha hai -> is baar skip`);
    return;
  }
  syncing.add(docId);

  try {
    await handleAfter(event, true); // Stage 1: tez, request ke andar
  } catch (e: any) {
    console.error('❌ Stage 1 error:', e.message);
  }

  console.log(`🚀 [${docId}] Stage 2 background mein shuru (posters/Gemini kuch der baad aayenge)`);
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
  async beforeCreate(event: any) { await handleBefore(event); },
  async beforeUpdate(event: any) { await handleBefore(event); },
  async afterCreate(event: any) { await afterHook(event); },
  async afterUpdate(event: any) { await afterHook(event); },
};