// Strapi end-to-end test of the Song automation (fake AI writer + images, sqlite).
// Put test values in .env (APP_KEYS etc., DATABASE_CLIENT=sqlite, DATABASE_FILENAME=.tmp/song-e2e.db, AI_WRITER_AUTOSTART=false), then
//   node tests/song-e2e/run.cjs
const assert = require('node:assert/strict');
const root = process.cwd();
const sharp = require(root + '/node_modules/sharp');
const { createStrapi, compileStrapi } = require(root + '/node_modules/@strapi/strapi');

let writer = {};
const calls = [];
const result = (over = {}, fields = {}) => ({
  ok: true, album_en: 'Test Film', category: 'Bollywood',
  platforms: [{ name: 'YouTube', url: 'https://www.youtube.com/watch?v=officialAAA' }, { name: 'Spotify', url: 'https://open.spotify.com/track/a' }], thumbnail_url: 'https://img.test/t.jpg',
  singers: [{ name: 'Voice One', name_en: 'Voice One' }, { name: 'Voice Two', name_en: 'Voice Two' }],
  artists: [{ name: 'Tune Maker', name_en: 'Tune Maker' }], genres: ['Romantic'], languages: ['Hindi'],
  notes: [], report: { source: 'iTunes', sources: [], seconds: 1 }, ...over,
  fields: { title: 'Test Song', title_en: 'Test Song', album: 'Test Film', duration: '4.28', releaseDate: '2022-07-17',
    body: 'Test Song is a romantic song. '.repeat(6), metadescription: 'Test Song from Test Film', language: 'en', ...fields },
});

(async () => {
  const jpg = await sharp({ create: { width: 160, height: 90, channels: 3, background: '#33c' } }).jpeg().toBuffer();
  global.fetch = async (input, init) => {
    const u = String(input?.url || input);
    if (u.includes('/song-writer')) { calls.push(JSON.parse(init.body)); return Response.json(writer, { status: writer.ok ? 200 : 404 }); }
    if (u.startsWith('https://img.test/')) return new Response(jpg, { headers: { 'content-type': 'image/jpeg' } });
    return new Response('{}', { status: 404 });
  };
  const app = await createStrapi(await compileStrapi()).load();
  const { generateSongDraft } = require(root + '/dist/src/api/song/services/ai-song.js');
  const docs = strapi.documents('api::song.song');
  const celebs = strapi.documents('api::celebrities-profile.celebrities-profile');
  await celebs.create({ data: { name: 'Voice One', Slug: 'voice-one', language: 'en' } });
  await celebs.create({ data: { name: 'वॉयस वन', Slug: 'voice-one-hindi', language: 'hi' } });
  await strapi.documents('api::category.category').create({ data: { name: 'Bollywood', slug: 'bollywood' } });
  await strapi.documents('api::music-genre.music-genre').create({ data: { name: 'Romantic', slug: 'romantic' }, status: 'published' });
  const populate = { categories: true, thumbnail: true, Platform: true, music_genres: true, song_language: true,
    song_singer: { populate: ['singer_profile'] }, song_artists: { populate: ['artist_profile'] } };
  const load = (documentId) => docs.findOne({ documentId, populate });

  writer = result();
  const r1 = await generateSongDraft(strapi, { name: 'Test Song' });
  let s = await load(r1.documentId);
  assert.equal(r1.action, 'created');
  assert.deepEqual([s.title, s.slug, s.album, s.duration, s.releaseDate, s.language, s.publishedAt],
    ['Test Song', 'test-song', 'Test Film', '4.28', '2022-07-17', 'en', null]);
  assert.ok(s.thumbnail && s.body.length >= 120);
  assert.deepEqual(s.Platform.map((p) => [p.name, p.icon]), [['YouTube', 'youtube'], ['Spotify', 'Spotify']]);
  assert.deepEqual(s.categories.map((c) => c.name), ['Bollywood']);
  assert.deepEqual(calls[0].genres, ['Romantic']);
  assert.deepEqual([s.music_genres.map((g) => g.name), s.song_language.map((l) => l.language)], [['Romantic'], ['Hindi']]);
  assert.deepEqual(s.song_singer.map((x) => [x.singer_profile?.name || null, x.singer_name, x.profile_Not_exist]), [['Voice One', null, false], [null, 'Voice Two', true]]);
  assert.deepEqual(s.song_artists.map((x) => [x.artist_name, x.profile_Notexist]), [['Tune Maker', true]]);
  console.log('1 create OK');

  await docs.update({ documentId: r1.documentId, data: { duration: '4.30' } });
  writer = result({}, { duration: '9.09' });
  const r2 = await generateSongDraft(strapi, { name: 'Test Song' });
  assert.deepEqual([r2.documentId, r2.action, r2.filled, (await load(r1.documentId)).duration], [r1.documentId, 'updated', [], '4.30']);
  await generateSongDraft(strapi, { name: 'Test Song', overwrite: true });
  assert.equal((await load(r1.documentId)).duration, '9.09');
  // Links found later are added; the editor's own link (typed only as icon text) stays, and no row is lost on overwrite.
  await docs.update({ documentId: r1.documentId, data: { Platform: [{ icon: 'youtube', url: 'https://youtu.be/editorsPick' }] } });
  const all = ['YouTube', 'Spotify', 'Apple Music', 'Jiosaavn', 'Gaana'].map((name) => ({ name, url: `https://${{ YouTube: 'www.youtube.com', Spotify: 'open.spotify.com', 'Apple Music': 'music.apple.com', Jiosaavn: 'www.jiosaavn.com', Gaana: 'gaana.com' }[name]}/x` }));
  writer = result({ platforms: all });
  assert.deepEqual((await generateSongDraft(strapi, { name: 'Test Song' })).filled, ['Platform']);
  s = await load(r1.documentId);
  assert.deepEqual(s.Platform.map((p) => p.icon), ['youtube', 'Spotify', 'Apple Music', 'Jiosaavn', 'Gaana']);
  assert.equal(s.Platform[0].url, 'https://youtu.be/editorsPick');
  assert.deepEqual((await generateSongDraft(strapi, { name: 'Test Song' })).filled, []);
  writer = result({ platforms: all.slice(0, 1) }, { duration: '9.09' });
  await generateSongDraft(strapi, { name: 'Test Song', overwrite: true });
  s = await load(r1.documentId);
  assert.deepEqual([s.Platform.length, s.Platform[0].url], [5, all[0].url]);
  console.log('2 re-run keeps editor values, overwrite replaces them OK');

  await docs.publish({ documentId: r1.documentId });
  writer = result({}, { duration: '1.11' });
  await generateSongDraft(strapi, { name: 'Test Song', overwrite: true });
  assert.equal((await docs.findOne({ documentId: r1.documentId, status: 'published' })).duration, '9.09');
  console.log('3 publishes; a later run changes only the draft OK');

  writer = result({ album_en: 'Other Film' }, { album: 'Other Film' });
  const r4 = await generateSongDraft(strapi, { name: 'Test Song - Other Film' });
  assert.ok(r4.documentId !== r1.documentId && (await load(r4.documentId)).slug === 'test-song-other-film');
  console.log('4 same title in another film = another song OK');

  writer = result({ singers: [{ name: 'वॉयस वन', name_en: 'Voice One' }] }, { title: 'टेस्ट सॉन्ग', album: 'टेस्ट फिल्म', language: 'hi' });
  const r5 = await generateSongDraft(strapi, { name: 'Test Song', language: 'hi' });
  s = await load(r5.documentId);
  assert.deepEqual([r5.action, s.slug, s.language, s.song_singer[0].singer_profile?.name], ['created', 'test-song-hindi', 'hi', 'वॉयस वन']);
  assert.equal((await generateSongDraft(strapi, { name: 'Test Song', language: 'hi' })).documentId, r5.documentId);
  assert.equal(calls.at(-1).language, 'hi');
  console.log('5 Hindi entry OK');

  // A song an editor typed with only a title is filled, not duplicated; missing data does not block the draft.
  const typed = await docs.create({ data: { title: 'Typed Song' } });
  writer = result({ platforms: [], category: null, thumbnail_url: null, singers: [], genres: [], languages: [] }, { title: 'Typed Song', title_en: 'Typed Song', body: null });
  const r6 = await generateSongDraft(strapi, { name: 'typed song' });
  assert.equal(r6.documentId, typed.documentId);
  writer = { ...writer, fields: { ...writer.fields, title: 'Bare', title_en: 'Bare', album: null } };
  assert.equal((await generateSongDraft(strapi, { name: 'Bare' })).action, 'created');
  writer = { ok: false, error: 'Song not found' };
  await assert.rejects(generateSongDraft(strapi, { name: 'x' }), /Song not found/);
  console.log('6 gaps and errors OK\nALL SONG E2E OK');
  await app.destroy();
  process.exit(0);
})().catch((e) => { console.error('FATAL', e, JSON.stringify(e.details || '')); process.exit(1); });
