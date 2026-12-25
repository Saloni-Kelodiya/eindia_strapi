// Offline test of the celebrity upsert (fake Strapi). Run from my-strapi: node --experimental-strip-types --import ./tests/ts-resolve.mjs tests/celebrity-upsert.test.mts
import assert from 'node:assert/strict';
import { upsertCelebrity, isEmpty, mergeComponent } from '../src/api/celebrities-profile/services/ai-celebrity.ts';

assert.equal(isEmpty({ id: 3, father: '', mother: null }), true);
assert.equal(isEmpty([{}]), false);
assert.deepEqual(mergeComponent({ id: 1, father: 'Shakti Kapoor', mother: '' }, { father: 'Not publicly disclosed', mother: 'Shivangi' }, true),
  { father: 'Shakti Kapoor', mother: 'Shivangi' });
assert.deepEqual(mergeComponent({ father: 'Old' }, { father: 'New' }, false), { father: 'Old' });

// fake Strapi + fake image downloads
let uploads = 0, nextId = 100;
const db: Record<string, any[]> = {
  'api::celebrities-profile.celebrities-profile': [{ documentId: 'costar1', name: 'Co Star', tmdb_id: '9' }],
  'api::tag.tag': [], 'api::profession.profession': [{ documentId: 'prof-actress', profession_Field: 'Actress' }],
};
const match = (row: any, filters: any): boolean => Object.entries(filters || {}).every(([k, v]: any) => {
  if (k === '$and') return v.every((f: any) => match(row, f));
  if (k === '$or') return v.some((f: any) => match(row, f));
  if (v && typeof v === 'object' && '$eqi' in v) return String(row[k] || '').toLowerCase() === String(v.$eqi).toLowerCase();
  if (v && typeof v === 'object' && '$null' in v) return (row[k] === undefined || row[k] === null) === v.$null;
  return row[k] === v;
});
const writes: any[] = [];
const strapi: any = {
  documents: (uid: string) => ({
    findFirst: async ({ filters }: any) => (db[uid] || []).find((r) => match(r, filters)) || null,
    create: async ({ data }: any) => { const doc = { documentId: `doc${nextId++}`, ...data }; db[uid].push(doc); writes.push({ uid, op: 'create', data }); return doc; },
    update: async ({ documentId, data }: any) => { const doc = db[uid].find((r) => r.documentId === documentId); Object.assign(doc, data); writes.push({ uid, op: 'update', data }); return doc; },
  }),
  plugin: () => ({ service: () => ({ upload: async () => [{ id: ++uploads }] }) }),
};
(globalThis as any).fetch = async (url: string) => {
  if (url.includes('broken')) return { ok: false, status: 404 } as any;
  return { ok: true, status: 200, headers: { get: () => 'image/jpeg' }, arrayBuffer: async () => new ArrayBuffer(10) } as any;
};

const result: any = {
  ok: true, tmdb_id: '77', notes: [], report: {},
  media: { avatar_url: 'https://image.tmdb.org/t/p/w500/a.jpg', bg_url: 'https://image.tmdb.org/t/p/w780/broken.jpg' },
  professions: ['Actress', 'Singer'],
  related: [{ name: 'Co Star', tmdb_id: '9', relation: 'Father: Co Star' }, { name: 'Nobody', tmdb_id: '5', relation: 'Brother: Nobody' }],
  fields: {
    name: 'Test Star', Slug: 'test-star', Bio: 'bio', Birthdate: '1987-03-03', tagline: 'Actress', language: 'en', trending: false,
    metadescription: 'meta', faqs: [{ question: 'Q?', answer: 'A.' }], popularname: 'TS',
    familyDetails: { father: 'Dad', mother: 'Not publicly disclosed' }, personalLife: { hometown: 'Mumbai' },
    social_account: [], awards: [{ name: 'Filmfare', year: '2019', won: true }],
    carrerTimeline: [{ year: '2013', title: 'Debut in First Hit', poster_url: 'https://image.tmdb.org/t/p/w342/p1.jpg' }],
    upcomingprojects: [], total_awards: 1, total_movies: 2, total_tvshows: 0, total_webseries: 0,
  },
};

// 1) create
const r1 = await upsertCelebrity(strapi, structuredClone(result));
assert.equal(r1.action, 'created');
const created = writes.at(-1).data;
for (const manual of ['movies', 'articles', 'galleries', 'category', 'industry', 'author'])
  assert.ok(!(manual in created), `manual field ${manual} must not be written`);
assert.equal(created.tmdb_id, '77'); assert.equal(created.trending, false);
assert.ok(typeof created.Avatar === 'number'); assert.ok(!('profile_bg_poster' in created));             // broken image skipped
assert.ok(r1.notes.some((n: string) => n.startsWith('MEDIA_FAIL test-star-bg')));
assert.ok(typeof created.carrerTimeline[0].poster === 'number' && created.carrerTimeline[0].poster !== created.Avatar); assert.ok(!('poster_url' in created.carrerTimeline[0]));
assert.deepEqual(created.faqs, [{ question: 'Q?', answer: 'A.' }]);
assert.equal(created.professions.length, 2);                                                // Actress found, Singer created
assert.ok(db['api::profession.profession'].some((p) => p.profession_Field === 'Singer'));
assert.deepEqual(created.relatedCelebrity, [{ celebrities_profiles: ['costar1'], relation: 'Father: Co Star' }]); // Nobody skipped
assert.ok(created.tag);
assert.equal(db['api::tag.tag'].length, 1);

// 2) update, overwrite off: editor values kept, empty fields filled, tag not duplicated
const doc = db['api::celebrities-profile.celebrities-profile'].find((d) => d.tmdb_id === '77');
doc.Bio = 'Editor bio'; doc.tagline = ''; doc.Avatar = { url: '/x.jpg', mime: 'image/jpeg' };
const again = structuredClone(result); again.fields.Bio = 'New AI bio'; again.fields.tagline = 'New tagline';
const r2 = await upsertCelebrity(strapi, again, false);
const upd = writes.at(-1).data;
assert.equal(r2.action, 'updated');
assert.ok(!('Bio' in upd)); assert.equal(upd.tagline, 'New tagline'); assert.ok(!('Avatar' in upd));
assert.ok(r2.kept.includes('Bio')); assert.ok(!('tag' in upd)); assert.equal(db['api::tag.tag'].length, 1);
assert.ok(!('Slug' in upd) && !('trending' in upd));

// 3) overwrite on: new values replace, empty values never do
const ow = structuredClone(result); ow.fields.Bio = 'Overwritten bio'; ow.fields.awards = [];
await upsertCelebrity(strapi, ow, true);
const upd3 = writes.at(-1).data;
assert.equal(upd3.Bio, 'Overwritten bio'); assert.ok(!('awards' in upd3));

// 4) an older schema without faqs / metadescription: those keys are skipped with a note, the save works
strapi.contentTypes = { 'api::celebrities-profile.celebrities-profile': { attributes: Object.fromEntries(
  ['name','Slug','Bio','Avatar','Birthdate','tagline','popularname','profile_bg_poster','professions','familyDetails','personalLife',
   'social_account','upcomingprojects','carrerTimeline','awards','relatedCelebrity','total_movies','total_awards','total_tvshows',
   'total_webseries','language','trending','deathDate','tmdb_id','tag'].map((k) => [k, {}])) } };
const old = structuredClone(result); old.tmdb_id = '88'; old.fields.name = 'Old Schema Star'; old.fields.Slug = 'old-schema-star';
const r4 = await upsertCelebrity(strapi, old);
const saved = writes.at(-1).data;
assert.ok(!('faqs' in saved) && !('metadescription' in saved) && saved.Bio === 'bio');
assert.ok(r4.notes.some((n: string) => n.includes('skipped') && n.includes('faqs')));
assert.ok(!r4.filled.includes('faqs'));

// 5) Hindi profile: separate entry (same tmdb_id as the English one), family linked to "-hindi" profiles
delete strapi.contentTypes;
db['api::celebrities-profile.celebrities-profile'].push(
  { documentId: 'costar-hi', name: 'को स्टार', Slug: 'co-star-hindi', language: 'hi', tmdb_id: '9' });
const hi = structuredClone(result); hi.fields.language = 'hi'; hi.fields.Slug = 'test-star-hindi'; hi.fields.name = 'टेस्ट स्टार';
const r5 = await upsertCelebrity(strapi, hi);
assert.equal(r5.action, 'created');                                       // English "Test Star" (tmdb 77) NOT overwritten
const hiDoc = writes.at(-1).data;
assert.equal(hiDoc.Slug, 'test-star-hindi'); assert.equal(hiDoc.language, 'hi');
assert.deepEqual(hiDoc.relatedCelebrity, [{ celebrities_profiles: ['costar-hi'], relation: 'Father: Co Star' }]);
const r6 = await upsertCelebrity(strapi, structuredClone(hi));
assert.equal(r6.action, 'updated');                                       // re-run finds the Hindi one by Slug
assert.equal(db['api::celebrities-profile.celebrities-profile'].filter((d) => d.tmdb_id === '77').length, 2);

// 6) old "Not publicly disclosed" placeholders are empty: filled when known, removed when still unknown
assert.equal(isEmpty('Not publicly disclosed'), true);
assert.deepEqual(mergeComponent({ id: 3, father: 'Not publicly disclosed', mother: 'Not publicly disclosed', spouse: 'Swaroop Sampat' },
  { father: 'Dahyalal Rawal', mother: null }, false), { father: 'Dahyalal Rawal', mother: null, spouse: 'Swaroop Sampat' });
console.log('ALL STRAPI UPSERT TESTS OK');
