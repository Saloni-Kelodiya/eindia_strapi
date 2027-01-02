// Admin routes for the Series & Shows Automation page. Same pattern as song/admin-routes.ts: admin auth only.
import type { Core } from '@strapi/strapi';
import { getSeriesJob, KINDS, SeriesError, startSeriesJob } from './series-automation';
import type { Kind } from './series-automation';

const fail = (ctx: any, status: number, error: string) => {
  ctx.status = status;
  ctx.body = { error };
};

const routes = (strapi: Core.Strapi) => [
  {
    method: 'GET',
    path: '/drafts',
    handler: async (ctx: any) => {
      const kind = String(ctx.query.kind || 'web-series') as Kind;
      if (!Object.prototype.hasOwnProperty.call(KINDS, kind)) return fail(ctx, 400, 'Unknown kind');
      const items = await strapi.documents(KINDS[kind].uid as any).findMany({
        status: 'draft', sort: 'updatedAt:desc', limit: 20, fields: ['title', 'tmdb_id', 'imdb_id', 'language', 'updatedAt'],
      } as any);
      ctx.body = { items };
    },
  },
  {
    // Starts the work and answers at once; the page then asks /jobs/:id
    method: 'POST',
    path: '/generate',
    handler: async (ctx: any) => {
      const body = ctx.request.body || {};
      try {
        ctx.body = startSeriesJob(strapi, {
          kind: body.kind,
          name: String(body.name ?? ''),
          instructions: body.instructions ? String(body.instructions) : undefined,
          overwrite: body.overwrite === true,
          writeText: body.writeText === true,
        });
      } catch (e: any) {
        if (!(e instanceof SeriesError)) throw e;
        fail(ctx, e.status, e.message);
      }
    },
  },
  {
    method: 'GET',
    path: '/jobs/:id',
    handler: async (ctx: any) => {
      const job = getSeriesJob(ctx.params.id);
      if (!job) return fail(ctx, 404, 'This run is no longer known: Strapi was restarted. Check the drafts below, then run it again.');
      ctx.body = job;
    },
  },
];

export const registerSeriesWriter = (strapi: Core.Strapi) => {
  strapi.server.routes({
    type: 'admin',
    prefix: '/series-writer',
    routes: routes(strapi).map((route) => ({ ...route, config: { policies: ['admin::isAuthenticatedAdmin'] } })),
  } as any);
};
