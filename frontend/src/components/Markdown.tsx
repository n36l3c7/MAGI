import { useMemo, type ComponentProps, type ReactNode } from 'react';
import ReactMarkdown, { type Components } from 'react-markdown';
import remarkGfm from 'remark-gfm';
import { t } from '../i18n';
import { CodeBlock } from './code/CodeBlock';
import styles from './Markdown.module.css';
import { cx } from './cx';
import { ENTITY_ATTRIBUTE, entityPlugin, type MarkedEntity } from './entityMarks';

const ALLOWED_PROTOCOLS = new Set(['http:', 'https:', 'mailto:']);

/**
 * Only http(s) and mailto links, in-page anchors and relative paths survive. Everything
 * else (`javascript:`, `data:`, `vbscript:`, ...) becomes an empty string.
 */
export function safeUrl(url: string): string {
  const value = url.trim();
  // Control characters and whitespace inside the scheme are a classic filter bypass.
  // eslint-disable-next-line no-control-regex
  const compact = value.replace(/[\u0000-\u0020\u007f-\u009f]/g, '');
  if (compact.startsWith('#')) return value;
  if (compact.startsWith('//')) return ''; // protocol-relative: could point anywhere
  const scheme = /^([a-zA-Z][a-zA-Z0-9+.-]*):/.exec(compact);
  if (!scheme) {
    // No scheme: a relative reference. Reject a colon before the first slash (odd schemes).
    const firstColon = compact.indexOf(':');
    const firstSlash = compact.search(/[/?#]/);
    return firstColon !== -1 && (firstSlash === -1 || firstColon < firstSlash) ? '' : value;
  }
  return ALLOWED_PROTOCOLS.has(`${scheme[1]!.toLowerCase()}:`) ? value : '';
}

function ExternalLink({
  href,
  children,
  allowAnchors = true,
}: {
  href?: string | undefined;
  children?: ReactNode;
  /** In-page anchors are kept only for trusted-ish text: model output cannot make jumps. */
  allowAnchors?: boolean;
}) {
  if (!href) return <span>{children}</span>;
  if (href.startsWith('#'))
    return allowAnchors ? <a href={href}>{children}</a> : <span>{children}</span>;
  return (
    <a href={href} target="_blank" rel="noopener noreferrer" referrerPolicy="no-referrer">
      {children}
    </a>
  );
}

/** Inline citation markers such as `[S1]`, drawn by the caller. */
export interface MarkdownCitations {
  /** Only markers with one of these labels are recognised; any other stays plain text. */
  labels: readonly string[];
  render: (label: string) => ReactNode;
}

interface MdNode {
  type: string;
  value?: string;
  url?: string;
  children?: MdNode[];
}

const MARKER = /\[(S\d{1,3})\]/g;
const CITE_PREFIX = '#cite-';

/** Turns `[S1]` markers of known sources into links with an internal address. */
function citationPlugin(labels: ReadonlySet<string>) {
  const visit = (node: MdNode): void => {
    if (!node.children) return;
    const next: MdNode[] = [];
    for (const child of node.children) {
      if (child.type === 'text' && typeof child.value === 'string') {
        let last = 0;
        for (const match of child.value.matchAll(MARKER)) {
          const label = match[1] ?? '';
          if (!labels.has(label)) continue;
          if (match.index > last)
            next.push({ type: 'text', value: child.value.slice(last, match.index) });
          next.push({
            type: 'link',
            url: `${CITE_PREFIX}${label}`,
            children: [{ type: 'text', value: match[0] }],
          });
          last = match.index + match[0].length;
        }
        if (last === 0) next.push(child);
        else if (last < child.value.length)
          next.push({ type: 'text', value: child.value.slice(last) });
      } else {
        // Links and code keep their text as written.
        if (child.type !== 'link' && child.type !== 'linkReference') visit(child);
        next.push(child);
      }
    }
    node.children = next;
  };
  return () => (tree: MdNode) => visit(tree);
}

/** A fenced or indented block: `pre > code`, its language in the class of `code`. */
const Pre: NonNullable<Components['pre']> = ({ node }) => {
  const code = node?.children[0];
  if (code?.type !== 'element') return null;
  const classes = code.properties.className;
  const language = Array.isArray(classes)
    ? classes.map(String).find((name) => name.startsWith('language-'))
    : undefined;
  return (
    <CodeBlock
      code={code.children.map((child) => (child.type === 'text' ? child.value : '')).join('')}
      info={language?.slice('language-'.length) ?? ''}
      position={node?.position?.start.offset ?? 0}
    />
  );
};

const components: Components = {
  pre: Pre,
  a: ({ href, children }) => <ExternalLink href={href}>{children}</ExternalLink>,
  // Remote images are never fetched (they would leak the reader's address and could track
  // them): an image becomes a link with its alt text.
  img: ({ src, alt }) => {
    const text = alt ? t('markdown.image', { alt }) : t('markdown.imageNoAlt');
    return typeof src === 'string' && src ? (
      <ExternalLink href={src}>{text}</ExternalLink>
    ) : (
      <span>{text}</span>
    );
  },
  table: ({ children }: ComponentProps<'table'>) => (
    <div className={styles.tableWrap}>
      <table>{children}</table>
    </div>
  ),
};

/** Known indicators to draw inside the text, by the caller. */
export interface MarkdownEntities {
  items: readonly MarkedEntity[];
  render: (entity: MarkedEntity, children: ReactNode) => ReactNode;
}

interface MarkdownProps {
  /** Untrusted text: a document, a transcript, a model answer. */
  children: string;
  className?: string;
  /**
   * Turns `[S1]`-style markers into the caller's own elements. Meant for model answers:
   * it also stops in-page anchors from working.
   */
  citations?: MarkdownCitations;
  entities?: MarkdownEntities;
  /** Ids for the headings, matched by their line in the text. */
  headings?: readonly { id: string; line: number }[] | undefined;
}

/** Headings that carry the id of their section, so that a link can lead to them. */
function headingComponents(ids: ReadonlyMap<number, string>): Components {
  const make = (Tag: 'h1' | 'h2' | 'h3' | 'h4' | 'h5' | 'h6'): Components[typeof Tag] =>
    function Heading({ node, children }) {
      const id = ids.get(node?.position?.start.line ?? 0);
      // Focusable by code only: the reader lands on the section.
      return (
        <Tag id={id} tabIndex={id ? -1 : undefined}>
          {children}
        </Tag>
      );
    };
  return {
    h1: make('h1'),
    h2: make('h2'),
    h3: make('h3'),
    h4: make('h4'),
    h5: make('h5'),
    h6: make('h6'),
  };
}

/**
 * Renders untrusted Markdown. Raw HTML is not interpreted (it appears as literal text),
 * links are filtered and open with `noopener noreferrer`, images are never loaded.
 */
export function Markdown({ children, className, citations, entities, headings }: MarkdownProps) {
  const hasCitations = citations !== undefined;
  const labelKey = citations?.labels.join('|') ?? '';
  const items = entities?.items;
  const plugins = useMemo(
    () => [
      remarkGfm,
      ...(hasCitations ? [citationPlugin(new Set(labelKey.split('|').filter(Boolean)))] : []),
      ...(items && items.length > 0 ? [entityPlugin(items)] : []),
    ],
    [hasCitations, labelKey, items],
  );
  const render = citations?.render;
  const renderEntity = entities?.render;
  const sections = useMemo<Components>(
    () =>
      headings && headings.length > 0
        ? { ...components, ...headingComponents(new Map(headings.map((h) => [h.line, h.id]))) }
        : components,
    [headings],
  );
  const merged = useMemo<Components>(() => {
    if (!render && !renderEntity) return sections;
    return {
      ...sections,
      a: ({ node, href, children: content }) => {
        const mark = node?.properties?.[ENTITY_ATTRIBUTE];
        const entity = mark === undefined ? undefined : items?.[Number(mark)];
        if (entity && renderEntity) return <>{renderEntity(entity, content)}</>;
        if (render && href?.startsWith(CITE_PREFIX)) {
          return <>{render(href.slice(CITE_PREFIX.length))}</>;
        }
        return (
          <ExternalLink href={href} allowAnchors={!render}>
            {content}
          </ExternalLink>
        );
      },
    };
  }, [render, renderEntity, items, sections]);
  return (
    <div className={cx(styles.root, className)}>
      <ReactMarkdown
        remarkPlugins={plugins}
        urlTransform={(url) => (citations && url.startsWith(CITE_PREFIX) ? url : safeUrl(url))}
        components={merged}
      >
        {children}
      </ReactMarkdown>
    </div>
  );
}
