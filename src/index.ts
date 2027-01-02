import type { Core } from '@strapi/strapi';
import { registerAiWriter } from './api/ai-article/ai-writer';
import { registerCelebrityWriter } from './api/celebrities-profile/admin-routes';
import { registerMovieAwards, registerMovieWriter } from './api/movie/admin-routes';
import { registerSongWriter } from './api/song/admin-routes';
import { registerSeriesWriter } from './utils/series-admin-routes';
import { startAiWriter, stopAiWriter } from './ai-writer-process';
import { fillWebStoryFromUrl, WEB_STORY_UID } from './utils/webStoryFetch';
import * as fs from 'fs';
import * as path from 'path';

const sharp = require('sharp');
const { Readable } = require('stream');

// ─── Pending user confirmations map ──────────────────────────────────────────
const pendingConfirmations = new Map<number, { username: string; username_hindi?: string }>();

// ─── Helper: Stream → Buffer ──────────────────────────────────────────────────
const streamToBuffer = async (stream: any) => {
  const chunks: any[] = [];
  for await (const chunk of stream) {
    chunks.push(chunk);
  }
  return Buffer.concat(chunks);
};

// ─── Log Entry Type ───────────────────────────────────────────────────────────
interface LogEntry {
  action: string;
  collection: string;
  entryId: number | string | null;
  user: string;
  role: string;
  ip: string;
  timestamp: string;
}

// ─── Logging Function ─────────────────────────────────────────────────────────
function logAction(action: string, collection: string, result: any, ctx: any): void {
  try {
    const logEntry: LogEntry = {
      action,
      collection,
      entryId: result?.id || null,
      user: ctx?.state?.user?.email || 'unknown',
      role: ctx?.state?.user?.roles?.[0]?.name || 'unknown',
      ip: ctx?.request?.ip || 'unknown',
      timestamp: new Date().toISOString(),
    };

    console.log('[DELETE TRACK]', JSON.stringify(logEntry));

    const logDir = path.join(process.cwd(), 'logs');
    const logFile = path.join(logDir, 'delete-history.log');

    fs.mkdirSync(logDir, { recursive: true });
    fs.appendFileSync(logFile, JSON.stringify(logEntry) + '\n');

    console.log('✅ Delete log written to:', logFile);

  } catch (err: any) {
    console.error('[DELETE TRACK ERROR]', err.message);
    console.error('[DELETE TRACK STACK]', err.stack);
  }
}

// ─── Main Export ──────────────────────────────────────────────────────────────
export default {
  register({ strapi }: { strapi: Core.Strapi }) {

  // ─── 1. AI WRITER REGISTER ──────────────────────────────────────────────
  registerAiWriter(strapi);
  registerCelebrityWriter(strapi); // Admin → Celebrity Profiles
  registerMovieAwards(strapi);     // Admin → Movie Awards
  registerMovieWriter(strapi);     // Admin → Movie Automation
  registerSongWriter(strapi);      // Admin → Song Automation
  registerSeriesWriter(strapi);    // Admin → Series & Shows Automation

  // ─── 2. SOCKET LOGIC ────────────────────────────────────────────────────
  strapi.server.use(async (ctx, next) => {
    if (ctx.req?.socket) {
      (ctx.req.socket as any).encrypted = true;
    }
    await next();
  });

  // ─── 3. WEBP IMAGE CONVERSION LOGIC ─────────────────────────────────────
  console.log('🚀 MAIN ENGINE: Custom WebP Converter Started!');
  const imageManipulationService = strapi.plugin('upload').service('image-manipulation');
  const originalOptimize = imageManipulationService.optimize;

  imageManipulationService.optimize = async (file: any) => {
    if (
      file.mime &&
      file.mime.startsWith('image/') &&
      !file.mime.includes('webp') &&
      !file.mime.includes('gif')
    ) {
      try {
        console.log(`🛠️ Converting ${file.name} to WebP format...`);

        let inputData;
        if (file.buffer) {
          inputData = file.buffer;
        } else if (typeof file.getStream === 'function') {
          inputData = await streamToBuffer(file.getStream());
        }

        if (inputData) {
          const { data: webpBuffer, info } = await sharp(inputData)
            .resize({ width: 1920, withoutEnlargement: true })
            .webp({ quality: 80, effort: 4 })
            .toBuffer({ resolveWithObject: true });

          file.buffer = webpBuffer;
          file.mime = 'image/webp';
          file.ext = '.webp';
          file.name = file.name.replace(/\.[^/.]+$/, '') + '.webp';
          file.width = info.width;
          file.height = info.height;
          file.size = info.size / 1000;
          file.getStream = () => Readable.from(file.buffer);

          console.log(`✅ Conversion Successful! New Size: ${file.size} KB`);
          return file;
        } else {
          console.log('⚠️ Could not find image input data in memory.');
        }
      } catch (err) {
        console.error('❌ WebP conversion failed:', err);
      }
    }
    return originalOptimize(file);
  };

  // ─── 4. WEB STORY AUTO-FETCH MIDDLEWARE ──────────────────────────────────
  strapi.documents.use(async (context, next) => {
    if (context.uid === WEB_STORY_UID && ['create', 'update'].includes(context.action)) {
      try {
        await fillWebStoryFromUrl(strapi, context.params);
      } catch (e: any) {
        console.error('❌ Web Story fetch fail:', e.message);
      }
    }
    return next();
  });

  // ─── 5. DELETE TRACKING MIDDLEWARE ───────────────────────────────────────
  strapi.documents.use(async (context, next) => {
    const result = await next();

    if (context.action === 'delete') {
      const ctx = strapi.requestContext.get();
      const logEntry: LogEntry = {
        action: 'DELETE',
        collection: context.uid,
        entryId: context.params?.documentId || null,
        user: ctx?.state?.user?.email || 'unknown',
        role: ctx?.state?.user?.roles?.[0]?.name || 'unknown',
        ip: ctx?.request?.ip || 'unknown',
        timestamp: new Date().toISOString(),
      };

      console.log('[DELETE TRACK]', JSON.stringify(logEntry));

      try {
        const logDir = path.join(process.cwd(), 'logs');
        const logFile = path.join(logDir, 'delete-history.log');
        fs.mkdirSync(logDir, { recursive: true });
        fs.appendFileSync(logFile, JSON.stringify(logEntry) + '\n');
        console.log('✅ Delete log written to:', logFile);
      } catch (err: any) {
        console.error('[DELETE TRACK ERROR]', err.message);
      }
    }

    return result;
  });
},
  destroy() {
    stopAiWriter();
  },

  async bootstrap({ strapi }: { strapi: Core.Strapi }) {
    console.log('🚀 MASTER FILE (TS): Strapi Bootstrapped Successfully!');

    // Mark AI articles that were still generating when Strapi stopped as failed (use Retry)
    await (strapi.service('api::ai-article.ai-article') as any).failInterruptedJobs();

    // ─── 5. AI WRITER START ───────────────────────────────────────────────────
    startAiWriter(strapi).catch((error: Error) => {
      strapi.log.error(`[ai-writer] failed to start: ${error.message}`);
    });

    // ─── 6. ACTION TRACKING (CREATE / UPDATE / DELETE) ────────────────────────
    strapi.db.lifecycles.subscribe({
      models: [], // Sabhi collections track hongi
      
      async afterDelete(event: any) {
        const ctx = strapi.requestContext.get();
        logAction('DELETE', event.model.uid, event.result, ctx);
      },
    });

    // ─── 7. USER CONFIRMATION NOTIFICATION LOGIC ──────────────────────────────
    strapi.db.lifecycles.subscribe({
      models: ['plugin::users-permissions.user'],

      async beforeUpdate(event: any) {
        const { data, where } = event.params;
        if (data.confirmed === true) {
          const existingUser = await strapi.db
            .query('plugin::users-permissions.user')
            .findOne({
              where,
              select: ['id', 'confirmed', 'username', 'username_hindi'],
            });
          if (existingUser && existingUser.confirmed === false) {
            pendingConfirmations.set(existingUser.id, {
              username: existingUser.username,
              username_hindi: existingUser.username_hindi,
            });
          }
        }
      },

      async afterUpdate(event: any) {
        const { result } = event;
        if (!result?.id) return;

        const pendingData = pendingConfirmations.get(result.id);
        if (!pendingData) return;

        pendingConfirmations.delete(result.id);
        const displayName = pendingData.username_hindi || pendingData.username || 'User';

        try {
          await strapi.entityService.create('api::notification.notification', {
            data: {
              title: '🎉 Welcome to Our Platform!',
              message: `Namaste ${displayName}! Aapka account successfully confirm ho gaya hai. Ab aap poori tarah se platform ka use kar sakte hain.`,
              type: 'welcome',
              state: 'unread',
              recipient: result.id,
              isRead: false,
              metadata: {
                confirmedAt: new Date().toISOString(),
                accountStatus: 'active',
                language: 'hi',
              },
              publishedAt: new Date(),
            },
          });
          console.log(`✅ Welcome notification sent to user ${result.id} (${displayName})`);
        } catch (error: any) {
          console.error(`❌ Failed to create confirmation notification:`, error);
        }
      },
    });
  },
};