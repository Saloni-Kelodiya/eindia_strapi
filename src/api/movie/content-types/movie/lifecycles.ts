import axios from 'axios';
import https from 'https';
import fs from 'fs';
import path from 'path';
import os from 'os';

console.log("🚀 Movie Lifecycle TS: FINAL MODE (Instant Publish & Safe Save)");

const MAX_CAST_IMAGES = 10; 
const MAX_CREW_IMAGES = 5; 
const MAX_DATA_LIMIT = 100; 

interface LifecycleEvent { 
  params: { data: Record<string, any> }; 
  state: Record<string, any>; 
  result?: Record<string, any>; 
  model: { uid: string }; 
}

const TMDB_BASE_URL = 'https://api.themoviedb.org/3';
const GENRE_UID = 'api::genre.genre';

const tmdbApi = axios.create({
  timeout: 30000,
  httpsAgent: new https.Agent({ keepAlive: true, family: 4 })
});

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

async function fetchOMDBAwards(imdbId: string, apiKey: string) {
  try {
    if (!imdbId || !imdbId.startsWith('tt')) return null;
    const response = await axios.get(`http://www.omdbapi.com/?i=${imdbId}&apikey=${apiKey}`);
    if (response.data && response.data.Awards && response.data.Awards !== 'N/A') return response.data.Awards;
    return null;
  } catch (error) {
    return null;
  }
}

async function uploadTMDBImageToStrapi(imagePath: string, fileName: string) {
  if (!imagePath) return null;
  let tmpPath = '';
  try {
    const imageUrl = `https://image.tmdb.org/t/p/original${imagePath}`;
    const response = await axios.get(imageUrl, { 
      responseType: 'arraybuffer', 
      timeout: 25000,
      httpsAgent: new https.Agent({ keepAlive: true, family: 4 }) 
    });
    
    const buffer = Buffer.from(response.data);
    tmpPath = path.join(os.tmpdir(), `${fileName}-${Date.now()}.jpg`);
    await fs.promises.writeFile(tmpPath, buffer);

    const file = {
      path: tmpPath, filepath: tmpPath, 
      name: `${fileName}.jpg`, originalFilename: `${fileName}.jpg`,   
      type: 'image/jpeg', mimetype: 'image/jpeg', size: buffer.byteLength,
    };

    const uploadService = strapi.plugin('upload').service('upload');
    const uploadedFiles = await uploadService.upload({ data: {}, files: file });
    
    return uploadedFiles?.[0]?.id || null;
  } catch (error) {
    return null;
  } finally {
    if (tmpPath && fs.existsSync(tmpPath)) await fs.promises.unlink(tmpPath).catch(() => {});
  }
}

const createSlug = (title: string): string => title.toLowerCase().replace(/[^a-z0-9अ-ह]+/g, '-').replace(/(^-|-$)+/g, '');

export default {
  // =========================================================
  // STEP 1: BEFORE CREATE
  // =========================================================
  async beforeCreate(event: LifecycleEvent) {
    const { data } = event.params;
    event.state = event.state || {};

    const inputId = data.tmdb_id || data.imdb_id;
    if (!inputId) return;

    // 🔥 PUBLISH GUARD: Ye code check karega ki agar duration ya description pehle se maujud hai,
    // iska matlab aap entry Publish kar rahe ho. Toh TMDB ko touch mat karo, Publish INSTANT ho jayega!
    if (data.duration || data.description) {
      console.log(`⚡ [Publish Bypass] Existing movie detected. Skipping TMDB fetch for fast publish!`);
      return; 
    }

    // Nayi movie ke waqt DB ko crash hone se bachane ke liye UI objects hata diye.
    // Publish ya Update ke time pe ye logic trigger hi nahi hoga.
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
    const OMDB_API_KEY = process.env.OMDB_API_KEY; 
    if (!TMDB_API_KEY) return;

    try {
      console.log(`🎬 1. Fetching Data for ID: ${inputId}`);
      const langCode = data.language === 'hi' ? 'hi-IN' : 'en-US';
      let tmdbId: number | null = null;
      let actualImdbId = data.imdb_id || "";

      const inputStr = String(inputId).trim();
      if (inputStr.startsWith('tt')) {
        const findUrl = `${TMDB_BASE_URL}/find/${inputStr}?api_key=${TMDB_API_KEY}&external_source=imdb_id&language=${langCode}`;
        const res = await tmdbGetWithRetry(findUrl).catch(() => null);
        if (res && res.movie_results?.length) tmdbId = res.movie_results[0].id;
      } else {
        tmdbId = Number(inputStr);
      }

      if (!tmdbId) return;

      const [details, awardsText] = await Promise.all([
        tmdbGetWithRetry(`${TMDB_BASE_URL}/movie/${tmdbId}?api_key=${TMDB_API_KEY}&language=${langCode}&append_to_response=credits,videos`).catch(() => null),
        (OMDB_API_KEY && actualImdbId) ? fetchOMDBAwards(actualImdbId, OMDB_API_KEY) : Promise.resolve(null)
      ]);
      
      if (!details) return;

      console.log(`📝 2. Setting Simple Data...`);
      data.imdb_id = details.imdb_id || data.imdb_id;
      data.title = details.title || data.title || "Unknown Title";
      if (!data.slug) data.slug = createSlug(data.title);
      data.releaseDate = details.release_date || data.releaseDate || new Date().toISOString().split('T')[0];
      data.description = details.overview || ""; 
      data.duration = details.runtime ? `${details.runtime} min` : null;
      data.country = details.origin_country?.[0] || "";
      
      const trailer = details.videos?.results?.find((v: any) => v.type === 'Trailer' && v.site === 'YouTube');
      if (trailer) data.trailer_id = trailer.key;

      console.log(`🖼️ 3. Uploading Poster & Backdrop...`);
      if (details.poster_path) {
        data.poster = await uploadTMDBImageToStrapi(details.poster_path, `${data.slug}-poster`);
      }
      if (details.backdrop_path) {
        data.backdrop = await uploadTMDBImageToStrapi(details.backdrop_path, `${data.slug}-backdrop`);
      }

      event.state.tmdbDetails = details;
      event.state.awardsText = awardsText;

      console.log(`✅ 4. Basic Data Ready for DB Save!`);

    } catch (error: any) {
      console.error(`❌ ERROR IN beforeCreate:`, error.message);
    }
  },

  // =========================================================
  // STEP 2: AFTER CREATE
  // =========================================================
  async afterCreate(event: LifecycleEvent) {
    const { tmdbDetails, awardsText } = event.state || {};
    const { documentId } = event.result || {};
    const uid = event.model.uid;

    // Agar bypass hua hai (Publish ke time), toh kuch mat karo
    if (!documentId || !tmdbDetails) return;

    try {
      console.log(`⚙️ 5. [afterCreate] Building Components...`);
      const updateData: any = {};

      if (tmdbDetails.budget != null || tmdbDetails.revenue != null) {
        updateData.boxOffice = [{
          budget: String(tmdbDetails.budget || 0),
          worldwideCollection: String(tmdbDetails.revenue || 0)
        }];
      }

      if (awardsText) {
        const awardString = String(awardsText).substring(0, 150);
        updateData.award = [{
          title: awardString,
          name: awardString,
          year: tmdbDetails.release_date ? tmdbDetails.release_date.substring(0,4) : ""
        }];
      }

      if (tmdbDetails.credits?.cast?.length) {
        console.log(`📸 Processing All Cast Data (Uploading Top ${MAX_CAST_IMAGES} Images)...`);
        updateData.cast = [];
        const totalCast = Math.min(tmdbDetails.credits.cast.length, MAX_DATA_LIMIT);
        
        for (let i = 0; i < totalCast; i++) {
          const p = tmdbDetails.credits.cast[i];
          const castObj: any = {
            characterName: String(p.character || 'Unknown').substring(0, 200),
            actor_name: String(p.name || 'Unknown').substring(0, 200)
          };
          
          if (i < MAX_CAST_IMAGES && p.profile_path) {
            const imgId = await uploadTMDBImageToStrapi(p.profile_path, `cast-${createSlug(p.name)}`);
            if (imgId) castObj.photo = imgId;
          }
          
          updateData.cast.push(castObj);
        }
      }

      if (tmdbDetails.credits?.crew?.length) {
        console.log(`📸 Processing All Crew Data (Uploading Top ${MAX_CREW_IMAGES} Images)...`);
        updateData.crewMembers = [];
        const totalCrew = Math.min(tmdbDetails.credits.crew.length, MAX_DATA_LIMIT);

        for (let i = 0; i < totalCrew; i++) {
          const p = tmdbDetails.credits.crew[i];
          const crewObj: any = {
            name: `${p.name} (${p.job || 'Crew'})`.substring(0, 200) 
          };
          
          if (i < MAX_CREW_IMAGES && p.profile_path) {
            const imgId = await uploadTMDBImageToStrapi(p.profile_path, `crew-${createSlug(p.name)}`);
            if (imgId) crewObj.photo = imgId;
          }

          updateData.crewMembers.push(crewObj);
        }
      }

      console.log(`🔄 6. Saving Final Data to Strapi...`);
      
      await strapi.documents(uid as any).update({
        documentId: documentId,
        data: updateData,
        status: 'draft' // Safe lock
      });

      console.log(`✅✅ SUCCESS: All Required Fields, Full Text Data, and Selected Images Saved!`);

    } catch (err: any) {
      console.error(`❌ ERROR in afterCreate:`, err.message);
    }
  }
};