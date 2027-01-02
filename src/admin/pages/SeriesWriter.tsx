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
  tmdb_id?: string | null;
  imdb_id?: string | null;
  language?: string | null;
  updatedAt: string;
};

type Entry = {
  language: 'en' | 'hi';
  documentId?: string;
  title?: string;
  action?: string;
  filled?: string[];
  notes?: string[];
  error?: string;
};

type Run =
  | { input: string; state: 'waiting' | 'running' }
  | { input: string; state: 'done'; kind: string; source?: string; notes: string[]; entries: Entry[] }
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

const KINDS = [
  { value: 'web-series', label: 'Web series' },
  { value: 'show', label: 'TV shows' },
  { value: 'web-show', label: 'Web shows' },
];
const entryUrl = (kind: string, documentId?: string) =>
  `/admin/content-manager/collection-types/api::${kind}.${kind}/${documentId}`;
const wait = (ms: number) => new Promise((resolve) => setTimeout(resolve, ms));

const SeriesWriter = () => {
  const { get, post } = useFetchClient();
  const [kind, setKind] = useState('web-series');
  const [writeText, setWriteText] = useState(false);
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
      const { data } = await get<{ items: Draft[] }>(`/series-writer/drafts?kind=${kind}`);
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
  }, [get, kind]);

  useEffect(() => {
    loadDrafts();
  }, [loadDrafts]);

  const lines = inputs.split('\n').map((l) => l.trim()).filter((l) => l.length >= 2);

  // The server works in the background; ask until it is finished. A short network problem is not a failure.
  const follow = async (id: string) => {
    for (let problems = 0; ;) {
      await wait(3000);
      try {
        const { data } = await get<any>(`/series-writer/jobs/${id}`);
        problems = 0;
        if (data.state === 'done') return data.result;
        if (data.state === 'error') throw { final: true, message: data.error };
      } catch (e: any) {
        if (e?.final || e?.response?.status === 404 || ++problems > 5) throw e;
      }
    }
  };

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    const list = [...new Set(lines)];
    setBusy(true);
    setRuns(list.map((input) => ({ input, state: 'waiting' })));
    for (let i = 0; i < list.length; i++) {
      setRuns((cur) => cur.map((r, k) => (k === i ? { input: r.input, state: 'running' } : r)));
      try {
        const { data } = await post<any>('/series-writer/generate', {
          kind,
          name: list[i],
          writeText,
          instructions: instructions.trim(),
          overwrite,
        });
        const result = await follow(data.id);
        setRuns((cur) => cur.map((r, k) => (k === i
          ? { input: r.input, state: 'done', kind, source: result.source, notes: result.notes || [], entries: result.entries || [] }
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
      <Page.Title>Series & Shows Automation</Page.Title>
      <Layouts.Header
        title="Series & Shows Automation"
        subtitle="Enter TMDB IDs, IMDb IDs (tt…) or titles, one per line. Each one is researched once and saved as two drafts: English (en) and Hindi (hi). Facts come from TMDB and are compared with TVmaze; the IMDb rating comes from OMDb and awards from Wikipedia. Hindi text that TMDB does not have is translated with OpenAI (small cost). Differences and missing details are listed below each result. Existing entries are updated. Review, then publish both."
      />
      <Layouts.Content>
        <Box padding={6} background="neutral0" shadow="filterShadow" hasRadius>
          <form onSubmit={submit}>
            <Flex direction="column" alignItems="stretch" gap={4}>
              <Field.Root name="kind">
                <Field.Label>Type</Field.Label>
                <SingleSelect value={kind} disabled={busy} onChange={(value: string | number) => setKind(String(value))}>
                  {KINDS.map((k) => <SingleSelectOption key={k.value} value={k.value}>{k.label}</SingleSelectOption>)}
                </SingleSelect>
              </Field.Root>
              <Field.Root name="TMDB ID, IMDb ID or title (one per line)">
                <Field.Label>TMDB ID, IMDb ID or title (one per line)</Field.Label>
                <Textarea
                name="inputs"
                placeholder={'1399\ntt6473300\nPanchayat (2020)'}
                value={inputs}
                onChange={(e: any) => setInputs(e.target.value)}/>
              </Field.Root>
              <Field.Root name="Editor notes (optional)">
                <Field.Label>Editor notes (optional)</Field.Label>
                <Textarea
                name="instructions"
                placeholder="used only when AI writes the description"
                value={instructions}
                onChange={(e: any) => setInstructions(e.target.value)}/>
              </Field.Root>
              <Checkbox checked={overwrite} onCheckedChange={(v: boolean) => setOverwrite(!!v)}>
                Overwrite existing values (off: only empty fields of an existing entry are filled)
              </Checkbox>
              <Checkbox checked={writeText} onCheckedChange={(v: boolean) => setWriteText(!!v)}>
                Write a longer description with AI (OpenAI, small cost; off: the TMDB description is used)
              </Checkbox>
              <Flex>
                <Button type="submit" loading={busy} disabled={busy || lines.length === 0}>
                  {lines.length > 1 ? `Research ${lines.length} titles (English + Hindi)` : 'Research and save English + Hindi drafts'}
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
                  {r.state === 'done' && r.notes.map((note) => (
                    <Typography key={note} variant="pi" textColor="neutral600" tag="p">
                      • {note}
                    </Typography>
                  ))}
                  {r.state === 'done' && r.entries.map((e) => (
                    <Box key={e.language} paddingTop={2} paddingLeft={4}>
                      <Flex gap={3} alignItems="center">
                        <Typography fontWeight="semiBold">{e.language === 'hi' ? 'Hindi' : 'English'}</Typography>
                        {e.error ? (
                          <Typography textColor="danger600">{e.error}</Typography>
                        ) : (
                          <>
                            <Badge variant="success">{e.action === 'created' ? 'Draft created' : 'Draft updated'}</Badge>
                            <a href={entryUrl(r.kind, e.documentId)}>
                              <Typography textColor="primary600">Open {e.title}</Typography>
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
                    <Th><Typography variant="sigma">TMDB ID</Typography></Th>
                    <Th><Typography variant="sigma">IMDb ID</Typography></Th>
                    <Th><Typography variant="sigma">Updated</Typography></Th>
                  </Tr>
                </Thead>
                <Tbody>
                  {drafts.map((d) => (
                    <Tr key={d.documentId}>
                      <Td>
                        <a href={entryUrl(kind, d.documentId)}>
                          <Typography fontWeight="bold">{d.title}</Typography>
                        </a>
                      </Td>
                      <Td><Typography>{d.language || '—'}</Typography></Td>
                      <Td><Typography>{d.tmdb_id || '—'}</Typography></Td>
                      <Td><Typography>{d.imdb_id || '—'}</Typography></Td>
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

export default SeriesWriter;
