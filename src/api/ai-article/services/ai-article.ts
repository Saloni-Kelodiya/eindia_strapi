import { factories } from '@strapi/strapi';
import { findOrCreateNamed } from '../../../utils/find-or-create';
import fs from 'fs/promises';
import http from 'http';
import https from 'https';
import os from 'os';
import path from 'path';
import { markdownToBlocks } from '../utils/markdown-to-blocks';
import { blocksToMarkdown } from '../utils/blocks-to-markdown';
import { addBodyImages, officialHandles } from '../utils/article-media';

const UID = 'api::ai-article.ai-article';

/** Markdown / HTML -> plain text (same rules as plain_text() in ai-writer/main.py). Paragraph breaks are kept. */
export const plainText = (value: unknown) =>
  String(value ?? '')
    .replace(/!\[[^\]]*\]\([^)]*\)/g, '')
    .replace(/\[([^\]]+)\]\([^)]*\)/g, '$1')
    .replace(/<\/?[a-zA-Z][^>]*>/g, '')
    .replace(/(\*\*|__)([\s\S]+?)\1/g, '$2')
    .replace(/(^|[^\w*])\*(?!\s)([^*\n]+?)\*(?![\w*])/g, '$1$2')
    .replace(/(^|[^\w_])_(?!\s)([^_\n]+?)_(?![\w_])/g, '$1$2')
    .replace(/`([^`]*)`/g, '$1')
    .replace(/^[ \t]{0,3}(#{1,6}\s+|>\s?|[-*+]\s+|\d+[.)]\s+)/gm, '')
    .replace(/\*\*|__/g, '')
    .replace(/[ \t]+/g, ' ')
    .replace(/\n\s*\n+/g, '\n\n')
    .trim();
const ARTICLE = 'api::article.article';
const sharp = require('sharp');

// Manual "Create an entry" form (api::article.article) ki allowed values
export const MAIN_CATEGORIES = ['news', 'article'];
export const TYPECONTENT = ['LatestNews', 'CelebrityNews', 'ViralNews'];
export const RELATED_TO = ['Movie Reviews', 'Music', 'Fashion', 'Awards'];
export const PLATFORMS: string[] = [
  'Amazon Prime', 'Netflix', 'SonyLIV', 'JioHotstar', 'Zee5', 'Stage', 'YouTube', 'Amazon Prime Video',
  'Disney+', 'Max', 'Hulu', 'Apple TV+', 'Paramount+', 'MX Player', 'Crunchyroll', 'BBC iPlayer', 'Tubi',
  'Pluto TV', 'Discovery+', 'Viki', 'Rakuten TV', 'The Roku Channel', 'Freevee', 'ITVX', 'MUBI', 'Aha',
  'Hoichoi', 'Sun NXT', 'Lionsgate Play', 'ALTBalaji', 'Eros Now', 'ShemarooMe', 'ManoramaMAX', 'Chaupal', 'Ullu',
];

class UserError extends Error {}

const splitList = (value: unknown): string[] =>
  [...new Set(String(value ?? '').split(/[\n,]/).map((item) => item.trim()).filter(Boolean))];

// Research + 2000+ words likhne me Python AI writer ko kuch minute lag sakte hain
const AI_WRITER_TIMEOUT_MS = 20 * 60 * 1000;

export type GenerateInput = {
  keyword: string;
  h1?: string;
  location?: string;
  language?: string;
  device?: 'desktop' | 'mobile';
  word_count?: number;
  content_type?: 'article' | 'news';
  word_min?: number;
  word_max?: number;
  secondary_keywords?: string[];
  page_type?: string;
  format?: string;
  instructions?: string;
  author?: string | null; // author documentId
  pair?: boolean; // also write the other language's version (English <-> Hindi); default on in the form
};

type CmsFields = {
  main_category?: string;
  language?: string;
  title?: string;
  h1_title?: string;
  category?: string | null;
  typecontent?: string | null;
  related_to?: string | null;
  primary_image_alt?: string;
  meta_description?: string;
  summary?: string;
  meta_keywords?: string;
  tags?: string[];
  tag_hindi?: Record<string, string>; // English tag name -> Hindi name (tag.hindi_name)
  genres?: string[];
  release_year?: number | null;
  rating?: number | null;
  pros_1?: string | null;
  pros_2?: string | null;
  cons_1?: string | null;
  cons_2?: string | null;
  watching_platform?: string[];
  trending?: boolean;
  reading_time?: number;
};

type AiWriterArticle = {
  h1: string;
  meta_title?: string;
  meta_description?: string;
  slug?: string;
  keywords?: string[] | string;
  content_markdown: string;
  image_alt?: string;
  faqs?: { question: string; answer: string }[];
  sources?: { title?: string; url: string }[];
  editor_notes?: string;
  cms?: CmsFields;
  news_images?: any[];
  pair?: AiWriterArticle & { language?: string };
  pair_notes?: string[];
};

// Node ka built-in fetch 5 minute baad headers timeout de deta hai, isliye http module
const postJson = (url: string, body: unknown, headers: Record<string, string>) =>
  new Promise<any>((resolve, reject) => {
    const payload = JSON.stringify(body);
    const target = new URL(url);
    const client = target.protocol === 'https:' ? https : http;
    const req = client.request(
      target,
      {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          'Content-Length': Buffer.byteLength(payload),
          ...headers,
        },
      },
      (res) => {
        const chunks: Buffer[] = [];
        res.on('data', (chunk) => chunks.push(chunk));
        res.on('end', () => {
          const text = Buffer.concat(chunks).toString('utf8');
          if (!res.statusCode || res.statusCode >= 400) {
            // Python AI writer error par { error: "readable message" } bhejta hai (HTTP 502)
            let reason = text.slice(0, 500);
            try {
              reason = JSON.parse(text).error || reason;
            } catch {}
            return reject(new Error(res.statusCode === 502 ? reason : `AI writer responded ${res.statusCode}: ${reason}`));
          }
          if (!text.trim()) {
            return reject(
              new Error('AI writer returned an empty response. Check the Python AI writer terminal for errors.')
            );
          }
          try {
            resolve(JSON.parse(text));
          } catch {
            reject(
              new Error(
                /^\s*</.test(text)
                  ? `A different program (not the AI writer) answered at ${url} - it returned a web page. Restart Strapi so it starts the AI writer on a free port, then click Retry.`
                  : `AI writer returned invalid JSON: ${text.slice(0, 300)}`
              )
            );
          }
        });
      }
    );
    req.setTimeout(AI_WRITER_TIMEOUT_MS, () => req.destroy(new Error('AI writer request timed out')));
    req.on('error', (error: any) => {
      // Node "connection refused" errors (AggregateError) ka message khaali hota hai; saaf wajah batao
      const code = error?.code || error?.errors?.[0]?.code || '';
      if (code === 'ECONNREFUSED' || code === 'ENOTFOUND' || code === 'EHOSTUNREACH' || !error?.message) {
        return reject(
          new Error(
            `Cannot reach the Python AI writer at ${url} (${code || 'no response'}). ` +
              'It is started by Strapi itself: restart Strapi and check the terminal for "[ai-writer]" lines, then click Retry.'
          )
        );
      }
      reject(error);
    });
    req.write(payload);
    req.end();
  });

const slugify = (value: string) =>
  value
    .toLowerCase()
    .normalize('NFKD')
    .replace(/[\u0300-\u036f]/g, '')
    .replace(/[^a-z0-9]+/g, '-')
    .replace(/^-+|-+$/g, '')
    .slice(0, 90) || 'article';

const aiWriterUrl = (endpoint: 'ai-article-writer' | 'featured-image' | 'learn') => {
  // Default: Python AI writer jo Strapi khud start karta hai (src/ai-writer-process.ts)
  const base = process.env.AI_WRITER_URL || 'http://127.0.0.1:8317/ai-article-writer';
  if (endpoint === 'ai-article-writer') return base;
  if (endpoint === 'learn') return new URL('/learn', base).toString();
  return process.env.AI_WRITER_IMAGE_URL || new URL('/featured-image', base).toString();
};

const LESSON = 'api::ai-lesson.ai-lesson';

const readingTime = (markdown: string) => {
  const words = markdown.replace(/[#*_>`|~-]/g, ' ').trim().split(/\s+/).filter(Boolean).length;
  return Math.max(1, Math.ceil(words / 200));
};

export default factories.createCoreService(UID, ({ strapi }) => ({
  async uniqueSlug(base: string, documentId: string) {
    return this.uniqueSlugFor(UID, base, documentId);
  },

  async uniqueSlugFor(uid: string, base: string, documentId?: string | null) {
    const root = slugify(base);
    for (let n = 1; ; n += 1) {
      const candidate = n === 1 ? root : `${root}-${n}`;
      const taken = await strapi.db.query(uid as any).findOne({
        where: documentId ? { slug: candidate, documentId: { $ne: documentId } } : { slug: candidate },
        select: ['id'],
      });
      if (!taken) return candidate;
    }
  },

  // Section 1: draft banao aur background me Python AI writer chalao; admin ko turant jawab milta hai
  async startGeneration(input: GenerateInput) {
    const draft = await strapi.documents(UID).create({
      data: {
        h1: input.h1?.trim() || input.keyword,
        slug: `ai-draft-${Date.now()}`,
        keywords: [input.keyword, ...(input.secondary_keywords || [])].join(', '),
        author: input.author || null,
        generation_status: 'generating',
        generation_error: null,
        generation_input: input,
      } as any,
    });

    this.runGeneration(draft.documentId, input).catch((error: Error) => {
      strapi.log.error(`[ai-writer] ${draft.documentId} failed: ${error.message}`);
    });

    return draft;
  },

  async runGeneration(documentId: string, input: GenerateInput) {
    const secret = process.env.AI_WRITER_SECRET;

    try {
      const webhookUrl = aiWriterUrl('ai-article-writer');

      let authorName: string | null = null;
      if (input.author) {
        const author = await strapi.documents('api::author.author').findOne({
          documentId: input.author,
          fields: ['name'],
        });
        authorName = author?.name ?? null;
      }

      // verified social accounts of celebrity profiles named in the keyword -> official embed in the body
      const official_handles = await officialHandles(strapi, `${input.keyword} ${input.h1 || ''}`).catch((e: any) => {
        strapi.log.warn(`[ai-writer] official handles lookup failed: ${e?.message || e}`);
        return [];
      });

      // the other language's version only on the first run (Rewrite / Retry change just this one version)
      const current: any = await strapi.documents(UID).findOne({ documentId, fields: ['pair_document_id'] as any });
      const wantPair = input.pair !== false && !current?.pair_document_id;

      const result: AiWriterArticle = await postJson(
        webhookUrl,
        { ...input, pair: wantPair, author_name: authorName, official_handles, ...(await this.learningPayload(input)) },
        secret ? { 'x-ai-writer-secret': secret } : {}
      );

      // one research, two articles: the other language's version is saved as a second AI Article + Article draft
      const images = new Map<string, any>();   // the same news images are uploaded once for both versions
      await this.saveResult(documentId, result, images);
      if (wantPair) await this.savePair(documentId, input, result, images);
    } catch (error: any) {
      await strapi.documents(UID).update({
        documentId,
        data: { generation_status: 'failed', generation_error: error?.message || String(error) || 'Unknown error' } as any,
      });
      throw error;
    }
  },

  /** Saves a writer result on one AI Article (fields, content, images) and syncs its Article draft. */
  async saveResult(documentId: string, result: AiWriterArticle, cache?: Map<string, any>) {
    if (!result?.content_markdown || !result?.h1) {
      throw new Error('AI writer response is missing h1 or content_markdown');
    }

    const faqs = (result.faqs || [])
      .filter((faq) => faq?.question && faq?.answer)
      .map((faq) => ({ question: faq.question, answer: faq.answer }));
    const keywords = Array.isArray(result.keywords) ? result.keywords.join(', ') : result.keywords;

    const cms: CmsFields = result.cms || {};
    const pick = (value: unknown, allowed: string[]) => (allowed.includes(String(value)) ? String(value) : null);
    const mainCategory = pick(cms.main_category, MAIN_CATEGORIES);

    const data: Record<string, any> = {
      h1: (cms.h1_title || result.h1).slice(0, 80),
      meta_title: (cms.title || result.meta_title)?.slice(0, 70),
      meta_description: (cms.meta_description || result.meta_description)?.slice(0, 170),
      slug: await this.uniqueSlug(result.slug || result.h1, documentId),
      keywords: cms.meta_keywords || keywords || undefined,
      featured_image_alt: cms.primary_image_alt || result.image_alt || result.h1,
      // Manual Article form ke fields (field guide ke rules Python me lag chuke hain)
      main_category: mainCategory,
      language: cms.language === 'hi' ? 'hi' : 'en',
      category: cms.category || null,
      typecontent: mainCategory === 'news' ? pick(cms.typecontent, TYPECONTENT) : null,
      related_to: mainCategory === 'article' ? pick(cms.related_to, RELATED_TO) : null,
      summary: cms.summary?.slice(0, 200) || null,
      tags: (cms.tags || []).join(', ') || null,
      tag_hindi: cms.tag_hindi && Object.keys(cms.tag_hindi).length ? cms.tag_hindi : null,
      genres: (cms.genres || []).join(', ') || null,
      release_year: cms.release_year ?? null,
      rating: cms.rating ?? null,
      pros_1: cms.pros_1 || null,
      pros_2: cms.pros_2 || null,
      cons_1: cms.cons_1 || null,
      cons_2: cms.cons_2 || null,
      watching_platform: (cms.watching_platform || []).filter((p) => PLATFORMS.includes(p)),
      trending: false,
      reading_time: cms.reading_time ?? readingTime(result.content_markdown),
      content: markdownToBlocks(result.content_markdown),
      sources: (result.sources || [])
        .filter((source) => source?.url)
        .map((source) => {
          // Google links me kabhi "#:~:text=..." highlight jud jaata hai; wo hata do
          const url = source.url.split('#:~:')[0];
          return { title: source.title || url, url };
        }),
      faqs,
      editor_notes: result.editor_notes?.trim() || null,
      generation_status: 'ready',
      generation_error: null,
    };

    // up to 2 images in 16:9, only visuals of THIS news (official YouTube video thumbnails) - never fails the article
    try {
      const media = await addBodyImages(strapi, data.content, { images: result.news_images || [], slug: data.slug, cache });
      data.content = media.blocks;
      if (media.notes.length) data.editor_notes = [data.editor_notes, ...media.notes].filter(Boolean).join('\n');
    } catch (e: any) {
      strapi.log.warn(`[ai-writer] body images skipped: ${e?.message || e}`);
    }

    await strapi.documents(UID).update({ documentId, data });

    // Article collection me draft (Content Manager me edit + publish)
    try {
      const synced = await this.syncArticleDraft(documentId);
      if (synced.warnings.length) {
        await strapi.documents(UID).update({
          documentId,
          data: { editor_notes: [data.editor_notes, `Article draft: ${synced.warnings.join(' · ')}`].filter(Boolean).join('\n') } as any,
        });
      }
    } catch (error: any) {
      strapi.log.error(`[ai-writer] ${documentId}: Article draft not created: ${error.message}`);
      await strapi.documents(UID).update({
        documentId,
        data: { editor_notes: [data.editor_notes, `Article draft not created: ${error.message}`].filter(Boolean).join('\n') } as any,
      });
    }
  },

  /** The other language's version: a second AI Article + Article draft, both linked (pair_document_id, alt_version). */
  async savePair(documentId: string, input: GenerateInput, result: AiWriterArticle, images?: Map<string, any>) {
    const pair = result.pair;
    const target = /^(hi|hindi)$/i.test(String(input.language || '')) ? 'English' : 'Hindi';
    if (!pair?.content_markdown || !pair?.h1) {
      const note = (result.pair_notes || [])[0] || `${target.toUpperCase()} VERSION: not written by the AI writer.`;
      const doc: any = await strapi.documents(UID).findOne({ documentId, fields: ['editor_notes'] });
      await strapi.documents(UID).update({ documentId, data: { editor_notes: [doc?.editor_notes, note].filter(Boolean).join('\n') } as any });
      return null;
    }
    // Rewrite / Retry of the new article writes only that language (pair: false)
    const pairInput: GenerateInput = { ...input, language: target, h1: undefined, pair: false };
    const twin = await strapi.documents(UID).create({
      data: {
        h1: pair.h1.slice(0, 80),
        slug: `ai-draft-${Date.now()}-${target === 'Hindi' ? 'hi' : 'en'}`,
        author: input.author || null,
        generation_status: 'generating',
        generation_error: null,
        generation_input: pairInput,
        pair_document_id: documentId,
      } as any,
    });
    await strapi.documents(UID).update({ documentId, data: { pair_document_id: twin.documentId } as any });
    try {
      await this.saveResult(twin.documentId, pair as AiWriterArticle, images);
      await this.linkAltVersions(documentId, twin.documentId);
    } catch (error: any) {
      await strapi.documents(UID).update({
        documentId: twin.documentId,
        data: { generation_status: 'failed', generation_error: error?.message || String(error) } as any,
      });
      strapi.log.error(`[ai-writer] ${twin.documentId} (${target} version) failed: ${error?.message || error}`);
    }
    return twin.documentId;
  },

  /** Article.alt_version both ways: the English draft points to the Hindi one and the Hindi draft to the English one. */
  async linkAltVersions(aiA: string, aiB: string) {
    if (!(strapi as any).contentTypes?.['api::article.article']?.attributes?.alt_version) return;
    const [a, b]: any[] = await Promise.all(
      [aiA, aiB].map((documentId) => strapi.documents(UID).findOne({ documentId, fields: ['article_document_id'] }))
    );
    if (!a?.article_document_id || !b?.article_document_id) return;
    for (const [from, to] of [[a.article_document_id, b.article_document_id], [b.article_document_id, a.article_document_id]]) {
      await strapi.documents('api::article.article').update({ documentId: from, data: { alt_version: to } as any });
    }
  },

  // ---------------------------------------------------------------------------
  // Publish: AI Article -> asli Article (wahi entry jo manual "Create an entry" form banata hai)
  // ---------------------------------------------------------------------------
  async findByName(uid: string, name: string) {
    const row = await strapi.db.query(uid as any).findOne({
      where: { name: { $eqi: name.trim() } },
      select: ['documentId', 'name'],
    });
    return row as { documentId: string; name: string } | null;
  },

  /** The Article type has its own FAQ field (web-series.faqs): FAQs go there, not into the body. */
  articleHasFaqs() {
    return Boolean((strapi as any).contentTypes?.['api::article.article']?.attributes?.faqs);
  },

  articleFaqs(doc: any) {
    // plain text only in the FAQ field: no **bold**, *italic*, headings, list markers, links or HTML (editors' rule)
    return (doc.faqs || [])
      .filter((faq: any) => faq?.question && faq?.answer)
      .map((faq: any) => ({ question: plainText(faq.question).slice(0, 255), answer: plainText(faq.answer) }))
      .filter((faq: any) => faq.question && faq.answer);
  },

  articleBody(doc: any) {
    let body = blocksToMarkdown(doc.content || []);
    // Only for an Article schema without the faqs field: then the FAQs are kept at the end of the body.
    const faqs = this.articleHasFaqs() ? [] : (doc.faqs || []).filter((faq: any) => faq?.question && faq?.answer);
    if (faqs.length) {
      const heading = doc.language === 'hi' ? 'अक्सर पूछे जाने वाले सवाल' : 'Frequently Asked Questions';
      body += `\n\n## ${heading}\n\n` + faqs.map((faq: any) => `### ${faq.question.trim()}\n\n${faq.answer.trim()}`).join('\n\n');
    }
    // No "Sources" section in the Article body (Dec 2026, editors' decision): no links to other websites.
    // The sources stay on the AI Article (sources component) for editors to check.
    return body.trim();
  },

  // Required fields wahi jo manual form me required hain (+ field guide ke "Always" fields)
  checkReadyToPublish(doc: any, body: string) {
    const problems: string[] = [];
    const title = String(doc.meta_title || '').trim();
    const h1 = String(doc.h1 || '').trim();
    if (!title) problems.push('Meta title (title) is required');
    else if (title.length > 80) problems.push(`Meta title is ${title.length} characters (max 80)`);
    if (!h1) problems.push('H1 title is required');
    else if (h1.length > 80) problems.push(`H1 title is ${h1.length} characters (max 80)`);
    if (!doc.main_category) problems.push('Choose MainCategory (news or article)');
    if (!doc.category) problems.push('Choose a category');
    if (doc.main_category === 'news' && !doc.typecontent) problems.push('Choose typecontent for news');
    const summary = String(doc.summary || '').trim();
    if (!summary) problems.push('Summary is required');
    else if (summary.length > 200) problems.push(`Summary is ${summary.length} characters (max 200)`);
    if (body.length < 500) problems.push(`Body is only ${body.length} characters (min 500)`);
    if (problems.length) throw new UserError(problems.join(' · '));
  },

  // AI Writer ka author (api::author) -> Article.Authors (website user). Naam match karo, warna default team user.
  async articleAuthorId(doc: any) {
    const names = [doc.author?.name, process.env.AI_WRITER_ARTICLE_AUTHOR || 'EntertainIndia-Team'].filter(Boolean);
    for (const name of names) {
      const user = await strapi.db.query('plugin::users-permissions.user').findOne({
        where: { $or: [{ username: { $eqi: name } }, { email: { $eqi: name } }] },
        select: ['documentId'],
      });
      if (user) return user.documentId as string;
    }
    return null;
  },

  // Manual "Create an entry" form jaisa hi payload (wahi fields, wahi rules)
  async buildArticleData(doc: any) {
    const warnings: string[] = [];
    const body = this.articleBody(doc);
    const isNews = doc.main_category === 'news';
    const isReview = !isNews && doc.related_to === 'Movie Reviews';

    const category = doc.category ? await this.findByName('api::category.category', doc.category) : null;
    if (doc.category && !category) warnings.push(`Category "${doc.category}" not found - choose it in the Article`);

    const tagIds: string[] = [];
    // tag.name = English name, tag.hindi_name = Hindi name (same as the movie / celebrity automation)
    const hindiOf: Record<string, string> = doc.tag_hindi && typeof doc.tag_hindi === 'object' ? doc.tag_hindi : {};
    const DEVANAGARI = /[\u0900-\u097F]/;
    for (const raw of splitList(doc.tags)) {
      let name = raw;
      let tagId: string | null = null;
      if (DEVANAGARI.test(name)) {
        // a Hindi name: use the tag that already has it as hindi_name (or its English name from this article)
        const english = Object.keys(hindiOf).find((en) => hindiOf[en] === name);
        const byHindi = await strapi.documents('api::tag.tag').findFirst({ filters: { hindi_name: { $eqi: name } } as any, fields: ['documentId'] as any });
        if (byHindi) tagId = byHindi.documentId;
        else if (english) name = english;
        else {
          // never create a tag with a Hindi name
          warnings.push(`Tag "${name}" skipped: no English name found - add the tag in the Article (English name + hindi_name)`);
          continue;
        }
      }
      const hindi = hindiOf[name] && DEVANAGARI.test(hindiOf[name]) ? hindiOf[name] : null;
      if (!tagId) {
        // safe when another draft creates the same new tag at the same moment ("name must be unique")
        tagId = await findOrCreateNamed(strapi, 'api::tag.tag', name, async () => ({
          slug: await this.uniqueSlugFor('api::tag.tag', name),
          ...(hindi ? { hindi_name: hindi } : {}),
        }));
      }
      if (!tagId) {
        warnings.push(`Tag "${name}" could not be added (a tag with almost the same name exists) - add it in the Article`);
        continue;
      }
      if (hindi) {
        // an existing tag without a Hindi name gets it now (never overwritten)
        const tag: any = await strapi.documents('api::tag.tag').findOne({ documentId: tagId, fields: ['hindi_name'] as any });
        if (tag && !String(tag.hindi_name || '').trim()) {
          await strapi.documents('api::tag.tag').update({ documentId: tagId, data: { hindi_name: hindi } as any }).catch(() => {});
        }
      }
      if (!tagIds.includes(tagId)) tagIds.push(tagId);
    }
    const genreIds: string[] = [];
    for (const name of splitList(doc.genres)) {
      const genre = await this.findByName('api::genre.genre', name);
      if (genre) genreIds.push(genre.documentId);
      else warnings.push(`Genre "${name}" not found, skipped`);
    }
    const authorId = await this.articleAuthorId(doc);

    const data: Record<string, any> = {
      MainCategory: MAIN_CATEGORIES.includes(doc.main_category) ? doc.main_category : null,
      language: doc.language === 'hi' ? 'hi' : 'en',
      title: String(doc.meta_title || doc.h1 || '').trim().slice(0, 80),
      h1_title: String(doc.h1 || '').trim().slice(0, 80),
      summary: String(doc.summary || '').trim().slice(0, 200) || null,
      meta_description: doc.meta_description || null,
      meta_keywords: String(doc.keywords || '').slice(0, 255) || null,
      body,
      reading_time: readingTime(body),
      typecontent: isNews ? doc.typecontent || null : null,
      related_to: isNews ? null : doc.related_to || null,
      hero_image: doc.featured_image?.id ?? null,
      primary_image_alt: doc.featured_image_alt || null,
      category: category ? [category.documentId] : [],
      tags: tagIds,
      genres: genreIds,
      releaseYear: doc.release_year ?? null,
      rating: doc.rating ?? null,
      pros_1: isReview ? doc.pros_1 || null : null,
      pros_2: isReview ? doc.pros_2 || null : null,
      cons_1: isReview ? doc.cons_1 || null : null,
      cons_2: isReview ? doc.cons_2 || null : null,
      watching_platform: (Array.isArray(doc.watching_platform) ? doc.watching_platform : [])
        .filter((p: string) => PLATFORMS.includes(p))
        .map((platform: string) => ({ platform })),
      trending: Boolean(doc.trending),
    };
    if (this.articleHasFaqs()) data.faqs = this.articleFaqs(doc);   // FAQ component field, not the body
    if (authorId) data.Authors = authorId;
    return { data, warnings };
  },

  // AI article -> Article collection me DRAFT banao (ya pehle se linked draft update karo).
  // Editing aur publishing ab Content Manager -> Article me hoti hai.
  async syncArticleDraft(documentId: string) {
    try {
      const doc: any = await strapi.documents(UID).findOne({
        documentId,
        populate: { featured_image: { fields: ['id'] }, faqs: true, sources: true, author: { fields: ['name'] } },
      });
      if (!doc) throw new UserError('Article not found');
      const { data, warnings } = await this.buildArticleData(doc);

      let articleId: string | null = doc.article_document_id || null;
      const existing = articleId ? await strapi.documents(ARTICLE).findOne({ documentId: articleId, fields: ['slug'] }) : null;
      if (existing) {
        // Draft update hota hai; live (published) version tab tak nahi badalta jab tak koi Publish na kare.
        // Slug aur moderation_status ko nahi chhedte.
        await strapi.documents(ARTICLE).update({ documentId: articleId!, data: data as any });
      } else {
        const created = await strapi.documents(ARTICLE).create({
          data: {
            ...data,
            slug: await this.uniqueSlugFor(ARTICLE, doc.slug && !String(doc.slug).startsWith('ai-draft-') ? doc.slug : data.title || 'article'),
            moderation_status: 'pending',
          } as any,
        });
        articleId = created.documentId;
        await strapi.documents(UID).update({ documentId, data: { article_document_id: articleId } as any });
      }
      return { documentId, articleDocumentId: articleId as string, warnings };
    } catch (error: any) {
      if (error instanceof UserError) throw error;
      const details = error?.details?.errors?.map((e: any) => `${(e.path || []).join('.')}: ${e.message}`).join(' · ');
      throw new UserError(`Could not save the Article draft: ${details || error.message}`);
    }
  },

  // Old flow (custom editor) ke liye: draft sync karke Article publish karo
  async publishToArticle(documentId: string) {
    const result = await this.syncArticleDraft(documentId);
    await strapi.documents(ARTICLE).publish({ documentId: result.articleDocumentId });
    return result;
  },

  async unpublishArticle(documentId: string) {
    const doc: any = await strapi.documents(UID).findOne({ documentId, fields: ['article_document_id'] });
    if (doc?.article_document_id) {
      const live = await strapi.documents(ARTICLE).findOne({
        documentId: doc.article_document_id,
        status: 'published',
        fields: ['documentId'],
      });
      if (live) await strapi.documents(ARTICLE).unpublish({ documentId: doc.article_document_id });
    }
  },

  // AI list se delete: Article sirf tab hatao jab wo kabhi publish nahi hua (live articles kabhi delete nahi)
  async removeWithDraft(documentId: string) {
    const doc: any = await strapi.documents(UID).findOne({ documentId, fields: ['article_document_id'] });
    const articleId = doc?.article_document_id;
    let articleDeleted = false;
    if (articleId) {
      const live = await strapi.documents(ARTICLE).findOne({ documentId: articleId, status: 'published', fields: ['documentId'] });
      if (!live) {
        await strapi.documents(ARTICLE).delete({ documentId: articleId }).catch(() => {});
        articleDeleted = true;
      }
    }
    await strapi.documents(UID).delete({ documentId });
    // the English / Hindi twin stays; it just no longer points to the deleted one
    const twins: any[] = await strapi.documents(UID).findMany({ filters: { pair_document_id: documentId } as any, fields: ['documentId'] as any });
    for (const twin of twins) await strapi.documents(UID).update({ documentId: twin.documentId, data: { pair_document_id: null } as any });
    return { documentId, articleDeleted };
  },

  // ---------------------------------------------------------------------------
  // LEARNING MEMORY: lessons from editors + real published articles as house-style samples
  // ---------------------------------------------------------------------------
  async learningPayload(input: GenerateInput) {
    try {
      const lessons = await strapi.documents(LESSON as any).findMany({
        filters: { active: { $ne: false } },
        fields: ['lesson'],
        sort: 'createdAt:desc',
        limit: 40,
      });
      // human-written, published articles in the same language (not AI drafts) = our house style
      const aiLinked = await strapi.db.query(UID).findMany({
        where: { article_document_id: { $notNull: true } },
        select: ['article_document_id'],
      });
      const exclude = [...new Set(aiLinked.map((x: any) => x.article_document_id).filter(Boolean))];
      const language = /hindi|^hi$/i.test(String(input.language || '')) ? 'hi' : 'en';
      const samples = await strapi.documents(ARTICLE).findMany({
        status: 'published',
        filters: {
          language,
          moderation_status: 'published',
          ...(exclude.length ? { documentId: { $notIn: exclude } } : {}),
        } as any,
        fields: ['title', 'h1_title', 'body'],
        sort: 'publishedAt:desc',
        limit: 3,
      });
      return {
        lessons: lessons.map((x: any) => x.lesson).filter(Boolean),
        style_samples: samples
          .filter((a: any) => String(a.body || '').length > 400)
          .map((a: any) => ({ title: a.h1_title || a.title, excerpt: String(a.body).slice(0, 1400) })),
      };
    } catch (error: any) {
      strapi.log.warn(`[ai-writer] learning memory not loaded: ${error.message}`);
      return { lessons: [], style_samples: [] };
    }
  },

  async saveLessons(lessons: string[], source: 'editor_edit' | 'rewrite_note', title: string) {
    const existing = await strapi.documents(LESSON as any).findMany({ fields: ['lesson'], limit: 500 });
    const norm = (t: string) => t.toLowerCase().replace(/\W+/g, ' ').trim();
    const seen = new Set(existing.map((x: any) => norm(String(x.lesson || ''))));
    let saved = 0;
    for (const lesson of lessons || []) {
      const text = String(lesson || '').trim().slice(0, 300);
      if (!text || seen.has(norm(text))) continue;
      seen.add(norm(text));
      await strapi.documents(LESSON as any).create({
        data: { lesson: text, source, active: true, article_title: String(title || '').slice(0, 250) } as any,
      });
      saved += 1;
    }
    if (saved) strapi.log.info(`[ai-writer] learned ${saved} new lesson(s) from "${title}" (${source})`);
    return saved;
  },

  async callLearn(payload: Record<string, any>) {
    const existing = await strapi.documents(LESSON as any).findMany({ fields: ['lesson'], sort: 'createdAt:desc', limit: 60 });
    const secret = process.env.AI_WRITER_SECRET;
    const result = await postJson(
      aiWriterUrl('learn'),
      { ...payload, existing: existing.map((x: any) => x.lesson) },
      secret ? { 'x-ai-writer-secret': secret } : {}
    );
    return (result?.lessons || []) as string[];
  },

  // An editor published an AI article: compare the AI draft with the published version and learn from it
  async learnFromPublish(articleDocumentId: string) {
    const ai: any = await strapi.db.query(UID).findOne({
      where: { article_document_id: articleDocumentId, learned_at: { $null: true } },
      select: ['documentId'],
    });
    if (!ai?.documentId) return 0;
    const doc: any = await strapi.documents(UID).findOne({ documentId: ai.documentId, populate: { faqs: true, sources: true } });
    const live: any = await strapi.documents(ARTICLE).findOne({
      documentId: articleDocumentId,
      status: 'published',
      fields: ['body', 'title', 'h1_title'],
    });
    if (!doc || !live?.body) return 0;
    await strapi.documents(UID).update({ documentId: ai.documentId, data: { learned_at: new Date() } as any });
    const lessons = await this.callLearn({
      title: live.h1_title || live.title,
      draft: this.articleBody(doc),
      final: String(live.body),
    });
    return this.saveLessons(lessons, 'editor_edit', live.h1_title || live.title);
  },

  // Rewrite note ("always add the singer and composer") -> general lesson when it applies to future articles
  async learnFromFeedback(documentId: string, feedback: string) {
    const doc: any = await strapi.documents(UID).findOne({ documentId, fields: ['h1'] });
    const lessons = await this.callLearn({ title: doc?.h1 || '', feedback });
    return this.saveLessons(lessons, 'rewrite_note', doc?.h1 || '');
  },

  // ---------------------------------------------------------------------------
  // Featured image: Python -> OpenAI -> 16:9 JPG -> Media Library (AVIF me convert nahi hota)
  // ---------------------------------------------------------------------------
  async makeFeaturedImage(documentId: string, idea?: string) {
    const doc: any = await strapi.documents(UID).findOne({
      documentId,
      fields: ['h1', 'meta_title', 'summary', 'meta_description', 'category', 'featured_image_alt', 'slug'],
    });
    if (!doc) throw new UserError('Article not found');
    const secret = process.env.AI_WRITER_SECRET;
    let result: any;
    try {
      result = await postJson(
        aiWriterUrl('featured-image'),
        {
          title: doc.h1 || doc.meta_title,
          summary: doc.summary || doc.meta_description || '',
          category: doc.category || '',
          idea: idea || '',
        },
        secret ? { 'x-ai-writer-secret': secret } : {}
      );
    } catch (error: any) {
      throw new UserError(error.message);
    }
    if (!result?.image_base64) throw new UserError('AI writer returned no image');

    const source = sharp(Buffer.from(result.image_base64, 'base64'));
    const meta = await source.metadata();
    const width = Math.min(meta.width || 1536, 1920);
    const height = Math.round((width * 9) / 16);
    const jpg: Buffer = await source
      .resize(width, height, { fit: 'cover', position: 'attention' })
      .jpeg({ quality: 85, mozjpeg: true })
      .toBuffer();

    // "-ai-featured.jpg" naam wali files ko src/index.ts AVIF me convert nahi karta
    const name = `${slugify(doc.slug && !doc.slug.startsWith('ai-draft-') ? doc.slug : doc.h1 || 'article').slice(0, 70)}-ai-featured.jpg`;
    const tmp = path.join(os.tmpdir(), `${Date.now()}-${name}`);
    await fs.writeFile(tmp, jpg);
    try {
      const alt = doc.featured_image_alt || doc.h1;
      const [uploaded] = await strapi.plugin('upload').service('upload').upload({
        data: { fileInfo: { name, alternativeText: alt, caption: null } },
        files: { filepath: tmp, originalFilename: name, mimetype: 'image/jpeg', size: jpg.length },
      });
      // same story in two languages: the image goes on this article and on its English / Hindi twin (each keeps its own alt)
      const self: any = await strapi.documents(UID).findOne({ documentId, fields: ['pair_document_id'] as any });
      for (const id of [documentId, self?.pair_document_id].filter(Boolean)) {
        const item: any = await strapi.documents(UID).findOne({ documentId: id, fields: ['article_document_id', 'featured_image_alt', 'h1'] });
        if (!item) continue;
        const itemAlt = id === documentId ? alt : item.featured_image_alt || item.h1 || alt;
        await strapi.documents(UID).update({ documentId: id, data: { featured_image: uploaded.id, featured_image_alt: itemAlt } as any });
        if (item.article_document_id) {
          await strapi.documents(ARTICLE).update({
            documentId: item.article_document_id,
            data: { hero_image: uploaded.id, primary_image_alt: itemAlt } as any,
          });
        }
      }
      return { id: uploaded.id, url: uploaded.url, name: uploaded.name, alt, width, height };
    } finally {
      await fs.unlink(tmp).catch(() => {});
    }
  },

  // Strapi restart hone par chal rahe jobs kho jaate hain; unhe failed mark karo taaki retry kar sakein
  async failInterruptedJobs() {
    const stuck = await strapi.db.query(UID).findMany({
      where: { generation_status: 'generating' },
      select: ['documentId'],
    });
    const documentIds = [...new Set(stuck.map((row: any) => row.documentId))];
    for (const documentId of documentIds) {
      await strapi.documents(UID).update({
        documentId: documentId as string,
        data: {
          generation_status: 'failed',
          generation_error: 'Server restarted while generating. Click Retry.',
        } as any,
      });
    }
  },
}));
