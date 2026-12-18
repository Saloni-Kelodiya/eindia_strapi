import { load } from 'cheerio';

type AwardRow = {
  title: string;
  category: string;
  year: number;
  awardStatus: 'Won' | 'Nominated';
  iconType: 'gold' | 'silver';
  name: string;
  sourceName: string;
  sourceUrl: string;
};
type AwardResult = {
  status: 'success' | 'not_found' | 'not_configured' | 'disabled' | 'error' | 'insufficient_data';
  data: AwardRow[];
  pageTitle?: string;
  sourceUrl?: string;
  message?: string;
};
type RawAwardRow = {
  award: string;
  date: string;
  category: string;
  recipients: string;
  result: string;
};

function clean(value: unknown): string | null {
  if (value === null || value === undefined) return null;
  const result = String(value).replace(/\s+/g, ' ').trim();
  return !result || result === 'N/A' || result === 'null' ? null : result;
}
function normalize(value: unknown): string {
  return String(value || '').toLowerCase().normalize('NFKD').replace(/[^a-z0-9]/g, '');
}
async function wikiJson(url: URL): Promise<any> {
  const response = await fetch(url.toString(), {
    headers: { 'User-Agent': 'EntertainIndiaMovieEnrichment/1.0 (movie metadata)' },
    signal: AbortSignal.timeout(18000),
  });
  if (!response.ok) throw new Error('Wikipedia API returned HTTP ' + response.status + '.');
  return response.json();
}
async function searchWikipediaPages(query: string): Promise<any[]> {
  const url = new URL('https://en.wikipedia.org/w/api.php');
  url.searchParams.set('action', 'query');
  url.searchParams.set('list', 'search');
  url.searchParams.set('srsearch', query);
  url.searchParams.set('srlimit', '8');
  url.searchParams.set('format', 'json');
  url.searchParams.set('formatversion', '2');
  const result = await wikiJson(url);
  return result?.query?.search || [];
}
async function getWikipediaPageByTitle(title: string): Promise<any | null> {
  const url = new URL('https://en.wikipedia.org/w/api.php');
  url.searchParams.set('action', 'query');
  url.searchParams.set('titles', title);
  url.searchParams.set('format', 'json');
  url.searchParams.set('formatversion', '2');
  const result = await wikiJson(url);
  return (result?.query?.pages || []).find((item: any) => !item?.missing && item?.pageid) || null;
}
async function findWikipediaAccoladesPages(title: string, releaseDate?: string): Promise<any[]> {
  const normalizedMovie = normalize(title);
  const year = clean(releaseDate)?.slice(0, 4);
  const found = new Map<number, any>();

  // Prefer a dedicated accolades page when one exists.
  const direct = await getWikipediaPageByTitle('List of accolades received by ' + title);
  if (direct?.pageid) found.set(Number(direct.pageid), direct);

  const accoladeResults = await searchWikipediaPages('"' + title + '" accolades awards');
  for (const item of accoladeResults) {
    const pageTitle = clean(item?.title) || '';
    const normalizedPage = normalize(pageTitle);
    if (!item?.pageid || !/accolades|awards|nominations/i.test(pageTitle)) continue;
    if (!normalizedPage.includes(normalizedMovie) || /disambiguation/i.test(pageTitle)) continue;
    found.set(Number(item.pageid), item);
  }

  // Many films keep their accolades table on the main article (e.g. Shaitaan (2024 film)).
  const movieResults = await searchWikipediaPages('"' + title + '"' + (year ? ' ' + year : '') + ' film');
  const moviePage = movieResults.find((item: any) => {
    const pageTitle = clean(item?.title) || '';
    const normalizedPage = normalize(pageTitle);
    const yearMatches = !year || pageTitle.includes(year);
    return item?.pageid && normalizedPage.startsWith(normalizedMovie) &&
      yearMatches && !/disambiguation/i.test(pageTitle);
  });
  if (moviePage?.pageid) found.set(Number(moviePage.pageid), moviePage);

  return [...found.values()].slice(0, 4);
}

/** Expands HTML rowspans and Wikipedia ditto markers before mapping cells. */
function parseAwardsTables(html: string): RawAwardRow[] {
  const $ = load(html);
  const output: RawAwardRow[] = [];

  $('table').each((_tableIndex, table) => {
    const grid: string[][] = [];
    const occupied: Record<number, { value: string; until: number }> = {};
    $(table).find('tr').toArray().forEach((row, rowIndex) => {
      const values: string[] = [];
      let col = 0;
      const fillOccupied = () => {
        while (occupied[col] && occupied[col].until > rowIndex) {
          values[col] = occupied[col].value;
          col++;
        }
      };
      fillOccupied();
      for (const cell of $(row).children('th, td').toArray()) {
        fillOccupied();
        const value = $(cell).text().replace(/\[[0-9]+\]/g, '').replace(/\s+/g, ' ').trim();
        const colspan = Math.max(1, Number($(cell).attr('colspan')) || 1);
        const rowspan = Math.max(1, Number($(cell).attr('rowspan')) || 1);
        for (let offset = 0; offset < colspan; offset++) {
          values[col + offset] = value;
          if (rowspan > 1) occupied[col + offset] = { value, until: rowIndex + rowspan };
        }
        col += colspan;
      }
      fillOccupied();
      grid.push(values);
    });

    const headerIndex = grid.findIndex((row) => {
      const header = row.join(' ').toLowerCase();
      return /award/.test(header) && /categor/.test(header) &&
        /recipient|winner|nominee|work/.test(header) && /result|outcome/.test(header);
    });
    if (headerIndex < 0) return;

    const headers = grid[headerIndex].map((value) => value.toLowerCase());
    const findColumn = (pattern: RegExp) => headers.findIndex((value) => pattern.test(value));
    const awardCol = findColumn(/award/);
    const dateCol = findColumn(/date|year/);
    const categoryCol = findColumn(/categor/);
    const recipientCol = findColumn(/recipient|winner|nominee|work/);
    const resultCol = findColumn(/result|outcome/);
    if ([awardCol, categoryCol, recipientCol, resultCol].some((index) => index < 0)) return;

    const previous: Record<number, string> = {};
    for (const row of grid.slice(headerIndex + 1)) {
      const expanded = row.map((cell, index) => {
        const value = String(cell || '').trim();
        const ditto = value === '^' || value === '—' || value === '–';
        const repeatableColumn = index === awardCol || index === dateCol ||
          index === categoryCol || index === resultCol;
        if (ditto || (!value && repeatableColumn)) return previous[index] || '';
        if (value) previous[index] = value;
        return value;
      });
      const record: RawAwardRow = {
        award: expanded[awardCol] || '',
        date: dateCol >= 0 ? expanded[dateCol] || '' : '',
        category: expanded[categoryCol] || '',
        recipients: expanded[recipientCol] || '',
        result: expanded[resultCol] || '',
      };
      if (record.award && record.category && record.recipients && record.result) output.push(record);
    }
  });
  return output;
}
function ceremonyYear(value: string): number | null {
  const match = value.match(/\b(19\d{2}|20\d{2}|21\d{2})\b/);
  if (!match) return null;
  const year = Number(match[1]);
  return year >= 1900 && year <= new Date().getFullYear() + 2 ? year : null;
}
function mapWikipediaRows(rows: RawAwardRow[], sourceUrl: string): AwardRow[] {
  const unique = new Map<string, AwardRow>();
  for (const row of rows) {
    const title = clean(row.award);
    const category = clean(row.category);
    const name = clean(row.recipients);
    const year = ceremonyYear(row.date);
    const result = clean(row.result);
    if (!title || !category || !name || !year || !result) continue;

    const normalizedResult = result.toLowerCase();
    const awardStatus = /\bwon\b|winner/i.test(normalizedResult)
      ? 'Won'
      : /\bnominated\b|nominee/i.test(normalizedResult)
        ? 'Nominated'
        : null;
    if (!awardStatus) continue;

    const award: AwardRow = {
      title: title.slice(0, 255),
      category: category.slice(0, 255),
      year,
      awardStatus,
      iconType: awardStatus === 'Won' ? 'gold' : 'silver',
      name: name.slice(0, 255),
      sourceName: 'Wikipedia',
      sourceUrl,
    };
    const key = [normalize(award.title), normalize(award.category), year,
      award.awardStatus, normalize(award.name)].join('|');
    if (!unique.has(key)) unique.set(key, award);
  }
  return [...unique.values()].slice(0, 100);
}

export async function fetchWikipediaAwardsFallback(movie: {
  title?: string;
  releaseDate?: string;
}): Promise<AwardResult> {
  const title = clean(movie.title);
  if (!title) return { status: 'insufficient_data', data: [], message: 'Movie title is missing.' };

  try {
    const pages = await findWikipediaAccoladesPages(title, movie.releaseDate);
    if (!pages.length) {
      return { status: 'not_found', data: [], message: 'No matching Wikipedia movie article or dedicated accolades page was found.' };
    }

    const allAwards: AwardRow[] = [];
    const processedPages: string[] = [];
    const errors: string[] = [];
    for (const page of pages) {
      const pageId = Number(page.pageid);
      const parseUrl = new URL('https://en.wikipedia.org/w/api.php');
      parseUrl.searchParams.set('action', 'parse');
      parseUrl.searchParams.set('pageid', String(pageId));
      parseUrl.searchParams.set('prop', 'text');
      parseUrl.searchParams.set('format', 'json');
      parseUrl.searchParams.set('formatversion', '2');

      try {
        const parsed = await wikiJson(parseUrl);
        const pageTitle = clean(parsed?.parse?.title) || clean(page.title) || 'Wikipedia accolades';
        const sourceUrl = 'https://en.wikipedia.org/wiki/' + encodeURIComponent(pageTitle.replace(/ /g, '_'));
        const html = typeof parsed?.parse?.text === 'string' ? parsed.parse.text : '';
        const rawRows = parseAwardsTables(html);
        const awards = mapWikipediaRows(rawRows, sourceUrl);
        processedPages.push(pageTitle);
        strapi.log.info('[Movie Awards] Deterministic Wikipedia parser: ' +
          rawRows.length + ' table rows, ' + awards.length + ' valid awards from ' + pageTitle + '.');
        allAwards.push(...awards);
      } catch (error: any) {
        errors.push((clean(page.title) || 'Wikipedia page') + ': ' + (error?.message || 'parse failed'));
      }
    }

    const unique = new Map<string, AwardRow>();
    for (const award of allAwards) {
      const key = [normalize(award.title), normalize(award.category), award.year,
        award.awardStatus, normalize(award.name)].join('|');
      if (!unique.has(key)) unique.set(key, award);
    }
    const data = [...unique.values()].slice(0, 100);
    const sourceUrl = data[0]?.sourceUrl;
    return {
      status: data.length ? 'success' : 'not_found',
      data,
      pageTitle: processedPages.join(' | '),
      sourceUrl,
      message: data.length ? undefined : (errors.join('; ') || 'The accolades page had no rows with a usable ceremony year, recipient and Won/Nominated result.'),
    };
  } catch (error: any) {
    return { status: 'error', data: [], message: error?.message || 'Wikipedia awards lookup failed.' };
  }
}

/**
 * SerpApi search snippets are discovery evidence, not a reliable structured awards
 * source. Do not turn snippets into CMS records using an LLM. Wikipedia's dedicated
 * accolades table is parsed deterministically above.
 */
export async function fetchSerpAwardsFallback(_movie: {
  title?: string;
  releaseDate?: string;
}): Promise<AwardResult> {
  return {
    status: 'disabled',
    data: [],
    message: 'SerpApi award extraction is disabled until result pages can be parsed and verified directly; no Gemini dependency is used.',
  };
}

// ==========================================
// AI awards: OpenAI first, Gemini backup (same model handling as ai-writer/main.py)
// ==========================================
const MAX_AI_AWARDS = Math.max(1, Number(process.env.MOVIE_AI_MAX_AWARDS || process.env.MOVIE_GEMINI_MAX_AWARDS) || 25);
const DEAD_OPENAI_MODELS = new Set<string>(); // 404 / not allowed for this key
let openAiModelCache: Set<string> | null = null;

/** 'fallback' (default): only when Wikipedia found no rows. 'always': every run. 'off': never. */
export function aiAwardsMode(): 'fallback' | 'always' | 'off' {
  const mode = String(process.env.MOVIE_AWARDS_AI || process.env.MOVIE_AWARDS_GEMINI || 'fallback').trim().toLowerCase();
  return mode === 'always' || mode === 'off' ? mode : 'fallback';
}

function modelVersion(name: string): number {
  const m = name.match(/^gpt-(\d+)(?:\.(\d+))?/);
  return m ? Number(m[1]) * 1000 + Number(m[2] || 0) : 0;
}

async function openAiModels(apiKey: string): Promise<Set<string>> {
  if (openAiModelCache) return openAiModelCache;
  const names = new Set<string>();
  try {
    const response = await fetch('https://api.openai.com/v1/models', {
      headers: { Authorization: 'Bearer ' + apiKey },
      signal: AbortSignal.timeout(20000),
    });
    if (response.ok) {
      const body: any = await response.json();
      for (const m of body?.data || []) if (m?.id) names.add(String(m.id));
    } else {
      strapi.log.warn('[Movie Awards] Could not list OpenAI models: HTTP ' + response.status);
    }
  } catch (error: any) {
    strapi.log.warn('[Movie Awards] Could not list OpenAI models: ' + (error?.message || 'failed'));
  }
  openAiModelCache = names;
  return names;
}

/** OPENAI_MODEL first (if set), then the newest flagship GPTs and newest mini this key can use. */
async function openAiChain(apiKey: string): Promise<string[]> {
  const forced = String(process.env.OPENAI_MODEL || '').trim();
  const cheapest = /^(cheapest|lowest|nano)$/i.test(forced);
  const avail = await openAiModels(apiKey);
  const pick = (re: RegExp) => [...avail].filter((n) => re.test(n)).sort((a, b) => modelVersion(b) - modelVersion(a));
  let chain: string[];
  if (cheapest) {
    chain = avail.size ? [...pick(/^gpt-\d+(\.\d+)?-nano$/).slice(0, 2), ...pick(/^gpt-\d+(\.\d+)?-mini$/).slice(-1)] : ['gpt-5-nano', 'gpt-5-mini'];
  } else {
    chain = forced ? [forced] : [];
    chain.push(...(avail.size ? [...pick(/^gpt-\d+(\.\d+)?$/).slice(0, 2), ...pick(/^gpt-\d+(\.\d+)?-mini$/).slice(0, 1)] : ['gpt-5', 'gpt-5-mini']));
  }
  return [...new Set(chain)].filter((m) => m && !DEAD_OPENAI_MODELS.has(m));
}

async function callOpenAi(apiKey: string, model: string, prompt: string): Promise<string> {
  const reasoning = /^(gpt-5|o\d)/.test(model);
  const payload: Record<string, unknown> = {
    model,
    messages: [{ role: 'user', content: prompt }],
    response_format: { type: 'json_object' },
    max_completion_tokens: 6000,
  };
  if (reasoning) payload.reasoning_effort = String(process.env.OPENAI_REASONING_EFFORT || '').trim() || 'low';
  else payload.temperature = 0.1;
  const response = await fetch('https://api.openai.com/v1/chat/completions', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', Authorization: 'Bearer ' + apiKey },
    signal: AbortSignal.timeout(Number(process.env.OPENAI_AWARDS_TIMEOUT_MS) || 90000),
    body: JSON.stringify(payload),
  });
  if (!response.ok) {
    const text = await response.text();
    if (response.status === 404) DEAD_OPENAI_MODELS.add(model);
    throw new Error('OpenAI HTTP ' + response.status + ': ' + text.slice(0, 300));
  }
  const body: any = await response.json();
  return String(body?.choices?.[0]?.message?.content || '').trim();
}

async function callGeminiText(apiKey: string, model: string, prompt: string): Promise<string> {
  const response = await fetch('https://generativelanguage.googleapis.com/v1beta/models/' + model + ':generateContent', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', 'x-goog-api-key': apiKey },
    signal: AbortSignal.timeout(Number(process.env.GEMINI_AWARDS_TIMEOUT_MS) || 60000),
    body: JSON.stringify({
      contents: [{ role: 'user', parts: [{ text: prompt }] }],
      generationConfig: { temperature: 0.1, responseMimeType: 'application/json' },
    }),
  });
  if (!response.ok) throw new Error('Gemini HTTP ' + response.status + ': ' + (await response.text()).slice(0, 300));
  const body: any = await response.json();
  return (body?.candidates?.[0]?.content?.parts || []).map((p: any) => p?.text || '').join('').trim();
}

function parseAiJson(text: string): any {
  const cleaned = text.replace(/```json/gi, '').replace(/```/g, '').trim();
  try {
    return JSON.parse(cleaned);
  } catch {
    const start = cleaned.search(/[[{]/);
    const end = Math.max(cleaned.lastIndexOf('}'), cleaned.lastIndexOf(']'));
    if (start < 0 || end <= start) throw new Error('AI did not return valid JSON.');
    return JSON.parse(cleaned.slice(start, end + 1));
  }
}

function mapAiAwards(list: any[], movieTitle: string, sourceName: string): AwardRow[] {
  const unique = new Map<string, AwardRow>();
  for (const item of list) {
    const awardTitle = clean(item?.name ?? item?.award ?? item?.title);
    const category = clean(item?.category) || 'Award';
    const year = ceremonyYear(String(item?.year ?? ''));
    const won = item?.won === true || /^(true|won|winner)$/i.test(String(item?.won ?? item?.result ?? ''));
    const recipient = clean(item?.recipient ?? item?.project) || movieTitle;
    if (!awardTitle || !year) continue;
    const awardStatus: AwardRow['awardStatus'] = won ? 'Won' : 'Nominated';
    const row: AwardRow = {
      title: awardTitle.slice(0, 255),
      category: category.slice(0, 255),
      year,
      awardStatus,
      iconType: won ? 'gold' : 'silver',
      name: recipient.slice(0, 255),
      sourceName,
      sourceUrl: '',
    };
    const key = [normalize(row.title), normalize(row.category), year, awardStatus, normalize(row.name)].join('|');
    if (!unique.has(key)) unique.set(key, row);
  }
  return [...unique.values()]
    .sort((a, b) => Number(b.awardStatus === 'Won') - Number(a.awardStatus === 'Won'))
    .slice(0, MAX_AI_AWARDS);
}

/**
 * Asks OpenAI for the movie's awards (Gemini only as a backup), mapped onto the
 * movie-elements.award component. Rows are labelled sourceName "OpenAI" or
 * "Gemini AI" so editors can review them.
 */
export async function fetchAiAwards(movie: {
  title?: string | null;
  releaseDate?: string | null;
  imdbId?: string | null;
  directors?: string[];
  cast?: string[];
  language?: 'English' | 'Hindi';
}): Promise<AwardResult & { model?: string }> {
  const openAiKey = process.env.OPENAI_API_KEY?.trim();
  const geminiKey = process.env.GEMINI_API_KEY?.trim();
  const useGeminiBackup = String(process.env.USE_GEMINI_BACKUP || 'true').toLowerCase() !== 'false';
  if (!openAiKey && !(geminiKey && useGeminiBackup)) {
    return { status: 'not_configured', data: [], message: 'OPENAI_API_KEY is not set.' };
  }
  const title = clean(movie.title);
  if (!title) return { status: 'insufficient_data', data: [], message: 'Movie title is missing.' };

  const releaseYear = clean(movie.releaseDate)?.slice(0, 4) || null;
  const isHindi = movie.language === 'Hindi';
  const identity = [
    'Title: ' + title,
    releaseYear ? 'Release year: ' + releaseYear : '',
    clean(movie.imdbId) ? 'IMDb ID: ' + clean(movie.imdbId) : '',
    movie.directors?.length ? 'Director: ' + movie.directors.slice(0, 3).join(', ') : '',
    movie.cast?.length ? 'Lead cast: ' + movie.cast.slice(0, 6).join(', ') : '',
  ].filter(Boolean).join('\n');

  const prompt = `List the awards and award nominations received by this movie (and its cast/crew for work on this movie).
${identity}

Rules:
- Only include real awards you are confident about for THIS exact movie (not a remake or another film with the same name).
- Include film awards ceremonies such as National Film Awards, Filmfare, IIFA, Screen, Zee Cine, Oscars, BAFTA, Golden Globes and festival awards.
- "year" is the ceremony year (YYYY).
- "recipient" is the person who received it, or the movie title when the movie itself is the recipient.
- "won" is true for a win and false for a nomination.
- If you do not know any awards for this movie, return an empty "awards" array. Do not guess.
- ${isHindi ? 'Write award names, categories and recipients in Hindi (Devanagari script). Keep JSON keys in English.' : 'Write all values in English.'}
- Return at most ${MAX_AI_AWARDS} rows, wins first.

Return ONLY a valid JSON object in exactly this structure:
{
  "awards": [{"name": "Award", "category": "Cat", "year": "YYYY", "recipient": "Person or movie", "won": true}]
}`;

  const attempts: Array<{ provider: 'OpenAI' | 'Gemini AI'; model: string }> = [];
  if (openAiKey) for (const model of await openAiChain(openAiKey)) attempts.push({ provider: 'OpenAI', model });
  if (geminiKey && (useGeminiBackup || !openAiKey)) {
    const geminiModels = (process.env.GEMINI_MODELS || 'gemini-3.8-flash,gemini-3.5-flash')
      .split(',').map((m) => m.trim().replace(/-+$/, '')).filter(Boolean);
    for (const model of geminiModels) attempts.push({ provider: 'Gemini AI', model });
  }

  const errors: string[] = [];
  for (const { provider, model } of attempts) {
    try {
      const text = provider === 'OpenAI'
        ? await callOpenAi(openAiKey as string, model, prompt)
        : await callGeminiText(geminiKey as string, model, prompt);
      if (!text) throw new Error('empty response');
      const parsed = parseAiJson(text);
      const list = Array.isArray(parsed) ? parsed : Array.isArray(parsed?.awards) ? parsed.awards : [];
      const data = mapAiAwards(list, title, provider);
      strapi.log.info('[Movie Awards] ' + provider + ' ' + model + ': ' + list.length + ' rows returned, ' + data.length + ' usable for ' + title + '.');
      return {
        status: data.length ? 'success' : 'not_found',
        data,
        model,
        message: data.length ? provider + ' model: ' + model : provider + ' (' + model + ') returned no usable awards.',
      };
    } catch (error: any) {
      errors.push(model + ': ' + (error?.message || 'failed'));
      strapi.log.warn('[Movie Awards] ' + provider + ' ' + model + ' failed: ' + (error?.message || 'unknown error'));
    }
  }
  return { status: 'error', data: [], message: 'All AI models failed. ' + errors.join(' | ').slice(0, 900) };
}

export default { fetchWikipediaAwardsFallback, fetchSerpAwardsFallback, fetchAiAwards };
