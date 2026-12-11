// Section 2: AI article ko edit karke publish karne ka page (AI Writer → Edit & publish)
import { useEffect, useRef, useState } from 'react';
import { useNavigate, useParams } from 'react-router-dom';
import { Layouts, Page, useFetchClient, useNotification } from '@strapi/strapi/admin';
import {
  Alert,
  Badge,
  Box,
  Button,
  Field,
  Flex,
  Grid,
  IconButton,
  MultiSelect,
  MultiSelectOption,
  NumberInput,
  SingleSelect,
  SingleSelectOption,
  TextInput,
  Textarea,
  Toggle,
  Typography,
} from '@strapi/design-system';
import { ArrowLeft, Check, ExternalLink, Plus, Sparkle, Trash, Upload } from '@strapi/icons';
import { BlockEditor } from '../components/BlockEditor';

type Source = { title: string; url: string };
type Faq = { question: string; answer: string };
type Author = { documentId: string; name: string };
type Taxonomy = {
  categories: { name: string; language?: string }[];
  genres: string[];
  platforms: string[];
  mainCategories: string[];
  typecontent: string[];
  relatedTo: string[];
};

type ArticleForm = {
  h1: string;
  meta_title: string;
  slug: string;
  meta_description: string;
  keywords: string;
  featured_image: { id: number; url: string; name?: string } | null;
  featured_image_alt: string;
  author: string;
  content: any[];
  sources: Source[];
  faqs: Faq[];
  // Manual "Create an entry" (Article) form ke fields
  main_category: string;
  language: string;
  category: string;
  typecontent: string;
  related_to: string;
  summary: string;
  tags: string;
  genres: string[];
  release_year?: number;
  rating?: number;
  pros_1: string;
  pros_2: string;
  cons_1: string;
  cons_2: string;
  watching_platform: string[];
  trending: boolean;
};

// Body ke reading time ka andaza (200 words / minute), blocks se
const countWords = (nodes: any[] = []): number =>
  nodes.reduce(
    (sum, node) =>
      sum +
      (typeof node?.text === 'string' ? node.text.trim().split(/\s+/).filter(Boolean).length : 0) +
      countWords(node?.children || []),
    0
  );

const mediaUrl = (url: string) =>
  url.startsWith('http') ? url : `${(window as any).strapi?.backendURL ?? ''}${url}`;

const Card = ({ title, children, extra }: { title: string; children: React.ReactNode; extra?: React.ReactNode }) => (
  <Box background="neutral0" hasRadius shadow="tableShadow" padding={6}>
    <Flex direction="column" alignItems="stretch" gap={5}>
      <Flex justifyContent="space-between">
        <Typography variant="delta" tag="h2">
          {title}
        </Typography>
        {extra}
      </Flex>
      {children}
    </Flex>
  </Box>
);

const Counter = ({ value, max }: { value: string; max: number }) => (
  <Typography variant="pi" textColor={value.length > max ? 'danger600' : 'neutral600'}>
    {value.length}/{max}
  </Typography>
);

const ArticleEditor = () => {
  const { documentId } = useParams();
  const navigate = useNavigate();
  const { get, put, post } = useFetchClient();
  const { toggleNotification } = useNotification();
  const fileInput = useRef<HTMLInputElement>(null);

  const [form, setForm] = useState<ArticleForm | null>(null);
  const [authors, setAuthors] = useState<Author[]>([]);
  const [taxonomy, setTaxonomy] = useState<Taxonomy | null>(null);
  const [articleId, setArticleId] = useState<string | null>(null);
  const [imageIdea, setImageIdea] = useState('');
  const [published, setPublished] = useState(false);
  const [editorNotes, setEditorNotes] = useState('');
  const [busy, setBusy] = useState<null | 'save' | 'publish' | 'unpublish' | 'upload' | 'image'>(null);

  useEffect(() => {
    get<Author[]>('/ai-writer/authors').then(({ data }) => setAuthors(data));
    get<Taxonomy>('/ai-writer/taxonomy').then(({ data }) => setTaxonomy(data));
    get<any>(`/ai-writer/articles/${documentId}`)
      .then(({ data }) => {
        setPublished(data.published);
        setEditorNotes(data.editor_notes || '');
        setArticleId(data.article_document_id || null);
        setForm({
          h1: data.h1 || '',
          meta_title: data.meta_title || '',
          slug: data.slug || '',
          meta_description: data.meta_description || '',
          keywords: data.keywords || '',
          featured_image: data.featured_image || null,
          featured_image_alt: data.featured_image_alt || '',
          author: data.author?.documentId || '',
          content: data.content || [],
          sources: (data.sources || []).map((s: any) => ({ title: s.title || '', url: s.url || '' })),
          faqs: (data.faqs || []).map((f: any) => ({ question: f.question || '', answer: f.answer || '' })),
          main_category: data.main_category || '',
          language: data.language || 'en',
          category: data.category || '',
          typecontent: data.typecontent || '',
          related_to: data.related_to || '',
          summary: data.summary || '',
          tags: data.tags || '',
          genres: String(data.genres || '')
            .split(',')
            .map((g: string) => g.trim())
            .filter(Boolean),
          release_year: data.release_year ?? undefined,
          rating: data.rating != null ? Number(data.rating) : undefined,
          pros_1: data.pros_1 || '',
          pros_2: data.pros_2 || '',
          cons_1: data.cons_1 || '',
          cons_2: data.cons_2 || '',
          watching_platform: Array.isArray(data.watching_platform) ? data.watching_platform : [],
          trending: Boolean(data.trending),
        });
      })
      .catch(() => {
        toggleNotification({ type: 'danger', message: 'Article not found' });
        navigate('/ai-writer');
      });
  }, [documentId, get]);

  if (!form) return <Page.Loading />;

  const set = <K extends keyof ArticleForm>(key: K, value: ArticleForm[K]) =>
    setForm((prev) => (prev ? { ...prev, [key]: value } : prev));

  const errorMessage = (error: any) =>
    error?.response?.data?.error?.message || error?.message || 'Something went wrong';

  const save = async () => {
    const { data } = await put<{ slug: string }>(`/ai-writer/articles/${documentId}`, {
      ...form,
      featured_image: form.featured_image?.id ?? null,
      author: form.author || null,
      genres: form.genres.join(', '),
      release_year: form.release_year ?? null,
      rating: form.rating ?? null,
    });
    set('slug', data.slug);
  };

  const onSaveDraft = async () => {
    setBusy('save');
    try {
      await save();
      toggleNotification({
        type: 'success',
        message: published ? 'Saved. Click "Update article" to put the changes live.' : 'Draft saved',
      });
    } catch (error) {
      toggleNotification({ type: 'danger', message: errorMessage(error) });
    } finally {
      setBusy(null);
    }
  };

  const onPublish = async () => {
    setBusy('publish');
    try {
      await save();
      const { data } = await post<{ articleDocumentId: string; warnings: string[] }>(
        `/ai-writer/articles/${documentId}/publish`,
        {}
      );
      setPublished(true);
      setArticleId(data.articleDocumentId);
      toggleNotification({
        type: 'success',
        message:
          (published ? 'Article updated in Articles' : 'Published to Articles (moderation: pending)') +
          (data.warnings?.length ? ` · ${data.warnings.join(' · ')}` : ''),
      });
    } catch (error) {
      toggleNotification({ type: 'danger', message: errorMessage(error) });
    } finally {
      setBusy(null);
    }
  };

  const onUnpublish = async () => {
    if (!window.confirm('Take this article offline? It stays here as a draft.')) return;
    setBusy('unpublish');
    try {
      await post(`/ai-writer/articles/${documentId}/unpublish`, {});
      setPublished(false);
      toggleNotification({ type: 'success', message: 'Article unpublished' });
    } catch (error) {
      toggleNotification({ type: 'danger', message: errorMessage(error) });
    } finally {
      setBusy(null);
    }
  };

  const onUpload = async (file: File | undefined) => {
    if (!file) return;
    setBusy('upload');
    try {
      const body = new FormData();
      body.append('file', file);
      body.append('alt', form.featured_image_alt || form.h1);
      const { data } = await post<{ id: number; url: string; name: string }>('/ai-writer/upload', body);
      set('featured_image', data);
    } catch (error) {
      toggleNotification({ type: 'danger', message: `Image upload failed: ${errorMessage(error)}` });
    } finally {
      setBusy(null);
      if (fileInput.current) fileInput.current.value = '';
    }
  };

  const onGenerateImage = async () => {
    if (form.featured_image && !window.confirm('Replace the current featured image with a new AI image?')) return;
    setBusy('image');
    try {
      await save(); // latest title / summary / category se image banti hai
      const { data } = await post<{ id: number; url: string; name: string; alt: string }>(
        `/ai-writer/articles/${documentId}/featured-image`,
        { idea: imageIdea }
      );
      set('featured_image', { id: data.id, url: data.url, name: data.name });
      if (!form.featured_image_alt) set('featured_image_alt', data.alt);
      toggleNotification({ type: 'success', message: 'Featured image created (JPG, 16:9)' });
    } catch (error) {
      toggleNotification({ type: 'danger', message: `Image generation failed: ${errorMessage(error)}` });
    } finally {
      setBusy(null);
    }
  };

  const isNews = form.main_category === 'news';
  const isArticle = form.main_category === 'article';
  const isReview = isArticle && form.related_to === 'Movie Reviews';
  const readingMinutes = Math.max(1, Math.ceil(countWords(form.content) / 200));
  const categoryNames = [...new Set((taxonomy?.categories || []).map((c) => c.name))];
  const platformOptions = [...new Set([...(taxonomy?.platforms || []), ...form.watching_platform])];
  const genreOptions = [...new Set([...(taxonomy?.genres || []), ...form.genres])];
  const onText =
    (key: keyof ArticleForm) => (e: React.ChangeEvent<HTMLInputElement | HTMLTextAreaElement>) =>
      set(key, e.target.value as any);

  const updateSource = (index: number, patch: Partial<Source>) =>
    set('sources', form.sources.map((s, i) => (i === index ? { ...s, ...patch } : s)));
  const updateFaq = (index: number, patch: Partial<Faq>) =>
    set('faqs', form.faqs.map((f, i) => (i === index ? { ...f, ...patch } : f)));

  const validFaqs = form.faqs.filter((f) => f.question.trim() && f.answer.trim()).length;

  const actions = (
    <Flex gap={2}>
      {published && (
        <Button variant="danger-light" onClick={onUnpublish} loading={busy === 'unpublish'} disabled={!!busy}>
          Unpublish
        </Button>
      )}
      <Button variant="secondary" onClick={onSaveDraft} loading={busy === 'save'} disabled={!!busy}>
        Save as draft
      </Button>
      <Button startIcon={<Check />} onClick={onPublish} loading={busy === 'publish'} disabled={!!busy}>
        {published ? 'Update article' : 'Publish'}
      </Button>
    </Flex>
  );

  return (
    <Page.Main>
      <Page.Title>Edit article</Page.Title>
      <Layouts.Header
        navigationAction={
          <Button variant="ghost" startIcon={<ArrowLeft />} onClick={() => navigate('/ai-writer')}>
            Back to AI Writer
          </Button>
        }
        title="Edit article"
        subtitle={
          <Flex gap={2} paddingTop={1}>
            <Badge variant={published ? 'success' : 'warning'}>{published ? 'Published' : 'Draft'}</Badge>
            <Typography variant="pi" textColor="neutral600">
              /{form.slug}
            </Typography>
            {articleId && (
              <Button
                variant="tertiary"
                size="S"
                endIcon={<ExternalLink />}
                onClick={() => navigate(`/content-manager/collection-types/api::article.article/${articleId}`)}
              >
                Open in Articles
              </Button>
            )}
          </Flex>
        }
        primaryAction={actions}
      />
      <Layouts.Content>
        <Box maxWidth="96rem" marginLeft="auto" marginRight="auto">
          <Flex direction="column" alignItems="stretch" gap={6}>
            {editorNotes && (
              <Alert variant="warning" title="Check before publishing" closeLabel="Hide" onClose={() => setEditorNotes('')}>
                <span style={{ whiteSpace: 'pre-line' }}>{editorNotes}</span>
              </Alert>
            )}
            <Card title="Article information">
              <Field.Root name="h1" required hint="h1_title · shown on the frontend only, not used for SEO">
                <Flex justifyContent="space-between">
                  <Field.Label>H1 title (Frontend Title)</Field.Label>
                  <Counter value={form.h1} max={80} />
                </Flex>
                <TextInput value={form.h1} onChange={(e: React.ChangeEvent<HTMLInputElement>) => set('h1', e.target.value)} />
                <Field.Hint />
              </Field.Root>

              <Field.Root name="meta_title" required hint="title · SEO meta title shown in Google, max 60 characters. The slug is made from it.">
                <Flex justifyContent="space-between">
                  <Field.Label>Title (Meta Title)</Field.Label>
                  <Counter value={form.meta_title} max={60} />
                </Flex>
                <TextInput
                  value={form.meta_title}
                  onChange={(e: React.ChangeEvent<HTMLInputElement>) => set('meta_title', e.target.value)}
                />
                <Field.Hint />
              </Field.Root>

              <Field.Root name="slug" required hint="Lowercase words separated by hyphens. Made unique automatically on save.">
                <Field.Label>Slug</Field.Label>
                <TextInput value={form.slug} onChange={(e: React.ChangeEvent<HTMLInputElement>) => set('slug', e.target.value)} />
                <Field.Hint />
              </Field.Root>

              <Field.Root name="meta_description">
                <Flex justifyContent="space-between">
                  <Field.Label>Meta description</Field.Label>
                  <Counter value={form.meta_description} max={160} />
                </Flex>
                <Textarea
                  value={form.meta_description}
                  onChange={(e: React.ChangeEvent<HTMLTextAreaElement>) => set('meta_description', e.target.value)}
                />
              </Field.Root>

              <Field.Root name="keywords" hint="meta_keywords · popular keywords, comma-separated">
                <Field.Label>Meta keywords</Field.Label>
                <Textarea
                  value={form.keywords}
                  onChange={(e: React.ChangeEvent<HTMLTextAreaElement>) => set('keywords', e.target.value)}
                />
                <Field.Hint />
              </Field.Root>

              <Field.Root name="author">
                <Field.Label>Author</Field.Label>
                <SingleSelect
                  placeholder="Select an author"
                  value={form.author}
                  onChange={(value: string | number) => set('author', String(value))}
                  onClear={() => set('author', '')}
                >
                  {authors.map((author) => (
                    <SingleSelectOption key={author.documentId} value={author.documentId}>
                      {author.name}
                    </SingleSelectOption>
                  ))}
                </SingleSelect>
              </Field.Root>

              <Flex direction="column" alignItems="stretch" gap={2}>
                <Typography variant="pi" fontWeight="bold">
                  Featured image
                </Typography>
                <input
                  ref={fileInput}
                  type="file"
                  accept="image/*"
                  style={{ display: 'none' }}
                  onChange={(e) => onUpload(e.target.files?.[0])}
                />
                {form.featured_image ? (
                  <Box position="relative" hasRadius borderColor="neutral200" padding={2}>
                    <img
                      src={mediaUrl(form.featured_image.url)}
                      alt={form.featured_image_alt}
                      style={{ width: '100%', maxHeight: 420, objectFit: 'cover', borderRadius: 4, display: 'block' }}
                    />
                    <Flex gap={2} paddingTop={2}>
                      <Button
                        variant="secondary"
                        startIcon={<Upload />}
                        onClick={() => fileInput.current?.click()}
                        loading={busy === 'upload'}
                      >
                        Replace image
                      </Button>
                      <Button variant="danger-light" startIcon={<Trash />} onClick={() => set('featured_image', null)}>
                        Remove
                      </Button>
                    </Flex>
                  </Box>
                ) : (
                  <Box
                    hasRadius
                    padding={8}
                    background="neutral100"
                    borderColor="neutral300"
                    borderStyle="dashed"
                    borderWidth="1px"
                    style={{ cursor: 'pointer', textAlign: 'center' }}
                    onClick={() => fileInput.current?.click()}
                    onDragOver={(e: React.DragEvent) => e.preventDefault()}
                    onDrop={(e: React.DragEvent) => {
                      e.preventDefault();
                      onUpload(e.dataTransfer.files?.[0]);
                    }}
                  >
                    <Flex direction="column" gap={2}>
                      <Upload width="2.4rem" height="2.4rem" />
                      <Typography textColor="neutral600">
                        {busy === 'upload' ? 'Uploading…' : 'Click or drop an image here'}
                      </Typography>
                    </Flex>
                  </Box>
                )}
                <Flex gap={2} alignItems="flex-end">
                  <Box flex="1">
                    <Field.Root name="image_idea" hint="Optional. e.g. 'a film set at night with a clapperboard'. Real faces and text are never drawn.">
                      <Field.Label>Image idea (for AI)</Field.Label>
                      <TextInput
                        value={imageIdea}
                        onChange={(e: React.ChangeEvent<HTMLInputElement>) => setImageIdea(e.target.value)}
                      />
                      <Field.Hint />
                    </Field.Root>
                  </Box>
                  <Box paddingBottom={6}>
                    <Button
                      variant="secondary"
                      startIcon={<Sparkle />}
                      onClick={onGenerateImage}
                      loading={busy === 'image'}
                      disabled={!!busy}
                    >
                      {busy === 'image' ? 'Creating image…' : form.featured_image ? 'Regenerate with AI' : 'Generate with AI'}
                    </Button>
                  </Box>
                </Flex>
                <Field.Root name="featured_image_alt">
                  <Field.Label>Image alt text (primary_image_alt)</Field.Label>
                  <TextInput
                    value={form.featured_image_alt}
                    onChange={(e: React.ChangeEvent<HTMLInputElement>) => set('featured_image_alt', e.target.value)}
                  />
                </Field.Root>
              </Flex>
            </Card>

            <Card title="Article fields (same as the manual Article form)">
              <Grid.Root gap={5}>
                <Grid.Item col={6} s={12} direction="column" alignItems="stretch">
                  <Field.Root name="main_category" required hint="news = news-type, article = article-type">
                    <Field.Label>MainCategory</Field.Label>
                    <SingleSelect
                      placeholder="Choose here"
                      value={form.main_category}
                      onChange={(value: string | number) => set('main_category', String(value))}
                    >
                      {(taxonomy?.mainCategories || ['news', 'article']).map((v) => (
                        <SingleSelectOption key={v} value={v}>
                          {v}
                        </SingleSelectOption>
                      ))}
                    </SingleSelect>
                    <Field.Hint />
                  </Field.Root>
                </Grid.Item>
                <Grid.Item col={6} s={12} direction="column" alignItems="stretch">
                  <Field.Root name="language" required>
                    <Field.Label>language</Field.Label>
                    <SingleSelect value={form.language} onChange={(value: string | number) => set('language', String(value))}>
                      <SingleSelectOption value="en">en</SingleSelectOption>
                      <SingleSelectOption value="hi">hi</SingleSelectOption>
                    </SingleSelect>
                  </Field.Root>
                </Grid.Item>

                <Grid.Item col={6} s={12} direction="column" alignItems="stretch">
                  <Field.Root name="category" required hint="Industry: Tollywood, Bollywood, Hollywood, Korean, TV or OTT">
                    <Field.Label>category</Field.Label>
                    <SingleSelect
                      placeholder="Choose here"
                      value={form.category}
                      onChange={(value: string | number) => set('category', String(value))}
                      onClear={() => set('category', '')}
                    >
                      {[...new Set([...categoryNames, ...(form.category ? [form.category] : [])])].map((name) => (
                        <SingleSelectOption key={name} value={name}>
                          {categoryNames.includes(name) ? name : `${name} (not in Categories)`}
                        </SingleSelectOption>
                      ))}
                    </SingleSelect>
                    <Field.Hint />
                  </Field.Root>
                </Grid.Item>
                <Grid.Item col={6} s={12} direction="column" alignItems="stretch">
                  {isNews && (
                    <Field.Root name="typecontent" required hint="Only for news">
                      <Field.Label>typecontent</Field.Label>
                      <SingleSelect
                        placeholder="Choose here"
                        value={form.typecontent}
                        onChange={(value: string | number) => set('typecontent', String(value))}
                      >
                        {(taxonomy?.typecontent || []).map((v) => (
                          <SingleSelectOption key={v} value={v}>
                            {v}
                          </SingleSelectOption>
                        ))}
                      </SingleSelect>
                      <Field.Hint />
                    </Field.Root>
                  )}
                  {isArticle && (
                    <Field.Root name="related_to" hint="Only for articles">
                      <Field.Label>related_to</Field.Label>
                      <SingleSelect
                        placeholder="Choose here"
                        value={form.related_to}
                        onChange={(value: string | number) => set('related_to', String(value))}
                        onClear={() => set('related_to', '')}
                      >
                        {(taxonomy?.relatedTo || []).map((v) => (
                          <SingleSelectOption key={v} value={v}>
                            {v}
                          </SingleSelectOption>
                        ))}
                      </SingleSelect>
                      <Field.Hint />
                    </Field.Root>
                  )}
                </Grid.Item>

                <Grid.Item col={12} direction="column" alignItems="stretch">
                  <Field.Root name="summary" required>
                    <Flex justifyContent="space-between">
                      <Field.Label>summary</Field.Label>
                      <Counter value={form.summary} max={200} />
                    </Flex>
                    <Textarea value={form.summary} onChange={onText('summary')} />
                  </Field.Root>
                </Grid.Item>

                <Grid.Item col={6} s={12} direction="column" alignItems="stretch">
                  <Field.Root name="tags" hint="Celebrity / movie / show names, comma-separated. Missing tags are created on publish.">
                    <Field.Label>tags</Field.Label>
                    <TextInput value={form.tags} onChange={onText('tags')} />
                    <Field.Hint />
                  </Field.Root>
                </Grid.Item>
                <Grid.Item col={6} s={12} direction="column" alignItems="stretch">
                  <Field.Root name="genres" hint="Only for movie / series / show (“what to watch”) content">
                    <Field.Label>genres</Field.Label>
                    <MultiSelect
                      placeholder="Choose genres"
                      withTags
                      value={form.genres}
                      onChange={(value: string[]) => set('genres', value)}
                      onClear={() => set('genres', [])}
                    >
                      {genreOptions.map((g) => (
                        <MultiSelectOption key={g} value={g}>
                          {(taxonomy?.genres || []).includes(g) ? g : `${g} (not in Genres)`}
                        </MultiSelectOption>
                      ))}
                    </MultiSelect>
                    <Field.Hint />
                  </Field.Root>
                </Grid.Item>

                <Grid.Item col={4} s={12} direction="column" alignItems="stretch">
                  <Field.Root name="release_year" hint="Movie / series / show content">
                    <Field.Label>releaseYear</Field.Label>
                    <NumberInput value={form.release_year} onValueChange={(v: number | undefined) => set('release_year', v)} />
                    <Field.Hint />
                  </Field.Root>
                </Grid.Item>
                <Grid.Item col={4} s={12} direction="column" alignItems="stretch">
                  <Field.Root name="rating" hint="Out of 5, e.g. 3.5">
                    <Field.Label>rating</Field.Label>
                    <NumberInput step={0.5} value={form.rating} onValueChange={(v: number | undefined) => set('rating', v)} />
                    <Field.Hint />
                  </Field.Root>
                </Grid.Item>
                <Grid.Item col={4} s={12} direction="column" alignItems="stretch">
                  <Field.Root name="reading_time" hint="Worked out from the body on publish">
                    <Field.Label>reading_time</Field.Label>
                    <TextInput value={`${readingMinutes} min`} disabled />
                    <Field.Hint />
                  </Field.Root>
                </Grid.Item>

                {isReview && (
                  <>
                    {(['pros_1', 'pros_2', 'cons_1', 'cons_2'] as const).map((key) => (
                      <Grid.Item key={key} col={6} s={12} direction="column" alignItems="stretch">
                        <Field.Root name={key}>
                          <Field.Label>{key}</Field.Label>
                          <TextInput value={form[key]} onChange={onText(key)} />
                        </Field.Root>
                      </Grid.Item>
                    ))}
                  </>
                )}

                <Grid.Item col={6} s={12} direction="column" alignItems="stretch">
                  <Field.Root name="watching_platform" hint="Only for “what to watch” content">
                    <Field.Label>watching_platform</Field.Label>
                    <MultiSelect
                      placeholder="Choose platforms"
                      withTags
                      value={form.watching_platform}
                      onChange={(value: string[]) => set('watching_platform', value)}
                      onClear={() => set('watching_platform', [])}
                    >
                      {platformOptions.map((p) => (
                        <MultiSelectOption key={p} value={p}>
                          {p}
                        </MultiSelectOption>
                      ))}
                    </MultiSelect>
                    <Field.Hint />
                  </Field.Root>
                </Grid.Item>
                <Grid.Item col={6} s={12} direction="column" alignItems="stretch">
                  <Field.Root name="trending" hint="Set by hand. moderation_status stays “pending” until an admin publishes.">
                    <Field.Label>trending</Field.Label>
                    <Toggle
                      onLabel="True"
                      offLabel="False"
                      checked={form.trending}
                      onChange={(e: React.ChangeEvent<HTMLInputElement>) => set('trending', e.target.checked)}
                    />
                    <Field.Hint />
                  </Field.Root>
                </Grid.Item>
              </Grid.Root>
            </Card>

            <Card title="Content">
              <Typography variant="pi" textColor="neutral600">
                Hover a paragraph and drag the ⠿ handle to move it. Select text to change headings, lists, bold or links.
              </Typography>
              <BlockEditor key={documentId} value={form.content} onChange={(blocks) => set('content', blocks)} />
            </Card>

            <Card
              title="Sources"
              extra={
                <Button
                  variant="tertiary"
                  size="S"
                  startIcon={<Plus />}
                  onClick={() => set('sources', [...form.sources, { title: '', url: '' }])}
                >
                  Add source
                </Button>
              }
            >
              <Typography variant="pi" textColor="neutral600">
                Pages the article was researched from. Check the facts against them before publishing.
              </Typography>
              {form.sources.map((source, index) => (
                <Grid.Root key={index} gap={2}>
                  <Grid.Item col={1} alignItems="center">
                    <Typography fontWeight="bold">{index + 1}.</Typography>
                  </Grid.Item>
                  <Grid.Item col={4} direction="column" alignItems="stretch">
                    <TextInput
                      aria-label="Source title"
                      placeholder="Title"
                      value={source.title}
                      onChange={(e: React.ChangeEvent<HTMLInputElement>) => updateSource(index, { title: e.target.value })}
                    />
                  </Grid.Item>
                  <Grid.Item col={6} direction="column" alignItems="stretch">
                    <TextInput
                      aria-label="Source URL"
                      placeholder="https://"
                      value={source.url}
                      onChange={(e: React.ChangeEvent<HTMLInputElement>) => updateSource(index, { url: e.target.value })}
                    />
                  </Grid.Item>
                  <Grid.Item col={1} alignItems="center">
                    <IconButton
                      label="Remove source"
                      variant="ghost"
                      onClick={() => set('sources', form.sources.filter((_, i) => i !== index))}
                    >
                      <Trash />
                    </IconButton>
                  </Grid.Item>
                </Grid.Root>
              ))}
            </Card>

            <Card
              title="FAQs"
              extra={
                <Button
                  variant="tertiary"
                  size="S"
                  startIcon={<Plus />}
                  onClick={() => set('faqs', [...form.faqs, { question: '', answer: '' }])}
                >
                  Add FAQ
                </Button>
              }
            >
              <Typography variant="pi" textColor="neutral600">
                FAQ schema (FAQPage JSON-LD) is generated automatically from these on save —{' '}
                {validFaqs ? `${validFaqs} question${validFaqs > 1 ? 's' : ''} will be included.` : 'add at least one.'}
              </Typography>
              {form.faqs.map((faq, index) => (
                <Box key={index} padding={4} hasRadius background="neutral100">
                  <Flex direction="column" alignItems="stretch" gap={3}>
                    <Flex justifyContent="space-between">
                      <Typography fontWeight="bold">Question {index + 1}</Typography>
                      <IconButton
                        label="Remove FAQ"
                        variant="ghost"
                        onClick={() => set('faqs', form.faqs.filter((_, i) => i !== index))}
                      >
                        <Trash />
                      </IconButton>
                    </Flex>
                    <TextInput
                      aria-label="Question"
                      placeholder="Question"
                      value={faq.question}
                      onChange={(e: React.ChangeEvent<HTMLInputElement>) => updateFaq(index, { question: e.target.value })}
                    />
                    <Textarea
                      aria-label="Answer"
                      placeholder="Answer"
                      value={faq.answer}
                      onChange={(e: React.ChangeEvent<HTMLTextAreaElement>) => updateFaq(index, { answer: e.target.value })}
                    />
                  </Flex>
                </Box>
              ))}
            </Card>

            <Box background="primary100" hasRadius padding={6} borderColor="primary200">
              <Flex direction="column" alignItems="stretch" gap={2}>
                <Typography variant="delta" textColor="primary700">
                  Publishing guidelines
                </Typography>
                <Typography textColor="neutral700">
                  • Check every figure and claim against the sources above
                  <br />• Make the H1 and meta title different, and keep the meta description under 160 characters
                  <br />• Add a featured image with descriptive alt text (upload one or click “Generate with AI”)
                  <br />• Publish creates the entry in Articles with moderation_status “pending” — an admin approves it there
                  <br />• FAQs are added to the end of the Article body; sources stay here for checking
                  <br />• Review spelling and grammar before publishing
                </Typography>
              </Flex>
            </Box>

            <Flex justifyContent="flex-end" paddingBottom={8}>
              {actions}
            </Flex>
          </Flex>
        </Box>
      </Layouts.Content>
    </Page.Main>
  );
};

export default ArticleEditor;
