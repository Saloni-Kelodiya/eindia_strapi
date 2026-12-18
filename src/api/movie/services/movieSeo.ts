type SeoContext = Record<string, unknown>;

function clean(value: unknown): string | null {
  if (typeof value !== 'string') return null;
  const result = value.replace(/\s+/g, ' ').trim();
  return !result || result === 'N/A' ? null : result;
}

function extractJson(text: string): any {
  const cleaned = text
    .replace(/^```json\s*/i, '')
    .replace(/^```\s*/i, '')
    .replace(/\s*```$/i, '')
    .trim();

  try {
    return JSON.parse(cleaned);
  } catch {
    const start = cleaned.indexOf('{');
    const end = cleaned.lastIndexOf('}');
    if (start < 0 || end <= start) throw new Error('Gemini did not return valid JSON.');
    return JSON.parse(cleaned.slice(start, end + 1));
  }
}

export type MovieSeoResult = {
  status: 'success' | 'not_configured' | 'insufficient_data' | 'error';
  data: { descriptionMarkdown: string | null; metaDescription: string | null; faqs: Array<{ question: string; answer: string }> } | null;
  message?: string;
};

/**
 * Creates SEO copy only from facts already collected by the movie enrichment pipeline.
 * Existing editorial values are preserved by the caller.
 */
export async function generateMovieSeo(
  context: SeoContext,
  language: 'English' | 'Hindi'
): Promise<MovieSeoResult> {
  const apiKey = process.env.GEMINI_API_KEY?.trim();
  if (!apiKey) return { status: 'not_configured', data: null };

  if (!clean(context.title)) {
    return { status: 'insufficient_data', data: null, message: 'Movie title is missing.' };
  }

  const models = (process.env.GEMINI_MODELS || 'gemini-4-hydrogen,gemini-3.8-flash').split(',').map((item) => item.trim().replace(/-+$/, '')).filter(Boolean);

  const prompt = `
You are an SEO editor for an Indian movie information website.
Create a detailed, readable movie description, a search-friendly meta description and movie FAQs using ONLY the verified facts in the JSON below.

OUTPUT LANGUAGE: ${language}

STRICT FACT RULES:
- Use only facts explicitly present in the supplied JSON. Do not use outside knowledge.
- Never invent or assume release dates, OTT platforms, ratings, awards, cast, crew, runtime, certification, plot details or box-office figures.
- If a fact is missing, do not create a question that requires that fact.
- Do not turn planned/upcoming information into a confirmed fact.
- Do not describe a movie as released unless its status/date in the data confirms it.
- Do not claim that a movie is streaming on a platform unless that platform is explicitly listed in ottAvailability.
- Keep answers direct, useful and specific to this exact movie.
- Avoid generic filler, keyword stuffing, exaggerated claims and duplicate questions.
- Do not simply copy the synopsis as the meta description.

DESCRIPTION (Markdown for Strapi richtext):
- Write 2-4 short paragraphs (about 100-180 words when enough facts exist; shorter when source data is limited).
- Explain the verified premise, genre, release information and confirmed cast/director only when present in the input.
- Use simple Markdown only: paragraphs and optionally **bold** labels. Do not use raw HTML, headings, links, lists or invented plot details.
- If the synopsis is missing or too short to support a meaningful description, return an empty descriptionMarkdown string rather than inventing a story.

META DESCRIPTION:
- Write one natural, click-worthy SEO meta description.
- Include the exact movie title and useful verified context such as genre, lead cast, director or release year when available.
- Maximum 155 characters. Do not exceed 155 characters.

FAQS:
- Create up to 8 useful FAQs; aim for 5 only when enough facts exist.
- Include only questions that can be answered completely from supplied facts.
- Prefer questions about story, release date/year, cast, director, genre, runtime, language, country, certification and OTT only when those facts exist.
- Each answer must be concise and factual.
- Return an empty array if no reliable FAQ can be created.

Return ONLY valid JSON in exactly this structure:
{
  "descriptionMarkdown": "",
  "metaDescription": "",
  "faqs": [
    { "question": "", "answer": "" }
  ]
}

VERIFIED MOVIE DATA:
${JSON.stringify(context)}
`;

  for (const model of models) {
    try {
      const url = `https://generativelanguage.googleapis.com/v1beta/models/${model}:generateContent`;
      const response = await fetch(url, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'x-goog-api-key': apiKey },
        signal: AbortSignal.timeout(Number(process.env.GEMINI_SEO_TIMEOUT_MS) || 40000),
        body: JSON.stringify({
          system_instruction: {
            parts: [{ text: 'Generate factual movie SEO metadata. Return only valid JSON matching the requested schema.' }],
          },
          contents: [{ role: 'user', parts: [{ text: prompt }] }],
          generationConfig: { temperature: 0.1, responseMimeType: 'application/json' },
        }),
      });
      if (!response.ok) {
        const message = await response.text();
        throw new Error(`HTTP ${response.status}: ${message.slice(0, 350)}`);
      }
      const result: any = await response.json();
      const generated = result?.candidates?.[0]?.content?.parts?.map((part: any) => part?.text || '').join('').trim();
      if (!generated) throw new Error('Gemini returned an empty response.');
      const parsed = extractJson(generated);
      const descriptionMarkdown = typeof parsed?.descriptionMarkdown === 'string' ? parsed.descriptionMarkdown.trim() : '';
      const safeDescription = descriptionMarkdown.length <= 12000 ? (descriptionMarkdown || null) : null;
      const metaDescription = clean(parsed?.metaDescription);
      const safeMetaDescription = metaDescription && metaDescription.length <= 160 ? metaDescription : null;
      const seen = new Set<string>();
      const faqs = (Array.isArray(parsed?.faqs) ? parsed.faqs : [])
        .map((item: any) => ({ question: clean(item?.question), answer: clean(item?.answer) }))
        .filter((item: any) => {
          if (!item.question || !item.answer) return false;
          const key = item.question.toLowerCase();
          if (seen.has(key)) return false;
          seen.add(key);
          return item.question.length <= 255;
        })
        .slice(0, 8);
      if (!safeDescription && !safeMetaDescription && faqs.length === 0) throw new Error('Gemini output did not contain usable movie description or SEO content.');
      return { status: 'success', data: { descriptionMarkdown: safeDescription, metaDescription: safeMetaDescription, faqs } };
    } catch (error: any) {
      strapi.log.warn(`[Movie SEO] Gemini ${model} failed: ${error.message}`);
    }
  }
  return { status: 'error', data: null, message: 'All configured Gemini models failed.' };
}

export default { generateMovieSeo };
