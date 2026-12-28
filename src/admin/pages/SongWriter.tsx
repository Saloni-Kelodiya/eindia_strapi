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
  album?: string | null;
  releaseDate?: string | null;
  language?: string | null;
  updatedAt: string;
  publishedAt?: string | null;
};

type Entry = {
  language: 'en' | 'hi';
  documentId?: string;
  title?: string;
  album?: string | null;
  action?: string;
  filled?: string[];
  notes?: string[];
  error?: string;
};

type Run =
  | { input: string; state: 'waiting' | 'running' }
  | { input: string; state: 'done'; source?: string; entries: Entry[] }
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

const CONTENT_MANAGER = '/admin/content-manager/collection-types/api::song.song';

const SongWriter = () => {
  const { get, post } = useFetchClient();
  const [inputs, setInputs] = useState('');
  const [instructions, setInstructions] = useState('');
  const [overwrite, setOverwrite] = useState(false);
  const [busy, setBusy] = useState(false);
  const [runs, setRuns] = useState<Run[]>([]);
  const [drafts, setDrafts] = useState<Draft[]>([]);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState('');

  const loadDrafts = useCallback(async () => {
    setLoading(true);
    try {
      const { data } = await get<{ items: Draft[] }>('/song-writer/drafts');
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

  // One song at a time: keeps search and AI use low.
  const submit = async (event: FormEvent) => {
    event.preventDefault();
    const list = [...new Set(lines)];
    setBusy(true);
    setRuns(list.map((input) => ({ input, state: 'waiting' })));
    for (let i = 0; i < list.length; i++) {
      setRuns((cur) => cur.map((r, k) => (k === i ? { input: r.input, state: 'running' } : r)));
      try {
        const { data } = await post<any>('/song-writer/generate', {
          name: list[i],
          instructions: instructions.trim(),
          overwrite,
        });
        setRuns((cur) => cur.map((r, k) => (k === i
          ? { input: r.input, state: 'done', source: data.source, entries: data.entries || [] }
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
      <Page.Title>Song Automation</Page.Title>
      <Layouts.Header
        title="Song Automation"
        subtitle="Enter song names, one per line. Each song is researched once and saved as two drafts: English (en) and Hindi (hi). Add the film or singer when a title is common (Kesariya - Brahmastra), or paste the YouTube link. Credits come from iTunes, Wikipedia and web pages; singers, composers, album, date, duration, YouTube link, thumbnail and page text are filled (existing songs are updated). Review, then publish both."
      />
      <Layouts.Content>
        <Box padding={6} background="neutral0" shadow="filterShadow" hasRadius>
          <form onSubmit={submit}>
            <Flex direction="column" alignItems="stretch" gap={4}>
              <Field.Root name="Songs (one per line)">
                <Field.Label>Songs (one per line)</Field.Label>
                <Textarea
                name="inputs"
                placeholder={'Kesariya - Brahmastra\nTum Hi Ho - Arijit Singh\nhttps://www.youtube.com/watch?v=…'}
                value={inputs}
                onChange={(e: any) => setInputs(e.target.value)}/>
              </Field.Root>
              <Field.Root name="Editor notes (optional)">
                <Field.Label>Editor notes (optional)</Field.Label>
                <Textarea
                name="instructions"
                placeholder="e.g. mention that it is a wedding song"
                value={instructions}
                onChange={(e: any) => setInstructions(e.target.value)}/>
              </Field.Root>
              <Checkbox checked={overwrite} onCheckedChange={(v: boolean) => setOverwrite(!!v)}>
                Overwrite existing values (off: only empty fields of an existing song are filled)
              </Checkbox>
              <Flex>
                <Button type="submit" loading={busy} disabled={busy || lines.length === 0}>
                  {lines.length > 1 ? `Research ${lines.length} songs` : 'Research and save English + Hindi drafts'}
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
                    {r.state === 'done' && r.source && <Badge>{r.source}</Badge>}
                  </Flex>
                  {r.state === 'done' && r.entries.map((e) => (
                    <Box key={e.language} paddingTop={2} paddingLeft={4}>
                      <Flex gap={3} alignItems="center">
                        <Typography fontWeight="semiBold">{e.language === 'hi' ? 'Hindi' : 'English'}</Typography>
                        {e.error ? (
                          <Typography textColor="danger600">{e.error}</Typography>
                        ) : (
                          <>
                            <Badge variant="success">{e.action === 'created' ? 'Draft created' : 'Draft updated'}</Badge>
                            <a href={`${CONTENT_MANAGER}/${e.documentId}`}>
                              <Typography textColor="primary600">Open {e.album ? `${e.title} (${e.album})` : e.title}</Typography>
                            </a>
                          </>
                        )}
                      </Flex>
                      {!e.error && (
                        <Typography variant="pi" textColor="neutral600" tag="p">
                          Filled: {(e.filled || []).join(', ') || 'nothing new'}
                        </Typography>
                      )}
                      {(e.notes || []).map((note) => (
                        <Typography key={note} variant="pi" textColor="neutral600" tag="p">
                          • {note}
                        </Typography>
                      ))}
                    </Box>
                  ))}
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
                    <Th><Typography variant="sigma">Film / album</Typography></Th>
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
                      <Td><Typography>{d.album || '—'}</Typography></Td>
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

export default SongWriter;
