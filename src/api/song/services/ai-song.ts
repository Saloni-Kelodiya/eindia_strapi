// Song automation: asks the Python writer (ai-writer/song.py) for verified data, then CREATES or
// UPDATES the song's DRAFT. Editors review and publish. Same approach as movie/services/ai-movie.ts.
//
// Rules
// - Input: a title ("Title", "Title - Film", "Title - Singer") or a YouTube link.
// - Upsert: an existing song is found by slug or title within the same language, and only when its album is the
//   same or empty (many songs share a title). On update only EMPTY fields are filled, unless "overwrite" is on.
// - Each song gives TWO entries from one research run: language "en" and language "hi".
// - Hindi song: a separate entry; slug from the English title + "-hindi"; names in Hindi, linked to Hindi profiles.
// - song_singer = who sings; song_artists = composer, then lyricist. Each is linked to a celebrity profile that
//   ALREADY exists, else saved by name with the "profile does not exist" switch on. Profiles are never created.
// - Lookup records it may find or create (published): music genre (only the writer's default list, when none exist), language.
// - categories: linked to the EXISTING industry category (Bollywood, Tollywood...) when it is clear, because the site
//   uses it in the song's address. Never created. Genres are picked from the ones this Strapi already has.
// - Platform: YouTube, Spotify, Apple Music, JioSaavn, Gaana. Missing ones are ADDED to a song that already has some.
// - NEVER touched: trending, author.

import { findCelebrityProfile, inLanguage, slugOf } from '../../../utils/celebrity-lookup';
import { findOrCreate, isEmpty, uploadMany } from '../../movie/services/ai-movie';

const UID = 'api::song.song';
const GENRE = 'api::music-genre.music-genre';
const CATEGORY = 'api::category.category';
const LANGUAGE = 'api::language.language';

export class SongError extends Error {
  status: number;
  constructor(message: string, status = 502) {
    super(message);
    this.status = status;
  }
}

const writerUrl = () => {
  const base = (process.env.AI_WRITER_URL || 'http://127.0.0.1:8317/ai-article-writer').trim().replace(/\/+$/, '');
  return base.replace(/\/ai-article-writer$/, '/song-writer');
};

export type SongInput = { name: string; language?: string; instructions?: string; overwrite?: boolean };

type Person = { name: string; name_en?: string };
type WriterResult = {
  ok: true;
  fields: any;
  album_en?: string | null;
  platforms?: { name: string; url: string }[];
  category?: string | null;
  thumbnail_url?: string | null;
  singers?: Person[];
  artists?: Person[];
  genres?: string[];
  languages?: string[];
  notes: string[];
  report: any;
};

const fetchSongFields = async (input: SongInput, genres: string[]): Promise<WriterResult[]> => {
  let res: Response;
  try {
    res = await fetch(writerUrl(), {
      method: 'POST',
      headers: { 'content-type': 'application/json', 'x-ai-writer-secret': process.env.AI_WRITER_SECRET || '' },
      body: JSON.stringify({ name: input.name, language: input.language, instructions: input.instructions, genres }),
      signal: AbortSignal.timeout(8 * 60 * 1000),
    });
  } catch (e: any) {
    throw new SongError(`Cannot reach the AI writer at ${writerUrl()}. Is it running? (${e?.message || e})`, 503);
  }
  const data: any = await res.json().catch(() => ({}));
  if (res.status === 403) {
    throw new SongError('The AI writer rejected the secret: AI_WRITER_SECRET must be set in .env, and be the same in ai-writer/.env if that file has one. Restart Strapi after changing it.');
  }
  if (res.status === 405 || (res.status === 404 && !data?.error)) {
    throw new SongError('The AI writer does not have the song endpoint yet. Update ai-writer (song.py, main.py) and restart Strapi.');
  }
  if (!res.ok || !data.ok) {
    throw new SongError(data.error || `AI writer error ${res.status}`, res.status >= 400 && res.status < 500 ? res.status : 502);
  }
  return data.versions as WriterResult[];
};

const same = (a?: string | null, b?: string | null) =>
  String(a || '').trim().toLowerCase() === String(b || '').trim().toLowerCase();

const POPULATE = {
  thumbnail: true, Platform: true, categories: true, music_genres: true, song_language: true, song_artists: true, song_singer: true,
};

const plain = (v: any) => String(v || '').toLowerCase().replace(/[^a-z0-9]/g, '');

// Which service a link belongs to, whatever the editor typed as its name ("youtube", "Jiosaavan"...).
const HOSTS: [RegExp, string][] = [
  [/youtube\.com|youtu\.be/i, 'YouTube'], [/spotify\.com/i, 'Spotify'], [/music\.apple\.com|itunes\.apple\.com/i, 'Apple Music'],
  [/jiosaavn\.com|saavn\.com/i, 'Jiosaavn'], [/gaana\.com/i, 'Gaana'],
];
const serviceOf = (row: any) => plain(HOSTS.find(([rx]) => rx.test(row.url || ''))?.[1] || row.icon || row.name);

/**
 * The song's platform rows with the found links added. A platform that is already there keeps its link unless
 * overwrite is on; rows are never removed. Returns null when nothing changes.
 * `icon` is the text the website shows, so it is always set; `name` only when this Strapi's list has it.
 */
const mergePlatforms = (strapi: any, current: any[], links: { name: string; url: string }[], overwrite: boolean) => {
  const component = strapi.contentTypes[UID].attributes.Platform?.component;
  const allowed: string[] | undefined = strapi.components[component]?.attributes?.name?.enum;
  const rows = (current || []).map(({ name, url, icon }: any) => ({ name, url, icon }));
  let changed = false;
  for (const { name, url } of links) {
    const row = {
      name: allowed ? allowed.find((a) => plain(a) === plain(name)) ?? null : name,
      url,
      icon: name === 'YouTube' ? 'youtube' : name,
    };
    const at = rows.findIndex((r) => serviceOf(r) === plain(name));
    if (at < 0) rows.push(row);
    else if (isEmpty(rows[at].url) || (overwrite && rows[at].url !== url)) rows[at] = row;
    else continue;
    changed = true;
  }
  return changed ? rows : null;
};

const findExisting = async (strapi: any, r: WriterResult, base: string, lang: string) => {
  const f = r.fields;
  const names = [...new Set([f.title, f.title_en].filter(Boolean))].map((t) => ({ title: { $eqi: t } }));
  const rows = await strapi.documents(UID).findMany({
    filters: { $and: [{ $or: [{ slug: base }, ...names] }, inLanguage(lang)] },
    status: 'draft', populate: POPULATE, limit: 20,
  });
  // The same title in another film is another song.
  const albums = [f.album, r.album_en].filter(Boolean);
  return rows.find((s: any) => albums.some((a) => same(s.album, a)))
    || rows.find((s: any) => isEmpty(s.album) || !albums.length) || null;
};

const uniqueSlug = async (strapi: any, title: string, album: string, suffix: string, selfId?: string) => {
  const options = [title, album && album !== title ? `${title}-${album}` : ''].filter(Boolean);
  for (let i = 2; i < 50; i++) options.push(`${title}-${i}`);
  for (const option of options) {
    const slug = option + suffix;
    const hit = await strapi.documents(UID).findFirst({ filters: { slug }, fields: ['slug'] });
    if (!hit || hit.documentId === selfId) return slug;
  }
  return `${title}-${Date.now()}${suffix}`;
};

/** Thumbnail URL -> media id, so the English and the Hindi entry share one uploaded file. */
type Uploads = Record<string, number>;

export const upsertSong = async (strapi: any, result: WriterResult, opts: { overwrite?: boolean; uploads?: Uploads } = {}) => {
  const f = result.fields;
  const lang = f.language === 'hi' ? 'hi' : 'en';
  const suffix = lang === 'hi' ? '-hindi' : '';
  const base = slugOf(f.title_en || f.title) || 'song';
  const notes: string[] = [...(result.notes || [])];
  const filled: string[] = [];
  const kept: string[] = [];
  const created: string[] = [];

  const existing = await findExisting(strapi, result, base + suffix, lang);
  const isNew = !existing;
  const data: any = {};
  /** True when the field may be written; remembers what was kept for the editor's note. */
  const want = (field: string, value: any) => {
    if (isEmpty(value)) return false;
    if (isNew || opts.overwrite || isEmpty(existing[field])) return true;
    kept.push(field);
    return false;
  };
  const set = (field: string, value: any) => { data[field] = value; filled.push(field); };

  for (const field of ['album', 'duration', 'releaseDate', 'body', 'metadescription']) {
    if (want(field, f[field])) set(field, f[field]);
  }
  if (isNew) data.language = lang;
  if (isNew || (opts.overwrite && f.title !== existing.title)) data.title = f.title;
  if (isNew || isEmpty(existing.slug)) {
    data.slug = await uniqueSlug(strapi, base, slugOf(result.album_en || ''), suffix, existing?.documentId);
  }

  const platforms = mergePlatforms(strapi, existing?.Platform, result.platforms || [], Boolean(opts.overwrite));
  if (platforms) set('Platform', platforms);
  const category = result.category
    ? await strapi.documents(CATEGORY).findFirst({ filters: { name: { $eqi: result.category } }, fields: ['name'] })
    : null;
  if (want('categories', category && [category.documentId])) set('categories', [category.documentId]);
  if (!category && isEmpty(existing?.categories)) notes.push('MISSING category: choose Bollywood, Hollywood... (the song page address uses it).');
  if (want('thumbnail', result.thumbnail_url)) {
    const url = result.thumbnail_url as string;
    const uploads = opts.uploads || {};
    const id = uploads[url] || (await uploadMany(strapi, [{ url, name: `${base}-thumbnail` }], notes))[0];
    if (id) {
      uploads[url] = id;
      set('thumbnail', id);
    }
  }

  for (const [field, uid, key, values] of [
    ['music_genres', GENRE, 'name', result.genres],
    ['song_language', LANGUAGE, 'language', result.languages],
  ] as const) {
    if (!want(field, values)) continue;
    const ids: (string | null)[] = [];
    for (const value of values || []) ids.push(await findOrCreate(strapi, uid, key, value, created));
    set(field, [...new Set(ids.filter(Boolean))]);
  }

  let unlinked = 0;
  for (const [field, people, profile, missing, name] of [
    ['song_singer', result.singers, 'singer_profile', 'profile_Not_exist', 'singer_name'],
    ['song_artists', result.artists, 'artist_profile', 'profile_Notexist', 'artist_name'],
  ] as const) {
    if (!want(field, people)) continue;
    const rows: any[] = [];
    for (const p of people || []) {
      const hit = await findCelebrityProfile(strapi, p, lang);
      if (!hit) unlinked++;
      rows.push(hit ? { [profile]: hit.documentId, [missing]: false } : { [name]: p.name, [missing]: true });
    }
    set(field, rows);
  }
  if (unlinked) notes.push(`CHECK ${unlinked} people have no ${lang === 'hi' ? 'Hindi ' : ''}celebrity profile yet (saved by name only).`);
  if (created.length) notes.push(`Created: ${created.join(', ')}`);
  if (kept.length) notes.unshift(`Kept existing values (overwrite off): ${kept.join(', ')}`);

  const docs = strapi.documents(UID);
  const entry = isNew
    ? await docs.create({ data })
    : Object.keys(data).length
      ? await docs.update({ documentId: existing.documentId, data }) // writes the draft only
      : existing;
  return { entry, action: isNew ? 'created' : 'updated', filled, kept, notes };
};

/** Researches the song once and saves an English and a Hindi entry (or only input.language when it is given). */
export const generateSongDraft = async (strapi: any, input: SongInput) => {
  const name = String(input.name || '').trim();
  if (!name) throw new SongError('Song title or YouTube link is required', 400);
  const genres = await strapi.documents(GENRE).findMany({ fields: ['name'], limit: 100 });
  const names = genres.map((g: any) => String(g.name || '').trim()).filter(Boolean);
  const versions = await fetchSongFields({ ...input, name }, [...new Set<string>(names)]);

  const entries: any[] = [];
  const uploads: Uploads = {};
  for (const version of versions) {
    const language = version.fields.language;
    try {
      const { entry, ...saved } = await upsertSong(strapi, version, { overwrite: input.overwrite, uploads });
      entries.push({ language, documentId: entry.documentId, title: entry.title, album: entry.album, status: 'draft', ...saved });
    } catch (e: any) {
      // One language failing must not hide that the other one was saved.
      strapi.log.error(`[song] ${language} entry of "${name}" not saved: ${e?.message || e}`);
      entries.push({ language, error: `Not saved: ${e?.message || e}` });
    }
  }
  if (entries.every((e) => e.error)) throw new SongError(entries[0]?.error || 'Nothing was saved');
  const report = versions[0]?.report;
  return { entries, source: report?.source, sources: report?.sources ?? [], seconds: report?.seconds };
};
