// src/middlewares/no-count-pagination.ts
import type { Core } from '@strapi/strapi';

export default (config: any, { strapi }: { strapi: Core.Strapi }) => {
  return async (ctx, next) => {
    if (
      ctx.method !== 'GET' ||
      !ctx.path.startsWith('/api/') ||
      ctx.path.startsWith('/api/upload') ||
      ctx.path.startsWith('/api/users-permissions')
    ) {
      return await next();
    }

    const queryPagination = (ctx.query?.pagination || {}) as Record<string, any>;

    if (
      queryPagination.start === undefined &&
      queryPagination.limit === undefined &&
      (queryPagination.page !== undefined || queryPagination.pageSize !== undefined)
    ) {
      const page = Math.max(1, Number(queryPagination.page) || 1);
      const pageSize = Math.max(1, Number(queryPagination.pageSize) || 12);
      const start = (page - 1) * pageSize;

      // ✅ Purane page aur pageSize hata kar sirf start & limit rakhein
      ctx.query.pagination = {
        start,
        limit: pageSize + 1,
      };

      await next();

      if (ctx.body && Array.isArray(ctx.body.data)) {
        const rawData = ctx.body.data;
        const hasMore = rawData.length > pageSize;
        ctx.body.data = hasMore ? rawData.slice(0, pageSize) : rawData;

        ctx.body.meta = {
          ...(ctx.body.meta || {}),
          pagination: {
            page,
            pageSize,
            hasMore,
            nextPage: hasMore ? page + 1 : null,
          },
        };
      }
      return;
    }

    await next();
  };
};