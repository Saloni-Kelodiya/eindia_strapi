// Admin routes for the Movie Awards page (/admin → Movie Awards).
// Same pattern as celebrities-profile/admin-routes.ts: admin auth only.
import type { Core } from '@strapi/strapi';
import { generateMovieAwards, findOrCreateMovie, MovieAwardsError } from './services/ai-movie-awards';

const MOVIE = 'api::movie.movie';

const routes = (strapi: Core.Strapi) => [
  {
    // ?search=title&missing=1 (only movies with no real award rows)&page=1
    method: 'GET',
    path: '/movies',
    handler: async (ctx: any) => {
      const search = String(ctx.query.search || '').trim();
      const missing = ctx.query.missing === '1' || ctx.query.missing === 'true';
      const page = Math.max(1, Number(ctx.query.page) || 1);
      const pageSize = 50;
      const filters: any = search ? { title: { $containsi: search } } : {};
      const rows = await strapi.documents(MOVIE as any).findMany({
        status: 'draft',
        filters,
        sort: 'releaseDate:desc',
        fields: ['title', 'releaseDate', 'updatedAt', 'publishedAt'],
        populate: { award: true },
        limit: missing ? 500 : pageSize,
        start: missing ? 0 : (page - 1) * pageSize,
      } as any);
      const items = rows
        .map((m: any) => {
          const awards = m.award || [];
          const real = awards.filter((a: any) => a.category || a.awardStatus);
          return {
            documentId: m.documentId,
            title: m.title,
            releaseDate: m.releaseDate,
            updatedAt: m.updatedAt,
            awards: real.length,
            won: real.filter((a: any) => a.awardStatus === 'Won').length,
            onlySummary: awards.length > 0 && real.length === 0,
          };
        })
        .filter((m: any) => !missing || m.awards === 0)
        .slice(0, missing ? pageSize : undefined);
      ctx.body = { items, page };
    },
  },
  {
    // Movie not in Strapi yet: { title, releaseDate } -> existing or new draft Movie
    method: 'POST',
    path: '/create',
    handler: async (ctx: any) => {
      const body = ctx.request.body || {};
      try {
        ctx.body = await findOrCreateMovie(strapi, String(body.title ?? ''), String(body.releaseDate ?? ''));
      } catch (e: any) {
        if (e instanceof MovieAwardsError) {
          ctx.status = e.status;
          ctx.body = { error: e.message };
          return;
        }
        throw e;
      }
    },
  },
  {
    method: 'POST',
    path: '/generate',
    handler: async (ctx: any) => {
      const body = ctx.request.body || {};
      try {
        ctx.body = await generateMovieAwards(
          strapi,
          String(body.documentId ?? ''),
          body.instructions ? String(body.instructions) : undefined,
        );
      } catch (e: any) {
        if (e instanceof MovieAwardsError) {
          ctx.status = e.status;
          ctx.body = { error: e.message };
          return;
        }
        throw e;
      }
    },
  },
];

export const registerMovieAwards = (strapi: Core.Strapi) => {
  strapi.server.routes({
    type: 'admin',
    prefix: '/movie-awards',
    routes: routes(strapi).map((route) => ({
      ...route,
      config: { policies: ['admin::isAuthenticatedAdmin'] },
    })),
  } as any);
};

// ---- Movie automation page (/admin → Movie Automation) ----------------------
import { generateMovieDraft, MovieError } from './services/ai-movie';

const writerRoutes = (strapi: Core.Strapi) => [
  {
    method: 'GET',
    path: '/drafts',
    handler: async (ctx: any) => {
      const items = await strapi.documents(MOVIE as any).findMany({
        status: 'draft',
        sort: 'updatedAt:desc',
        limit: 20,
        fields: ['title', 'releaseDate', 'tmdb_id', 'language', 'updatedAt', 'publishedAt'],
      } as any);
      ctx.body = { items };
    },
  },
  {
    method: 'POST',
    path: '/generate',
    handler: async (ctx: any) => {
      const body = ctx.request.body || {};
      try {
        ctx.body = await generateMovieDraft(strapi, {
          name: String(body.name ?? ''),
          language: body.language ? String(body.language) : undefined,
          instructions: body.instructions ? String(body.instructions) : undefined,
          overwrite: body.overwrite === true || body.overwrite === 'true',
          awards: body.awards !== false && body.awards !== 'false',
        });
      } catch (e: any) {
        if (e instanceof MovieError) {
          ctx.status = e.status;
          ctx.body = { error: e.message };
          return;
        }
        throw e;
      }
    },
  },
];

export const registerMovieWriter = (strapi: Core.Strapi) => {
  strapi.server.routes({
    type: 'admin',
    prefix: '/movie-writer',
    routes: writerRoutes(strapi).map((route) => ({
      ...route,
      config: { policies: ['admin::isAuthenticatedAdmin'] },
    })),
  } as any);
};
