// AI Writer: media for the article body (Dec 2026).
//  - officialHandles: verified social accounts of EntertainIndia celebrity profiles named in the keyword, sent to the
//    Python writer so it can find an official Instagram / X / YouTube post to embed.
//  - addBodyImages: up to 2 images in 16:9, ONLY from safe sources:
//      1. the tagged celebrity's profile_bg_poster / the tagged movie's backdrop (already in the Media Library),
//      2. else a free-licence Wikimedia Commons photo from the writer (cropped to 16:9, credit as caption + line).
//    News-site photos are never used (copyright).
import fs from 'fs/promises';
import os from 'os';
import path from 'path';
import { findCelebrityProfile, inLanguage, slugOf } from '../../../utils/celebrity-lookup';

const sharp = require('sharp');
const CELEB = 'api::celebrities-profile.celebrities-profile';
const MOVIE = 'api::movie.movie';
const SKIP_HEAD = /faq|frequently|final (word|thought|verdict)|conclusion|what'?s next|sawal/i;

type Block = Record<string, any>;
export type Photo = { name: string; url: string; credit: string; alt?: string; page?: string };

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

const isSixteenNine = (f: any) => {
  const w = Number(f?.width), h = Number(f?.height);
  return w > 0 && h > 0 && Math.abs(w / h - 16 / 9) / (16 / 9) <= 0.05;
};

/** 16:9 images the site already has for the tagged people / movies. */
const ownImages = async (strapi: any, tags: string[], lang: string) => {
  const out: { file: any; name: string }[] = [];
  for (const tag of tags.slice(0, 4)) {
    try {
      const prof = await findCelebrityProfile(strapi, { name: tag }, lang, { populate: { profile_bg_poster: true } });
      if (prof?.profile_bg_poster && isSixteenNine(prof.profile_bg_poster)) {
        out.push({ file: prof.profile_bg_poster, name: tag });
        continue;
      }
      const movie = await strapi.documents(MOVIE).findFirst({
        filters: { $and: [{ title: { $eqi: tag } }, inLanguage(lang)] },
        populate: { backdrop: true },
      });
      if (movie?.backdrop && isSixteenNine(movie.backdrop)) out.push({ file: movie.backdrop, name: tag });
    } catch {
      /* a lookup problem just means no image from this tag */
    }
  }
  return out;
};

/** Downloads a Commons photo, crops it to 16:9 (1280x720, keeps the interesting part) and uploads it. */
const uploadCommons = async (strapi: any, photo: Photo, slug: string) => {
  if (!/^https:\/\/upload\.wikimedia\.org\//.test(photo.url)) return null;   // free-licence photos only
  const res = await fetch(photo.url, {
    signal: AbortSignal.timeout(30000),
    headers: { 'User-Agent': 'EntertainIndia-AIWriter/1.0 (entertainindia.in@gmail.com)' },
  });
  if (!res.ok) throw new Error(`HTTP ${res.status}`);
  const buf = await sharp(Buffer.from(await res.arrayBuffer()))
    .rotate()
    .resize(1280, 720, { fit: 'cover', position: sharp.strategy.attention })
    .jpeg({ quality: 85 })
    .toBuffer();
  const fileName = `${slugOf(slug).slice(0, 50)}-${slugOf(photo.name).slice(0, 30)}-16x9.jpg`;
  const tmp = path.join(os.tmpdir(), `${Date.now()}-${fileName}`);
  await fs.writeFile(tmp, buf);
  try {
    const [file] = await strapi.plugin('upload').service('upload').upload({
      data: { fileInfo: { name: fileName, alternativeText: photo.alt || photo.name, caption: photo.credit } },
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
  opts: { tags: string[]; lang: string; photos?: Photo[]; slug: string }
) => {
  const notes: string[] = [];
  const picked: { block: Block[]; why: string }[] = [];
  const used = new Set<number>();
  for (const own of await ownImages(strapi, opts.tags || [], opts.lang)) {
    if (picked.length >= 2 || used.has(own.file.id)) continue;
    used.add(own.file.id);
    picked.push({ block: [imageBlock(own.file, own.name)], why: `${own.name} (EntertainIndia media)` });
  }
  for (const photo of opts.photos || []) {
    if (picked.length >= 2) break;
    try {
      const file = await uploadCommons(strapi, photo, opts.slug);
      if (file) picked.push({ block: [imageBlock(file, photo.alt || photo.name), creditBlock(photo.credit)], why: `${photo.name} (Wikimedia Commons, ${photo.page || photo.url})` });
    } catch (e: any) {
      notes.push(`IMAGE skipped: Commons photo of ${photo.name} could not be added (${e?.message || e})`);
    }
  }
  if (!picked.length) {
    notes.push('IMAGES: none added - no 16:9 image in the tagged profiles / movies and no free-licence photo found.');
    return { blocks, notes };
  }
  const where = slots(blocks);
  const out = [...blocks];
  // insert from the back so earlier positions stay right
  const plan = picked.slice(0, where.length).map((p, k) => ({ ...p, at: where[k] })).sort((a, b) => b.at - a.at);
  for (const p of plan) out.splice(p.at, 0, ...p.block);
  notes.push(`IMAGES: ${plan.length} added in 16:9 - ${picked.slice(0, where.length).map((p) => p.why).join('; ')}.`);
  return { blocks: out, notes };
};
