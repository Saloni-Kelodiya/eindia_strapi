// Web series, TV show and web show automation: asks the Python writer (ai-writer/series.py) for facts from
// TMDB + TVmaze (+ OMDb, awards from Wikipedia), then CREATES or UPDATES two DRAFTS, English ("en") and Hindi ("hi"), from one request.
//
// Rules
// - An existing entry is found by tmdb_id, imdb_id, slug or title, always within the same language.
// - Only EMPTY fields are filled, unless "overwrite" is on. Seasons and episodes are matched by number: an existing
//   season keeps what the editor wrote, missing seasons and episodes are added.
// - The entry is read again just before saving, so an edit made while photos were uploading is not lost.
// - Slug: "<english-title>" and "<english-title>-hindi". Category: OTT / TV when that category exists.
// - Never publishes. Never touches author, trending or the site's own user reviews.
// - Jobs run one at a time in the background: the page asks for progress, so no request can time out.

import { randomUUID } from 'crypto';
import { findOrCreate, isEmpty, slugOf, uploadMany } from '../api/movie/services/ai-movie';
import { DEVANAGARI, findCelebrityProfile, inLanguage } from './celebrity-lookup';
import { findOrCreateNamed } from './find-or-create';
import { SIXTEEN_NINE } from './image-shape';

export const KINDS = {
  'web-series': { uid: 'api::web-series.web-series', category: 'ott' },
  show: { uid: 'api::show.show', category: 'tv' },
  'web-show': { uid: 'api::web-show.web-show', category: 'ott' },
} as const;
export type Kind = keyof typeof KINDS;

const MAX_CAST_PHOTOS = 15; // per season
const MAX_CREW_PHOTOS = 5; // per season
const MAX_STILLS = 15; // per season
const MAX_PHOTOS = 200; // per run

export class SeriesError extends Error {
  constructor(message: string, public status = 502) {
    super(message);
  }
}

export type SeriesInput = {
  kind: Kind;
  name: string;
  language?: string; // empty = both
  instructions?: string;
  overwrite?: boolean;
  writeText?: boolean;
  documentId?: string; // fill this exact entry (used when an editor creates one with an ID)
};

/** Documents being saved here right now, so the lifecycles do not start a second run. */
let saving = 0;
export const automationIsSaving = () => saving > 0;

// ---- writer ------------------------------------------------------------------

const writerUrl = () =>
  (process.env.AI_WRITER_URL || 'http://127.0.0.1:8317/ai-article-writer').trim().replace(/\/+$/, '').replace(/\/ai-article-writer$/, '/series-writer');

const fetchSeries = async (input: SeriesInput): Promise<any> => {
  let res: Response;
  try {
    res = await fetch(writerUrl(), {
      method: 'POST',
      headers: { 'content-type': 'application/json', 'x-ai-writer-secret': process.env.AI_WRITER_SECRET || '' },
      body: JSON.stringify({
        name: input.name, kind: input.kind, language: input.language, instructions: input.instructions, write_text: input.writeText === true,
      }),
      signal: AbortSignal.timeout(12 * 60 * 1000),
    });
  } catch (e: any) {
    throw new SeriesError(`Cannot reach the AI writer at ${writerUrl()}. Is it running? (${e?.message || e})`, 503);
  }
  const data: any = await res.json().catch(() => ({}));
  if (res.status === 403) throw new SeriesError('The AI writer rejected the secret: AI_WRITER_SECRET must be set in .env, and be the same in ai-writer/.env if that file has one. Restart Strapi after changing it.');
  if (res.status === 405 || (res.status === 404 && !data?.error)) throw new SeriesError('The AI writer does not have the series endpoint yet. Update ai-writer (series.py, main.py) and restart Strapi.');
  if (!res.ok || !data.ok) throw new SeriesError(data.error || `AI writer error ${res.status}`, res.status);
  return data;
};

// ---- fitting values to the schema ---------------------------------------------

const norm = (v: any) => String(v ?? '').toLowerCase().replace(/[^a-z0-9]/g, '');

/** The value in the shape its field accepts, or undefined when the field cannot hold it. */
const fit = (attr: any, value: any): any => {
  if (!attr || isEmpty(value)) return undefined;
  switch (attr.type) {
    case 'enumeration':
      return attr.enum.find((o: string) => o === value) ?? attr.enum.find((o: string) => norm(o) === norm(value));
    case 'integer':
      return Number.isFinite(Number(value)) ? Math.round(Number(value)) : undefined;
    case 'decimal':
      return Number.isFinite(Number(value)) ? Number(value) : undefined;
    case 'blocks':
      return [{ type: 'paragraph', children: [{ type: 'text', text: String(value) }] }];
    case 'string':
    case 'text':
    case 'richtext': {
      const max = attr.maxLength || (attr.type === 'string' ? 255 : Infinity);
      const s = String(value);
      return s.length > max ? `${s.slice(0, max - 1).trimEnd()}…` : s;
    }
    default:
      return value;
  }
};

const fitRow = (attrs: any, row: Record<string, any>) =>
  Object.fromEntries(Object.entries(row).map(([k, v]) => [k, fit(attrs[k], v)]).filter(([, v]) => v !== undefined));

// ---- lookups -------------------------------------------------------------------

type Photo = { target: any; field: string; multiple: boolean; url: string; name: string };
type Uploads = Map<string, Promise<number | null>>; // shared by the English and the Hindi entry

const firstKey = (attrs: any, keys: string[]) => keys.find((k) => attrs[k]);

const findEntry = async (strapi: any, uid: string, v: any, populate: any, documentId?: string) => {
  const docs = strapi.documents(uid);
  if (documentId) return docs.findOne({ documentId, status: 'draft', populate });
  const scope = inLanguage(v.fields.language);
  const first = (filter: any) => docs.findFirst({ filters: { $and: [filter, scope] }, status: 'draft', populate });
  for (const key of ['tmdb_id', 'imdb_id']) {
    const hit = v[key] && (await first({ [key]: String(v[key]) }));
    if (hit) return hit;
  }
  // Same slug or title: only when that entry is not clearly another series (other ID, other year).
  const { title, title_en: english, releaseDate, language } = v.fields;
  const rows = await docs.findMany({
    filters: { $and: [{ $or: [{ slug: seriesSlug(english, language) }, { title: { $eqi: title } }, { title: { $eqi: english } }] }, scope] },
    status: 'draft', populate, limit: 10,
  });
  return rows.find((m: any) => {
    const date = m.releaseDate || m.realeaseDate || m.releasedate;
    return ['tmdb_id', 'imdb_id'].every((k) => !m[k] || !v[k] || String(m[k]) === String(v[k]))
      && (!date || !releaseDate || String(date).slice(0, 4) === releaseDate.slice(0, 4));
  }) || null;
};

/** "mirzapur" / "mirzapur-hindi", always from the English title. */
export const seriesSlug = (english: string, language: string) => slugOf(english) + (language === 'hi' ? '-hindi' : '');

const freeSlug = async (strapi: any, uid: string, v: any, selfId?: string) => {
  const { title_en: english, language, releaseDate } = v.fields;
  const year = String(releaseDate || '').slice(0, 4);
  const options = [seriesSlug(english, language), ...(year ? [seriesSlug(`${english} ${year}`, language)] : []), seriesSlug(`${english} ${v.tmdb_id || Date.now()}`, language)];
  for (const slug of options) {
    const hit = await strapi.documents(uid).findFirst({ filters: { slug }, fields: ['slug'] });
    if (!hit || hit.documentId === selfId) return slug;
  }
  return `${options[0]}-${Date.now()}`;
};

const findTag = async (strapi: any, english: string, hindi: string | null) => {
  const docs = strapi.documents('api::tag.tag');
  const hindiName = hindi && DEVANAGARI.test(hindi) ? { hindi_name: hindi } : {};
  const found = (await docs.findFirst({ filters: { name: { $eqi: english } } })) || (await docs.findFirst({ filters: { slug: slugOf(english) } }));
  if (!found) return findOrCreateNamed(strapi, 'api::tag.tag', english, { slug: slugOf(english), ...hindiName });
  if (!isEmpty(hindiName) && isEmpty(found.hindi_name)) await docs.update({ documentId: found.documentId, data: hindiName });
  return found.documentId as string;
};

// ---- seasons -------------------------------------------------------------------

const buildSeasons = async (strapi: any, seasonAttrs: any, v: any, existing: any[], overwrite: boolean, base: string, photos: Photo[], notes: string[]) => {
  const comp = (key: string) => strapi.components[seasonAttrs[key].component].attributes;
  const [castA, crewA, epA, reviewA, awardA] = ['cast', 'crew', 'episodes_list', 'season_reviews', 'awards'].map(comp);
  const language = v.fields.language;
  const profiles = new Map<string, any>();
  const people = async (list: any[], attrs: any, limit: number, prefix: string) => {
    const rows: any[] = [];
    for (const [i, p] of (list || []).entries()) {
      const english = p.name_en || p.name;
      const key = `${p.tmdb_id}|${english}`;
      if (!profiles.has(key)) profiles.set(key, await findCelebrityProfile(strapi, { tmdb_id: p.tmdb_id, name: p.name, name_en: p.name_en }, language));
      const hit = profiles.get(key);
      const row: any = fitRow(attrs, {
        realName: language === 'hi' && hit && DEVANAGARI.test(hit.name) ? hit.name : p.name,
        characterName: p.role || p.character,
        celebrities_profiles: hit ? [hit.documentId] : null,
      });
      if (p.photo_url && i < limit) photos.push({ target: row, field: 'image', multiple: !!attrs.image.multiple, url: p.photo_url, name: `${prefix}-${slugOf(english)}` });
      rows.push(row);
    }
    return rows;
  };
  const episode = (e: any, n: number, i: number) => {
    const row: any = fitRow(epA, e);
    if (e.image_url && i < MAX_STILLS) photos.push({ target: row, field: 'image', multiple: !!epA.image.multiple, url: e.image_url, name: `${base}-s${n}-e${e.episodes_number}` });
    return row;
  };

  if (existing.some((s) => !s.season_number)) {
    notes.push('CHECK an existing season has no season number, so seasons were not changed: add the number and run again.');
    return { rows: null, profiles };
  }
  // An award the editor moved to another season is not added a second time.
  const awardKey = (a: any) => ['award_organization', 'award_category', 'award_winnerName', 'award_year'].map((k) => String(a[k] ?? '').trim().toLowerCase()).join('|');
  const haveAwards = new Set(overwrite ? [] : existing.flatMap((s) => (s.awards || []).map(awardKey)));
  const awardRows = (list: any[]) => (list || []).map((a) => fitRow(awardA, a)).filter((a) => !haveAwards.has(awardKey(a)));
  const out: any[] = [];
  let changed = false;
  const fresh = new Map<number, any>((v.seasons || []).map((s: any) => [s.season_number, s]));
  for (const old of existing) {
    const s = fresh.get(old.season_number);
    const row: any = { id: old.id };
    out.push(row);
    if (!s) continue;
    fresh.delete(old.season_number);
    const before = photos.length;
    const { cast, crew, episodes_list: episodes, awards, season_number: n, ...plain } = s;
    for (const [k, value] of Object.entries(fitRow(seasonAttrs, plain))) if (overwrite || isEmpty(old[k])) row[k] = value;
    if (cast?.length && (overwrite || isEmpty(old.cast))) row.cast = await people(cast, castA, MAX_CAST_PHOTOS, `${base}-cast`);
    if (crew?.length && (overwrite || isEmpty(old.crew))) row.crew = await people(crew, crewA, MAX_CREW_PHOTOS, `${base}-crew`);
    if (overwrite || isEmpty(old.awards)) {
      const rows = awardRows(awards);
      if (rows.length) row.awards = rows;
    }
    const have = new Map<number, any>((old.episodes_list || []).map((e: any) => [e.episodes_number, e]));
    const merged = (old.episodes_list || []).map((e: any) => ({ id: e.id }));
    let touched = false;
    const numbered = (old.episodes_list || []).every((e: any) => e.episodes_number);
    if (!numbered) notes.push(`CHECK season ${n} has an episode without a number: its episode list was not changed.`);
    for (const [i, e] of (numbered ? episodes || [] : []).entries()) {
      const now = have.get(e.episodes_number);
      const mark = photos.length;
      const next = episode(e, n, i);
      if (!now) { merged.push(next); touched = true; continue; }
      const target = merged.find((m: any) => m.id === now.id);
      for (const [k, value] of Object.entries(next)) if (overwrite || isEmpty(now[k])) { target[k] = value; touched = true; }
      if (photos.length > mark) {
        if (overwrite || isEmpty(now.image)) { photos[mark].target = target; touched = true; } else photos.length = mark;
      }
    }
    if (touched) row.episodes_list = merged;
    if (Object.keys(row).length > 1 || photos.length > before) changed = true;
  }
  for (const s of fresh.values()) {
    changed = true;
    const { cast, crew, episodes_list: episodes, awards, ...plain } = s;
    const row: any = fitRow(seasonAttrs, plain);
    row.cast = await people(cast, castA, MAX_CAST_PHOTOS, `${base}-cast`);
    row.crew = await people(crew, crewA, MAX_CREW_PHOTOS, `${base}-crew`);
    row.episodes_list = (episodes || []).map((e: any, i: number) => episode(e, s.season_number, i));
    row.awards = awardRows(awards);
    // TMDB reviews are about the whole series; every season shows them, as before.
    row.season_reviews = (v.reviews || []).map((r: any) => fitRow(reviewA, r));
    out.push(row);
  }
  return changed ? { rows: out, profiles } : { rows: null, profiles };
};

// ---- save ----------------------------------------------------------------------

const upload = async (strapi: any, photos: Photo[], uploads: Uploads, notes: string[]) => {
  const urls = [...new Map(photos.map((p) => [p.url, p])).values()];
  const todo = urls.filter((p) => !uploads.has(p.url)).slice(0, Math.max(0, MAX_PHOTOS - uploads.size));
  const all = uploadMany(strapi, todo.map(({ url, name }) => ({ url, name })), notes);
  todo.forEach((p, i) => uploads.set(p.url, all.then((ids) => ids[i])));
  for (const p of photos) {
    const id = await uploads.get(p.url);
    if (id) p.target[p.field] = p.multiple ? [id] : id;
  }
  const left = urls.filter((p) => !uploads.has(p.url)).length;
  if (left) notes.push(`CHECK ${left} photos were not uploaded (limit ${MAX_PHOTOS} per run): run again to add more.`);
};

export const upsertSeries = async (strapi: any, kind: Kind, v: any, opts: { overwrite?: boolean; documentId?: string; uploads?: Uploads } = {}) => {
  const { uid, category } = KINDS[kind];
  const attrs = strapi.contentTypes[uid].attributes;
  const overwrite = Boolean(opts.overwrite);
  const uploads: Uploads = opts.uploads || new Map();
  const f = v.fields;
  const notes: string[] = [...(v.notes || [])];
  const seasonsKey = firstKey(attrs, ['series_seasons', 'shows_seasons', 'seasons'])!;
  const ottKey = firstKey(attrs, ['watchingPlatform', 'watching_platform'])!;
  const categoryKey = firstKey(attrs, ['categories', 'category'])!;
  const populate: any = {
    poster: true, backdrop_poster: true, genres: true, languages: true, tag: true, faqs: true, gallery: true, [ottKey]: true, [categoryKey]: true,
    [seasonsKey]: { populate: { cast: true, crew: true, awards: true, episodes_list: { populate: ['image'] } } },
  };
  const existing = await findEntry(strapi, uid, v, populate, opts.documentId);
  if (opts.documentId && !existing) throw new SeriesError('The entry was not found.', 404);
  const want = (key: string) => attrs[key] && (overwrite || isEmpty(existing?.[key]));
  const data: any = {};
  const kept: string[] = [];
  const put = (key: string, value: any) => {
    if (!attrs[key] || isEmpty(value)) return;
    const fitted = fit(attrs[key], value);
    if (fitted === undefined) notes.push(`CHECK ${key} "${value}" is not in this Strapi's list: left empty.`);
    else if (want(key)) data[key] = fitted;
    else kept.push(key);
  };

  put('title', f.title);
  for (const key of ['description', 'metadescription', 'tagline', 'country', 'production_company', 'runtime', 'trailer_id', 'age_rating', 'running_status']) put(key, f[key]);
  for (const key of ['releaseDate', 'releasedate', 'realeaseDate']) put(key, f.releaseDate); // TV shows have two date fields; the site reads one of them
  for (const key of ['seasonNumber', 'total_seasons']) put(key, f.season_count);
  // Rating and votes belong together: never one from IMDb and the other from somewhere else.
  if (overwrite || (isEmpty(existing?.rating) && isEmpty(existing?.total_votes))) { put('rating', f.rating); put('total_votes', f.total_votes); } else kept.push('rating');
  for (const key of ['tmdb_id', 'imdb_id']) if (v[key] && isEmpty(existing?.[key])) data[key] = String(v[key]);
  if (isEmpty(existing?.language)) data.language = f.language;
  if (isEmpty(existing?.slug)) data.slug = await freeSlug(strapi, uid, v, existing?.documentId);
  const base = data.slug || existing.slug;
  for (const [key, rows] of [['faqs', f.faqs], [ottKey, f.where_to_watch]] as const) {
    if (!rows?.length) continue;
    const rowAttrs = strapi.components[attrs[key].component].attributes;
    if (want(key)) data[key] = rows.map((r: any) => fitRow(rowAttrs, r)); else kept.push(key);
  }

  // Lookup records
  const created: string[] = [];
  for (const [key, lookup, field, values] of [['genres', 'api::genre.genre', 'name', v.genres], ['languages', 'api::language.language', 'language', v.languages]] as const) {
    if (!values?.length) continue;
    if (!want(key)) { kept.push(key); continue; }
    const ids = [];
    for (const value of values) ids.push(await findOrCreate(strapi, lookup, field, value, created));
    data[key] = [...new Set(ids.filter(Boolean))];
  }
  if (want(categoryKey)) {
    const row = await strapi.documents('api::category.category').findFirst({ filters: { slug: category }, fields: ['slug'] });
    if (row) data[categoryKey] = attrs[categoryKey].relation === 'manyToMany' ? [row.documentId] : row.documentId;
    else notes.push(`CHECK category "${category}" does not exist: choose the category yourself.`);
  }
  if (want('tag')) data.tag = await findTag(strapi, f.title_en, f.language === 'hi' ? f.title : null);

  // Seasons and photos
  const photos: Photo[] = [];
  const seasons = await buildSeasons(strapi, strapi.components[attrs[seasonsKey].component].attributes, v, existing?.[seasonsKey] || [], overwrite, base, photos, notes);
  if (seasons.rows) data[seasonsKey] = seasons.rows;
  const media = v.media || {};
  const images = [
    ...(media.poster_url && want('poster') ? [{ field: 'poster', url: media.poster_url, name: `${base}-poster` }] : []),
    ...(media.backdrop_url && want('backdrop_poster') ? [{ field: 'backdrop_poster', url: media.backdrop_url, name: `${base}-backdrop`, aspect: SIXTEEN_NINE }] : []),
  ];
  // Poster and backdrop first, so a long list of episode photos never uses up their place.
  for (const img of images) {
    if (!uploads.has(img.url)) uploads.set(img.url, uploadMany(strapi, [img], notes).then((ids) => ids[0]));
    const id = await uploads.get(img.url);
    if (id) data[img.field] = id;
  }
  if (media.gallery?.length && want('gallery')) {
    const rows = media.gallery.map(() => ({ caption: f.title }));
    rows.forEach((target: any, i: number) => photos.unshift({ target, field: 'image', multiple: false, url: media.gallery[i], name: `${base}-gallery-${i + 1}` }));
    data.gallery = rows;
  }
  await upload(strapi, photos, uploads, notes);
  if (data.gallery) {
    data.gallery = data.gallery.filter((r: any) => r.image);
    if (!data.gallery.length) delete data.gallery;
  }

  // Photos take minutes. What an editor filled in the meantime stays; changed seasons are left alone.
  if (existing && !overwrite) {
    const now = await strapi.documents(uid).findOne({ documentId: existing.documentId, status: 'draft', populate });
    if (!now) throw new SeriesError('The entry was deleted while it was being filled.', 409);
    for (const key of Object.keys(data)) {
      if (key === seasonsKey ? JSON.stringify(now[key]) !== JSON.stringify(existing[key]) : !isEmpty(now[key])) {
        delete data[key];
        notes.push(`CHECK ${key} was edited while this ran: not changed. Run again to fill what is still empty.`);
      }
    }
  }

  const unlinked = [...seasons.profiles.values()].filter((p) => !p).length;
  if (unlinked) notes.push(`CHECK ${unlinked} cast / crew members have no ${f.language === 'hi' ? 'Hindi ' : ''}celebrity profile yet (saved by name only).`);
  if (created.length) notes.push(`Created: ${created.join(', ')}`);
  if (kept.length) notes.unshift(`Kept existing values: ${[...new Set(kept)].join(', ')}`);

  const docs = strapi.documents(uid);
  saving++;
  try {
    const entry = !existing ? await docs.create({ data })
      : Object.keys(data).length ? await docs.update({ documentId: existing.documentId, data }) // the draft only
      : existing;
    return { documentId: entry.documentId, title: entry.title, language: f.language, action: existing ? 'updated' : 'created', filled: Object.keys(data), notes };
  } finally {
    saving--;
  }
};

const run = async (strapi: any, input: SeriesInput) => {
  const result = await fetchSeries(input);
  const uploads: Uploads = new Map();
  const entries: any[] = [];
  for (const v of result.versions) {
    try {
      entries.push(await upsertSeries(strapi, input.kind, v, { overwrite: input.overwrite, documentId: input.documentId, uploads }));
    } catch (e: any) {
      // One language failing must not hide that the other one was saved.
      const where = e?.details?.errors?.[0]?.path?.join?.('.');
      strapi.log.error(`[series] ${v.fields.language} entry of "${input.name}" not saved: ${e?.message || e}${where ? ` (${where})` : ''}`);
      entries.push({ language: v.fields.language, error: `Not saved: ${e?.message || e}${where ? ` (${where})` : ''}` });
    }
  }
  if (entries.every((e) => e.error)) throw new SeriesError(entries[0]?.error || 'Nothing was saved');
  return { entries, notes: result.notes, source: result.report?.source, sources: result.report?.sources ?? [], seconds: result.report?.seconds };
};

// ---- jobs ----------------------------------------------------------------------

export type Job = { id: string; kind: Kind; input: string; state: 'waiting' | 'running' | 'done' | 'error'; result?: any; error?: string; at: number };
const jobs = new Map<string, Job>();
let queue: Promise<unknown> = Promise.resolve();

export const startSeriesJob = (strapi: any, input: SeriesInput): Job => {
  const name = String(input.name || '').trim();
  if (!name) throw new SeriesError('Title, IMDb ID or TMDB ID is required', 400);
  if (!Object.prototype.hasOwnProperty.call(KINDS, input.kind)) throw new SeriesError('Choose web series, TV show or web show', 400);
  for (const [id, old] of jobs) if (Date.now() - old.at > 24 * 3600 * 1000 && ['done', 'error'].includes(old.state)) jobs.delete(id);
  const job: Job = { id: randomUUID(), kind: input.kind, input: name, state: 'waiting', at: Date.now() };
  jobs.set(job.id, job);
  queue = queue.then(async () => {
    job.state = 'running';
    try {
      job.result = await run(strapi, { ...input, name });
      job.state = 'done';
    } catch (e: any) {
      job.error = e?.message || String(e);
      job.state = 'error';
      strapi.log.error(`[series] "${name}" failed: ${job.error}`);
    }
  });
  return job;
};
export const getSeriesJob = (id: string) => jobs.get(id);

// ---- lifecycle -------------------------------------------------------------------

/**
 * An editor creates an entry in the Content Manager with a TMDB / IMDb ID: that draft is filled once, in the
 * background (empty fields only). Saving and publishing later never fetch again, so editor changes stay.
 */
export const seriesLifecycle = (kind: Kind) => ({
  async afterCreate(event: any) {
    const r = event.result || {};
    const id = String(r.tmdb_id || r.imdb_id || '').trim();
    if (!r.documentId || r.publishedAt || !id || automationIsSaving()) return;
    // After the save is committed, and with this entry's language only: the other language is made on the page.
    setTimeout(() => startSeriesJob(strapi, { kind, name: id, documentId: r.documentId, language: r.language === 'hi' ? 'hi' : 'en' }), 1500);
  },
});
