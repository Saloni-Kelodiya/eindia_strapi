import { enrichMovieByDocumentId } from '../../services/movieEnrichment';

const pending = new Set<string>();

function hasIdentity(data: Record<string, any> = {}) {
  return Boolean(
    (typeof data.tmdb_id === 'string' && data.tmdb_id.trim()) ||
    (typeof data.imdb_id === 'string' && /^tt\d+$/.test(data.imdb_id.trim())) ||
    (typeof data.title === 'string' && data.title.trim())
  );
}

function scheduleMovieEnrichment(documentId: string, identityData: Record<string, any> = {}) {
  if (!documentId || !hasIdentity(identityData) || pending.has(documentId)) return;
  pending.add(documentId);

  // Never block the Strapi admin save. The service performs exact title/year matching
  // when TMDB/IMDb IDs are not supplied and safely stops when a match is ambiguous.
  setTimeout(() => {
    enrichMovieByDocumentId(documentId)
      .then((result) => strapi.log.info(
        `[Movie Enrichment] ${documentId}: ${result.status}; TMDB=${('tmdbId' in result ? result.tmdbId : null) || 'not matched'}; fields=${(result.updatedFields || []).join(', ')}`
      ))
      .catch((error) => strapi.log.error(`[Movie Enrichment] Failed for ${documentId}: ${error.message}`))
      .finally(() => pending.delete(documentId));
  }, 1500);
}

export default {
  async afterCreate(event: any) {
    const documentId = event.result?.documentId;
    const identity = { ...(event.params?.data || {}), ...(event.result || {}) };
    scheduleMovieEnrichment(documentId, identity);
  },

  async afterUpdate(event: any) {
    const data = event.params?.data || {};
    // Ignore service-authored enrichment updates to prevent lifecycle recursion.
    if (data.enrichment_sources || data.last_enriched_at || data.enrichment_status) return;
    const documentId = event.result?.documentId || event.params?.where?.documentId;
    if (!('title' in data || 'releaseDate' in data || 'tmdb_id' in data || 'imdb_id' in data)) return;
    const identity = { ...data, ...(event.result || {}) };
    scheduleMovieEnrichment(documentId, identity);
  },
};
