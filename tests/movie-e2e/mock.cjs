const sharp = require(process.cwd() + '/node_modules/sharp');
const real = global.fetch;
let JPG = null;
let WIDE = null;
sharp({ create: { width: 40, height: 60, channels: 3, background: '#c33' } }).jpeg().toBuffer().then((b) => (JPG = b));
sharp({ create: { width: 160, height: 90, channels: 3, background: '#33c' } }).jpeg().toBuffer().then((b) => (WIDE = b));  // 16:9
global.__writerCalls = [];
const result = (name) => ({
  ok: true, tmdb_id: '555', imdb_id: 'tt7654321',
  fields: {
    title: 'Test Film', releaseDate: '2024-03-08', releaseType: 'released', duration: '154 min', country: 'India',
    trailer_id: 'tr1', description: 'Test Film is a 2024 Hindi action thriller.\n\n## Plot\nA cop hunts a smuggler.',
    metadescription: 'Test Film: a 2024 Hindi thriller.', faqs: [{ question: 'When?', answer: '2024.' }],
    boxOffice: [{ budget: '₹80 crore', worldwideCollection: '₹310 crore', verdict: 'Superhit', sourceName: 'x' }],
    where_to_watch: [{ platform: 'Netflix', watch_status: 'subscription', url: 'https://tmdb/watch' }, { platform: 'Bad TV', watch_status: 'free' }],
    award: [{ title: 'Filmfare Awards', category: 'Best Film', name: 'Test Film', year: 2025, awardStatus: 'Won', iconType: 'gold' }],
    language: 'en',
  },
  media: { poster_url: 'https://img.test/p.jpg', backdrop_url: 'https://img.test/tall.jpg' },   // portrait: must be skipped
  genres: ['Action', 'Thriller'], languages: ['Hindi'], release_year: '2024', age_rating: 'UA',
  cast: [{ actor_name: 'Lead Star', characterName: 'Inspector Rao', tmdb_id: '9', photo_url: 'https://img.test/l.jpg' },
         { actor_name: 'Side Star', characterName: 'Smuggler', tmdb_id: '10', photo_url: null }],
  crew: [{ name: 'Big Director', role: 'Director', tmdb_id: '20', photo_url: 'https://img.test/d.jpg' }],
  imdb_rating: '8.1',
  notes: ['Sources: test'], report: { source: 'TMDB', sources: ['https://www.themoviedb.org/movie/555'], seconds: 1 },
});
// Hindi run: what movie.py returns for a Hindi movie (names in Hindi, English kept for the profile lookup)
const hindi = (r) => {
  r.fields.language = 'hi';
  r.media.backdrop_url = 'https://img.test/wide.jpg';                                            // 16:9: saved
  r.fields.title_en = r.fields.title; r.fields.title = 'टेस्ट फ़िल्म';
  r.fields.award = [{ ...r.fields.award[0], title: 'फिल्मफेयर अवॉर्ड्स', category: 'सर्वश्रेष्ठ फिल्म', name: 'टेस्ट फिल्म' }];
  r.cast = r.cast.map((c) => ({ ...c, actor_name_en: c.actor_name, actor_name: c.actor_name === 'Lead Star' ? 'लीड स्टार' : 'साइड स्टार' }));
  r.crew = r.crew.map((c) => ({ ...c, name_en: c.name, name: 'बिग डायरेक्टर' }));
  return r;
};
global.fetch = async (input, init) => {
  const u = String(input?.url || input);
  if (u.includes('/movie-writer')) { const body = JSON.parse(init.body); global.__writerCalls.push(body); return new Response(JSON.stringify(body.language === 'hi' ? hindi(result(body.name)) : result(body.name)), { status: 200, headers: { 'content-type': 'application/json' } }); }
  if (u.startsWith('https://img.test/')) {
    if (u.includes('broken')) return new Response('no', { status: 404 });
    while (!JPG || !WIDE) await new Promise((r) => setTimeout(r, 20));
    return new Response(u.includes('wide') ? WIDE : JPG, { status: 200, headers: { 'content-type': 'image/jpeg' } });
  }
  return new Response('{}', { status: 404 });
};
