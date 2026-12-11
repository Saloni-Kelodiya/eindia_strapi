/**
 * Custom movie routes.
 */
export default {
  routes: [
    {
      method: 'POST',
      path: '/movies/:documentId/enrich',
      handler: 'movie.enrich',
      config: {
        policies: [],
      },
    },
  ],
};
