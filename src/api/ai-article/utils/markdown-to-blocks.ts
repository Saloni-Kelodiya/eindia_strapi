// Markdown (jo Python AI writer / Gemini se aata hai) ko Strapi "blocks" editor format me convert karta hai.
// Supported: headings, paragraphs, bullet/numbered lists, quotes, code blocks,
// **bold**, *italic*, `code`, ~~strike~~ aur [links](url).
// Tables: code block (language 'table') me markdown table ke roop me save hote hain.

type TextNode = {
  type: 'text';
  text: string;
  bold?: boolean;
  italic?: boolean;
  code?: boolean;
  strikethrough?: boolean;
};
type LinkNode = { type: 'link'; url: string; children: TextNode[] };
type InlineNode = TextNode | LinkNode;
type Block = Record<string, any>;

type Marks = Pick<TextNode, 'bold' | 'italic' | 'code' | 'strikethrough'>;

const INLINE_PATTERN =
  /(\*\*[^*]+?\*\*|__[^_]+?__|~~[^~]+?~~|`[^`]+?`|\[[^\]]+?\]\([^)\s]+?\)|\*[^*\s][^*]*?\*|_[^_\s][^_]*?_)/;

const parseInline = (input: string, marks: Marks = {}): InlineNode[] => {
  const nodes: InlineNode[] = [];
  let rest = input;

  while (rest.length > 0) {
    const match = rest.match(INLINE_PATTERN);
    if (!match || match.index === undefined) {
      nodes.push({ type: 'text', text: rest, ...marks });
      break;
    }
    if (match.index > 0) {
      nodes.push({ type: 'text', text: rest.slice(0, match.index), ...marks });
    }

    const token = match[0];
    if (token.startsWith('**') || token.startsWith('__')) {
      nodes.push(...parseInline(token.slice(2, -2), { ...marks, bold: true }));
    } else if (token.startsWith('~~')) {
      nodes.push(...parseInline(token.slice(2, -2), { ...marks, strikethrough: true }));
    } else if (token.startsWith('`')) {
      nodes.push({ type: 'text', text: token.slice(1, -1), ...marks, code: true });
    } else if (token.startsWith('[')) {
      const linkMatch = token.match(/^\[([^\]]+)\]\(([^)\s]+)\)$/);
      if (linkMatch) {
        const children = parseInline(linkMatch[1], marks).filter(
          (n): n is TextNode => n.type === 'text'
        );
        nodes.push({ type: 'link', url: linkMatch[2], children });
      } else {
        nodes.push({ type: 'text', text: token, ...marks });
      }
    } else {
      nodes.push(...parseInline(token.slice(1, -1), { ...marks, italic: true }));
    }

    rest = rest.slice(match.index + token.length);
  }

  // Blocks editor ko har block me kam se kam ek text node chahiye
  return nodes.length > 0 ? nodes : [{ type: 'text', text: '' }];
};

const HEADING = /^(#{1,6})\s+(.*)$/;
const UNORDERED_ITEM = /^\s*[-*+•]\s+(.*)$/;
const ORDERED_ITEM = /^\s*\d+[.)]\s+(.*)$/;
const QUOTE = /^\s*>\s?(.*)$/;
const FENCE = /^\s*```/;
const TABLE_ROW = /^\s*\|.*\|\s*$/;
const TABLE_DIVIDER = /^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*$/;

const isBlockStart = (line: string) =>
  HEADING.test(line) ||
  UNORDERED_ITEM.test(line) ||
  ORDERED_ITEM.test(line) ||
  QUOTE.test(line) ||
  FENCE.test(line) ||
  TABLE_ROW.test(line);

export const splitTableRow = (line: string) =>
  line
    .trim()
    .replace(/^\|/, '')
    .replace(/\|$/, '')
    .split('|')
    .map((cell) => cell.trim());

export const markdownToBlocks = (markdown: string): Block[] => {
  const lines = (markdown || '').replace(/\r\n?/g, '\n').split('\n');
  const blocks: Block[] = [];
  let i = 0;

  while (i < lines.length) {
    const line = lines[i];

    if (!line.trim()) {
      i += 1;
      continue;
    }

    if (FENCE.test(line)) {
      // ```embed = official Instagram / X embed HTML from the AI writer: kept as a code block (language 'embed')
      const isEmbed = line.trim().slice(3).trim().toLowerCase() === 'embed';
      const code: string[] = [];
      i += 1;
      while (i < lines.length && !FENCE.test(lines[i])) {
        code.push(lines[i]);
        i += 1;
      }
      i += 1; // closing fence
      blocks.push({ type: 'code', ...(isEmbed ? { language: 'embed' } : {}), children: [{ type: 'text', text: code.join('\n') }] });
      continue;
    }

    const heading = line.match(HEADING);
    if (heading) {
      blocks.push({
        type: 'heading',
        level: heading[1].length,
        children: parseInline(heading[2].replace(/\s+#+\s*$/, '').trim()),
      });
      i += 1;
      continue;
    }

    if (UNORDERED_ITEM.test(line) || ORDERED_ITEM.test(line)) {
      const ordered = ORDERED_ITEM.test(line);
      const itemPattern = ordered ? ORDERED_ITEM : UNORDERED_ITEM;
      const items: Block[] = [];
      while (i < lines.length && itemPattern.test(lines[i])) {
        const text = lines[i].match(itemPattern)![1];
        items.push({ type: 'list-item', children: parseInline(text.trim()) });
        i += 1;
      }
      blocks.push({ type: 'list', format: ordered ? 'ordered' : 'unordered', children: items });
      continue;
    }

    if (QUOTE.test(line)) {
      const quote: string[] = [];
      while (i < lines.length && QUOTE.test(lines[i])) {
        quote.push(lines[i].match(QUOTE)![1]);
        i += 1;
      }
      blocks.push({ type: 'quote', children: parseInline(quote.join(' ').trim()) });
      continue;
    }

    if (TABLE_ROW.test(line)) {
      // Blocks editor me table type nahi hai (Strapi validator reject karta hai), isliye table ko
      // code block (language: 'table') me markdown ke roop me rakhte hain. Admin editor aur
      // frontend isko asli table ki tarah dikhate hain.
      const tableLines: string[] = [];
      while (i < lines.length && TABLE_ROW.test(lines[i])) {
        tableLines.push(lines[i].trim());
        i += 1;
      }
      blocks.push({ type: 'code', language: 'table', children: [{ type: 'text', text: tableLines.join('\n') }] });
      continue;
    }

    // Paragraph: agle khaali line ya naye block tak ki saari lines
    const paragraph: string[] = [line.trim()];
    i += 1;
    while (i < lines.length && lines[i].trim() && !isBlockStart(lines[i])) {
      paragraph.push(lines[i].trim());
      i += 1;
    }
    blocks.push({ type: 'paragraph', children: parseInline(paragraph.join(' ')) });
  }

  return blocks;
};
