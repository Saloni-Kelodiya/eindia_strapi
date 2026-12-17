import type { StrapiApp } from '@strapi/strapi/admin';
import { Feather } from '@strapi/icons';

export default {
  config: {
    locales: [],
  },
  register(app: StrapiApp) {
    // Section 1: keyword daalo → Python AI writer research karke article likhta hai → AI Article editor me khulta hai
    app.addMenuLink({
      to: 'ai-writer',
      icon: Feather,
      intlLabel: { id: 'ai-writer.menu', defaultMessage: 'AI Writer' },
      Component: () => import('./pages/AiWriter'),
      permissions: [],
    });
  },
  bootstrap() {},
};
