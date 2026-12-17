import { factories } from '@strapi/strapi';

export default factories.createCoreController('api::reel.reel', ({ strapi }) => ({
  async incrementView(ctx) {
    const { id } = ctx.params;

    let reel: any = await strapi.documents('api::reel.reel').findOne({
      documentId: id,
    });

    if (!reel && !isNaN(Number(id))) {
      const found = await strapi.documents('api::reel.reel').findMany({
        filters: { id: Number(id) },
        limit: 1,
      });
      reel = found?.[0] || null;
    }

    if (!reel) {
      return ctx.notFound('Reel not found');
    }

    const updatedViews = Number(reel.views || 0) + 1;

    await strapi.documents('api::reel.reel').update({
      documentId: reel.documentId,
      data: {
        views: updatedViews,
      } as any,
      status: 'published',
    });

    return { views: updatedViews };
  },

  async toggleLike(ctx) {
    const { id } = ctx.params;
    const user = ctx.state.user;

    if (!user) {
      return ctx.unauthorized('Login required to like this Reel');
    }

    let reel: any = await strapi.documents('api::reel.reel').findOne({
      documentId: id,
      populate: ['liked_by'],
    });

    if (!reel && !isNaN(Number(id))) {
      const found = await strapi.documents('api::reel.reel').findMany({
        filters: { id: Number(id) },
        populate: ['liked_by'],
        limit: 1,
      });
      reel = found?.[0] || null;
    }

    if (!reel) {
      return ctx.notFound('Reel not found');
    }

    const likedUsers = Array.isArray(reel.liked_by) ? reel.liked_by : [];
    const alreadyLiked = likedUsers.some(
      (u: any) =>
        u.id === user.id || (u.documentId && u.documentId === user.documentId)
    );

    const newLikesCount = alreadyLiked
      ? Math.max(0, likedUsers.length - 1)
      : likedUsers.length + 1;

    const userDocId = user.documentId || user.id;

    await strapi.documents('api::reel.reel').update({
      documentId: reel.documentId,
      data: {
        liked_by: alreadyLiked
          ? { disconnect: [userDocId] }
          : { connect: [userDocId] },
        likes: newLikesCount,
      } as any,
      status: 'published',
    });

    return {
      liked: !alreadyLiked,
      likes: newLikesCount,
    };
  },
}));