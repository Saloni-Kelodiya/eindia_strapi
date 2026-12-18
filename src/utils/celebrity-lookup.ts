// Finding a celebrity profile in the right language (shared by the Movie and Celebrity automations).
// Hindi and English profiles of one person are separate entries with the same tmdb_id:
//   English: Slug "salman-khan"        language "en" (or empty)
//   Hindi:   Slug "salman-khan-hindi"  language "hi"

const CELEB = 'api::celebrities-profile.celebrities-profile';
export const DEVANAGARI = /[\u0900-\u097F]/;

export const slugOf = (name: string) =>
  String(name || '').toLowerCase().normalize('NFKD').replace(/[^a-z0-9]+/g, '-').replace(/^-+|-+$/g, '').slice(0, 80);

/** "salman-khan" / "salman-khan-hindi", from the English name. Empty when there is no English name. */
export const profileSlug = (englishName: string, lang: string) => {
  const base = slugOf(englishName);
  return base ? base + (lang === 'hi' ? '-hindi' : '') : '';
};

/** Filter for one language; an entry without a language counts as English. */
export const inLanguage = (lang: string) =>
  lang === 'hi' ? { language: 'hi' } : { $or: [{ language: 'en' }, { language: { $null: true } }] };

/**
 * The profile in that language (never created here):
 *  1. Slug from the English name ("salman-khan-hindi" for Hindi)
 *  2. same TMDB person ID, same language
 *  3. same name (Hindi or English spelling), same language
 */
export const findCelebrityProfile = async (
  strapi: any,
  p: { tmdb_id?: string | null; name: string; name_en?: string | null },
  lang: string,
  opts: { status?: 'draft' | 'published'; populate?: any; fields?: string[] } = {}
) => {
  const docs = strapi.documents(CELEB);
  const q = (filters: any) =>
    docs.findFirst({
      filters,
      ...(opts.status ? { status: opts.status } : {}),
      ...(opts.populate ? { populate: opts.populate } : { fields: opts.fields || ['name', 'Slug', 'language'] }),
    });
  const english = p.name_en || (DEVANAGARI.test(p.name || '') ? '' : p.name);
  const slug = english ? profileSlug(english, lang) : '';
  if (slug) {
    const bySlug = await q({ Slug: slug });
    if (bySlug) return bySlug;
  }
  const scope = inLanguage(lang);
  if (p.tmdb_id) {
    const byTmdb = await q({ $and: [{ tmdb_id: String(p.tmdb_id) }, scope] });
    if (byTmdb) return byTmdb;
  }
  for (const name of [...new Set([p.name, english].filter(Boolean))]) {
    const byName = await q({ $and: [{ name: { $eqi: name } }, scope] });
    if (byName) return byName;
  }
  return null;
};
