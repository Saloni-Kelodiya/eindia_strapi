// AI Article ka "blocks" content wapas Markdown me (Article.body richtext / React Markdown ke liye).
// markdown-to-blocks.ts ka ulta: headings, paragraphs, lists, quotes, code, images, links aur
// tables (code block, language 'table') sab pure Markdown ban jaate hain. Sirf 'embed' code block
// (official Instagram / X post) raw HTML ki tarah body me jaata hai.

type Node = Record<string, any>;

const inline = (nodes: Node[] = []): string =>
  nodes
    .map((node) => {
      if (node.type === 'link') return `[${inline(node.children)}](${node.url})`;
      if (node.type !== 'text') return inline(node.children || []);
      const text: string = node.text || '';
      if (!text.trim()) return text;
      if (node.code) return '`' + text + '`';
      // markers ke andar whitespace nahi hona chahiye ("** bold**" Markdown me bold nahi banta)
      const [, lead, core, trail] = text.match(/^(\s*)([\s\S]*?)(\s*)$/) as RegExpMatchArray;
      let out = core;
      if (node.bold) out = `**${out}**`;
      if (node.italic) out = `*${out}*`;
      if (node.strikethrough) out = `~~${out}~~`;
      return lead + out + trail;
    })
    .join('');

const list = (block: Node, depth = 0): string =>
  (block.children || [])
    .map((item: Node, index: number) => {
      if (item.type === 'list') return list(item, depth + 1);
      const marker = block.format === 'ordered' ? `${index + 1}.` : '-';
      return `${'  '.repeat(depth)}${marker} ${inline(item.children)}`;
    })
    .join('\n');

export const blocksToMarkdown = (blocks: Node[] = []): string =>
  (Array.isArray(blocks) ? blocks : [])
    .map((block) => {
      switch (block.type) {
        case 'heading':
          return `${'#'.repeat(Math.min(Math.max(Number(block.level) || 2, 1), 6))} ${inline(block.children)}`;
        case 'list':
          return list(block);
        case 'quote':
          return inline(block.children)
            .split('\n')
            .map((line) => `> ${line}`)
            .join('\n');
        case 'code': {
          const text = (block.children || []).map((child: Node) => child.text || '').join('');
          // 'table' = Markdown table, 'embed' = Instagram / X embed HTML: both go into the body as they are
          return block.language === 'table' || block.language === 'embed'
            ? text
            : '```' + (block.language || '') + '\n' + text + '\n```';
        }
        case 'image':
          return block.image?.url ? `![${block.image.alternativeText || ''}](${block.image.url})` : '';
        default:
          return inline(block.children);
      }
    })
    .filter((part) => part.trim())
    .join('\n\n');
