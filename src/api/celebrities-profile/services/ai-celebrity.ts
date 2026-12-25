// AI celebrity profile (v2): asks the Python writer (ai-writer/celebrity.py) for verified data,
// then CREATES or UPDATES the celebrity's DRAFT. Editors review and publish.
//
// Rules
// - Input: a name, an IMDb ID (nm…) or a TMDB person ID / link.
// - Upsert: the existing profile is found by Slug, tmdb_id or name, in the SAME language (Hindi = "<name>-hindi"). On update only EMPTY fields are
//   filled, unless "overwrite" is on. A non-empty field is never replaced by an empty value.
// - Media: Avatar, profile_bg_poster and the posters of career timeline / upcoming projects are
//   downloaded from TMDB and uploaded to the Media Library.
// - Relations filled here: professions (found by name, created only if missing), tag (find or
//   create), relatedCelebrity (only FAMILY members that already have a profile; never created).
// - NEVER touched: movies, articles, galleries, category, industry, author. trending stays false.

import fs from 'fs/promises';
import os from 'os';
import path from 'path';
import { assertAspect, ShapeError, SIXTEEN_NINE } from '../../../utils/image-shape';
import { findOrCreateNamed } from '../../../utils/find-or-create';
import { findCelebrityProfile } from '../../../utils/celebrity-lookup';

const UID = 'api::celebrities-profile.celebrities-profile';
const TAG = 'api::tag.tag';
const PROFESSION = 'api::profession.profession';
const NOT_DISCLOSED = 'Not publicly disclosed';
const MAX_TIMELINE_POSTERS = 20;
const MAX_UPCOMING_POSTERS = 10;

export class CelebrityError extends Error {
  status: number;
  constructor(message: string, status = 502) {
    super(message);
    this.status = status;
  }
}

// Same AI writer server as articles, different endpoint.
const writerUrl = () => {
  const base = (process.env.AI_WRITER_URL || 'http://127.0.0.1:8317/ai-article-writer').trim().replace(/\/+$/, '');
  return base.replace(/\/ai-article-writer$/, '/celebrity-profile-writer');
};

export type CelebrityInput = { name: string; language?: string; instructions?: string; overwrite?: boolean };

type WriterResult = {
  ok: true;
  fields: any;
  notes: string[];
  report: any;
  tmdb_id?: string | null;
  media?: { avatar_url?: string | null; bg_url?: string | null };
  professions?: string[];
  related?: { name: string; tmdb_id: string; relation: string }[];
};

export const fetchCelebrityFields = async (input: CelebrityInput): Promise<WriterResult> => {
  let res: Response;
  try {
    res = await fetch(writerUrl(), {
      method: 'POST',
      headers: { 'content-type': 'application/json', 'x-ai-writer-secret': process.env.AI_WRITER_SECRET || '' },
      body: JSON.stringify({ name: input.name, language: input.language, instructions: input.instructions }),
      signal: AbortSignal.timeout(12 * 60 * 1000),
    });
  } catch (e: any) {
    throw new CelebrityError(`Cannot reach the AI writer at ${writerUrl()}. Is it running? (${e?.message || e})`, 503);
  }
  const data: any = await res.json().catch(() => ({}));
  if (res.status === 403) {
    throw new CelebrityError(
      process.env.AI_WRITER_SECRET
        ? 'The AI writer rejected the secret: AI_WRITER_SECRET in .env and in ai-writer/.env are different. Make them the same (or remove it from ai-writer/.env) and restart Strapi.'
        : 'AI_WRITER_SECRET is missing in .env. Add it (same value as in ai-writer/.env, if that file has one) and restart Strapi.',
      502,
    );
  }
  if (res.status === 404 || res.status === 405) {
    throw new CelebrityError('The AI writer does not have the celebrity endpoint yet. Update ai-writer/main.py and restart.', 502);
  }
  if (!res.ok || !data.ok) {
    throw new CelebrityError(data.error || `AI writer error ${res.status}`, res.status >= 400 && res.status < 500 ? res.status : 502);
  }
  return data as WriterResult;
};

const slugOf = (name: string) =>
  name.toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-+|-+$/g, '').slice(0, 80) || 'celebrity';

// ---- emptiness -------------------------------------------------------------

const META_KEYS = new Set(['id', '__component', 'documentId']);
// Old runs wrote this placeholder; it counts as empty so a new run can fill the field.
const PLACEHOLDERS = new Set(['not publicly disclosed', 'not disclosed', 'unknown', 'n/a']);
export const isEmpty = (v: any): boolean => {
  if (v === null || v === undefined) return true;
  if (typeof v === 'string') return v.trim() === '' || PLACEHOLDERS.has(v.trim().toLowerCase());
  if (typeof v === 'number') return false;
  if (Array.isArray(v)) return v.length === 0;
  if (typeof v === 'object') {
    if ('url' in v && 'mime' in v) return false; // a media file
    return Object.entries(v).every(([k, x]) => META_KEYS.has(k) || isEmpty(x));
  }
  return false;
};

const stripIds = (v: any): any => {
  if (Array.isArray(v)) return v.map(stripIds);
  if (v && typeof v === 'object') {
    const out: any = {};
    for (const [k, x] of Object.entries(v)) if (!META_KEYS.has(k)) out[k] = stripIds(x);
    return out;
  }
  return v;
};

// Single components (family / personal life): key by key. A real value is never replaced by
// "Not publicly disclosed" or an empty value; without overwrite the existing value always wins.
export const mergeComponent = (existing: any, incoming: any, overwrite: boolean) => {
  const old = stripIds(existing || {});
  const out: any = { ...old };
  for (const [k, v] of Object.entries(incoming || {})) {
    const have = old[k];
    if (isEmpty(v)) continue;
    if (isEmpty(have) || (overwrite && !(v === NOT_DISCLOSED && have !== NOT_DISCLOSED))) out[k] = v;
  }
  // Remove old "Not publicly disclosed" placeholders that are still unknown.
  for (const [k, have] of Object.entries(out)) {
    if (typeof have === 'string' && PLACEHOLDERS.has(have.trim().toLowerCase())) out[k] = null;
  }
  return out;
};

// ---- media -----------------------------------------------------------------

const uploadFromUrl = async (strapi: any, url: string, name: string, aspect?: number): Promise<number | null> => {
  // Wikimedia refuses downloads without a descriptive User-Agent.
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
      // Commons photos are free to reuse with credit (licence on the file page).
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

// Runs uploads 4 at a time; a failed image is logged in notes and skipped (MEDIA_FAIL).
const uploadMany = async (strapi: any, jobs: { url: string; name: string; aspect?: number; field?: string }[], notes: string[]) => {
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

// ---- relations -------------------------------------------------------------

// One tag per celebrity: reuse the existing tag (case-insensitive), create it only if missing.
// Tag = the English name; a Hindi profile also fills the tag's empty hindi_name.
const findOrCreateTag = async (strapi: any, name: string, hindi?: string | null): Promise<string> => {
  const hi = hindi && /[\u0900-\u097F]/.test(hindi) ? hindi : null;
  const existing = await strapi.documents(TAG).findFirst({ filters: { name: { $eqi: name } } });
  if (existing) {
    if (hi && !String(existing.hindi_name || '').trim()) {
      await strapi.documents(TAG).update({ documentId: existing.documentId, data: { hindi_name: hi } }).catch(() => {});
    }
    return existing.documentId;
  }
  return (await findOrCreateNamed(strapi, TAG, name, { slug: slugOf(name), ...(hi ? { hindi_name: hi } : {}) })) as string;
};

// Profession is the ONLY record type this automation may create.
const findOrCreateProfessions = async (strapi: any, names: string[]) => {
  const ids: string[] = [];
  const created: string[] = [];
  for (const raw of names) {
    const name = String(raw || '').trim();
    if (!name) continue;
    const filters = { profession_Field: { $eqi: name } };
    const found =
      (await strapi.documents(PROFESSION).findFirst({ filters, status: 'published' })) ||
      (await strapi.documents(PROFESSION).findFirst({ filters }));
    if (found) {
      ids.push(found.documentId);
      continue;
    }
    const doc = await strapi.documents(PROFESSION).create({
      data: { profession_Field: name, slug: slugOf(name) },
      status: 'published',
    });
    ids.push(doc.documentId);
    created.push(name);
  }
  return { ids: [...new Set(ids)], created };
};

// Family members (father, wife, brother, ...) that ALREADY have a profile (by tmdb_id, else by name).
// The relation text is only the relationship and the name, e.g. "Father: Salim Khan". Nothing is created.
// Same language as this profile: a Hindi profile links "salim-khan-hindi", an English one "salim-khan".
const resolveRelated = async (strapi: any, related: WriterResult['related'], selfId: string | undefined, lang: string) => {
  const out: any[] = [];
  for (const r of related || []) {
    if (out.length >= 10) break;
    const hit = await findCelebrityProfile(strapi, { tmdb_id: r.tmdb_id, name: r.name }, lang);
    if (hit && hit.documentId !== selfId) {
      out.push({ celebrities_profiles: [hit.documentId], relation: String(r.relation || r.name).slice(0, 250) });
    }
  }
  return out;
};

// ---- upsert ----------------------------------------------------------------

const POPULATE = {
  Avatar: true, profile_bg_poster: true, familyDetails: true, personalLife: true, social_account: true,
  upcomingprojects: true, carrerTimeline: true, awards: true, relatedCelebrity: true, faqs: true,
  professions: true, tag: true,
};

// Data fields the writer returns (manual relations are never in this list).
const DATA_FIELDS = [
  'name', 'Bio', 'Birthdate', 'deathDate', 'tagline', 'popularname', 'metadescription', 'social_account',
  'upcomingprojects', 'carrerTimeline', 'awards', 'faqs', 'total_awards', 'total_movies', 'total_tvshows',
  'total_webseries',
];

export const upsertCelebrity = async (strapi: any, result: WriterResult, overwrite = false) => {
  const f = { ...result.fields };
  const notes: string[] = [...(result.notes || [])];
  const filled: string[] = [];
  const kept: string[] = [];

  // Same language only: the Hindi and the English profile of a person are separate entries.
  const lang = f.language === 'hi' ? 'hi' : 'en';
  const existing =
    (f.Slug && (await strapi.documents(UID).findFirst({ filters: { Slug: f.Slug }, status: 'draft', populate: POPULATE }))) ||
    (await findCelebrityProfile(strapi, { tmdb_id: result.tmdb_id, name: f.name, name_en: f.name_en }, lang, { status: 'draft', populate: POPULATE }));
  const isNew = !existing;
  const slug = existing?.Slug || f.Slug || slugOf(f.name);
  const want = (field: string) => isNew || overwrite || isEmpty(existing?.[field]);

  const data: any = {};
  for (const field of DATA_FIELDS) {
    const value = f[field];
    if (isEmpty(value) || (typeof value === 'number' && value === 0 && !isNew)) continue; // never write empty
    if (want(field)) {
      data[field] = value;
      filled.push(field);
    } else kept.push(field);
  }
  for (const comp of ['familyDetails', 'personalLife']) {
    if (isEmpty(f[comp])) continue;
    data[comp] = mergeComponent(isNew ? {} : existing?.[comp], f[comp], overwrite);
    filled.push(comp);
  }
  if (isNew) {
    data.Slug = slug;
    data.language = f.language || 'en';
    data.trending = false;
  }
  if (result.tmdb_id && (isNew || isEmpty(existing?.tmdb_id))) data.tmdb_id = result.tmdb_id;

  // Posters for the timeline / upcoming projects we are writing (from TMDB).
  if (data.carrerTimeline) {
    const items = data.carrerTimeline as any[];
    const jobs = items.map((t, i) => ({ i, url: t.poster_url, name: `${slug}-timeline-${t.year}-${i + 1}` }))
      .filter((j) => j.url).slice(0, MAX_TIMELINE_POSTERS);
    const ids = await uploadMany(strapi, jobs, notes);
    jobs.forEach((j, k) => { if (ids[k]) items[j.i].poster = ids[k]; });
    data.carrerTimeline = items.map(({ poster_url, ...rest }) => rest);
  }
  if (data.upcomingprojects) {
    const items = data.upcomingprojects as any[];
    const jobs = items.map((p, i) => ({ i, url: p.poster_url, name: `${slug}-upcoming-${i + 1}` }))
      .filter((j) => j.url).slice(0, MAX_UPCOMING_POSTERS);
    const ids = await uploadMany(strapi, jobs, notes);
    jobs.forEach((j, k) => { if (ids[k]) items[j.i].poster = ids[k]; });
    data.upcomingprojects = items.map(({ poster_url, ...rest }) => rest);
  }

  // Avatar and background poster.
  const media = result.media || {};
  const mediaJobs: { field: string; url: string; name: string; aspect?: number }[] = [];
  if (media.avatar_url && want('Avatar')) mediaJobs.push({ field: 'Avatar', url: media.avatar_url, name: `${slug}-avatar` });
  if (media.bg_url && want('profile_bg_poster')) mediaJobs.push({ field: 'profile_bg_poster', url: media.bg_url, name: `${slug}-bg`, aspect: SIXTEEN_NINE });
  const mediaIds = await uploadMany(strapi, mediaJobs, notes);
  mediaJobs.forEach((j, k) => { if (mediaIds[k]) { data[j.field] = mediaIds[k]; filled.push(j.field); } });
  if (!media.avatar_url && isEmpty(existing?.Avatar)) notes.push('MISSING Avatar: no TMDB photo; upload it manually.');
  if (!media.bg_url && isEmpty(existing?.profile_bg_poster)) notes.push('MISSING profile_bg_poster: no 16:9 image found; left empty (upload one manually).');

  // Professions (find or create by name).
  if ((result.professions || []).length && want('professions')) {
    const { ids, created } = await findOrCreateProfessions(strapi, result.professions || []);
    const old = (existing?.professions || []).map((p: any) => p.documentId);
    data.professions = [...new Set([...old, ...ids])];
    filled.push('professions');
    if (created.length) notes.push(`Created profession(s): ${created.join(', ')}`);
  }

  // Tag (find or create) only when the profile has none.
  if (isNew || isEmpty(existing?.tag)) {
    data.tag = await findOrCreateTag(strapi, f.name_en || f.name, lang === 'hi' ? f.name : null);
    filled.push('tag');
  }

  // Related celebrities: only profiles that already exist.
  if (want('relatedCelebrity')) {
    const related = await resolveRelated(strapi, result.related, existing?.documentId, lang);
    if (related.length) {
      data.relatedCelebrity = related;
      filled.push('relatedCelebrity');
    } else if ((result.related || []).length) {
      notes.push(`CHECK related celebrities: family members (${(result.related || []).slice(0, 6).map((r) => r.relation).join(', ')}) have no profile yet.`);
    }
  }

  // Only write fields this Strapi's schema has (an older local copy may lack faqs, tag or metadescription).
  const attributes = strapi.contentTypes?.[UID]?.attributes || strapi.getModel?.(UID)?.attributes;
  if (attributes) {
    const unknown = Object.keys(data).filter((k) => !(k in attributes));
    for (const k of unknown) delete data[k];
    if (unknown.length) {
      notes.push(`CHECK skipped ${unknown.join(', ')}: this Strapi's celebrities-profile schema has no such field (update schema.json).`);
      for (const k of unknown) {
        const i = filled.indexOf(k);
        if (i >= 0) filled.splice(i, 1);
      }
    }
  }

  const entry = isNew
    ? await strapi.documents(UID).create({ data })
    : await strapi.documents(UID).update({ documentId: existing.documentId, data }); // writes the draft only
  if (kept.length) notes.unshift(`Kept existing values (overwrite off): ${kept.join(', ')}`);
  return { entry, action: isNew ? 'created' : 'updated', filled, kept, notes };
};

export const generateCelebrityDraft = async (strapi: any, input: CelebrityInput) => {
  const name = String(input.name || '').trim();
  if (!name) throw new CelebrityError('Name, IMDb ID or TMDB ID is required', 400);
  const result = await fetchCelebrityFields({ ...input, name });
  const { entry, action, filled, kept, notes } = await upsertCelebrity(strapi, result, Boolean(input.overwrite));
  return {
    documentId: entry.documentId,
    name: result.fields?.name,
    action,
    status: 'draft',
    filled,
    kept,
    notes,
    sources: result.report?.sources ?? [],
    seconds: result.report?.seconds,
  };
};
