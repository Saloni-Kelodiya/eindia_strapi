export default {
  routes: [
    {
      method: 'POST',
      path: '/reels/:id/increment-view',
      handler: 'reel.incrementView',
      config: {
        auth: false,
      },
    },
    {
      method: 'POST',
      path: '/reels/:id/toggle-like',
      handler: 'reel.toggleLike',
      config: {
        policies: [],
        middlewares: [],
      },
    },
  ],
};