// Movie automation: asks the Python writer (ai-writer/movie.py) for verified data, then CREATES or
// UPDATES the movie's DRAFT. Editors review and publish. Same approach as ai-celebrity.ts.
//
// Rules
// - Input: a title ("Title" or "Title (2024)"), an IMDb ID (tt…) or a TMDB movie ID / link.
// - Upsert: the existing movie is found by tmdb_id, else by title + release year, ALWAYS within the same
//   language (the Hindi and the English entry of a film are separate movies). On update only EMPTY
//   fields are filled, unless "overwrite" is on. A non-empty field is never replaced by an empty value.
// - Hindi movie: new slug gets "-hindi"; cast is linked to the Hindi celebrity profile (Slug "<name>-hindi")
//   and cast / crew / award names are in Hindi (the profile's name, else the writer's Hindi form).
// - rating = the IMDb rating (OMDb), as a Rating record with that title, e.g. "8.1".
// - tag = the film's tag (English title; hindi_name = Hindi title), found or created, so articles can link to it.
// - Media: poster, backdrop, 10 cast photos and 5 crew photos are uploaded to the Media Library.
// - Lookup records it may find or create (published): genre, language, release-year, age-rating, rating.
// - Cast is linked to celebrity profiles that ALREADY exist (by tmdb_id, else exact name). Never created.
// - NEVER touched: category, articles, movie_reviews, video, similarMovies, author, poll, trending.
// - Only keys that exist in this Strapi's schema (and its components) are written.

import fs from 'fs/promises';
import os from 'os';
import path from 'path';
import { assertAspect, ShapeError, SIXTEEN_NINE } from '../../../utils/image-shape';
import { findOrCreateNamed } from '../../../utils/find-or-create';
import { DEVANAGARI, findCelebrityProfile, inLanguage } from '../../../utils/celebrity-lookup';

const UID = 'api::movie.movie';
const GENRE = 'api::genre.genre';
const LANGUAGE = 'api::language.language';
const YEAR = 'api::release-year.release-year';
const AGE = 'api::age-rating.age-rating';
const RATING = 'api::rating.rating';
const TAG = 'api::tag.tag';
const MAX_CAST_PHOTOS = 10;
const MAX_CREW_PHOTOS = 5;

/** Set while this service creates a movie, so the movie lifecycle does not start a second run. */
export const automationWrites = new Set<string>();

export class MovieError extends Error {
  status: number;
  constructor(message: string, status = 502) {
    super(message);
    this.status = status;
  }
}

const writerUrl = () => {
  const base = (process.env.AI_WRITER_URL || 'http://127.0.0.1:8317/ai-article-writer').trim().replace(/\/+$/, '');
  return base.replace(/\/ai-article-writer$/, '/movie-writer');
};

export type MovieInput = {
  name: string;
  language?: string;
  instructions?: string;
  overwrite?: boolean;
  awards?: boolean;
  documentId?: string; // fill this exact movie (used by the lifecycle)
};

type Person = { tmdb_id?: string; photo_url?: string | null };
type WriterResult = {
  ok: true;
  fields: any;
  tmdb_id?: string | null;
  imdb_id?: string | null;
  media?: { poster_url?: string | null; backdrop_url?: string | null };
  genres?: string[];
  languages?: string[];
  release_year?: string | null;
  age_rating?: string | null;
  imdb_rating?: string | null;
  cast?: (Person & { actor_name: string; actor_name_en?: string; characterName?: string })[];
  crew?: (Person & { name: string; name_en?: string; role: string })[];
  notes: string[];
  report: any;
};

export const fetchMovieFields = async (input: MovieInput): Promise<WriterResult> => {
  let res: Response;
  try {
    res = await fetch(writerUrl(), {
      method: 'POST',
      headers: { 'content-type': 'application/json', 'x-ai-writer-secret': process.env.AI_WRITER_SECRET || '' },
      body: JSON.stringify({
        name: input.name, language: input.language, instructions: input.instructions, awards: input.awards !== false,
      }),
      signal: AbortSignal.timeout(12 * 60 * 1000),
    });
  } catch (e: any) {
    throw new MovieError(`Cannot reach the AI writer at ${writerUrl()}. Is it running? (${e?.message || e})`, 503);
  }
  const data: any = await res.json().catch(() => ({}));
  if (res.status === 403) {
    throw new MovieError(
      process.env.AI_WRITER_SECRET
        ? 'The AI writer rejected the secret: AI_WRITER_SECRET in .env and in ai-writer/.env are different. Make them the same (or remove it from ai-writer/.env) and restart Strapi.'
        : 'AI_WRITER_SECRET is missing in .env. Add it (same value as in ai-writer/.env, if that file has one) and restart Strapi.',
      502,
    );
  }
  if (res.status === 405 || (res.status === 404 && !data?.error)) {
    throw new MovieError('The AI writer does not have the movie endpoint yet. Update ai-writer (movie.py, main.py) and restart Strapi.', 502);
  }
  if (!res.ok || !data.ok) {
    throw new MovieError(data.error || `AI writer error ${res.status}`, res.status >= 400 && res.status < 500 ? res.status : 502);
  }
  return data as WriterResult;
};

export const slugOf = (name: string) =>
  name.toLowerCase().normalize('NFKD').replace(/[^a-z0-9]+/g, '-').replace(/^-+|-+$/g, '').slice(0, 80) || 'movie';

const META_KEYS = new Set(['id', '__component', 'documentId']);
export const isEmpty = (v: any): boolean => {
  if (v === null || v === undefined) return true;
  if (typeof v === 'string') return v.trim() === '';
  if (typeof v === 'number') return false;
  if (Array.isArray(v)) return v.length === 0;
  if (typeof v === 'object') {
    if ('url' in v && 'mime' in v) return false; // a media file
    return Object.entries(v).every(([k, x]) => META_KEYS.has(k) || isEmpty(x));
  }
  return false;
};

// ---- media -----------------------------------------------------------------

const uploadFromUrl = async (strapi: any, url: string, name: string, aspect?: number): Promise<number | null> => {
  const res = await fetch(url, {
    signal: AbortSignal.timeout(30000),
    headers: { 'User-Agent': 'EntertainIndia-AIWriter/1.0 (entertainindia.in@gmail.com)' },
  });
  if (!res.ok) throw new Error(`HTTP ${res.status}`);
  const buf = Buffer.from(await res.arrayBuffer());
  if (aspect) await assertAspect(buf, aspect); // backdrops: only a real 16:9 image, else the field stays empty
  const mime = res.headers.get('content-type') || 'image/jpeg';
  const ext = mime.includes('png') ? 'png' : mime.includes('webp') ? 'webp' : 'jpg';
  const fileName = `${name}.${ext}`;
  const tmp = path.join(os.tmpdir(), `${Date.now()}-${fileName}`);
  await fs.writeFile(tmp, buf);
  try {
    const [uploaded] = await strapi.plugin('upload').service('upload').upload({
      data: {
        fileInfo: {
          name: fileName,
          alternativeText: name.replace(/-/g, ' '),
          caption: url.includes('commons.wikimedia.org')
            ? 'Photo: Wikimedia Commons'
            : url.includes('upload.wikimedia.org/wikipedia/en') ? 'Poster via Wikipedia' : null,
        },
      },
      files: { filepath: tmp, originalFilename: fileName, mimetype: mime, size: buf.length },
    });
    return uploaded?.id ?? null;
  } finally {
    await fs.unlink(tmp).catch(() => {});
  }
};

export const uploadMany = async (strapi: any, jobs: { url: string; name: string; aspect?: number; field?: string }[], notes: string[]) => {
  const out: (number | null)[] = new Array(jobs.length).fill(null);
  let next = 0;
  const worker = async () => {
    while (next < jobs.length) {
      const i = next++;
      try {
        out[i] = await uploadFromUrl(strapi, jobs[i].url, jobs[i].name, jobs[i].aspect);
      } catch (e: any) {
        notes.push(e instanceof ShapeError
          ? `SKIPPED ${jobs[i].field || jobs[i].name}: ${e.message}; left empty (only 16:9 images are used).`
          : `MEDIA_FAIL ${jobs[i].name}: ${e?.message || e}`);
      }
    }
  };
  await Promise.all([worker(), worker(), worker(), worker()]);
  return out;
};

// ---- lookup records (genre, language, release year, age rating) -------------

export const findOrCreate = async (strapi: any, uid: string, field: string, value: string, created: string[]) => {
  const name = String(value || '').trim();
  if (!name) return null;
  const filters = { [field]: { $eqi: name } };
  const found =
    (await strapi.documents(uid).findFirst({ filters, status: 'published' })) ||
    (await strapi.documents(uid).findFirst({ filters }));
  if (found) return found.documentId as string;
  const data: any = { [field]: name };
  if (strapi.contentTypes?.[uid]?.attributes?.slug || !strapi.contentTypes) data.slug = slugOf(name);
  const { [field]: _, ...rest } = data;
  const id = await findOrCreateNamed(strapi, uid, name, rest, { field, status: 'published' });
  if (id) created.push(`${uid.split('.').pop()} "${name}"`);
  return id;
};

/** The film's tag: found by English title (or slug), else created. A Hindi movie also fills the tag's empty hindi_name. */
const findOrCreateMovieTag = async (strapi: any, english: string, hindi: string | null, created: string[]) => {
  const name = String(english || '').trim();
  if (!name) return null;
  const docs = strapi.documents(TAG);
  const slug = slugOf(name);
  const found = (await docs.findFirst({ filters: { name: { $eqi: name } } })) || (await docs.findFirst({ filters: { slug } }));
  if (found) {
    if (hindi && DEVANAGARI.test(hindi) && !String(found.hindi_name || '').trim()) {
      await docs.update({ documentId: found.documentId, data: { hindi_name: hindi } }).catch(() => {});
    }
    return found.documentId as string;
  }
  const id = await findOrCreateNamed(strapi, TAG, name, { slug, ...(hindi && DEVANAGARI.test(hindi) ? { hindi_name: hindi } : {}) });
  if (id) created.push(`tag "${name}"`);
  return id;
};

const findCelebrity = (strapi: any, p: { tmdb_id?: string; name: string; name_en?: string }, lang: string) =>
  findCelebrityProfile(strapi, p, lang);

const uniqueSlug = async (strapi: any, base: string, year: string | null | undefined, selfId?: string) => {
  const taken = async (slug: string) => {
    const hit = await strapi.documents(UID).findFirst({ filters: { slug }, fields: ['slug'] });
    return Boolean(hit && hit.documentId !== selfId);
  };
  if (!(await taken(base))) return base;
  if (year && !(await taken(`${base}-${year}`))) return `${base}-${year}`;
  for (let i = 2; i < 50; i++) if (!(await taken(`${base}-${year || 'movie'}-${i}`))) return `${base}-${year || 'movie'}-${i}`;
  return `${base}-${Date.now()}`;
};

// ---- schema filter -----------------------------------------------------------

/** Drops keys this Strapi's movie schema (or a component's schema) does not have. */
export const fitSchema = (strapi: any, data: any, notes: string[]) => {
  const attributes = strapi.contentTypes?.[UID]?.attributes || strapi.getModel?.(UID)?.attributes;
  if (!attributes) return data;
  const skipped: string[] = [];
  for (const key of Object.keys(data)) {
    const attr = attributes[key];
    if (!attr) {
      skipped.push(key);
      delete data[key];
      continue;
    }
    if (attr.type === 'component' && Array.isArray(data[key])) {
      const compAttrs = strapi.components?.[attr.component]?.attributes;
      if (!compAttrs) continue;
      let dropped = 0;
      data[key] = data[key].map((row: any) => {
        const out: any = {};
        for (const [k, v] of Object.entries(row || {})) {
          if (!(k in compAttrs)) continue;
          const a = compAttrs[k];
          if (a.type === 'enumeration' && v != null && !a.enum.includes(v)) { dropped++; return null; } // e.g. unknown OTT platform
          out[k] = v;
        }
        return out;
      }).filter((row: any) => row && !isEmpty(row));
      if (dropped) notes.push(`CHECK ${key}: ${dropped} row(s) dropped (value not allowed by the schema).`);
    }
    if (attr.type === 'enumeration' && data[key] != null && !attr.enum.includes(data[key])) {
      skipped.push(`${key}=${data[key]}`);
      delete data[key];
    }
  }
  if (skipped.length) notes.push(`CHECK skipped ${skipped.join(', ')}: not in this Strapi's movie schema (update schema.json).`);
  return data;
};

// ---- upsert ------------------------------------------------------------------

const BASE_POPULATE = {
  poster: true, backdrop: true, genres: true, languages: true, release_year: true, age_rating: true, rating: true,
  cast: true, crewMembers: true, boxOffice: true, where_to_watch: true, award: true, celebrities_profiles: true,
};
const DATA_FIELDS = ['releaseDate', 'releaseType', 'duration', 'country', 'trailer_id', 'description',
  'metadescription', 'faqs', 'boxOffice', 'where_to_watch', 'award'];

const hasAttr = (strapi: any, key: string) => {
  const attributes = strapi.contentTypes?.[UID]?.attributes || strapi.getModel?.(UID)?.attributes;
  return attributes ? key in attributes : true;
};

/** "ramayan" (English movie) / "ramayan-hindi" (Hindi movie), always from the ENGLISH title. */
export const movieSlug = (englishTitle: string, lang: string) => {
  return slugOf(englishTitle) + (lang === 'hi' ? '-hindi' : '');
};

const findExisting = async (strapi: any, result: WriterResult, documentId?: string) => {
  const scope = inLanguage(result.fields?.language === 'hi' ? 'hi' : 'en');
  const docs = strapi.documents(UID);
  // faqs exist only in some copies of the schema: populate them when present, so editor FAQs are seen and kept.
  const POPULATE: any = { ...BASE_POPULATE };
  for (const k of ['faqs', 'tag']) if (hasAttr(strapi, k)) POPULATE[k] = true;
  if (documentId) return docs.findOne({ documentId, status: 'draft', populate: POPULATE });
  if (result.tmdb_id) {
    const hit = await docs.findFirst({ filters: { $and: [{ tmdb_id: String(result.tmdb_id) }, scope] }, status: 'draft', populate: POPULATE });
    if (hit) return hit;
  }
  const title = result.fields?.title;
  const titleEn = result.fields?.title_en || title;
  if (!title) return null;
  const year = String(result.release_year || result.fields?.releaseDate || '').slice(0, 4);
  // Slug from the English title: "ramayan" / "ramayan-hindi" (or with the year, when that one was taken).
  const lang = result.fields?.language === 'hi' ? 'hi' : 'en';
  const base = movieSlug(titleEn, lang);
  for (const slug of [base, year ? `${base}-${year}` : ''].filter(Boolean)) {
    const hit = await docs.findFirst({ filters: { $and: [{ slug }, scope] }, status: 'draft', populate: POPULATE });
    if (hit && (!hit.releaseDate || !year || String(hit.releaseDate).startsWith(year))) return hit;
  }
  // Title in either spelling (a Hindi entry may carry the Hindi or the English title).
  const titles = [...new Set([title, titleEn].filter(Boolean))].map((t) => ({ title: { $eqi: t } }));
  const same = await docs.findMany({ filters: { $and: [{ $or: titles }, scope] }, status: 'draft', populate: POPULATE, limit: 10 });
  // Same title, same year (or no date yet). A remake with another year is a different movie.
  return same.find((m: any) => !m.releaseDate || !year || String(m.releaseDate).startsWith(year)) || null;
};

export const upsertMovie = async (strapi: any, result: WriterResult, opts: { overwrite?: boolean; documentId?: string } = {}) => {
  const overwrite = Boolean(opts.overwrite);
  const f = { ...result.fields };
  const notes: string[] = [...(result.notes || [])];
  const filled: string[] = [];
  const kept: string[] = [];
  const created: string[] = [];

  const existing = await findExisting(strapi, result, opts.documentId);
  if (opts.documentId && !existing) throw new MovieError('Movie document was not found.', 404);
  const isNew = !existing;
  const want = (field: string) => isNew || overwrite || isEmpty(existing?.[field]);
  const data: any = {};

  for (const field of DATA_FIELDS) {
    const value = f[field];
    if (isEmpty(value)) continue;
    if (want(field)) { data[field] = value; filled.push(field); } else kept.push(field);
  }
  if (isNew) data.language = f.language || 'en';
  // Title: Hindi movie = Hindi title. Set on create; replaced on an existing movie only with overwrite.
  if (f.title && (isNew || overwrite) && f.title !== existing?.title) data.title = f.title;
  if (result.tmdb_id && (isNew || isEmpty(existing?.tmdb_id))) data.tmdb_id = String(result.tmdb_id);
  if (result.imdb_id && hasAttr(strapi, 'imdb_id') && (isNew || isEmpty(existing?.imdb_id))) data.imdb_id = String(result.imdb_id);
  const year = result.release_year || String(f.releaseDate || '').slice(0, 4) || null;
  const lang = f.language === 'hi' ? 'hi' : 'en';
  if (isNew || isEmpty(existing?.slug)) {
    const baseSlug = movieSlug(f.title_en || f.title || existing?.title || '', lang);
    data.slug = await uniqueSlug(strapi, baseSlug, year, existing?.documentId);
  }

  const base = data.slug || existing?.slug || slugOf(f.title || '');

  // Poster and backdrop.
  const media = result.media || {};
  const mediaJobs: { field: string; url: string; name: string; aspect?: number }[] = [];
  if (media.poster_url && want('poster')) mediaJobs.push({ field: 'poster', url: media.poster_url, name: `${base}-poster` });
  if (media.backdrop_url && want('backdrop')) mediaJobs.push({ field: 'backdrop', url: media.backdrop_url, name: `${base}-backdrop`, aspect: SIXTEEN_NINE });
  const mediaIds = await uploadMany(strapi, mediaJobs, notes);
  mediaJobs.forEach((j, k) => { if (mediaIds[k]) { data[j.field] = mediaIds[k]; filled.push(j.field); } });
  if (!media.poster_url && isEmpty(existing?.poster)) notes.push('MISSING poster: upload it manually (required to publish).');

  // Lookup relations.
  if ((result.genres || []).length && want('genres')) {
    const ids = [];
    for (const g of result.genres || []) ids.push(await findOrCreate(strapi, GENRE, 'name', g, created));
    data.genres = [...new Set(ids.filter(Boolean))];
    filled.push('genres');
  }
  if ((result.languages || []).length && want('languages')) {
    const ids = [];
    for (const l of result.languages || []) ids.push(await findOrCreate(strapi, LANGUAGE, 'language', l, created));
    data.languages = [...new Set(ids.filter(Boolean))];
    filled.push('languages');
  }
  if (year && want('release_year')) { data.release_year = await findOrCreate(strapi, YEAR, 'title', year, created); filled.push('release_year'); }
  if (result.age_rating && want('age_rating')) { data.age_rating = await findOrCreate(strapi, AGE, 'title', result.age_rating, created); filled.push('age_rating'); }
  if (hasAttr(strapi, 'tag') && want('tag')) {
    const tag = await findOrCreateMovieTag(strapi, f.title_en || f.title || existing?.title, lang === 'hi' ? f.title : null, created);
    if (tag) { data.tag = tag; filled.push('tag'); }
  }
  if (result.imdb_rating && want('rating')) { data.rating = await findOrCreate(strapi, RATING, 'title', result.imdb_rating, created); filled.push('rating'); }

  // Cast and crew, with photos and links to existing celebrity profiles.
  const linked: string[] = [];
  let unlinked = 0;
  if ((result.cast || []).length && want('cast')) {
    const people = result.cast || [];
    const jobs = people.map((p, i) => ({ i, url: p.photo_url || '', name: `${base}-cast-${slugOf(p.actor_name_en || p.actor_name)}` }))
      .filter((j) => j.url).slice(0, MAX_CAST_PHOTOS);
    const ids = await uploadMany(strapi, jobs, notes);
    const photos: Record<number, number> = {};
    jobs.forEach((j, k) => { if (ids[k]) photos[j.i] = ids[k] as number; });
    const rows: any[] = [];
    for (let i = 0; i < people.length; i++) {
      const p = people[i];
      const row: any = { actor_name: p.actor_name, characterName: p.characterName || null };
      if (photos[i]) row.photo = photos[i];
      const hit = await findCelebrity(strapi, { tmdb_id: p.tmdb_id, name: p.actor_name, name_en: p.actor_name_en }, lang);
      if (hit) {
        row.celebrities_profile = hit.documentId;
        if (lang === 'hi' && DEVANAGARI.test(hit.name || '')) row.actor_name = hit.name; // same spelling as the profile
        if (i < 15) linked.push(hit.documentId);
      } else unlinked++;
      rows.push(row);
    }
    data.cast = rows;
    filled.push('cast');
  }
  if ((result.crew || []).length && want('crewMembers')) {
    const people = result.crew || [];
    const jobs = people.map((p, i) => ({ i, url: p.photo_url || '', name: `${base}-crew-${slugOf(p.name_en || p.name)}` }))
      .filter((j) => j.url).slice(0, MAX_CREW_PHOTOS);
    const ids = await uploadMany(strapi, jobs, notes);
    const rows: any[] = people.map((p) => ({ name: p.name, role: p.role }));
    jobs.forEach((j, k) => { if (ids[k]) rows[j.i].photo = [ids[k]]; });
    for (let i = 0; i < people.length; i++) {
      const p = people[i];
      if (p.role !== 'Director' && i >= 5) continue;
      const hit = await findCelebrity(strapi, { tmdb_id: p.tmdb_id, name: p.name, name_en: p.name_en }, lang);
      if (!hit) continue;
      if (lang === 'hi' && DEVANAGARI.test(hit.name || '')) rows[i].name = hit.name;
      if (p.role === 'Director') linked.push(hit.documentId);
    }
    data.crewMembers = rows;
    filled.push('crewMembers');
  }
  if (linked.length && want('celebrities_profiles')) {
    data.celebrities_profiles = [...new Set(linked)];
    filled.push('celebrities_profiles');
  }
  if (unlinked) notes.push(`CHECK ${unlinked} cast members have no ${lang === 'hi' ? 'Hindi ' : ''}celebrity profile yet (saved by name only).`);
  if (created.length) notes.push(`Created: ${created.join(', ')}`);

  fitSchema(strapi, data, notes);
  for (const k of [...filled]) if (!(k in data)) filled.splice(filled.indexOf(k), 1);

  automationWrites.add(base);
  let entry: any;
  try {
    entry = isNew
      ? await strapi.documents(UID).create({ data })
      : await strapi.documents(UID).update({ documentId: existing.documentId, data }); // writes the draft only
  } finally {
    automationWrites.delete(base);
  }
  if (kept.length) notes.unshift(`Kept existing values (overwrite off): ${kept.join(', ')}`);
  return { entry, action: isNew ? 'created' : 'updated', filled, kept, notes };
};

export const generateMovieDraft = async (strapi: any, input: MovieInput) => {
  const name = String(input.name || '').trim();
  if (!name) throw new MovieError('Title, IMDb ID or TMDB ID is required', 400);
  const result = await fetchMovieFields({ ...input, name });
  const { entry, action, filled, kept, notes } = await upsertMovie(strapi, result, {
    overwrite: input.overwrite, documentId: input.documentId,
  });
  return {
    documentId: entry.documentId,
    title: result.fields?.title,
    year: result.release_year,
    tmdb_id: result.tmdb_id,
    action,
    status: 'draft',
    filled,
    kept,
    notes,
    source: result.report?.source,
    sources: result.report?.sources ?? [],
    seconds: result.report?.seconds,
  };
};
