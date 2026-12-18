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
  TextInput,
  Th,
  Thead,
  Tr,
  Typography,
} from '@strapi/design-system';

type MovieRow = {
  documentId: string;
  title: string;
  releaseDate?: string | null;
  awards: number;
  won: number;
  onlySummary: boolean;
};

type RowResult =
  | { state: 'running' }
  | { state: 'done'; added: number; won: number; total: number; saved: boolean; notes: string[] }
  | { state: 'error'; error: string };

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

const MovieAwards = () => {
  const { get, post } = useFetchClient();
  const [search, setSearch] = useState('');
  const [missing, setMissing] = useState(false);
  const [movies, setMovies] = useState<MovieRow[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [selected, setSelected] = useState<string[]>([]);
  const [results, setResults] = useState<Record<string, RowResult>>({});
  const [running, setRunning] = useState(false);
  const [newTitle, setNewTitle] = useState('');
  const [newDate, setNewDate] = useState('');
  const [addMsg, setAddMsg] = useState<{ kind: 'ok' | 'error'; text: string } | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    setError('');
    try {
      const params = new URLSearchParams({ search: search.trim(), missing: missing ? '1' : '0' });
      const { data } = await get<{ items: MovieRow[] }>(`/movie-awards/movies?${params}`);
      setMovies(data.items || []);
      setSelected([]);
    } catch {
      setError('Could not load movies.');
    } finally {
      setLoading(false);
    }
  }, [get, search, missing]);

  useEffect(() => {
    load();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [missing]);

  const onSearch = (e: FormEvent) => {
    e.preventDefault();
    load();
  };

  const toggle = (id: string) =>
    setSelected((cur) => (cur.includes(id) ? cur.filter((x) => x !== id) : [...cur, id]));

  const generateOne = async (id: string) => {
    setResults((r) => ({ ...r, [id]: { state: 'running' } }));
    try {
      const { data } = await post<any>('/movie-awards/generate', { documentId: id });
      setResults((r) => ({
        ...r,
        [id]: { state: 'done', added: data.added, won: data.counts?.won ?? 0, total: data.counts?.total ?? 0, saved: data.saved, notes: data.notes || [] },
      }));
      setMovies((cur) =>
        cur.map((m) => (m.documentId === id ? { ...m, awards: data.counts?.total ?? m.awards, won: data.counts?.won ?? m.won, onlySummary: false } : m)),
      );
    } catch (e: any) {
      setResults((r) => ({ ...r, [id]: { state: 'error', error: errorText(e, 'Failed') } }));
    }
  };

  // One movie again (new sources since last time, or the first run missed some): existing rows are kept,
  // only awards not already on the Movie are added.
  const researchOne = async (id: string) => {
    setRunning(true);
    await generateOne(id);
    setRunning(false);
  };

  // Movie not in Strapi: create a draft (or reuse the existing one), show it in the list, find its awards.
  const addAndRun = async (e: FormEvent) => {
    e.preventDefault();
    setAddMsg(null);
    setRunning(true);
    try {
      const { data } = await post<{ documentId: string; title: string; releaseDate: string; created: boolean }>(
        '/movie-awards/create',
        { title: newTitle.trim(), releaseDate: newDate },
      );
      setAddMsg({
        kind: 'ok',
        text: data.created
          ? `Draft Movie "${data.title}" created. Finding its awards… Add the poster and other details in Content Manager.`
          : `"${data.title}" is already in Strapi. Finding its awards…`,
      });
      setMovies((cur) => [
        { documentId: data.documentId, title: data.title, releaseDate: data.releaseDate, awards: 0, won: 0, onlySummary: false },
        ...cur.filter((m) => m.documentId !== data.documentId),
      ]);
      setNewTitle('');
      setNewDate('');
      await generateOne(data.documentId);
    } catch (err: any) {
      setAddMsg({ kind: 'error', text: errorText(err, 'Could not add the movie.') });
    } finally {
      setRunning(false);
    }
  };

  // One movie at a time: each takes 30 s – 2 min, and keeps the writer's search use low.
  const runSelected = async () => {
    setRunning(true);
    for (const id of selected) {
      await generateOne(id);
    }
    setRunning(false);
  };

  const allSelected = movies.length > 0 && selected.length === movies.length;

  return (
    <Page.Main>
      <Page.Title>Movie Awards</Page.Title>
      <Layouts.Header
        title="Movie Awards"
        subtitle="Awards come only from the film's Wikipedia awards list and the official IIFA winners pages, and only for that film. Each run rebuilds the Movie's award list in its draft (old rows are replaced). Review, then publish."
      />
      <Layouts.Content>
        <Box padding={6} background="neutral0" shadow="filterShadow" hasRadius>
          <form onSubmit={onSearch}>
            <Flex gap={4} alignItems="flex-end" wrap="wrap">
              <Box style={{ minWidth: 280 }}>
                <Field.Root>
                  <Field.Label>Search movies</Field.Label>
                  <TextInput
                  name="search"
                  placeholder="e.g. Pathaan"
                  value={search}
                  onChange={(e: any) => setSearch(e.target.value)}
                  />
                </Field.Root>
              </Box>
              <Button type="submit" variant="secondary">Search</Button>
              <Checkbox checked={missing} onCheckedChange={(v: boolean) => setMissing(!!v)}>
                Only movies without awards
              </Checkbox>
            </Flex>
          </form>
        </Box>

        <Box marginTop={6} padding={6} background="neutral0" shadow="filterShadow" hasRadius>
          <Typography variant="beta" tag="h2">Movie not in the list?</Typography>
          <Typography variant="pi" textColor="neutral600" tag="p">
            Type the title and release date. A draft Movie is created (if it does not exist yet) and its awards are found.
          </Typography>
          <form onSubmit={addAndRun}>
            <Flex gap={4} alignItems="flex-end" wrap="wrap" marginTop={4}>
              <Box style={{ minWidth: 280 }}>
                <Field.Root>
                  <Field.Label>Movie title</Field.Label>
                  <TextInput
                  name="newTitle"
                  placeholder="e.g. Pathaan"
                  value={newTitle}
                  onChange={(e: any) => setNewTitle(e.target.value)}
                  />
                </Field.Root>
              </Box>
              <Box>
                <Field.Root>
                  <Field.Label>Release date</Field.Label>
                  <TextInput
                  name="newDate"
                  type="date"
                  value={newDate}
                  onChange={(e: any) => setNewDate(e.target.value)}
                  />
                </Field.Root>
              </Box>
              <Button type="submit" loading={running} disabled={running || newTitle.trim().length < 2 || !newDate}>
                Add movie and find awards
              </Button>
            </Flex>
          </form>
          {addMsg && (
            <Box marginTop={3}>
              <Typography variant="omega" textColor={addMsg.kind === 'error' ? 'danger600' : 'success600'}>
                {addMsg.text}
              </Typography>
            </Box>
          )}
        </Box>

        <Box marginTop={6} padding={6} background="neutral0" shadow="filterShadow" hasRadius>
          <Flex justifyContent="space-between" alignItems="center">
            <Typography variant="beta" tag="h2">Movies</Typography>
            <Button onClick={runSelected} loading={running} disabled={running || selected.length === 0}>
              Find awards for {selected.length || ''} selected
            </Button>
          </Flex>
          {error && <Typography textColor="danger600">{error}</Typography>}
          <Box marginTop={4}>
            {loading ? (
              <Loader small>Loading movies…</Loader>
            ) : movies.length === 0 ? (
              <Typography textColor="neutral600">No movies match.</Typography>
            ) : (
              <Table colCount={6} rowCount={movies.length}>
                <Thead>
                  <Tr>
                    <Th>
                      <Checkbox
                        aria-label="Select all"
                        checked={allSelected}
                        onCheckedChange={() => setSelected(allSelected ? [] : movies.map((m) => m.documentId))}
                      />
                    </Th>
                    <Th><Typography variant="sigma">Movie</Typography></Th>
                    <Th><Typography variant="sigma">Release</Typography></Th>
                    <Th><Typography variant="sigma">Awards now</Typography></Th>
                    <Th><Typography variant="sigma">Action</Typography></Th>
                    <Th><Typography variant="sigma">Result</Typography></Th>
                  </Tr>
                </Thead>
                <Tbody>
                  {movies.map((m) => {
                    const r = results[m.documentId];
                    return (
                      <Tr key={m.documentId}>
                        <Td>
                          <Checkbox
                            aria-label={`Select ${m.title}`}
                            checked={selected.includes(m.documentId)}
                            onCheckedChange={() => toggle(m.documentId)}
                            disabled={running}
                          />
                        </Td>
                        <Td>
                          <a href={`${CONTENT_MANAGER}/${m.documentId}`}>
                            <Typography fontWeight="bold">{m.title}</Typography>
                          </a>
                        </Td>
                        <Td><Typography>{(m.releaseDate || '—').slice(0, 10)}</Typography></Td>
                        <Td>
                          <Typography>
                            {m.awards} ({m.won} won){m.onlySummary ? ' · OMDb summary only' : ''}
                          </Typography>
                        </Td>
                        <Td>
                          <Button
                            size="S"
                            variant={m.awards > 0 ? 'secondary' : 'default'}
                            onClick={() => researchOne(m.documentId)}
                            disabled={running}
                            loading={r?.state === 'running'}
                          >
                            {m.awards > 0 ? 'Research again' : 'Find awards'}
                          </Button>
                        </Td>
                        <Td>
                          {!r ? (
                            <Typography textColor="neutral500">—</Typography>
                          ) : r.state === 'running' ? (
                            <Loader small>Searching…</Loader>
                          ) : r.state === 'error' ? (
                            <Typography textColor="danger600">{r.error}</Typography>
                          ) : (
                            <Box>
                              <Badge variant={r.added > 0 ? 'success' : 'secondary'}>
                                {r.saved ? `+${r.added} added · ${r.won}/${r.total} won · draft saved` : 'Nothing new found'}
                              </Badge>
                              {r.notes.slice(0, 3).map((n) => (
                                <Typography key={n} variant="pi" textColor="neutral600" tag="p">• {n}</Typography>
                              ))}
                            </Box>
                          )}
                        </Td>
                      </Tr>
                    );
                  })}
                </Tbody>
              </Table>
            )}
          </Box>
        </Box>
      </Layouts.Content>
    </Page.Main>
  );
};

export default MovieAwards;
