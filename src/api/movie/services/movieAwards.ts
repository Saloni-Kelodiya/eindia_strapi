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

export default { fetchWikipediaAwardsFallback, fetchSerpAwardsFallback };
