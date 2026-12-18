/**
 * Movie enrichment controller.
 */
import { factories } from '@strapi/strapi';
import { enrichMovieByDocumentId } from '../services/movieEnrichment';

export default factories.createCoreController('api::movie.movie', () => ({
  async enrich(ctx) {
    const documentId = String(ctx.params.documentId || '').trim();
    if (!documentId) return ctx.badRequest('documentId is required.');

    try {
      const result = await enrichMovieByDocumentId(documentId);
      ctx.body = { data: result };
    } catch (error: any) {
      strapi.log.error(`[Movie Enrichment] ${error.message}`);
      if (error.message === 'Movie document was not found.') return ctx.notFound(error.message);
      return ctx.badRequest(error.message || 'Movie enrichment failed.');
    }
  },
}));
