import { useCallback, useEffect, useState } from 'react';
import type { FormEvent } from 'react';
import { Layouts, Page, useFetchClient } from '@strapi/strapi/admin';
import {
  Badge,
  Box,
  Button,
  Checkbox,
  Field,
  Flex,
  Loader,
  SingleSelect,
  SingleSelectOption,
  Table,
  Tbody,
  Td,
  Textarea,
  Th,
  Thead,
  Tr,
  Typography,
} from '@strapi/design-system';

type Draft = {
  documentId: string;
  title: string;
  releaseDate?: string | null;
  language?: string | null;
  tmdb_id?: string | null;
  updatedAt: string;
  publishedAt?: string | null;
};

type Run =
  | { input: string; state: 'waiting' | 'running' }
  | { input: string; state: 'done'; documentId: string; name: string; action: string; source?: string; filled: string[]; notes: string[] }
  | { input: string; state: 'error'; error: string };

// Strapi errors come back as { error: { status, name, message, details } }; our own routes send
// { error: "text" }. Always turn them into text (React cannot render an object).
const errorText = (e: any, fallback: string): string => {
  const err = e?.response?.data?.error;
  if (typeof err === 'string') return err;
  if (err && typeof err === 'object') {
    const first = err.details?.errors?.[0];
    const where = first?.path ? ` (${[].concat(first.path).join('.')}: ${first.message})` : '';
    return `${err.message || err.name || fallback}${where}`;
  }
  return e?.message || fallback;
};

const CONTENT_MANAGER = '/admin/content-manager/collection-types/api::movie.movie';

const MovieWriter = () => {
  const { get, post } = useFetchClient();
  const [inputs, setInputs] = useState('');
  const [language, setLanguage] = useState('en');
  const [instructions, setInstructions] = useState('');
  const [overwrite, setOverwrite] = useState(false);
  const [awards, setAwards] = useState(true);
  const [busy, setBusy] = useState(false);
  const [runs, setRuns] = useState<Run[]>([]);
  const [drafts, setDrafts] = useState<Draft[]>([]);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState('');

  const loadDrafts = useCallback(async () => {
    setLoading(true);
    try {
      const { data } = await get<{ items: Draft[] }>('/movie-writer/drafts');
      setDrafts(data.items || []);
      setLoadError('');
    } catch (e: any) {
      // Show the real reason (status + server message), so a live-server problem can be identified.
      const status = e?.response?.status;
      const hint =
        status === 401 ? ' Your admin login expired: log out and log in again.'
        : status === 404 || status === 405 ? ' This route is missing on the server: rebuild (delete dist, npm run build) and restart Strapi.'
        : status === 403 ? ' The server refused the request (policy or proxy).'
        : '';
      setLoadError(`Could not load the draft list${status ? ` (HTTP ${status})` : ''}: ${errorText(e, 'no response')}.${hint}`);
    } finally {
      setLoading(false);
    }
  }, [get]);

  useEffect(() => {
    loadDrafts();
  }, [loadDrafts]);

  const lines = inputs.split('\n').map((l) => l.trim()).filter((l) => l.length >= 2);

  // One movie at a time: each takes 1–4 minutes and keeps search use low.
  const submit = async (event: FormEvent) => {
    event.preventDefault();
    const list = [...new Set(lines)];
    setBusy(true);
    setRuns(list.map((input) => ({ input, state: 'waiting' })));
    for (let i = 0; i < list.length; i++) {
      setRuns((cur) => cur.map((r, k) => (k === i ? { input: r.input, state: 'running' } : r)));
      try {
        const { data } = await post<any>('/movie-writer/generate', {
          name: list[i],
          language,
          instructions: instructions.trim(),
          overwrite,
          awards,
        });
        setRuns((cur) => cur.map((r, k) => (k === i
          ? { input: r.input, state: 'done', documentId: data.documentId, name: data.year ? `${data.title} (${data.year})` : data.title, action: data.action, source: data.source,
              filled: data.filled || [], notes: data.notes || [] }
          : r)));
      } catch (e: any) {
        const error = errorText(e, 'Generation failed.');
        setRuns((cur) => cur.map((r, k) => (k === i ? { input: r.input, state: 'error', error } : r)));
      }
    }
    setBusy(false);
    loadDrafts();
  };

  return (
    <Page.Main>
      <Page.Title>Movie Automation</Page.Title>
      <Layouts.Header
        title="Movie Automation"
        subtitle="Enter movie titles (add the year for remakes: Don (2006)), IMDb IDs (tt…) or TMDB IDs, one per line. Data comes from TMDB, or Wikidata + Wikipedia when TMDB fails; poster, cast, crew, OTT, box office, awards and description are saved as a draft (an existing movie is updated). Review, then publish."
      />
      <Layouts.Content>
        <Box padding={6} background="neutral0" shadow="filterShadow" hasRadius>
          <form onSubmit={submit}>
            <Flex direction="column" alignItems="stretch" gap={4}>
              <Field.Root name="Movies (one per line)">
                <Field.Label>Movies (one per line)</Field.Label>
                <Textarea
                name="inputs"
                placeholder={'Dhurandhar (2025)\ntt1187043\n20453'}
                value={inputs}
                onChange={(e: any) => setInputs(e.target.value)}/>
              </Field.Root>
              <Field.Root name="lang">
                <Field.Label>Content language (description, FAQs)</Field.Label>
                <SingleSelect value={language} onChange={(value: string | number) => setLanguage(String(value))}>
                <SingleSelectOption value="en">English (en)</SingleSelectOption>
                <SingleSelectOption value="hi">Hindi (hi)</SingleSelectOption>
              </SingleSelect>
              </Field.Root>
              <Field.Root name="Editor notes (optional)">
                <Field.Label>Editor notes (optional)</Field.Label>
                <Textarea
                name="instructions"
                placeholder="e.g. mention the music in detail"
                value={instructions}
                onChange={(e: any) => setInstructions(e.target.value)}/>
              </Field.Root>
              <Checkbox checked={overwrite} onCheckedChange={(v: boolean) => setOverwrite(!!v)}>
                Overwrite existing values (off: only empty fields of an existing movie are filled)
              </Checkbox>
              <Checkbox checked={awards} onCheckedChange={(v: boolean) => setAwards(!!v)}>
                Fetch awards too (Wikipedia + IIFA only; adds about a minute)
              </Checkbox>
              <Flex>
                <Button type="submit" loading={busy} disabled={busy || lines.length === 0}>
                  {lines.length > 1 ? `Research ${lines.length} movies` : 'Research and save draft'}
                </Button>
              </Flex>
            </Flex>
          </form>

          {runs.length > 0 && (
            <Box marginTop={6}>
              {runs.map((r) => (
                <Box key={r.input} paddingTop={3} paddingBottom={3}>
                  <Flex gap={3} alignItems="center">
                    <Typography fontWeight="bold">{r.input}</Typography>
                    {r.state === 'waiting' && <Typography textColor="neutral500">waiting</Typography>}
                    {r.state === 'running' && <Loader small>Researching…</Loader>}
                    {r.state === 'error' && <Typography textColor="danger600">{r.error}</Typography>}
                    {r.state === 'done' && (
                      <>
                        <Badge variant="success">{r.action === 'created' ? 'Draft created' : 'Draft updated'}</Badge>
                        {r.source && <Badge>{r.source}</Badge>}
                        <a href={`${CONTENT_MANAGER}/${r.documentId}`}>
                          <Typography textColor="primary600">Open {r.name}</Typography>
                        </a>
                      </>
                    )}
                  </Flex>
                  {r.state === 'done' && (
                    <Box paddingTop={1}>
                      <Typography variant="pi" textColor="neutral600" tag="p">
                        Filled: {r.filled.join(', ') || 'nothing new'}
                      </Typography>
                      {r.notes.map((note) => (
                        <Typography key={note} variant="pi" textColor="neutral600" tag="p">
                          • {note}
                        </Typography>
                      ))}
                    </Box>
                  )}
                </Box>
              ))}
            </Box>
          )}
        </Box>

        <Box marginTop={6} padding={6} background="neutral0" shadow="filterShadow" hasRadius>
          <Typography variant="beta" tag="h2">
            Recent drafts
          </Typography>
          {loadError && <Typography textColor="danger600">{loadError}</Typography>}
          <Box marginTop={4}>
            {loading ? (
              <Loader small>Loading drafts…</Loader>
            ) : drafts.length === 0 ? (
              <Typography textColor="neutral600">No drafts yet.</Typography>
            ) : (
              <Table colCount={5} rowCount={drafts.length}>
                <Thead>
                  <Tr>
                    <Th><Typography variant="sigma">Title</Typography></Th>
                    <Th><Typography variant="sigma">Language</Typography></Th>
                    <Th><Typography variant="sigma">TMDB ID</Typography></Th>
                    <Th><Typography variant="sigma">Release</Typography></Th>
                    <Th><Typography variant="sigma">Updated</Typography></Th>
                  </Tr>
                </Thead>
                <Tbody>
                  {drafts.map((d) => (
                    <Tr key={d.documentId}>
                      <Td>
                        <a href={`${CONTENT_MANAGER}/${d.documentId}`}>
                          <Typography fontWeight="bold">{d.title}</Typography>
                        </a>
                      </Td>
                      <Td><Typography>{d.language || '—'}</Typography></Td>
                      <Td><Typography>{d.tmdb_id || '—'}</Typography></Td>
                      <Td><Typography>{d.releaseDate || '—'}{d.publishedAt ? '' : ' · draft'}</Typography></Td>
                      <Td><Typography>{(d.updatedAt || '').slice(0, 16).replace('T', ' ')}</Typography></Td>
                    </Tr>
                  ))}
                </Tbody>
              </Table>
            )}
          </Box>
        </Box>
      </Layouts.Content>
    </Page.Main>
  );
};

export default MovieWriter;
