// Admin routes for the Celebrity Profiles page (/admin → Celebrity Profiles).
// Same pattern as the AI Writer routes in api/ai-article/ai-writer.ts: admin auth only.
import type { Core } from '@strapi/strapi';
import { generateCelebrityDraft, CelebrityError } from './services/ai-celebrity';

const UID = 'api::celebrities-profile.celebrities-profile';

const routes = (strapi: Core.Strapi) => [
  {
    method: 'GET',
    path: '/drafts',
    handler: async (ctx: any) => {
      const items = await strapi.documents(UID as any).findMany({
        status: 'draft',
        sort: 'updatedAt:desc',
        limit: 20,
        fields: ['name', 'tagline', 'language', 'tmdb_id', 'updatedAt'],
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
        ctx.body = await generateCelebrityDraft(strapi, {
          name: String(body.name ?? ''),
          language: body.language ? String(body.language) : undefined,
          instructions: body.instructions ? String(body.instructions) : undefined,
          overwrite: body.overwrite === true || body.overwrite === 'true',
        });
      } catch (e: any) {
        if (e instanceof CelebrityError) {
          ctx.status = e.status;
          ctx.body = { error: e.message };
          return;
        }
        throw e;
      }
    },
  },
];

export const registerCelebrityWriter = (strapi: Core.Strapi) => {
  strapi.server.routes({
    type: 'admin',
    prefix: '/celebrity-writer',
    routes: routes(strapi).map((route) => ({
      ...route,
      config: { policies: ['admin::isAuthenticatedAdmin'] },
    })),
  } as any);
};
