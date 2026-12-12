import { enrichMovieByDocumentId } from '../../services/movieEnrichment';

function scheduleMovieEnrichment(documentId: string, imdbId: unknown) {
  if (!documentId || typeof imdbId !== 'string' || !/^tt\d+$/.test(imdbId.trim())) return;

  // Never delay the admin save request for external provider latency.
  setImmediate(() => {
    enrichMovieByDocumentId(documentId)
      .then((result) => strapi.log.info(`[Movie Enrichment] Auto-enriched ${documentId}: ${result.status}`))
      .catch((error) => strapi.log.error(`[Movie Enrichment] Auto-enrichment failed for ${documentId}: ${error.message}`));
  });
}

export default {
  async afterCreate(event: any) {
    const documentId = event.result?.documentId;
    const imdbId = event.result?.imdb_id || event.params?.data?.imdb_id;
    scheduleMovieEnrichment(documentId, imdbId);
  },

  // Also enrich existing Movies when an IMDb ID is added or changed.
  async afterUpdate(event: any) {
    const documentId = event.result?.documentId || event.params?.where?.documentId;
    const imdbId = event.params?.data?.imdb_id;
    if (!imdbId) return;
    scheduleMovieEnrichment(documentId, imdbId);
  },
};
