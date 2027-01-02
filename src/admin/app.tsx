import type { StrapiApp } from '@strapi/strapi/admin';
// Each automation has its own sidebar icon (Feather belongs to the Content Manager).
import { Crown, MusicNotes, Pencil, Play, Television, User } from '@strapi/icons';

export default {
  config: {
    locales: [],
  },
  register(app: StrapiApp) {
    // Section 1: keyword daalo → Python AI writer research karke article likhta hai → AI Article editor me khulta hai
    app.addMenuLink({
      to: 'ai-writer',
      icon: Pencil,
      intlLabel: { id: 'ai-writer.menu', defaultMessage: 'AI Writer' },
      Component: () => import('./pages/AiWriter'),
      permissions: [],
    });

    // Celebrity profiles: name → verified research → draft celebrities-profile entry
    app.addMenuLink({
      to: 'celebrity-writer',
      icon: User,
      intlLabel: { id: 'celebrity-writer.menu', defaultMessage: 'Celebrity Profiles' },
      Component: () => import('./pages/CelebrityWriter'),
      permissions: [],
    });

    // Movie automation: title / IMDb ID / TMDB ID → verified data → Movie draft
    app.addMenuLink({
      to: 'movie-writer',
      icon: Play,
      intlLabel: { id: 'movie-writer.menu', defaultMessage: 'Movie Automation' },
      Component: () => import('./pages/MovieWriter'),
      permissions: [],
    });

    // Movie awards: pick movies → verified awards/nominations → saved on the Movie draft
    app.addMenuLink({
      to: 'movie-awards',
      icon: Crown,
      intlLabel: { id: 'movie-awards.menu', defaultMessage: 'Movie Awards' },
      Component: () => import('./pages/MovieAwards'),
      permissions: [],
    });

    // Song automation: title / YouTube link → verified credits + page text → Song draft
    app.addMenuLink({
      to: 'song-writer',
      icon: MusicNotes,
      intlLabel: { id: 'song-writer.menu', defaultMessage: 'Song Automation' },
      Component: () => import('./pages/SongWriter'),
      permissions: [],
    });

    // Web series / TV shows / web shows: TMDB ID / IMDb ID / title → English draft + Hindi draft
    app.addMenuLink({
      to: 'series-writer',
      icon: Television,
      intlLabel: { id: 'series-writer.menu', defaultMessage: 'Series & Shows Automation' },
      Component: () => import('./pages/SeriesWriter'),
      permissions: [],
    });
  },
  bootstrap() {},
};
