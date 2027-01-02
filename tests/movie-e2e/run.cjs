// Strapi end-to-end test of the Movie automation (fake AI writer + images, sqlite).
// From my-strapi: put test values in .env (APP_KEYS etc., DATABASE_FILENAME=tmp/e2e.db), then
//   NODE_PATH=$PWD/node_modules node -r ./tests/movie-e2e/mock.cjs tests/movie-e2e/run.cjs
const { createStrapi, compileStrapi } = require('@strapi/strapi');
const wait = (ms) => new Promise((r) => setTimeout(r, ms));
(async () => {
  const app = await createStrapi(await compileStrapi()).load();
  const { generateMovieDraft } = require(process.cwd() + '/dist/src/api/movie/services/ai-movie.js');
  const docs = strapi.documents('api::movie.movie');
  const C = strapi.documents('api::celebrities-profile.celebrities-profile');
  await C.create({ data: { name: 'Lead Star', Slug: 'lead-star', tmdb_id: '9', language: 'en' } });
  await C.create({ data: { name: 'लीड स्टार जी', Slug: 'lead-star-hindi', tmdb_id: '9', language: 'hi' } });   // Hindi profile
  const POP = { tag: true, rating: true, poster: true, backdrop: true, genres: true, languages: true, release_year: true, age_rating: true, cast: { populate: ['photo', 'celebrities_profile'] }, crewMembers: { populate: ['photo'] }, boxOffice: true, where_to_watch: true, award: true, celebrities_profiles: true };
  const show = (m) => JSON.stringify({ tag: m.tag ? [m.tag.name, m.tag.hindi_name || null] : null, lang: m.language, rating: m.rating?.title, title: m.title, slug: m.slug, tmdb: m.tmdb_id, date: m.releaseDate, type: m.releaseType, dur: m.duration, desc: (m.description||'').slice(0, 30), poster: !!m.poster, backdrop: !!m.backdrop,
    genres: m.genres?.map((g) => g.name), langs: m.languages?.map((l) => l.language), year: m.release_year?.title, age: m.age_rating?.title,
    cast: m.cast?.map((c) => [c.actor_name, c.characterName, !!c.photo, c.celebrities_profile?.name || null]), crew: m.crewMembers?.map((c) => [c.name, c.role, c.photo?.length || 0]),
    awardT: m.award?.map((a) => [a.title, a.category, a.name]), box: m.boxOffice, ott: m.where_to_watch?.map((w) => w.platform), award: m.award?.length, celebs: m.celebrities_profiles?.map((c) => c.name) });
  const r1 = await generateMovieDraft(strapi, { name: 'Test Film', overwrite: false });
  console.log('1', r1.action, 'filled=', r1.filled.join(','), '\n  notes=', r1.notes.join(' | '));
  console.log('  backdrop 16:9 check:', r1.filled.includes('backdrop') ? 'SAVED (wrong)' : 'skipped', '|', r1.notes.find((n) => n.startsWith('SKIPPED backdrop')));
  console.log('  saved', show(await docs.findOne({ documentId: r1.documentId, populate: POP })));
  // 2) run again: found by tmdb_id, nothing overwritten
  await docs.update({ documentId: r1.documentId, data: { duration: '2h 34m (editor)' } });
  const r2 = await generateMovieDraft(strapi, { name: 'tt7654321' });
  const m2 = await docs.findOne({ documentId: r1.documentId });
  console.log('2', r2.action, r2.documentId === r1.documentId, 'duration kept =', m2.duration, 'imdb =', m2.imdb_id, 'filled=', r2.filled.join(',') || 'none');
  const count1 = (await docs.findMany({})).length;
  // 3) overwrite
  const r3 = await generateMovieDraft(strapi, { name: 'Test Film', overwrite: true });
  console.log('3 overwrite duration =', (await docs.findOne({ documentId: r1.documentId })).duration, 'movies =', count1, (await docs.findMany({})).length);
  // 4) publish works (required poster present) and does not call the writer
  const before = global.__writerCalls.length;
  await docs.publish({ documentId: r1.documentId }); await wait(3000);
  console.log('4 published ok; writer calls during publish =', global.__writerCalls.length - before);
  // 5) editor creates a movie in the Content Manager with only a TMDB id -> lifecycle fills it
  const c = await docs.create({ data: { title: 'Typed by editor', tmdb_id: '555' } });
  await wait(6000);
  const m5 = await docs.findOne({ documentId: c.documentId, populate: POP });
  console.log('5 lifecycle run: writer got', JSON.stringify(global.__writerCalls.at(-1)), '\n  saved', show(m5));
  // 6) Hindi movie: a separate entry, Hindi names, linked to the "-hindi" profile
  const r6 = await generateMovieDraft(strapi, { name: 'Test Film', language: 'hi' });
  const m6 = await docs.findOne({ documentId: r6.documentId, populate: POP });
  console.log('6 hindi backdrop (16:9) saved =', r6.filled.includes('backdrop'));
  console.log('6 hindi', r6.action, 'separate entry =', r6.documentId !== r1.documentId, '\n  saved', show(m6));
  const r7 = await generateMovieDraft(strapi, { name: 'Test Film', language: 'hi' });
  console.log('7 hindi re-run finds the Hindi entry =', r7.documentId === r6.documentId, r7.action);
  await app.destroy(); process.exit(0);
})().catch((e) => { console.error('FATAL', e.message, JSON.stringify(e.details || '')); process.exit(1); });
