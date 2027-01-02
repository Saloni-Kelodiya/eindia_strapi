// Strapi end-to-end test of the Series & Shows automation (fake AI writer + images, sqlite).
// Put test values in .env (APP_KEYS etc., DATABASE_CLIENT=sqlite, DATABASE_FILENAME=.tmp/series-e2e.db, AI_WRITER_AUTOSTART=false), then
//   node tests/series-e2e/run.cjs web-series     (or: show, web-show; a new database file each time)
const assert = require('node:assert/strict');
const root = process.cwd();
const sharp = require(root + '/node_modules/sharp');
const { createStrapi, compileStrapi } = require(root + '/node_modules/@strapi/strapi');
const kind = process.argv[2] || 'web-series';
const uid = `api::${kind}.${kind}`;
const wait = (ms) => new Promise((r) => setTimeout(r, ms));

const calls = [];
let images = 0;
let seasonCount = 2;
let onImage = null;
const version = (language) => {
  const hi = language === 'hi';
  const t = (en, h) => (hi ? h : en);
  return {
    tmdb_id: '77', imdb_id: 'tt6473300', genres: ['Crime'], languages: ['Hindi'], notes: [],
    media: { poster_url: 'https://img.test/p.jpg', backdrop_url: 'https://img.test/b.jpg', gallery: ['https://img.test/g.jpg'] },
    reviews: hi ? [] : [{ username: 'bob', rating: 8.5, comment: 'Nice' }],
    fields: {
      language, title: t('Mirzapur', 'मिर्ज़ापुर'), title_en: 'Mirzapur', description: t('English text', 'हिंदी विवरण'), metadescription: 'm'.repeat(150),
      releaseDate: '2018-11-16', country: 'India', runtime: '50 min', age_rating: 'U/A 16+', rating: 8.4, total_votes: 90123, running_status: 'Completed',
      season_count: seasonCount, trailer_id: 'yt', faqs: [{ question: t('When?', 'कब?'), answer: '2018' }],
      where_to_watch: [{ platform: 'Netflix', watch_status: 'subscription', url: 'https://tmdb/w' }],
    },
    seasons: Array.from({ length: seasonCount }, (_, i) => i + 1).map((n) => ({
      season_number: n, season_description: t('Season text', 'सीज़न विवरण'), season_releaseDate: '2018-11-16', season_episodes: 2, season_rating: 8, season_trailer: 'st', platform: 'Netflix', watch_status: 'Subscription',
      cast: [{ name: 'Lead Star', name_en: 'Lead Star', character: 'Guddu', tmdb_id: '1', photo_url: 'https://img.test/l.jpg' }],
      awards: [{ award_organization: t('iReel Awards', 'आईरील अवॉर्ड्स'), award_category: t('Best Actor', 'सर्वश्रेष्ठ अभिनेता'), award_winnerName: t('Lead Star', 'लीड स्टार'), award_year: `${2018 + n}`, won: n === 1 }],
      crew: [{ name: 'Maker', role: 'Makeup Artist', tmdb_id: '2', photo_url: null }],
      episodes_list: [1, 2].map((k) => ({ episodes_number: k, title: t(`Ep ${k}`, `एपिसोड ${k}`), title_en: `Ep ${k}`, description: '', duration: '45 min', release_date: '2018-11-16', rating: 8, image_url: `https://img.test/s${n}e${k}.jpg` })),
    })),
  };
};

(async () => {
  const jpg = await sharp({ create: { width: 160, height: 90, channels: 3, background: '#33c' } }).jpeg().toBuffer();
  global.fetch = async (input, init) => {
    const u = String(input?.url || input);
    if (u.includes('/series-writer')) {
      const body = JSON.parse(init.body);
      calls.push(body);
      if (body.name === 'missing') return Response.json({ ok: false, error: 'Not found' }, { status: 404 });
      return Response.json({ ok: true, versions: (body.language ? [body.language] : ['en', 'hi']).map(version), notes: ['CHECK shared'], report: { source: 'TMDB + TVmaze', sources: [] } });
    }
    if (u.startsWith('https://img.test/')) { images++; await onImage?.(); return new Response(jpg, { headers: { 'content-type': 'image/jpeg' } }); }
    return new Response('{}', { status: 404 });
  };
  const app = await createStrapi(process.env.SKIP_COMPILE ? { appDir: root, distDir: root + '/dist' } : await compileStrapi()).load();
  const { startSeriesJob, getSeriesJob } = require(root + '/dist/src/utils/series-automation.js');
  const attrs = strapi.contentTypes[uid].attributes;
  const S = ['series_seasons', 'shows_seasons', 'seasons'].find((k) => attrs[k]);
  const C = attrs.categories ? 'categories' : 'category';
  const W = attrs.watchingPlatform ? 'watchingPlatform' : 'watching_platform';
  const populate = { [C]: true, [W]: true, genres: true, languages: true, tag: true, poster: true, backdrop_poster: true, faqs: true, gallery: { populate: ['image'] },
    [S]: { populate: { cast: { populate: ['image', 'celebrities_profiles'] }, crew: true, awards: true, episodes_list: { populate: ['image'] }, season_reviews: true } } };
  const docs = strapi.documents(uid);
  const load = (documentId, status = 'draft') => docs.findOne({ documentId, status, populate });
  const names = (v) => [].concat(v || []).map((x) => x.name || x.language);
  const finish = async (input) => {
    const { id } = startSeriesJob(strapi, { kind, ...input });
    while (['waiting', 'running'].includes(getSeriesJob(id).state)) await wait(50);
    return getSeriesJob(id);
  };
  for (const [name, slug] of [['OTT', 'ott'], ['TV', 'tv']]) await strapi.documents('api::category.category').create({ data: { name, slug } });
  const celebs = strapi.documents('api::celebrities-profile.celebrities-profile');
  await celebs.create({ data: { name: 'Lead Star', Slug: 'lead-star', language: 'en' } });
  await celebs.create({ data: { name: 'लीड स्टार', Slug: 'lead-star-hindi', language: 'hi' } });

  // 1) one request, two entries: en and hi, each complete in its own language
  const job = await finish({ name: '77' });
  assert.equal(job.state, 'done', job.error);
  assert.equal(calls.length, 1);
  assert.deepEqual(job.result.entries.map((e) => [e.language, e.action, e.error]), [['en', 'created', undefined], ['hi', 'created', undefined]]);
  const [enId, hiId] = job.result.entries.map((e) => e.documentId);
  const en = await load(enId);
  const hi = await load(hiId);
  assert.deepEqual([en.language, en.slug, en.title, hi.language, hi.slug, hi.title], ['en', 'mirzapur', 'Mirzapur', 'hi', 'mirzapur-hindi', 'मिर्ज़ापुर']);
  for (const e of [en, hi]) {
    assert.deepEqual([names(e[C]), names(e.genres), names(e.languages)], [[kind === 'show' ? 'TV' : 'OTT'], ['Crime'], ['Hindi']]);
    assert.ok(e.poster && e.backdrop_poster && e.gallery[0].image && e.tag && e.tmdb_id === '77' && e.imdb_id === 'tt6473300');
    assert.equal(e[S].length, 2);
    assert.ok(e[S].every((s) => s.cast[0].image && s.episodes_list.every((x) => x.image) && s.platform === 'Netflix' && s.crew[0].characterName.trim() === 'Makeup Artist'));
    assert.equal(e.age_rating, kind === 'show' ? 'UA16+' : 'U/A 16+');
    if (kind === 'show') assert.ok(e.realeaseDate === '2018-11-16' && e.releasedate === '2018-11-16');
  }
  assert.deepEqual([en[S][0].cast[0].celebrities_profiles[0].language, hi[S][0].cast[0].celebrities_profiles[0].language, hi[S][0].cast[0].realName], ['en', 'hi', 'लीड स्टार']);
  const award = (s) => s.awards.map((a) => [a.award_organization, a.award_category, a.award_winnerName, a.award_year, a.won]);
  assert.deepEqual([award(en[S][0]), award(en[S][1]), award(hi[S][0])], [[['iReel Awards', 'Best Actor', 'Lead Star', '2019', true]], [['iReel Awards', 'Best Actor', 'Lead Star', '2020', false]], [['आईरील अवॉर्ड्स', 'सर्वश्रेष्ठ अभिनेता', 'लीड स्टार', '2019', true]]]);
  assert.equal(en[S][0].season_reviews[0].rating, 9);          // 8.5 no longer stops the save
  assert.equal(images, 8, 'each photo is uploaded once for both entries');

  // 2) editor changes survive a save, a publish and another run; nothing is fetched again by saving
  images = 0;
  await docs.update({ documentId: enId, data: { tmdb_id: '77', title: 'Editor title', description: 'Editor text', [S]: en[S].map((s) => ({ id: s.id, ...(s.season_number === 1 ? { platform: 'Zee5', season_trailer: 'mine', awards: [{ award_organization: 'iReel Awards', award_category: 'Best Actor', award_winnerName: 'Lead Star', award_year: '2020' }] } : { awards: [] }) })) } });
  await docs.publish({ documentId: enId });
  await docs.publish({ documentId: hiId });
  await wait(2500);
  assert.deepEqual([calls.length, images], [1, 0]);
  const live = await load(enId, 'published');
  assert.deepEqual([live.title, names(live.genres), names(live[C]).length, names(live.languages), live[S].length, live[S][0].platform, live[S][0].cast[0].realName], ['Editor title', ['Crime'], 1, ['Hindi'], 2, 'Zee5', 'Lead Star']);
  seasonCount = 3;
  const again = await finish({ name: 'tt6473300' });
  assert.deepEqual(again.result.entries.map((e) => [e.documentId, e.action]), [[enId, 'updated'], [hiId, 'updated']]);
  const after = await load(enId);
  assert.deepEqual([after.title, after.description, after[S].length, after[S][0].platform, after[S][0].season_trailer, after[S][0].episodes_list.length, !!after[S][0].cast[0].image, after[S][2].season_number],
    ['Editor title', 'Editor text', 3, 'Zee5', 'mine', 2, true, 3]);
  assert.deepEqual(after[S].map((s) => s.awards.map((a) => a.award_year)), [['2020'], [], ['2021']], 'editor awards stay, a moved award is not added twice');
  assert.equal(images, 3, 'only the new season: one cast photo, two stills');
  assert.equal((await docs.findMany({})).length, 2);

  // 3) an edit made while photos upload is kept
  await docs.update({ documentId: enId, data: { country: null, gallery: [] } });
  onImage = async () => { onImage = null; await docs.update({ documentId: enId, data: { country: 'Editor country' } }); };
  await finish({ name: '77' });
  assert.equal((await load(enId)).country, 'Editor country');

  // 4) overwrite replaces, errors reach the page
  await finish({ name: '77', overwrite: true });
  const over = await load(enId);
  assert.deepEqual([over.title, over[S].length, over[S][0].platform, over[S][0].episodes_list.length, over.slug], ['Mirzapur', 3, 'Netflix', 2, 'mirzapur']);
  assert.deepEqual(over[S].map((s) => s.awards.map((a) => a.award_year)), [['2019'], ['2020'], ['2021']]);
  const bad = await finish({ name: 'missing' });
  assert.deepEqual([bad.state, bad.error], ['error', 'Not found']);
  assert.throws(() => startSeriesJob(strapi, { kind: 'toString', name: 'x' }));

  // 5) an entry an editor creates with an ID is filled once, in its own language
  const before = calls.length;
  const own = await docs.create({ data: { tmdb_id: '77', language: 'hi', description: 'मेरा' } });
  await wait(3500);
  const filled = await load(own.documentId);
  assert.deepEqual([calls.length - before, calls.at(-1).language, filled.title, filled.description, filled.slug, filled[S].length], [1, 'hi', 'मिर्ज़ापुर', 'मेरा', 'mirzapur-2018-hindi', 3]);
  await docs.create({ data: { title: 'No ID' } });
  await wait(2000);
  assert.equal(calls.length - before, 1);

  // 6) the routes need an admin login
  app.server.listen(0, '127.0.0.1');
  while (!app.server.httpServer.address()) await wait(50);
  const port = app.server.httpServer.address().port;
  const status = (p) => new Promise((ok, no) => require('http').get({ host: '127.0.0.1', port, path: p }, (r) => { r.resume(); ok(r.statusCode); }).on('error', no));
  assert.deepEqual([await status(`/series-writer/drafts?kind=${kind}`), await status('/series-writer/jobs/x')], [401, 401]);
  process.stdout.write(`ALL OK ${kind}\n`);
  await app.destroy();
  process.exit(0);
})().catch((e) => { process.stderr.write(`FAILED ${kind} ${e.stack} ${JSON.stringify(e.details || '')}\n`); process.exit(1); });
