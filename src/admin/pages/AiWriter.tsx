import { useCallback, useEffect, useState } from 'react';
import { Route, Routes, useNavigate } from 'react-router-dom';
import { Layouts, Page, useFetchClient, useNotification } from '@strapi/strapi/admin';
import {
  Badge,
  Checkbox,
  Box,
  Button,
  Combobox,
  ComboboxOption,
  EmptyStateLayout,
  Field,
  Flex,
  Grid,
  IconButton,
  Loader,
  Modal,
  NumberInput,
  SingleSelect,
  SingleSelectOption,
  Table,
  Tbody,
  Td,
  TextButton,
  TextInput,
  Textarea,
  Th,
  Thead,
  Tr,
  Typography,
} from '@strapi/design-system';
import { ArrowClockwise, Pencil, Play, Sparkle, Trash } from '@strapi/icons';
import ArticleEditor from './ArticleEditor';

// Google (SerpAPI) location names; koi city bhi type kar sakte ho, e.g. "Mumbai, Maharashtra, India"
const COUNTRIES = [
  'United States', 'India', 'United Kingdom', 'Canada', 'Australia', 'New Zealand', 'Ireland',
  'Singapore', 'United Arab Emirates', 'Saudi Arabia', 'Qatar', 'Kuwait', 'South Africa',
  'Nigeria', 'Kenya', 'Pakistan', 'Bangladesh', 'Sri Lanka', 'Nepal', 'Malaysia',
  'Philippines', 'Indonesia', 'Thailand', 'Japan', 'South Korea', 'Hong Kong', 'Germany',
  'France', 'Spain', 'Italy', 'Netherlands', 'Sweden', 'Switzerland', 'Brazil', 'Mexico',
  'Argentina',
];

type Author = { documentId: string; name: string };
type AiArticle = {
  documentId: string;
  h1: string;
  generation_status: 'generating' | 'ready' | 'failed';
  generation_error?: string | null;
  editor_notes?: string | null;
  generation_input?: { keyword?: string; word_count?: number; content_type?: string } | null;
  author?: { name: string } | null;
  published: boolean;
  articleDocumentId?: string | null;
  language?: 'en' | 'hi' | null;
  pair_document_id?: string | null;
  updatedAt: string;
};

// Strapi-style pop-up with a text box (Rewrite feedback / image idea) - replaces window.prompt
type PromptDialogProps = {
  open: boolean;
  title: string;
  description: React.ReactNode;
  label: string;
  placeholder: string;
  hint?: string;
  confirmLabel: string;
  busy: boolean;
  onConfirm: (text: string) => void;
  onClose: () => void;
};

const PromptDialog = ({ open, title, description, label, placeholder, hint, confirmLabel, busy, onConfirm, onClose }: PromptDialogProps) => {
  const [text, setText] = useState('');
  useEffect(() => {
    if (open) setText('');
  }, [open]);
  return (
    <Modal.Root open={open} onOpenChange={(isOpen: boolean) => !isOpen && !busy && onClose()}>
      <Modal.Content>
        <Modal.Header>
          <Modal.Title>{title}</Modal.Title>
        </Modal.Header>
        <Modal.Body>
          <Flex direction="column" alignItems="stretch" gap={4}>
            <Typography textColor="neutral600">{description}</Typography>
            <Field.Root name="prompt-dialog-text" hint={hint}>
              <Field.Label>{label}</Field.Label>
              <Textarea
                autoFocus
                placeholder={placeholder}
                value={text}
                onChange={(e: React.ChangeEvent<HTMLTextAreaElement>) => setText(e.target.value)}
                onKeyDown={(e: React.KeyboardEvent) => {
                  if (e.key === 'Enter' && (e.metaKey || e.ctrlKey) && !busy) onConfirm(text.trim());
                }}
              />
              {hint && <Field.Hint />}
            </Field.Root>
          </Flex>
        </Modal.Body>
        <Modal.Footer>
          <Button variant="tertiary" onClick={onClose} disabled={busy}>
            Cancel
          </Button>
          <Button onClick={() => onConfirm(text.trim())} loading={busy}>
            {confirmLabel}
          </Button>
        </Modal.Footer>
      </Modal.Content>
    </Modal.Root>
  );
};

const ARTICLE_EDIT_URL = (articleId: string) => `/content-manager/collection-types/api::article.article/${articleId}`;

// Default length per content type (editable in the form)
const WORD_RANGE: Record<string, [number, number]> = { article: [900, 1200], news: [600, 1000] };

const EMPTY_FORM = {
  keyword: '',
  location: 'India',
  language: 'English',
  content_type: 'article' as 'article' | 'news',
  word_min: WORD_RANGE.article[0] as number | undefined,
  word_max: WORD_RANGE.article[1] as number | undefined,
  h1: '',
  author: '',
  secondary_keywords: '',
  page_type: 'blog post',
  format: 'SEO article',
  instructions: '',
  // also write the other language's version (English <-> Hindi) from the same research
  pair: true,
};

const StatusBadge = ({ article }: { article: AiArticle }) => {
  if (article.generation_status === 'generating') return <Badge variant="secondary">Generating…</Badge>;
  if (article.generation_status === 'failed') return <Badge variant="danger">Failed</Badge>;
  if (article.published) return <Badge variant="success">Published</Badge>;
  return <Badge variant="warning">Draft in Articles</Badge>;
};

const Generator = () => {
  const { get, post, del } = useFetchClient();
  const { toggleNotification } = useNotification();
  const navigate = useNavigate();

  const [form, setForm] = useState(EMPTY_FORM);
  const [authors, setAuthors] = useState<Author[]>([]);
  const [articles, setArticles] = useState<AiArticle[]>([]);
  const [submitting, setSubmitting] = useState(false);
  const [imageBusy, setImageBusy] = useState<string | null>(null);
  const [dialog, setDialog] = useState<null | { kind: 'rewrite' | 'image'; article: AiArticle }>(null);
  const [dialogBusy, setDialogBusy] = useState(false);

  const set = (key: keyof typeof EMPTY_FORM) => (value: any) =>
    setForm((prev) => ({ ...prev, [key]: value }));

  const loadArticles = useCallback(async () => {
    const { data } = await get<AiArticle[]>('/ai-writer/articles');
    setArticles(data);
  }, [get]);

  useEffect(() => {
    get<Author[]>('/ai-writer/authors').then(({ data }) => setAuthors(data));
    loadArticles();
  }, [get, loadArticles]);

  // Jab tak koi article generate ho raha hai, har 5 second me status refresh karo
  const anyGenerating = articles.some((a) => a.generation_status === 'generating');
  useEffect(() => {
    if (!anyGenerating) return;
    const timer = setInterval(loadArticles, 5000);
    return () => clearInterval(timer);
  }, [anyGenerating, loadArticles]);

  const generate = async (event: React.FormEvent) => {
    event.preventDefault();
    if (!form.keyword.trim()) {
      toggleNotification({ type: 'warning', message: 'Target keyword is required' });
      return;
    }
    const min = Math.round(form.word_min || WORD_RANGE[form.content_type][0]);
    const max = Math.round(form.word_max || WORD_RANGE[form.content_type][1]);
    if (min < 300 || max > 6000 || min > max) {
      toggleNotification({ type: 'warning', message: 'Words: minimum 300, maximum 6000, and min must not be more than max' });
      return;
    }
    setSubmitting(true);
    try {
      await post('/ai-writer/generate', {
        ...form,
        word_min: min,
        word_max: max,
        word_count: Math.round((min + max) / 2),
        page_type: form.content_type === 'news' ? 'news article' : 'feature article',
        format: form.content_type === 'news' ? 'news report' : 'SEO article',
        author: form.author || null,
      });
      toggleNotification({
        type: 'success',
        message: 'Research started. The article will appear on the right in a few minutes.',
      });
      setForm((prev) => ({ ...prev, keyword: '', h1: '', secondary_keywords: '', instructions: '' }));
      await loadArticles();
    } catch (error: any) {
      console.error('[ai-writer] generate failed', error);
      toggleNotification({
        type: 'danger',
        message: `Could not start generation: ${
          error?.response?.data?.error?.message || error?.message || 'unknown error'
        }`,
      });
    } finally {
      setSubmitting(false);
    }
  };

  const retry = async (documentId: string) => {
    await post(`/ai-writer/articles/${documentId}/retry`, {});
    await loadArticles();
  };

  // Content pasand nahi aaya: dobara research + likho, feedback pop-up ke saath
  const rewrite = (article: AiArticle) => setDialog({ kind: 'rewrite', article });

  const submitRewrite = async (article: AiArticle, feedback: string) => {
    setDialogBusy(true);
    try {
      await post(`/ai-writer/articles/${article.documentId}/retry`, { feedback });
      toggleNotification({ type: 'success', message: 'Rewriting… the article will be ready in a few minutes' });
      setDialog(null);
    } catch (error: any) {
      toggleNotification({
        type: 'danger',
        message: error?.response?.data?.error?.message || error?.message || 'Could not start the rewrite',
      });
    } finally {
      setDialogBusy(false);
    }
    await loadArticles();
  };

  const errorText = (error: any) => error?.response?.data?.error?.message || error?.message || 'Something went wrong';

  // "Edit & publish": seedha Content Manager -> Article (draft) me kholo
  const openInArticles = async (article: AiArticle) => {
    try {
      const { data } = await post<{ articleDocumentId: string; warnings?: string[] }>(
        `/ai-writer/articles/${article.documentId}/open`,
        {}
      );
      if (data.warnings?.length) toggleNotification({ type: 'warning', message: data.warnings.join(' · ') });
      navigate(ARTICLE_EDIT_URL(data.articleDocumentId));
    } catch (error) {
      toggleNotification({ type: 'danger', message: errorText(error) });
    }
  };

  // OpenAI featured image (JPG 16:9) -> Article ki hero_image
  const makeImage = (article: AiArticle) => setDialog({ kind: 'image', article });

  const submitImage = async (article: AiArticle, idea: string) => {
    setDialog(null);
    setImageBusy(article.documentId);
    try {
      await post(`/ai-writer/articles/${article.documentId}/featured-image`, { idea });
      toggleNotification({ type: 'success', message: 'Featured image added to the Article' });
    } catch (error) {
      toggleNotification({ type: 'danger', message: `Image generation failed: ${errorText(error)}` });
    } finally {
      setImageBusy(null);
    }
  };

  const remove = async (article: AiArticle) => {
    const note = article.published
      ? 'The published Article stays live; only the AI record is removed.'
      : 'Its draft in Articles is deleted too.';
    if (!window.confirm(`Delete "${article.h1}"? ${note} This cannot be undone.`)) return;
    try {
      await del(`/ai-writer/articles/${article.documentId}`);
    } catch (error) {
      toggleNotification({ type: 'danger', message: errorText(error) });
    }
    await loadArticles();
  };

  return (
    <Page.Main>
      <Page.Title>AI Writer</Page.Title>
      <Layouts.Header
        title="AI Writer"
        subtitle="Enter a keyword: the top 10 Google results are researched and a sourced article is drafted for you to edit and publish."
      />
      <Layouts.Content>
        <Grid.Root gap={6}>
          <Grid.Item col={5} s={12} direction="column" alignItems="stretch">
            <Box background="neutral0" hasRadius shadow="tableShadow" padding={6}>
              <form onSubmit={generate}>
                <Flex direction="column" alignItems="stretch" gap={5}>
                  <Typography variant="delta" tag="h2">
                    Generate article
                  </Typography>

                  <Field.Root name="keyword" required>
                    <Field.Label>Target keyword</Field.Label>
                    <TextInput
                      placeholder="Enter keyword"
                      value={form.keyword}
                      onChange={(e: React.ChangeEvent<HTMLInputElement>) => set('keyword')(e.target.value)}
                    />
                  </Field.Root>

                  <Grid.Root gap={4}>
                    <Grid.Item col={6} direction="column" alignItems="stretch">
                      <Field.Root name="location">
                        <Field.Label>Location</Field.Label>
                        <Combobox
                          value={COUNTRIES.includes(form.location) ? form.location : undefined}
                          textValue={form.location}
                          onChange={(value?: string) => set('location')(value ?? '')}
                          onTextValueChange={(text?: string) => set('location')(text ?? '')}
                          onClear={() => set('location')('')}
                          allowCustomValue
                          placeholder="Select or type a country"
                        >
                          {COUNTRIES.map((country) => (
                            <ComboboxOption key={country} value={country}>
                              {country}
                            </ComboboxOption>
                          ))}
                        </Combobox>
                      </Field.Root>
                    </Grid.Item>
                    <Grid.Item col={6} direction="column" alignItems="stretch">
                      <Field.Root name="language">
                        <Field.Label>Language</Field.Label>
                        <TextInput
                          value={form.language}
                          onChange={(e: React.ChangeEvent<HTMLInputElement>) => set('language')(e.target.value)}
                        />
                      </Field.Root>
                    </Grid.Item>
                    <Grid.Item col={12} direction="column" alignItems="stretch">
                      <Checkbox
                        checked={form.pair}
                        onCheckedChange={(v: boolean) => setForm((prev) => ({ ...prev, pair: !!v }))}
                      >
                        {/^(hi|hindi)$/i.test(form.language.trim()) ||
                        (form.pair && /[\u0900-\u097F]/.test(`${form.keyword} ${form.h1}`))
                          ? 'Also write the English version (same research, own title, slug and keywords) - Hindi keyword: the main article is Hindi'
                          : 'Also write the Hindi version (same research, own title, slug and keywords)'}
                      </Checkbox>
                    </Grid.Item>
                    <Grid.Item col={6} direction="column" alignItems="stretch">
                      <Field.Root
                        name="content_type"
                        hint={form.content_type === 'news' ? 'Latest-update news report' : 'Explanatory feature / list article'}
                      >
                        <Field.Label>Content type</Field.Label>
                        <SingleSelect
                          value={form.content_type}
                          onChange={(value: string | number) => {
                            const type = value === 'news' ? 'news' : 'article';
                            // switching type loads that type's default length (still editable)
                            setForm((prev) => ({
                              ...prev,
                              content_type: type,
                              word_min: WORD_RANGE[type][0],
                              word_max: WORD_RANGE[type][1],
                            }));
                          }}
                        >
                          <SingleSelectOption value="article">Article</SingleSelectOption>
                          <SingleSelectOption value="news">News</SingleSelectOption>
                        </SingleSelect>
                        <Field.Hint />
                      </Field.Root>
                    </Grid.Item>
                    <Grid.Item col={3} direction="column" alignItems="stretch">
                      <Field.Root name="word_min" hint="Min words">
                        <Field.Label>Words from</Field.Label>
                        <NumberInput value={form.word_min} onValueChange={set('word_min')} step={50} />
                        <Field.Hint />
                      </Field.Root>
                    </Grid.Item>
                    <Grid.Item col={3} direction="column" alignItems="stretch">
                      <Field.Root name="word_max" hint="Max words">
                        <Field.Label>to</Field.Label>
                        <NumberInput value={form.word_max} onValueChange={set('word_max')} step={50} />
                        <Field.Hint />
                      </Field.Root>
                    </Grid.Item>
                  </Grid.Root>

                  <Field.Root name="h1" hint="Optional. Leave empty and the AI picks one.">
                    <Field.Label>Recommended H1</Field.Label>
                    <TextInput
                      placeholder="Optional"
                      value={form.h1}
                      onChange={(e: React.ChangeEvent<HTMLInputElement>) => set('h1')(e.target.value)}
                    />
                    <Field.Hint />
                  </Field.Root>

                  <Field.Root name="author">
                    <Field.Label>Author</Field.Label>
                    <SingleSelect
                      placeholder="Select an author"
                      value={form.author}
                      onChange={set('author')}
                      onClear={() => set('author')('')}
                    >
                      {authors.map((author) => (
                        <SingleSelectOption key={author.documentId} value={author.documentId}>
                          {author.name}
                        </SingleSelectOption>
                      ))}
                    </SingleSelect>
                  </Field.Root>

                  <Field.Root
                    name="secondary_keywords"
                    hint="Mention these naturally in context where they fit. Do not force exact-match repetition."
                  >
                    <Field.Label>Secondary keywords</Field.Label>
                    <Textarea
                      placeholder="One per line or comma-separated"
                      value={form.secondary_keywords}
                      onChange={(e: React.ChangeEvent<HTMLTextAreaElement>) =>
                        set('secondary_keywords')(e.target.value)
                      }
                    />
                    <Field.Hint />
                  </Field.Root>

                  <Field.Root
                    name="instructions"
                    hint="Optional. Extra guidance for this article, e.g. 'Focus on OTT release details' or 'Include India net and worldwide gross'."
                  >
                    <Field.Label>Additional instructions</Field.Label>
                    <Textarea
                      placeholder="Anything specific the AI should cover or avoid"
                      value={form.instructions}
                      onChange={(e: React.ChangeEvent<HTMLTextAreaElement>) =>
                        set('instructions')(e.target.value)
                      }
                    />
                    <Field.Hint />
                  </Field.Root>

                  <Grid.Root gap={4}>
                    <Grid.Item col={6} direction="column" alignItems="stretch">
                      <Field.Root name="page_type">
                        <Field.Label>Page type</Field.Label>
                        <TextInput
                          value={form.page_type}
                          onChange={(e: React.ChangeEvent<HTMLInputElement>) => set('page_type')(e.target.value)}
                        />
                      </Field.Root>
                    </Grid.Item>
                    <Grid.Item col={6} direction="column" alignItems="stretch">
                      <Field.Root name="format">
                        <Field.Label>Format</Field.Label>
                        <TextInput
                          value={form.format}
                          onChange={(e: React.ChangeEvent<HTMLInputElement>) => set('format')(e.target.value)}
                        />
                      </Field.Root>
                    </Grid.Item>
                  </Grid.Root>

                  <Button type="submit" size="L" fullWidth startIcon={<Play />} loading={submitting}>
                    Generate article
                  </Button>
                </Flex>
              </form>
            </Box>
          </Grid.Item>

          <Grid.Item col={7} s={12} direction="column" alignItems="stretch">
            <Box background="neutral0" hasRadius shadow="tableShadow" padding={6}>
              <Flex direction="column" alignItems="stretch" gap={4}>
                <Flex justifyContent="space-between">
                  <Typography variant="delta" tag="h2">
                    AI articles
                  </Typography>
                  <TextButton startIcon={<ArrowClockwise />} onClick={loadArticles}>
                    Refresh
                  </TextButton>
                </Flex>

                {articles.length === 0 ? (
                  <EmptyStateLayout content="Generated articles show up here. Open one to edit and publish it." />
                ) : (
                  <Table colCount={3} rowCount={articles.length + 1}>
                    <Thead>
                      <Tr>
                        <Th>
                          <Typography variant="sigma">Article</Typography>
                        </Th>
                        <Th>
                          <Typography variant="sigma">Status</Typography>
                        </Th>
                        <Th>
                          <Typography variant="sigma">Action</Typography>
                        </Th>
                      </Tr>
                    </Thead>
                    <Tbody>
                      {articles.map((article) => (
                        <Tr key={article.documentId}>
                          <Td style={{ whiteSpace: 'normal', maxWidth: 360 }}>
                            <Flex direction="column" alignItems="flex-start" gap={1}>
                              <Flex gap={2} alignItems="center">
                                <Badge>{article.language === 'hi' ? 'HI' : 'EN'}</Badge>
                                <Typography fontWeight="semiBold">{article.h1}</Typography>
                              </Flex>
                              {article.pair_document_id && (
                                <Typography variant="pi" textColor="neutral600">
                                  Linked {article.language === 'hi' ? 'English' : 'Hindi'} version in this list (alt_version)
                                </Typography>
                              )}
                              <Typography variant="pi" textColor="neutral600">
                                {article.generation_input?.keyword}
                                {article.author?.name ? ` · ${article.author.name}` : ''}
                                {` · ${new Date(article.updatedAt).toLocaleString()}`}
                              </Typography>
                              {article.generation_error && (
                                <Typography variant="pi" textColor="danger600">
                                  {article.generation_error}
                                </Typography>
                              )}
                            </Flex>
                          </Td>
                          <Td>
                            <StatusBadge article={article} />
                          </Td>
                          <Td>
                            <Flex gap={2}>
                              {article.generation_status === 'failed' ? (
                                <Button
                                  variant="secondary"
                                  size="S"
                                  startIcon={<ArrowClockwise />}
                                  onClick={() => retry(article.documentId)}
                                >
                                  Retry
                                </Button>
                              ) : (
                                <Button
                                  variant="tertiary"
                                  size="S"
                                  startIcon={<Pencil />}
                                  disabled={article.generation_status === 'generating'}
                                  onClick={() => openInArticles(article)}
                                >
                                  Edit &amp; publish
                                </Button>
                              )}
                              {article.generation_status === 'ready' && (
                                <IconButton
                                  label="AI featured image"
                                  variant="ghost"
                                  disabled={imageBusy !== null}
                                  onClick={() => makeImage(article)}
                                >
                                  {imageBusy === article.documentId ? <Loader small /> : <Sparkle />}
                                </IconButton>
                              )}
                              {article.generation_status === 'ready' && (
                                <Button
                                  variant="secondary"
                                  size="S"
                                  startIcon={<ArrowClockwise />}
                                  onClick={() => rewrite(article)}
                                >
                                  Rewrite
                                </Button>
                              )}
                              <IconButton
                                label="Delete"
                                variant="ghost"
                                disabled={article.generation_status === 'generating'}
                                onClick={() => remove(article)}
                              >
                                <Trash />
                              </IconButton>
                            </Flex>
                          </Td>
                        </Tr>
                      ))}
                    </Tbody>
                  </Table>
                )}
              </Flex>
            </Box>
          </Grid.Item>
        </Grid.Root>
      </Layouts.Content>
      <PromptDialog
        open={dialog !== null}
        busy={dialogBusy}
        title={dialog?.kind === 'image' ? 'Create AI featured image' : 'Rewrite article'}
        description={
          dialog?.kind === 'image' ? (
            <>
              A new 16:9 JPG image is created for <b>{dialog?.article.h1}</b> and set as the Article&apos;s hero image
              (it replaces the current one). Takes about a minute.
            </>
          ) : (
            <>
              <b>{dialog?.article.h1}</b> is researched and written again (3–10 minutes). The new version replaces the
              draft in Articles, so edits made there are overwritten.
              {dialog?.article.published ? ' The live article only changes when you publish it again.' : ''}
            </>
          )
        }
        label={dialog?.kind === 'image' ? 'Image idea (optional)' : 'What should change? (optional)'}
        placeholder={
          dialog?.kind === 'image'
            ? 'e.g. a grand palace at sunset with warriors in silhouette, cinematic lighting'
            : 'e.g. Add a cast table with character names, explain Yash\'s role as Ravana, keep paragraphs shorter, add more about the release plan'
        }
        hint={
          dialog?.kind === 'image'
            ? 'Real faces and text are never drawn in AI images.'
            : 'Leave empty for a fresh attempt. Press Cmd/Ctrl + Enter to start.'
        }
        confirmLabel={dialog?.kind === 'image' ? 'Create image' : 'Rewrite article'}
        onClose={() => setDialog(null)}
        onConfirm={(text) =>
          dialog && (dialog.kind === 'image' ? submitImage(dialog.article, text) : submitRewrite(dialog.article, text))
        }
      />
    </Page.Main>
  );
};

// /ai-writer → generate + list, /ai-writer/:documentId → edit & publish
const AiWriter = () => (
  <Routes>
    <Route index element={<Generator />} />
    <Route path=":documentId" element={<ArticleEditor />} />
  </Routes>
);

export default AiWriter;
