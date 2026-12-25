// AI movie awards: asks the Python writer (ai-writer/movie_awards.py) for the film's verified
// awards, then saves them in the Movie's `award` component on the DRAFT only.
// The live page changes only when an editor publishes. No other Movie field is touched.

const MOVIE = 'api::movie.movie';

export class MovieAwardsError extends Error {
  status: number;
  constructor(message: string, status = 502) {
    super(message);
    this.status = status;
  }
}

// Same AI writer server as articles, different endpoint.
const writerUrl = () => {
  const base = (process.env.AI_WRITER_URL || 'http://127.0.0.1:8317/ai-article-writer').trim().replace(/\/+$/, '');
  return base.replace(/\/ai-article-writer$/, '/movie-awards-writer');
};

type AwardRow = {
  title?: string | null;
  category?: string | null;
  year?: number | string | null;
  awardStatus?: 'Won' | 'Nominated' | null;
  iconType?: 'gold' | 'silver' | null;
  name?: string | null;
};

const fetchAwards = async (input: { title: string; year?: string; tmdb_id?: string; existing: AwardRow[]; instructions?: string }) => {
  let res: Response;
  try {
    res = await fetch(writerUrl(), {
      method: 'POST',
      headers: { 'content-type': 'application/json', 'x-ai-writer-secret': process.env.AI_WRITER_SECRET || '' },
      body: JSON.stringify(input),
      signal: AbortSignal.timeout(10 * 60 * 1000),
    });
  } catch (e: any) {
    throw new MovieAwardsError(`Cannot reach the AI writer at ${writerUrl()}. Is it running? (${e?.message || e})`, 503);
  }
  const data: any = await res.json().catch(() => ({}));
  if (res.status === 403) {
    throw new MovieAwardsError(
      process.env.AI_WRITER_SECRET
        ? 'The AI writer rejected the secret: AI_WRITER_SECRET in .env and in ai-writer/.env are different. Make them the same (or remove it from ai-writer/.env) and restart Strapi.'
        : 'AI_WRITER_SECRET is missing in .env. Add it (same value as in ai-writer/.env, if that file has one) and restart Strapi.',
      502,
    );
  }
  if (res.status === 404 || res.status === 405) {
    throw new MovieAwardsError('The AI writer does not have the movie awards endpoint yet. Update ai-writer and restart.', 502);
  }
  if (!res.ok || !data.ok) {
    throw new MovieAwardsError(data.error || `AI writer error ${res.status}`, res.status >= 400 && res.status < 500 ? res.status : 502);
  }
  return data as {
    ok: true;
    award: AwardRow[];
    added: number;
    removed_summaries: number;
    changed?: boolean;
    counts: { total: number; won: number; nominated: number };
    notes: string[];
    report: any;
  };
};

// Component rows go back without their ids: Strapi replaces the whole repeatable list.
const toComponent = (rows: AwardRow[]) =>
  rows.map((r) => ({
    title: r.title ?? null,
    category: r.category ?? null,
    year: r.year === '' || r.year == null ? null : Number(r.year),
    awardStatus: r.awardStatus ?? null,
    iconType: r.iconType ?? null,
    name: r.name ?? null,
  }));

export const generateMovieAwards = async (strapi: any, documentId: string, instructions?: string) => {
  if (!documentId) throw new MovieAwardsError('documentId is required', 400);
  const movie = await strapi.documents(MOVIE).findOne({
    documentId,
    status: 'draft',
    fields: ['title', 'releaseDate', 'tmdb_id'],
    populate: { award: true },
  });
  if (!movie) throw new MovieAwardsError('Movie not found', 404);

  const existing: AwardRow[] = (movie.award || []).map(({ id, ...rest }: any) => rest);
  const result = await fetchAwards({
    title: movie.title,
    year: movie.releaseDate ? String(movie.releaseDate).slice(0, 4) : undefined,
    tmdb_id: movie.tmdb_id || undefined,
    existing,
    instructions,
  });

  // changed: awards added, old summary/duplicate rows removed, or names cleaned up
  const changed = result.changed ?? (result.added > 0 || result.removed_summaries > 0);
  if (changed) {
    // update() without status writes the draft; published version stays as it is.
    await strapi.documents(MOVIE).update({ documentId, data: { award: toComponent(result.award) } });
  }
  return {
    documentId,
    title: movie.title,
    saved: changed,
    added: result.added,
    removedSummaries: result.removed_summaries,
    counts: result.counts,
    notes: result.notes,
    sources: result.report?.sources ?? [],
    searches: result.report?.searches ?? 0,
    seconds: result.report?.seconds,
  };
};

const slugOf = (text: string) =>
  text.toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-+|-+$/g, '').slice(0, 80) || 'movie';

// Typed-in movie that is not in Strapi yet: create a bare DRAFT (title, slug, release date).
// Poster, cast etc. are added by the editor later (required fields are only checked on publish).
// No tmdb_id is set, so the Movie lifecycle does not call TMDB here.
export const findOrCreateMovie = async (strapi: any, titleIn: string, releaseDateIn: string) => {
  const title = String(titleIn || '').trim().slice(0, 200);
  const releaseDate = String(releaseDateIn || '').trim();
  if (title.length < 2) throw new MovieAwardsError('Movie title is required', 400);
  if (!/^\d{4}-\d{2}-\d{2}$/.test(releaseDate)) throw new MovieAwardsError('Release date is required (YYYY-MM-DD)', 400);

  const year = releaseDate.slice(0, 4);
  const existing = await strapi.documents(MOVIE).findMany({
    status: 'draft',
    filters: { title: { $eqi: title } },
    fields: ['title', 'releaseDate'],
  });
  const same = existing.find((m: any) => String(m.releaseDate || '').slice(0, 4) === year) || (existing.length === 1 ? existing[0] : null);
  if (same) return { documentId: same.documentId, title: same.title, releaseDate: same.releaseDate, created: false };

  let slug = slugOf(`${title}-${year}`);
  for (let i = 2; await strapi.documents(MOVIE).findFirst({ filters: { slug }, status: 'draft' }); i++) {
    slug = slugOf(`${title}-${year}-${i}`);
  }
  const today = new Date().toISOString().slice(0, 10);
  const entry = await strapi.documents(MOVIE).create({
    data: { title, slug, releaseDate, releaseType: releaseDate > today ? 'upcoming' : 'released', language: 'en' },
  });
  return { documentId: entry.documentId, title, releaseDate, created: true };
};
