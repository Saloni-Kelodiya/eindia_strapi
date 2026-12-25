// Movie lifecycle (Dec 2026). The old TMDB-only lifecycle was replaced by the Movie automation
// (services/ai-movie.ts): it stripped relations on create, used fields this schema does not have
// (imdb_id) and stored OMDb's award summary as a fake award row.
//
// Now: when an editor creates a movie in the Content Manager with a TMDB ID, the Movie automation
// fills that draft in the background (empty fields only). Publishing never starts a run.
import { generateMovieDraft, automationWrites } from '../../services/ai-movie';

const running = new Set<string>();

export default {
  async afterCreate(event: any) {
    const r = event.result || {};
    const tmdb = String(r.tmdb_id || '').trim();
    // Skip: published copy (publish creates a row), automation's own create, no TMDB ID, already running.
    if (!r.documentId || r.publishedAt || automationWrites.size || !tmdb || running.has(r.documentId)) return;
    running.add(r.documentId);
    setTimeout(async () => {
      try {
        const res = await generateMovieDraft(strapi, { name: tmdb, documentId: r.documentId, language: r.language || 'en' });
        strapi.log.info(`[Movie automation] ${r.documentId}: filled ${res.filled.join(', ') || 'nothing'}`);
      } catch (e: any) {
        strapi.log.error(`[Movie automation] ${r.documentId} failed: ${e?.message || e}`);
      } finally {
        running.delete(r.documentId);
      }
    }, 1500);
  },
};
