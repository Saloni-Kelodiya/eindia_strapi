import { enrichMovieByDocumentId } from '../../services/movieEnrichment';

/**
 * Movie enrichment now uses IMDb ID + independent metadata providers.
 * The old synchronous TMDB-only lifecycle has been removed.
 */
export default {
  async afterCreate(event: any) {
    const documentId = event.result?.documentId;
    const imdbId = event.result?.imdb_id || event.params?.data?.imdb_id;
    if (!documentId || !imdbId) return;

    // Never delay the admin create request for external provider latency.
    setImmediate(() => {
      enrichMovieByDocumentId(documentId)
        .then((result) => strapi.log.info(`[Movie Enrichment] Auto-enriched ${documentId}: ${result.status}`))
        .catch((error) => strapi.log.error(`[Movie Enrichment] Auto-enrichment failed for ${documentId}: ${error.message}`));
    });
  },
};
