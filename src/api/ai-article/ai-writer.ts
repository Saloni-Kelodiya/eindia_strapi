import type { Core } from '@strapi/strapi';
import { buildFaqSchema } from './utils/faq-schema';
import { MAIN_CATEGORIES, PLATFORMS, RELATED_TO, TYPECONTENT } from './services/ai-article';
import type { GenerateInput } from './services/ai-article';

const UID = 'api::ai-article.ai-article';

const service = (strapi: Core.Strapi) => strapi.service(UID) as any;

const parseList = (value: unknown): string[] => {
  const raw = Array.isArray(value) ? value.join('\n') : String(value ?? '');
  return raw
    .split(/[\n,]/)
    .map((item) => item.trim())
    .filter(Boolean);
};

const DEVANAGARI = /[\u0900-\u097F]/;

/** A Hindi keyword / H1 with "also write the other version" on = the main article is Hindi, the twin English
 * (the form's Language field stays "English" by default, and the Hindi title then gave two Hindi articles). */
const mainLanguage = (body: any) => {
  const chosen = String(body?.language ?? '').trim() || 'English';
  const pair = !(body?.pair === false || body?.pair === 'false');
  const hindiText = DEVANAGARI.test(`${body?.keyword ?? ''} ${body?.h1 ?? ''}`);
  return pair && hindiText && /^(en|english)$/i.test(chosen) ? 'Hindi' : chosen;
};

const toInput = (body: any): GenerateInput => ({
  keyword: String(body?.keyword ?? '').trim(),
  h1: String(body?.h1 ?? '').trim() || undefined,
  location: String(body?.location ?? '').trim() || 'India',
  language: mainLanguage(body),
  device: body?.device === 'mobile' ? 'mobile' : 'desktop',
  word_count: Math.min(Math.max(Number(body?.word_count) || 1050, 300), 6000),
  content_type: body?.content_type === 'news' ? 'news' : 'article',
  word_min: Math.min(Math.max(Number(body?.word_min) || 0, 0), 6000) || undefined,
  word_max: Math.min(Math.max(Number(body?.word_max) || 0, 0), 6000) || undefined,
  secondary_keywords: parseList(body?.secondary_keywords),
  page_type: String(body?.page_type ?? '').trim() || 'blog post',
  format: String(body?.format ?? '').trim() || 'SEO article',
  instructions: String(body?.instructions ?? '').trim() || undefined,
  author: body?.author || null,
  // also write the other language's version (English <-> Hindi); on unless the form switches it off
  pair: !(body?.pair === false || body?.pair === 'false'),
});

const errorText = (error: any) => error?.message || 'Something went wrong';

const pickEnum = (value: unknown, allowed: string[]) => (allowed.includes(String(value)) ? String(value) : null);
const toNumber = (value: unknown, integer = false) => {
  if (value === '' || value === null || value === undefined) return null;
  const n = Number(value);
  if (!Number.isFinite(n)) return null;
  return integer ? Math.trunc(n) : n;
};
const cleanText = (value: unknown, max?: number) => {
  const text = String(value ?? '').trim();
  return text ? (max ? text.slice(0, max) : text) : null;
};

// Admin panel ke "AI Writer" page ke routes (sirf logged-in admins ke liye)
const routes = (strapi: Core.Strapi) => [
  {
    method: 'GET',
    path: '/taxonomy',
    handler: async (ctx: any) => {
      // Editor ke dropdowns: wahi categories / genres jo manual Article form me hain
      const categories = await strapi.db.query('api::category.category').findMany({
        select: ['name', 'language'],
        orderBy: { name: 'asc' },
        limit: 500,
      });
      const genres = await strapi.db.query('api::genre.genre').findMany({
        select: ['name'],
        where: { publishedAt: { $notNull: true } },
        orderBy: { name: 'asc' },
        limit: 500,
      });
      ctx.body = {
        categories,
        genres: [...new Set(genres.map((g: any) => g.name).filter(Boolean))],
        platforms: PLATFORMS,
        mainCategories: MAIN_CATEGORIES,
        typecontent: TYPECONTENT,
        relatedTo: RELATED_TO,
      };
    },
  },
  {
    method: 'GET',
    path: '/authors',
    handler: async (ctx: any) => {
      ctx.body = await strapi.documents('api::author.author').findMany({
        fields: ['name'],
        sort: 'name:asc',
        limit: 500,
      });
    },
  },
  {
    method: 'GET',
    path: '/articles',
    handler: async (ctx: any) => {
      const drafts = await strapi.documents(UID).findMany({
        status: 'draft',
        fields: ['h1', 'slug', 'generation_status', 'generation_error', 'editor_notes', 'generation_input', 'updatedAt', 'article_document_id', 'language', 'pair_document_id'] as any,
        populate: { author: { fields: ['name'] } },
        sort: 'createdAt:desc',
        limit: 25,
      });
      // Status ab Article collection se: live (published) hai ya sirf draft
      const articleIds = drafts.map((doc: any) => doc.article_document_id).filter(Boolean);
      const live = articleIds.length
        ? await strapi.documents('api::article.article').findMany({
            status: 'published',
            fields: ['documentId'],
            filters: { documentId: { $in: articleIds } },
            limit: articleIds.length,
          })
        : [];
      const liveIds = new Set(live.map((doc: any) => doc.documentId));
      ctx.body = drafts.map((doc: any) => ({
        ...doc,
        articleDocumentId: doc.article_document_id || null,
        published: liveIds.has(doc.article_document_id),
      }));
    },
  },
  {
    method: 'POST',
    path: '/generate',
    handler: async (ctx: any) => {
      const input = toInput(ctx.request.body);
      if (!input.keyword) return ctx.badRequest('Target keyword is required');
      const draft = await service(strapi).startGeneration(input);
      ctx.body = { documentId: draft.documentId };
    },
  },
  {
    method: 'POST',
    path: '/articles/:documentId/retry',
    handler: async (ctx: any) => {
      const { documentId } = ctx.params;
      const doc = await strapi.documents(UID).findOne({ documentId, fields: ['generation_input'] });
      if (!doc?.generation_input) return ctx.notFound('Article has no generation settings to retry');
      const saved = doc.generation_input as any;
      // Rewrite: editor ka feedback is run ke instructions me jaata hai (pichhla feedback replace hota hai)
      const base = saved.base_instructions ?? saved.instructions ?? '';
      const feedback = String(ctx.request.body?.feedback ?? '').trim().slice(0, 1000);
      if (feedback) {
        // the note also teaches the AI for future articles (in the background)
        service(strapi)
          .learnFromFeedback(documentId, feedback)
          .catch((error: Error) => strapi.log.warn(`[ai-writer] learning from rewrite note failed: ${error.message}`));
      }
      const input: GenerateInput = {
        ...saved,
        instructions:
          [base, feedback && `Editor feedback on the previous draft (must be followed): ${feedback}`]
            .filter(Boolean)
            .join('\n') || undefined,
      };

      await strapi.documents(UID).update({
        documentId,
        data: {
          generation_status: 'generating',
          generation_error: null,
          generation_input: { ...input, base_instructions: base },
        } as any,
      });
      service(strapi)
        .runGeneration(documentId, input)
        .catch((error: Error) => strapi.log.error(`[ai-writer] ${documentId} failed: ${error.message}`));
      ctx.body = { documentId };
    },
  },

  // Section 2: Edit & publish page
  {
    method: 'GET',
    path: '/articles/:documentId',
    handler: async (ctx: any) => {
      const { documentId } = ctx.params;
      const doc = await strapi.documents(UID).findOne({
        documentId,
        populate: {
          featured_image: { fields: ['url', 'name', 'alternativeText'] },
          author: { fields: ['name'] },
          sources: true,
          faqs: true,
        },
      });
      if (!doc) return ctx.notFound('Article not found');
      const published = await strapi.documents(UID).findOne({
        documentId,
        status: 'published',
        fields: ['publishedAt'],
      });
      ctx.body = { ...doc, published: Boolean(published), publishedAt: published?.publishedAt ?? null };
    },
  },
  {
    method: 'PUT',
    path: '/articles/:documentId',
    handler: async (ctx: any) => {
      const { documentId } = ctx.params;
      const body = ctx.request.body || {};
      if (!String(body.h1 || '').trim()) return ctx.badRequest('Article title (H1) is required');

      const data = {
        h1: String(body.h1).trim(),
        meta_title: body.meta_title || null,
        slug: await service(strapi).uniqueSlug(body.slug || body.h1, documentId),
        meta_description: body.meta_description || null,
        keywords: body.keywords || null,
        featured_image: body.featured_image || null,
        featured_image_alt: body.featured_image_alt || null,
        author: body.author || null,
        content: Array.isArray(body.content) ? body.content : [],
        // Manual Article form ke fields
        main_category: pickEnum(body.main_category, MAIN_CATEGORIES),
        language: body.language === 'hi' ? 'hi' : 'en',
        category: cleanText(body.category),
        typecontent: body.main_category === 'news' ? pickEnum(body.typecontent, TYPECONTENT) : null,
        related_to: body.main_category === 'article' ? pickEnum(body.related_to, RELATED_TO) : null,
        summary: cleanText(body.summary),
        tags: cleanText(body.tags),
        genres: cleanText(body.genres),
        release_year: toNumber(body.release_year, true),
        rating: toNumber(body.rating),
        pros_1: cleanText(body.pros_1, 255),
        pros_2: cleanText(body.pros_2, 255),
        cons_1: cleanText(body.cons_1, 255),
        cons_2: cleanText(body.cons_2, 255),
        watching_platform: (Array.isArray(body.watching_platform) ? body.watching_platform : []).filter((p: string) =>
          PLATFORMS.includes(p)
        ),
        trending: Boolean(body.trending),
        sources: (body.sources || [])
          .filter((source: any) => String(source?.url || '').trim())
          .map((source: any) => ({ title: source.title || source.url, url: String(source.url).trim() })),
        faqs: (body.faqs || [])
          .filter((faq: any) => String(faq?.question || '').trim() && String(faq?.answer || '').trim())
          .map((faq: any) => ({ question: faq.question.trim(), answer: faq.answer.trim() })),
      };

      await strapi.documents(UID).update({ documentId, data: data as any });
      ctx.body = { documentId, slug: data.slug };
    },
  },
  {
    method: 'POST',
    path: '/articles/:documentId/publish',
    handler: async (ctx: any) => {
      // AI Article publish + asli Article (manual form wala) create / update
      try {
        const result = await service(strapi).publishToArticle(ctx.params.documentId);
        ctx.body = { ...result, published: true };
      } catch (error) {
        return ctx.badRequest(errorText(error));
      }
    },
  },
  {
    method: 'POST',
    path: '/articles/:documentId/unpublish',
    handler: async (ctx: any) => {
      const { documentId } = ctx.params;
      try {
        await service(strapi).unpublishArticle(documentId);
      } catch (error) {
        return ctx.badRequest(errorText(error));
      }
      ctx.body = { documentId, published: false };
    },
  },
  {
    method: 'POST',
    path: '/articles/:documentId/featured-image',
    handler: async (ctx: any) => {
      // Sirf button click par: OpenAI se 16:9 JPG featured image
      try {
        ctx.body = await service(strapi).makeFeaturedImage(ctx.params.documentId, cleanText(ctx.request.body?.idea, 500));
      } catch (error) {
        return ctx.badRequest(errorText(error));
      }
    },
  },
  {
    method: 'DELETE',
    path: '/articles/:documentId',
    handler: async (ctx: any) => {
      try {
        ctx.body = { ...(await service(strapi).removeWithDraft(ctx.params.documentId)), deleted: true };
      } catch (error) {
        return ctx.badRequest(errorText(error));
      }
    },
  },
  {
    method: 'POST',
    path: '/articles/:documentId/open',
    handler: async (ctx: any) => {
      // "Edit & publish": linked Article draft kholo. Purane AI articles ke liye draft pehli baar banta hai.
      // Pehle se bana ho to dobara sync NAHI karte, taaki Content Manager me kiye edits safe rahein.
      try {
        const { documentId } = ctx.params;
        const doc: any = await strapi.documents(UID).findOne({ documentId, fields: ['article_document_id'] });
        if (!doc) return ctx.notFound('Article not found');
        const existing = doc.article_document_id
          ? await strapi.documents('api::article.article').findOne({ documentId: doc.article_document_id, fields: ['documentId'] })
          : null;
        ctx.body = existing
          ? { articleDocumentId: doc.article_document_id, warnings: [] }
          : await service(strapi).syncArticleDraft(documentId);
      } catch (error) {
        return ctx.badRequest(errorText(error));
      }
    },
  },
  {
    method: 'POST',
    path: '/upload',
    handler: async (ctx: any) => {
      const file = ctx.request.files?.file;
      if (!file || Array.isArray(file)) return ctx.badRequest('Send exactly one image as "file"');
      if (!String(file.mimetype || '').startsWith('image/')) return ctx.badRequest('Only images are allowed');

      const [uploaded] = await strapi.plugin('upload').service('upload').upload({
        data: { fileInfo: { alternativeText: ctx.request.body?.alt || null } },
        files: file,
      });
      ctx.body = { id: uploaded.id, url: uploaded.url, name: uploaded.name };
    },
  },
];

export const registerAiWriter = (strapi: Core.Strapi) => {
  strapi.server.routes({
    type: 'admin',
    prefix: '/ai-writer',
    routes: routes(strapi).map((route) => ({
      ...route,
      config: { policies: ['admin::isAuthenticatedAdmin'] },
    })),
  } as any);

  // FAQs save hote hi FAQPage schema dobara banao (admin editor, API, AI writer — sab par lagta hai)
  // LEARNING: when an editor publishes an AI-written Article, learn from what they changed
  strapi.documents.use(async (context: any, next) => {
    const result = await next();
    if (context.uid === 'api::article.article' && context.action === 'publish' && context.params?.documentId) {
      const documentId = context.params.documentId;
      setTimeout(() => {
        service(strapi)
          .learnFromPublish(documentId)
          .catch((error: Error) => strapi.log.warn(`[ai-writer] learning from published article failed: ${error.message}`));
      }, 2000);
    }
    return result;
  });

  strapi.documents.use(async (context: any, next) => {
    if (
      context.uid === UID &&
      (context.action === 'create' || context.action === 'update') &&
      context.params?.data &&
      'faqs' in context.params.data
    ) {
      context.params.data.faq_schema = buildFaqSchema(context.params.data.faqs);
    }
    return next();
  });
};
