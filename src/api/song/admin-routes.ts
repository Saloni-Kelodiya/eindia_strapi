// Admin routes for the Song Automation page (/admin → Song Automation).
// Same pattern as movie/admin-routes.ts: admin auth only.
import type { Core } from '@strapi/strapi';
import { generateSongDraft, SongError } from './services/ai-song';

const SONG = 'api::song.song';

const routes = (strapi: Core.Strapi) => [
  {
    method: 'GET',
    path: '/drafts',
    handler: async (ctx: any) => {
      const items = await strapi.documents(SONG as any).findMany({
        status: 'draft',
        sort: 'updatedAt:desc',
        limit: 20,
        fields: ['title', 'album', 'releaseDate', 'language', 'updatedAt', 'publishedAt'],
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
        ctx.body = await generateSongDraft(strapi, {
          name: String(body.name ?? ''),
          language: body.language ? String(body.language) : undefined,
          instructions: body.instructions ? String(body.instructions) : undefined,
          overwrite: body.overwrite === true || body.overwrite === 'true',
        });
      } catch (e: any) {
        if (e instanceof SongError) {
          ctx.status = e.status;
          ctx.body = { error: e.message };
          return;
        }
        throw e;
      }
    },
  },
];

export const registerSongWriter = (strapi: Core.Strapi) => {
  strapi.server.routes({
    type: 'admin',
    prefix: '/song-writer',
    routes: routes(strapi).map((route) => ({
      ...route,
      config: { policies: ['admin::isAuthenticatedAdmin'] },
    })),
  } as any);
};
