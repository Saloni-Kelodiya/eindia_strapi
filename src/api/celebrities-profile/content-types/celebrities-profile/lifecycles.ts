import axios from 'axios';
import https from 'https';
import fs from 'fs';
import path from 'path';
import os from 'os';

// ==========================================
// 🔑 KEYS DIRECTLY FROM .ENV
// ==========================================
const TMDB_API_KEY = process.env.TMDB_API_KEY ? process.env.TMDB_API_KEY.trim() : null;
const RAPIDAPI_KEY = process.env.RAPIDAPI_KEY ? process.env.RAPIDAPI_KEY.trim() : null;
const GEMINI_KEY = process.env.GEMINI_API_KEY ? process.env.GEMINI_API_KEY.trim() : null;

const RAPIDAPI_HOST = 'imdb236.p.rapidapi.com';
const TMDB_BASE_URL = 'https://api.themoviedb.org/3';

const MAX_TIMELINE_ITEMS = 50; 
const MAX_OTHER_WORKS = 20;
const MAX_UPCOMING_ITEMS = 15; 
const MAX_AWARDS = 15;

console.log("🌟 Celebrity Lifecycle: EXACT 'LANGUAGE' FIELD FIX | TS");

const tmdbApi = axios.create({
  timeout: 30000,
  httpsAgent: new https.Agent({ keepAlive: true, family: 4 })
});

// ==========================================
// 🛠️ HELPER FUNCTIONS
// ==========================================
async function tmdbGetWithRetry(url: string, retries = 3): Promise<any> {
  for (let i = 0; i < retries; i++) {
    try {
      const response = await tmdbApi.get(url);
      return response.data;
    } catch (err: any) {
      if (i === retries - 1) throw err;
      await new Promise((resolve) => setTimeout(resolve, 2000));
    }
  }
}

async function uploadTMDBImageToStrapi(imagePath: string, fileName: string): Promise<any> {
  if (!imagePath) return null;
  let tmpPath = '';
  try {
    const imageUrl = 'https://image.tmdb.org/t/p/original' + imagePath;
    const response = await axios.get(imageUrl, {
      responseType: 'arraybuffer',
      timeout: 25000,
      httpsAgent: new https.Agent({ keepAlive: true, family: 4 })
    });

    const buffer = Buffer.from(response.data);
    tmpPath = path.join(os.tmpdir(), fileName + '-' + Date.now() + '.jpg');
    await fs.promises.writeFile(tmpPath, buffer);

    const file = {
      path: tmpPath, filepath: tmpPath,
      name: fileName + '.jpg', originalFilename: fileName + '.jpg',
      type: 'image/jpeg', mimetype: 'image/jpeg', size: buffer.byteLength,
    };

    const uploadService = strapi.plugin('upload').service('upload');
    const uploadedFiles = await uploadService.upload({ data: {}, files: file });

    return uploadedFiles && uploadedFiles.length > 0 ? uploadedFiles[0].id : null;
  } catch (error) {
    return null;
  } finally {
    if (tmpPath && fs.existsSync(tmpPath)) await fs.promises.unlink(tmpPath).catch(() => { });
  }
}

const createSlug = (title: string): string => title.toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/(^-|-$)+/g, '');

// ==========================================
// 🚀 LIFECYCLE: BEFORE 
// ==========================================
async function handleBefore(event: any) {
  const { data, where } = event.params;
  
  // 🚀 FIX: Aapki photo ke mutabik field ka exact naam 'language' hai
  let currentLocale = 'en'; 
  
  if (data && data.language) {
      currentLocale = data.language;
  } else if (where && where.language) {
      currentLocale = where.language;
  } else {
      try {
          const ctx = (strapi as any).requestContext?.get?.();
          if (ctx?.request?.body?.language) {
              currentLocale = ctx.request.body.language;
          }
      } catch (e) {}
  }

  const safeLang = String(currentLocale).toLowerCase().trim();
  const isHindi = safeLang === 'hi';
  const tmdbLang = isHindi ? 'hi-IN' : 'en-US';
  
  event.state = { ...event.state, isHindi, tmdbLang, currentLocale: safeLang };

  console.log("==========================================");
  console.log(`🚀 BEFORE TRIGGERED: Field 'language' selected as -> [${safeLang}]`);
  console.log(`📡 TMDB WILL FETCH IN -> [${tmdbLang}]`);
  console.log("==========================================");

  const inputId = data?.tmdb_id || where?.tmdb_id; 
  if (!inputId) return;

  if (data.Bio) return;

  const fieldsToStrip = [
    'professions', 'industry', 'movies', 'articles', 'galleries',
    'familyDetails', 'personalLife', 'social_account', 'upcomingprojects',
    'carrerTimeline', 'otherWorks', 'awards', 'relatedCelebrity', 'category', 'author',
    'Avatar', 'profile_bg_poster'
  ];
  fieldsToStrip.forEach(field => {
    if (data[field] !== undefined) delete data[field];
  });

  if (!TMDB_API_KEY) return;

  try {
    const inputStr = String(inputId).trim();
    let tmdbId: number | null = null;
    let rapidApiBio = "";
    let rapidApiName = "";
    let rapidApiBirth = null;

    if (inputStr.startsWith('nm')) {
      if (RAPIDAPI_KEY) {
        try {
          const rapidResponse = await axios.get(`https://${RAPIDAPI_HOST}/actors/${inputStr}`, {
            headers: { 'x-rapidapi-host': RAPIDAPI_HOST, 'x-rapidapi-key': RAPIDAPI_KEY }
          });
          if (rapidResponse.data) {
             rapidApiBio = rapidResponse.data.biography || "";
             rapidApiName = rapidResponse.data.name || "";
             rapidApiBirth = rapidResponse.data.birthDate || null;
          }
        } catch (err: any) { }
      }

      const findUrl = TMDB_BASE_URL + '/find/' + inputStr + '?api_key=' + TMDB_API_KEY + '&external_source=imdb_id';
      const res = await tmdbGetWithRetry(findUrl).catch(() => null);
      if (res && res.person_results && res.person_results.length > 0) {
        tmdbId = res.person_results[0].id;
      } else {
        return;
      }
    } else {
      tmdbId = Number(inputStr);
    }

    if (!tmdbId) return;

    // TMDB strictly usi language mein data dega jo select hui hai
    const fetchUrl = TMDB_BASE_URL + '/person/' + tmdbId + '?api_key=' + TMDB_API_KEY + '&language=' + tmdbLang + '&append_to_response=external_ids,combined_credits,images';
    
    const details = await tmdbGetWithRetry(fetchUrl).catch(() => null);
    if (!details) return;

    data.tmdb_id = String(tmdbId);
    data.name = details.name || rapidApiName || data.name || "Unknown Celebrity";
    if (!data.Slug) data.Slug = createSlug(data.name);
    
    data.Bio = details.biography || rapidApiBio || "";
    data.Birthdate = details.birthday || rapidApiBirth || null;
    data.deathDate = details.deathday || null;
    data.popularname = (details.also_known_as && details.also_known_as.length > 0) ? details.also_known_as[0] : "";
    data.tagline = details.known_for_department || "";

    event.state.tmdbDetails = details;

  } catch (error: any) {
    console.error("❌ ERROR IN handleBefore:", error.message);
  }
}

// ==========================================
// 🖼️ LIFECYCLE: AFTER 
// ==========================================
async function handleAfter(event: any) {
  const { tmdbDetails, isHindi, currentLocale } = event.state || {};
  const { documentId } = event.result || {};
  const uid = event.model.uid;

  if (!documentId || !tmdbDetails) return;

  try {
    console.log(`⚙️ 2. Uploading Images & Filtering Movies for [${currentLocale.toUpperCase()}]...`);
    const updateData: any = {}; 
    const slug = tmdbDetails.name ? createSlug(tmdbDetails.name) : 'celebrity';

    if (tmdbDetails.profile_path) {
      updateData.Avatar = await uploadTMDBImageToStrapi(tmdbDetails.profile_path, slug + '-avatar');
    }
    if (tmdbDetails.images && tmdbDetails.images.profiles && tmdbDetails.images.profiles.length > 1) {
      updateData.profile_bg_poster = await uploadTMDBImageToStrapi(tmdbDetails.images.profiles[1].file_path, slug + '-bg');
    }

    const credits = tmdbDetails.combined_credits?.cast || [];
    const unwantedRoles = ['narrator', 'voice', 'cameo', 'special appearance', 'guest', 'himself', 'herself', 'uncredited', 'self', 'judge', 'host'];
    
    const validActingCredits = credits.filter((item: any) => {
      if (item.media_type !== 'movie' && item.media_type !== 'tv') return false;
      if (item.vote_count !== undefined && item.vote_count < 15) return false;
      if (item.character) {
        const charName = item.character.toLowerCase();
        if (unwantedRoles.some(role => charName.includes(role) || charName === role)) return false;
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

    const top50Movies = pastMovies.slice(0, MAX_TIMELINE_ITEMS);
    updateData.carrerTimeline = await Promise.all(top50Movies.map(async (item: any) => {
      let posterId = await uploadTMDBImageToStrapi(item.poster_path, slug + '-movie-' + item.id);
      return { 
        year: (item.release_date || item.first_air_date || '').split('-')[0], 
        title: item.title || item.name, 
        poster: posterId 
      };
    }));

    const upcomingMovies = validActingCredits.filter((item: any) => {
      const releaseStr = item.release_date || item.first_air_date;
      if (!releaseStr) return true; 
      return new Date(releaseStr).getTime() > today;
    });

    let formattedUpcoming = await Promise.all(upcomingMovies.slice(0, MAX_UPCOMING_ITEMS).map(async (item: any) => {
      let posterId = await uploadTMDBImageToStrapi(item.poster_path, slug + '-upcoming-' + item.id);
      
      let rawDate = item.release_date || item.first_air_date || '';
      let safeDate = /^\d{4}-\d{2}-\d{2}$/.test(rawDate) ? rawDate : null;

      return { 
        title: item.title || item.name, 
        role: item.character || 'Lead Actor', 
        releaseDate: safeDate, 
        discription: item.overview || '', 
        poster: posterId 
      };
    }));

    const crewCredits = tmdbDetails.combined_credits?.crew || [];
    const allowedJobs = ['Producer', 'Executive Producer', 'Director', 'Writer', 'Original Music Composer', 'Playback Singer', 'Singer', 'Music Director', 'Choreographer'];

    const validCrew = crewCredits.filter((item: any) => {
      if (item.media_type !== 'movie' && item.media_type !== 'tv') return false;
      if (item.vote_count !== undefined && item.vote_count < 10) return false;
      return allowedJobs.includes(item.job);
    });

    validCrew.sort((a: any, b: any) => new Date(b.release_date || b.first_air_date || "2099").getTime() - new Date(a.release_date || a.first_air_date || "2099").getTime());

    const topOtherWorks = validCrew.slice(0, MAX_OTHER_WORKS);
    updateData.otherWorks = await Promise.all(topOtherWorks.map(async (item: any) => {
      let posterId = await uploadTMDBImageToStrapi(item.poster_path, slug + '-crew-' + item.id);
      return { 
        year: (item.release_date || item.first_air_date || '').split('-')[0], 
        title: item.title || item.name, 
        role: item.job, 
        poster: posterId 
      };
    }));

    updateData.total_movies = pastMovies.filter((i: any) => i.media_type === 'movie').length;
    updateData.total_tvshows = pastMovies.filter((i: any) => i.media_type === 'tv').length;
    
    updateData.personalLife = { hometown: tmdbDetails.place_of_birth || "", real_name: tmdbDetails.name || "" };

    const socials = tmdbDetails.external_ids || {};
    const socialAccounts = [];
    if (socials.instagram_id) socialAccounts.push({ platform: 'Instagram', username: socials.instagram_id, verified: true, profileurl: 'https://instagram.com/' + socials.instagram_id });
    if (socials.twitter_id) socialAccounts.push({ platform: 'Twitter', username: socials.twitter_id, verified: true, profileurl: 'https://twitter.com/' + socials.twitter_id });
    if (socials.facebook_id) socialAccounts.push({ platform: 'Facebook', username: socials.facebook_id, verified: true, profileurl: 'https://facebook.com/' + socials.facebook_id });
    if (socialAccounts.length > 0) updateData.social_account = socialAccounts;

    // ==========================================
    // 🧠 3. GEMINI AI 
    // ==========================================
    const GEMINI_KEY = process.env.GEMINI_API_KEY ? process.env.GEMINI_API_KEY.trim() : null;
    
    if (GEMINI_KEY) {
      console.log(`🤖 Asking Gemini AI for ${tmdbDetails.name}'s details in [${isHindi ? 'HINDI' : 'ENGLISH'}]...`);
      
      const languageInstruction = isHindi ? 
        "IMPORTANT: You MUST provide all text values (education, religion, hobbies, award names, movie descriptions) strictly in Hindi language (Devanagari script). However, KEEP all JSON keys exactly in English." 
        : "You MUST provide all text values strictly in English language.";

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

      const modelsToTry = [
        "gemini-3.5-flash-lite", 
        "gemini-3.6-flash", 
        "gemini-3.8-flash", 
        "gemini-3.1-pro",
        "gemini-1.5-flash"
      ];
      
      let aiData = null;

      for (const model of modelsToTry) {
        try {
          const geminiUrl = `https://generativelanguage.googleapis.com/v1beta/models/${model}:generateContent?key=${GEMINI_KEY}`;
          const requestBody = {
            contents: [{ parts: [{ text: promptText }] }],
            generationConfig: { responseMimeType: "application/json" }
          };

          const aiResponse = await axios.post(geminiUrl, requestBody, { headers: { "Content-Type": "application/json" } });
          
          let aiText = aiResponse.data.candidates[0].content.parts[0].text;
          
          aiText = aiText.replace(/```json/gi, '').replace(/```/gi, '').trim();
          aiData = JSON.parse(aiText);
          break;
          
        } catch (aiErr: any) {}
      }

      if (aiData) {
        updateData.personalLife = {
          ...updateData.personalLife,
          netWorth: aiData.netWorth || "", 
          religion: aiData.religion || "", 
          education: aiData.education || "",
          hobbies: aiData.hobbies || "", 
          nationality: aiData.nationality || "", 
          height: aiData.height || ""
        };

        updateData.familyDetails = {
          father: aiData.father || "", mother: aiData.mother || "", spouse: aiData.spouse || "",
          brother: aiData.brother || "", sister: aiData.sister || "", children: aiData.children || ""
        };

        if (aiData.awards && Array.isArray(aiData.awards)) {
          updateData.awards = aiData.awards.slice(0, 15); 
        }

        if (isHindi && aiData.hindiBio && aiData.hindiBio.length > 20) {
           updateData.Bio = aiData.hindiBio;
        }
      }
    }

    updateData.upcomingprojects = formattedUpcoming.slice(0, MAX_UPCOMING_ITEMS);
    
    await strapi.documents(uid as any).update({
      documentId: documentId,
      data: updateData,
      status: 'draft'
    });

    console.log(`✅✅ SUCCESS: Mega Update Complete for [${currentLocale.toUpperCase()}]!`);

  } catch (err: any) {
    console.error("❌ ERROR in handleAfter:", err.message);
  }
}

export default {
  async beforeCreate(event: any) { await handleBefore(event); },
  async beforeUpdate(event: any) { await handleBefore(event); },
  async afterCreate(event: any) { await handleAfter(event); },
  async afterUpdate(event: any) { await handleAfter(event); }
};