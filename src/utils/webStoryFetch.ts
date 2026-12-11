import axios from 'axios';
import * as cheerio from 'cheerio';
import fs from 'fs';
import path from 'path';
import os from 'os';

export const WEB_STORY_UID = 'api::web-story.web-story';

const HEADERS = {
  'User-Agent':
    'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36',
  Accept: 'text/html,application/xhtml+xml,image/avif,image/webp,image/*,*/*;q=0.8',
  'Accept-Language': 'en-US,en;q=0.9',
};

const MIME_EXT: Record<string, string> = {
  'image/jpeg': 'jpg',
  'image/jpg': 'jpg',
  'image/png': 'png',
  'image/webp': 'webp',
  'image/gif': 'gif',
  'image/avif': 'avif',
};

const createSlug = (t: string) =>
  t.toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/(^-|-$)+/g, '').substring(0, 60);

const cut = (s: string, n: number) => (s.length > n ? s.substring(0, n - 3) + '...' : s);

async function uploadImage(strapi: any, imageUrl: string, baseName: string) {
  let tmpPath = '';
  try {
    const res = await axios.get(imageUrl, {
      responseType: 'arraybuffer',
      timeout: 20000,
      headers: HEADERS,
    });
    const mime = String(res.headers['content-type'] || 'image/jpeg').split(';')[0].trim().toLowerCase();
    if (!mime.startsWith('image/')) throw new Error(`Not an image (${mime})`);
    const ext = MIME_EXT[mime] || 'jpg';
    const buffer = Buffer.from(res.data);
    const fileName = `${baseName}.${ext}`;

    tmpPath = path.join(os.tmpdir(), `${baseName}-${Date.now()}.${ext}`);
    await fs.promises.writeFile(tmpPath, buffer);

    // Strapi 5 expects: filepath, originalFilename, mimetype, size
    const uploaded = await strapi.plugin('upload').service('upload').upload({
      data: { fileInfo: { name: fileName, alternativeText: baseName } },
      files: {
        filepath: tmpPath,
        originalFilename: fileName,
        mimetype: mime,
        size: buffer.byteLength,
      },
    });
    return uploaded?.length ? uploaded[0].id : null;
  } catch (e: any) {
    console.error(`❌ Image upload failed [${baseName}]:`, e.message);
    return null;
  } finally {
    if (tmpPath && fs.existsSync(tmpPath)) await fs.promises.unlink(tmpPath).catch(() => {});
  }
}

function pickImage($slide: cheerio.Cheerio<any>, pageUrl: string): string | null {
  const el = $slide.find('amp-img, img').first();
  let src =
    el.attr('src') ||
    el.attr('srcset')?.split(',')[0].trim().split(' ')[0] ||
    el.attr('data-src') ||
    $slide.find('amp-video').first().attr('poster') ||
    '';
  if (!src) return null;
  try {
    return new URL(src, pageUrl).href; // handles relative + protocol-relative urls
  } catch {
    return null;
  }
}

async function slugIsTaken(strapi: any, slug: string, ownDocumentId?: string) {
  const found = await strapi.documents(WEB_STORY_UID).findMany({
    filters: { slug },
    status: 'draft',
    limit: 2,
  });
  return found.some((d: any) => d.documentId !== ownDocumentId);
}

/** Called from document-service middleware. Mutates context.params.data */
export async function fillWebStoryFromUrl(strapi: any, params: any) {
  const data = params.data;
  if (!data) return;

  const sourceUrl = String(data.source_url ?? '').trim();
  if (!sourceUrl.startsWith('http')) return;

  // Update case: same URL + slides already exist => don't overwrite manual edits
  if (params.documentId) {
    const existing = await strapi
      .documents(WEB_STORY_UID)
      .findOne({ documentId: params.documentId, status: 'draft', populate: ['slides'] })
      .catch(() => null);
    if (existing && existing.source_url === sourceUrl && existing.slides?.length) {
      console.log('ℹ️ Source URL same hai, scrape skip.');
      return;
    }
  }

  console.log(`🔍 Fetching Web Story: ${sourceUrl}`);
  const response = await axios.get(sourceUrl, { headers: HEADERS, timeout: 20000 });
  const $ = cheerio.load(response.data);

  const title = cut(
    ($('amp-story').attr('title') ||
      $('meta[property="og:title"]').attr('content') ||
      $('title').text() ||
      '').trim(),
    80
  );
  if (!title) throw new Error('Page pe title nahi mila');

  data.title = title;
  data.seo_title = title;
  data.seo_description = cut(
    ($('meta[name="description"]').attr('content') ||
      $('meta[property="og:description"]').attr('content') ||
      title).trim(),
    160
  );

  // Slug: form ka default "web-story-N" overwrite karo
  if (!data.slug || /^web-story(-\d+)?$/.test(data.slug)) {
    let slug = createSlug(title) || 'web-story';
    if (await slugIsTaken(strapi, slug, params.documentId)) slug += `-${Date.now().toString(36)}`;
    data.slug = slug;
  }

  // Slides
  const raw: { image: string | null; heading: string; text: string }[] = [];
  $('amp-story-page').each((_, el) => {
    const s = $(el);
    const heading = s.find('h1, h2, h3').first().text().trim();
    const text = s.find('p').first().text().trim();
    const image = pickImage(s, sourceUrl);
    if (image || heading || text) raw.push({ image, heading, text });
  });

  if (!raw.length) {
    console.log('⚠️ Is URL pe koi slide nahi mili (AMP story hai?).');
    // heroText required hai, fallback
    data.heroText = data.heroText || title;
    return;
  }

  console.log(`⏳ ${raw.length} slides ki images download ho rahi hain...`);
  const slides: any[] = [];
  for (let i = 0; i < raw.length; i++) {
    const r = raw[i];
    const slide: any = {
      heading: cut(r.heading || r.text, 80),
      description: r.text || '', // Markdown editor => plain string
      ctaText: 'Read More',
      ctaUrl: sourceUrl,
    };
    if (r.image) {
      const id = await uploadImage(strapi, r.image, `slide-${i + 1}-${data.slug}`);
      if (id) {
        slide.image = id;
        if (i === 0) data.thumbnail = id;
      }
    }
    slides.push(slide);
  }

  data.slides = slides;
  data.heroText = cut(raw[0].heading || title, 80);
  console.log(`✅ Web Story ready: ${slides.length} slides`);
}