// Google-Docs jaisa content editor. Data Strapi ke "blocks" format me hi rehta hai
// (wahi format jo Python AI writer se aata hai aur frontend /api/ai-articles me padhta hai).
import { useCallback, useMemo, useState } from 'react';
import { createEditor, Descendant, Editor, Element as SlateElement, Node, Range, Transforms } from 'slate';
import { withHistory } from 'slate-history';
import { Editable, ReactEditor, RenderElementProps, RenderLeafProps, Slate, withReact } from 'slate-react';
import styled from 'styled-components';
import { Box, Flex, IconButton, SingleSelect, SingleSelectOption, Typography } from '@strapi/design-system';
import { Bold, BulletList, Drag, Italic, Link as LinkIcon, NumberList, StrikeThrough, Underline } from '@strapi/icons';

type Mark = 'bold' | 'italic' | 'underline' | 'strikethrough';
type BlockKind = 'paragraph' | 'h2' | 'h3' | 'h4' | 'quote';

// ---- Tables: stored as code blocks with language 'table' (markdown table text)
const parseTable = (markdown: string): string[][] =>
  markdown
    .split('\n')
    .map((line) => line.trim())
    .filter((line) => line.startsWith('|') && !/^\|?\s*:?-{2,}/.test(line))
    .map((line) =>
      line
        .replace(/^\|/, '')
        .replace(/\|$/, '')
        .split('|')
        .map((cell) => cell.trim().replace(/\*\*(.+?)\*\*/g, '$1'))
    );

const TableBox = styled.div`
  overflow-x: auto;
  margin: 8px 0 4px;
  table {
    border-collapse: collapse;
    width: 100%;
    font-size: 14px;
  }
  th,
  td {
    border: 1px solid ${({ theme }) => theme.colors.neutral200};
    padding: 8px 10px;
    text-align: left;
    vertical-align: top;
  }
  th {
    background: ${({ theme }) => theme.colors.neutral100};
    font-weight: 600;
  }
`;

const TableSource = styled.pre`
  font-size: 11px;
  opacity: 0.55;
  white-space: pre-wrap;
  margin: 0 0 8px;
`;

const TablePreview = ({ markdown }: { markdown: string }) => {
  const [header, ...rows] = parseTable(markdown);
  if (!header) return null;
  return (
    <TableBox contentEditable={false}>
      <table>
        <thead>
          <tr>
            {header.map((cell, i) => (
              <th key={i}>{cell}</th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.map((row, r) => (
            <tr key={r}>
              {row.map((cell, c) => (
                <td key={c}>{cell}</td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </TableBox>
  );
};

const EMPTY: Descendant[] = [{ type: 'paragraph', children: [{ type: 'text', text: '' }] } as any];

// Strapi har text node pe type: 'text' expect karta hai; Slate naye nodes bina type ke banata hai
const toStrapiBlocks = (nodes: any[]): any[] =>
  nodes.map((node) => {
    if ('text' in node) return { ...node, type: 'text' };
    return { ...node, children: toStrapiBlocks(node.children || []) };
  });

const withInlines = (editor: Editor) => {
  const { isInline } = editor;
  editor.isInline = (element: any) => element.type === 'link' || isInline(element);
  return editor;
};

const isMarkActive = (editor: Editor, mark: Mark) => Boolean((Editor.marks(editor) as any)?.[mark]);

const toggleMark = (editor: Editor, mark: Mark) => {
  if (isMarkActive(editor, mark)) Editor.removeMark(editor, mark);
  else Editor.addMark(editor, mark, true);
};

const currentBlock = (editor: Editor): any => {
  if (!editor.selection) return null;
  const entry = Editor.above(editor, {
    match: (n: any) => SlateElement.isElement(n) && Editor.isBlock(editor, n) && (n as any).type !== 'list',
  });
  return entry?.[0] ?? null;
};

const activeList = (editor: Editor): 'ordered' | 'unordered' | null => {
  if (!editor.selection) return null;
  const entry = Editor.above(editor, { match: (n: any) => SlateElement.isElement(n) && (n as any).type === 'list' });
  return entry ? ((entry[0] as any).format as 'ordered' | 'unordered') : null;
};

const blockKind = (editor: Editor): BlockKind => {
  const block = currentBlock(editor);
  if (block?.type === 'heading') return `h${Math.min(Math.max(block.level, 2), 4)}` as BlockKind;
  if (block?.type === 'quote') return 'quote';
  return 'paragraph';
};

const unwrapList = (editor: Editor) =>
  Transforms.unwrapNodes(editor, {
    match: (n: any) => SlateElement.isElement(n) && (n as any).type === 'list',
    split: true,
  });

const setBlockKind = (editor: Editor, kind: BlockKind) => {
  unwrapList(editor);
  const props: any =
    kind === 'paragraph'
      ? { type: 'paragraph', level: undefined }
      : kind === 'quote'
        ? { type: 'quote', level: undefined }
        : { type: 'heading', level: Number(kind.slice(1)) };
  Transforms.setNodes(editor, props, {
    match: (n: any) => SlateElement.isElement(n) && Editor.isBlock(editor, n) && (n as any).type !== 'list',
  });
};

const toggleList = (editor: Editor, format: 'ordered' | 'unordered') => {
  const current = activeList(editor);
  unwrapList(editor);
  Transforms.setNodes(editor, { type: current === format ? 'paragraph' : 'list-item', level: undefined } as any, {
    match: (n: any) => SlateElement.isElement(n) && Editor.isBlock(editor, n) && (n as any).type !== 'list',
  });
  if (current !== format) {
    Transforms.wrapNodes(editor, { type: 'list', format, children: [] } as any, {
      match: (n: any) => SlateElement.isElement(n) && (n as any).type === 'list-item',
    });
  }
};

const insertLink = (editor: Editor) => {
  const existing = Editor.above(editor, { match: (n: any) => SlateElement.isElement(n) && (n as any).type === 'link' });
  if (existing) {
    Transforms.unwrapNodes(editor, { match: (n: any) => SlateElement.isElement(n) && (n as any).type === 'link' });
    return;
  }
  const url = window.prompt('Link URL (https://…)');
  if (!url) return;
  if (editor.selection && Range.isCollapsed(editor.selection)) {
    Transforms.insertNodes(editor, { type: 'link', url, children: [{ type: 'text', text: url }] } as any);
  } else {
    Transforms.wrapNodes(editor, { type: 'link', url, children: [] } as any, { split: true });
  }
};

const Surface = styled.div`
  padding: ${({ theme }) => `${theme.spaces[4]} ${theme.spaces[4]} ${theme.spaces[4]} ${theme.spaces[8]}`};
  min-height: 320px;
  color: ${({ theme }) => theme.colors.neutral800};
  font-size: 1.5rem;
  line-height: 1.7;

  [data-slate-editor] {
    outline: none;
    min-height: 300px;
  }
  h2 { font-size: 2.2rem; font-weight: 700; margin: 1.6rem 0 0.6rem; }
  h3 { font-size: 1.9rem; font-weight: 600; margin: 1.4rem 0 0.5rem; }
  h4 { font-size: 1.65rem; font-weight: 600; margin: 1.2rem 0 0.4rem; }
  p { margin: 0 0 1rem; }
  ul, ol { margin: 0 0 1rem; padding-left: 2.4rem; }
  ul { list-style: disc; }
  ol { list-style: decimal; }
  li { margin-bottom: 0.3rem; }
  blockquote {
    margin: 0 0 1rem;
    padding-left: 1.2rem;
    border-left: 3px solid ${({ theme }) => theme.colors.primary500};
    color: ${({ theme }) => theme.colors.neutral600};
  }
  a { color: ${({ theme }) => theme.colors.primary600}; text-decoration: underline; }
  pre { background: ${({ theme }) => theme.colors.neutral100}; padding: 1rem; border-radius: 4px; }
`;

const BlockRow = styled.div<{ $dropTarget: boolean }>`
  position: relative;
  border-top: 2px solid ${({ $dropTarget, theme }) => ($dropTarget ? theme.colors.primary500 : 'transparent')};

  .drag-handle {
    position: absolute;
    left: -2.8rem;
    top: 0.3rem;
    opacity: 0;
    cursor: grab;
    color: ${({ theme }) => theme.colors.neutral500};
    display: flex;
    padding: 2px;
    border-radius: 4px;
  }
  &:hover .drag-handle { opacity: 1; }
  .drag-handle:hover { background: ${({ theme }) => theme.colors.neutral150}; }
`;

type BlockEditorProps = {
  value: any[] | null | undefined;
  onChange: (blocks: any[]) => void;
};

export const BlockEditor = ({ value, onChange }: BlockEditorProps) => {
  const editor = useMemo(() => withInlines(withHistory(withReact(createEditor()))) as ReactEditor, []);
  const initialValue = useMemo(() => (value && value.length ? (value as Descendant[]) : EMPTY), []);
  const [, forceToolbarUpdate] = useState(0);
  const [dragFrom, setDragFrom] = useState<number | null>(null);
  const [dropAt, setDropAt] = useState<number | null>(null);

  // Enter on heading → next line paragraph; Enter on empty list item → list se bahar
  const onKeyDown = (event: React.KeyboardEvent) => {
    const mod = event.metaKey || event.ctrlKey;
    if (mod && ['b', 'i', 'u'].includes(event.key.toLowerCase())) {
      event.preventDefault();
      toggleMark(editor, ({ b: 'bold', i: 'italic', u: 'underline' } as const)[event.key.toLowerCase() as 'b' | 'i' | 'u']);
      return;
    }
    if (event.key !== 'Enter' || event.shiftKey) return;
    const block = currentBlock(editor);
    if (block?.type === 'list-item' && Node.string(block) === '') {
      event.preventDefault();
      toggleList(editor, activeList(editor) || 'unordered');
      return;
    }
    if (block?.type === 'heading' || block?.type === 'quote') {
      event.preventDefault();
      Transforms.splitNodes(editor, { always: true });
      Transforms.setNodes(editor, { type: 'paragraph', level: undefined } as any);
    }
  };

  const moveBlock = (from: number, to: number) => {
    if (from === to || from + 1 === to) return;
    Transforms.moveNodes(editor, { at: [from], to: [to > from ? to - 1 : to] });
  };

  const renderElement = useCallback(
    ({ attributes, children, element }: RenderElementProps) => {
      const el = element as any;
      let content: React.ReactNode;
      switch (el.type) {
        case 'heading': {
          const Tag = `h${Math.min(Math.max(el.level || 2, 1), 6)}` as 'h2';
          content = <Tag {...attributes}>{children}</Tag>;
          break;
        }
        case 'list':
          content =
            el.format === 'ordered' ? <ol {...attributes}>{children}</ol> : <ul {...attributes}>{children}</ul>;
          break;
        case 'list-item':
          return <li {...attributes}>{children}</li>;
        case 'quote':
          content = <blockquote {...attributes}>{children}</blockquote>;
          break;
        case 'code':
          if (el.language === 'table') {
            // Table (markdown text) ko asli table ki tarah dikhao; neeche text editable rehta hai
            content = (
              <div {...attributes}>
                <TablePreview markdown={Node.string(el)} />
                <TableSource>
                  <code>{children}</code>
                </TableSource>
              </div>
            );
            break;
          }
          content = (
            <pre {...attributes}>
              <code>{children}</code>
            </pre>
          );
          break;
        case 'link':
          return (
            <a {...attributes} href={el.url} title={el.url}>
              {children}
            </a>
          );
        default:
          content = <p {...attributes}>{children}</p>;
      }

      // Sirf top-level blocks draggable hain
      const path = ReactEditor.findPath(editor, element);
      if (path.length !== 1) return <>{content}</>;
      const index = path[0];
      return (
        <BlockRow
          $dropTarget={dropAt === index && dragFrom !== null}
          onDragOver={(event) => {
            if (dragFrom === null) return;
            event.preventDefault();
            const rect = (event.currentTarget as HTMLElement).getBoundingClientRect();
            setDropAt(event.clientY > rect.top + rect.height / 2 ? index + 1 : index);
          }}
          onDrop={(event) => {
            if (dragFrom === null) return;
            event.preventDefault();
            if (dropAt !== null) moveBlock(dragFrom, dropAt);
            setDragFrom(null);
            setDropAt(null);
          }}
        >
          <span
            className="drag-handle"
            contentEditable={false}
            draggable
            title="Drag to move"
            onDragStart={(event) => {
              event.dataTransfer.effectAllowed = 'move';
              setDragFrom(index);
            }}
            onDragEnd={() => {
              setDragFrom(null);
              setDropAt(null);
            }}
          >
            <Drag width="1.4rem" height="1.4rem" />
          </span>
          {content}
        </BlockRow>
      );
    },
    [editor, dragFrom, dropAt]
  );

  const renderLeaf = useCallback(({ attributes, children, leaf }: RenderLeafProps) => {
    const l = leaf as any;
    let out = children;
    if (l.bold) out = <strong>{out}</strong>;
    if (l.italic) out = <em>{out}</em>;
    if (l.underline) out = <u>{out}</u>;
    if (l.strikethrough) out = <s>{out}</s>;
    if (l.code) out = <code>{out}</code>;
    return <span {...attributes}>{out}</span>;
  }, []);

  const text = editor.children.map((n) => Node.string(n)).join(' ');
  const words = text.trim() ? text.trim().split(/\s+/).length : 0;

  const markButton = (mark: Mark, label: string, Icon: typeof Bold) => (
    <IconButton
      label={label}
      variant={isMarkActive(editor, mark) ? 'secondary' : 'ghost'}
      onMouseDown={(event: React.MouseEvent) => {
        event.preventDefault();
        toggleMark(editor, mark);
        forceToolbarUpdate((n) => n + 1);
      }}
    >
      <Icon />
    </IconButton>
  );

  return (
    <Box borderColor="neutral200" hasRadius background="neutral0">
      <Slate
        editor={editor}
        initialValue={initialValue}
        onChange={() => {
          forceToolbarUpdate((n) => n + 1);
          if (editor.operations.some((op) => op.type !== 'set_selection')) {
            onChange(toStrapiBlocks(editor.children as any[]));
          }
        }}
      >
        <Flex
          gap={1}
          padding={2}
          borderColor="neutral200"
          background="neutral100"
          style={{ borderWidth: '0 0 1px 0', borderStyle: 'solid', position: 'sticky', top: 0, zIndex: 1 }}
          wrap="wrap"
        >
          <Box width="16rem">
            <SingleSelect
              aria-label="Text style"
              size="S"
              value={blockKind(editor)}
              onChange={(kind: string | number) => {
                setBlockKind(editor, kind as BlockKind);
                ReactEditor.focus(editor);
              }}
            >
              <SingleSelectOption value="paragraph">Paragraph</SingleSelectOption>
              <SingleSelectOption value="h2">Heading 2</SingleSelectOption>
              <SingleSelectOption value="h3">Heading 3</SingleSelectOption>
              <SingleSelectOption value="h4">Heading 4</SingleSelectOption>
              <SingleSelectOption value="quote">Quote</SingleSelectOption>
            </SingleSelect>
          </Box>
          {markButton('bold', 'Bold (Cmd+B)', Bold)}
          {markButton('italic', 'Italic (Cmd+I)', Italic)}
          {markButton('underline', 'Underline (Cmd+U)', Underline)}
          {markButton('strikethrough', 'Strikethrough', StrikeThrough)}
          <IconButton
            label="Link"
            variant="ghost"
            onMouseDown={(event: React.MouseEvent) => {
              event.preventDefault();
              insertLink(editor);
            }}
          >
            <LinkIcon />
          </IconButton>
          <IconButton
            label="Bulleted list"
            variant={activeList(editor) === 'unordered' ? 'secondary' : 'ghost'}
            onMouseDown={(event: React.MouseEvent) => {
              event.preventDefault();
              toggleList(editor, 'unordered');
            }}
          >
            <BulletList />
          </IconButton>
          <IconButton
            label="Numbered list"
            variant={activeList(editor) === 'ordered' ? 'secondary' : 'ghost'}
            onMouseDown={(event: React.MouseEvent) => {
              event.preventDefault();
              toggleList(editor, 'ordered');
            }}
          >
            <NumberList />
          </IconButton>
        </Flex>
        <Surface>
          <Editable
            renderElement={renderElement}
            renderLeaf={renderLeaf}
            onKeyDown={onKeyDown}
            placeholder="Start writing…"
            spellCheck
          />
        </Surface>
      </Slate>
      <Flex justifyContent="flex-end" padding={3} gap={3}>
        <Typography variant="pi" textColor="neutral600">
          Characters: {text.replace(/\s/g, '').length} · Words: {words}
        </Typography>
      </Flex>
    </Box>
  );
};

