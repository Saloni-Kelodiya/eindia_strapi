// AI Writer: media for the article body (Dec 2026).
//  - officialHandles: verified social accounts of EntertainIndia celebrity profiles named in the keyword, sent to the
//    Python writer so it can find an official Instagram / X / YouTube post to embed.
//  - addBodyImages: up to 2 images in 16:9 that belong to THIS news only: thumbnails of official YouTube videos
//    about it, found and checked by the Python writer (official channel, topic, date). Never a general photo of the
//    person / movie (profile background, Commons), never a news-site photo (copyright).
import fs from 'fs/promises';
import os from 'os';
import path from 'path';
import { slugOf } from '../../../utils/celebrity-lookup';
import { assertAspect } from '../../../utils/image-shape';

const CELEB = 'api::celebrities-profile.celebrities-profile';
const SKIP_HEAD = /faq|frequently|final (word|thought|verdict)|conclusion|what'?s next|sawal/i;

type Block = Record<string, any>;
export type NewsImage = { name: string; url: string; credit: string; alt?: string; video?: string };

const COMMON = new Set(['news', 'latest', 'today', 'live', 'record', 'world', 'breaks', 'instagram', 'video', 'movie',
  'film', 'release', 'date', 'trailer', 'review', 'box', 'office', 'collection', 'with', 'from', 'about', 'after']);

/** 1-3 word phrases of the keyword / H1 that could be a person's name or nickname. */
export const namePhrases = (text: string) => {
  const words = String(text || '').replace(/[^\p{L}\p{N}' ]+/gu, ' ').split(/\s+/).filter(Boolean);
  const out = new Set<string>();
  for (let n = 3; n >= 1; n--) {
    for (let i = 0; i + n <= words.length; i++) {
      const phrase = words.slice(i, i + n).join(' ');
      if (phrase.length < 4 || (n === 1 && COMMON.has(phrase.toLowerCase()))) continue;
      out.add(phrase);
    }
  }
  return [...out].slice(0, 40);
};

export const officialHandles = async (strapi: any, text: string) => {
  const phrases = namePhrases(text);
  if (!phrases.length) return [];
  const profiles = await strapi.documents(CELEB).findMany({
    filters: { $or: [...phrases.map((p) => ({ name: { $eqi: p } })),
      ...phrases.filter((p) => p.length >= 5).map((p) => ({ popularname: { $containsi: p } }))] },
    fields: ['name', 'popularname'],
    populate: { social_account: true },
    limit: 10,
  });
  const lower = new Set(phrases.map((p) => p.toLowerCase()));
  const out: any[] = [];
  for (const prof of profiles || []) {
    // a nickname counts only when it is one whole entry of popularname ("ScoutOP", not part of a word)
    const nick = String(prof.popularname || '').split(',').map((x) => x.trim().toLowerCase()).some((x) => lower.has(x));
    if (!lower.has(String(prof.name || '').toLowerCase()) && !nick) continue;
    for (const acc of prof.social_account || []) {
      if (acc?.verified === false || !['Instagram', 'Twitter', 'YouTube'].includes(acc?.platform)) continue;
      if (!acc.username && !acc.profileurl) continue;
      out.push({ platform: acc.platform, username: acc.username || null, url: acc.profileurl || null, name: prof.name });
    }
  }
  return out.slice(0, 12);
};

/** Downloads the thumbnail of an official YouTube video about THIS news; kept only when it is really 16:9. */
const uploadNewsImage = async (strapi: any, img: NewsImage, slug: string) => {
  if (!/^https:\/\/i\.ytimg\.com\/vi\/[A-Za-z0-9_-]{11}\/maxresdefault\.jpg$/.test(img.url)) return null;
  const res = await fetch(img.url, { signal: AbortSignal.timeout(30000) });
  if (!res.ok) throw new Error(`HTTP ${res.status}`);
  const buf = Buffer.from(await res.arrayBuffer());
  await assertAspect(buf);   // never cropped or stretched: a thumbnail that is not 16:9 is skipped
  const id = img.url.split('/')[4];
  const fileName = `${slugOf(slug).slice(0, 50)}-youtube-${id}.jpg`;
  const tmp = path.join(os.tmpdir(), `${Date.now()}-${fileName}`);
  await fs.writeFile(tmp, buf);
  try {
    const [file] = await strapi.plugin('upload').service('upload').upload({
      data: { fileInfo: { name: fileName, alternativeText: img.alt || img.name, caption: img.credit } },
      files: { filepath: tmp, originalFilename: fileName, mimetype: 'image/jpeg', size: buf.length },
    });
    return file || null;
  } finally {
    await fs.unlink(tmp).catch(() => {});
  }
};

const imageBlock = (file: any, alt: string): Block => ({
  type: 'image',
  image: { ...file, alternativeText: file.alternativeText || alt },
  children: [{ type: 'text', text: '' }],
});

const creditBlock = (credit: string): Block => ({ type: 'paragraph', children: [{ type: 'text', text: credit, italic: true }] });

/** Where images go: before the first H2 (after the intro), then before the middle H2. */
const slots = (blocks: Block[]) => {
  const heads = blocks
    .map((b, i) => ({ b, i }))
    .filter(({ b }) => b.type === 'heading' && Number(b.level) === 2)
    .filter(({ b }) => !SKIP_HEAD.test((b.children || []).map((c: any) => c.text || '').join(' ')))
    .map(({ i }) => i);
  if (!heads.length) return [blocks.length];
  const second = heads.length >= 3 ? heads[Math.floor(heads.length / 2)] : heads[1];
  return [heads[0], ...(second && second !== heads[0] ? [second] : [])];
};

export const addBodyImages = async (
  strapi: any,
  blocks: Block[],
  opts: { images?: NewsImage[]; slug: string; cache?: Map<string, any> }
) => {
  const notes: string[] = [];
  const picked: { block: Block[]; why: string }[] = [];
  for (const img of opts.images || []) {
    if (picked.length >= 2) break;
    try {
      // the Hindi / English twin reuses the file uploaded for the first version
      const file = opts.cache?.get(img.url) || (await uploadNewsImage(strapi, img, opts.slug));
      if (file) opts.cache?.set(img.url, file);
      if (file) picked.push({ block: [imageBlock(file, img.alt || img.name), creditBlock(img.credit)], why: img.video || img.url });
    } catch (e: any) {
      notes.push(`IMAGE skipped: ${img.video || img.url} (${e?.message || e})`);
    }
  }
  if (!picked.length) {
    notes.push('IMAGES: none - no official video / post image about this news was found (general photos are not used).');
    return { blocks, notes };
  }
  const where = slots(blocks);
  const out = [...blocks];
  // insert from the back so earlier positions stay right
  const plan = picked.slice(0, where.length).map((p, k) => ({ ...p, at: where[k] })).sort((a, b) => b.at - a.at);
  for (const p of plan) out.splice(p.at, 0, ...p.block);
  notes.push(`IMAGES: ${plan.length} added in 16:9 from official videos about this news - ${picked.slice(0, where.length).map((p) => p.why).join('; ')}.`);
  return { blocks: out, notes };
};
