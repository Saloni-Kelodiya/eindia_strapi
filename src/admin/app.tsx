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

    // Celebrity profiles: name → verified research → draft celebrities-profile entry
    app.addMenuLink({
      to: 'celebrity-writer',
      icon: Feather,
      intlLabel: { id: 'celebrity-writer.menu', defaultMessage: 'Celebrity Profiles' },
      Component: () => import('./pages/CelebrityWriter'),
      permissions: [],
    });

    // Movie automation: title / IMDb ID / TMDB ID → verified data → Movie draft
    app.addMenuLink({
      to: 'movie-writer',
      icon: Feather,
      intlLabel: { id: 'movie-writer.menu', defaultMessage: 'Movie Automation' },
      Component: () => import('./pages/MovieWriter'),
      permissions: [],
    });

    // Movie awards: pick movies → verified awards/nominations → saved on the Movie draft
    app.addMenuLink({
      to: 'movie-awards',
      icon: Feather,
      intlLabel: { id: 'movie-awards.menu', defaultMessage: 'Movie Awards' },
      Component: () => import('./pages/MovieAwards'),
      permissions: [],
    });
  },
  bootstrap() {},
};
