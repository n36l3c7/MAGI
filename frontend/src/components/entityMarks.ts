/**
 * Finds known indicators in the text nodes of a Markdown tree and wraps them in links. The
 * text is never rewritten: a link holds exactly the characters that were there, also when the
 * indicator is written defanged (`hxxp`, `[.]`, `(.)`, `[at]`) or in another case. Code and
 * links written by the author are left alone.
 */

export interface MarkedEntity {
  type: string;
  /** Normalised value. */
  value: string;
}

/** The hast attribute of a wrapped indicator: Markdown text cannot set it. */
export const ENTITY_ATTRIBUTE = 'dataEntity';

interface Node {
  type: string;
  value?: string;
  url?: string;
  data?: { hProperties?: Record<string, string> };
  children?: Node[];
}

const DOT = String.raw`(?:\.|\[\.\]|\(\.\)|\{\.\}|\[dot\]|\(dot\))`;
const AT = String.raw`(?:@|\[at\]|\(at\)|\[@\])`;
/** Not in the middle of a longer word, name, address or number. */
const BEFORE = String.raw`(?<![\p{L}\p{N}_@-]|[\p{L}\p{N}](?:\.|\[\.\]|\(\.\)))`;
const AFTER = String.raw`(?![\p{L}\p{N}_@]|-[\p{L}\p{N}]|(?:\.|\[\.\]|\(\.\))[\p{L}\p{N}]|\[at\])`;
const URL_AFTER = String.raw`(?![\p{L}\p{N}_]|[-/?#&=%.:][\p{L}\p{N}])`;

const escape = (text: string) => text.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');

function body(value: string): string {
  return escape(value)
    .replace(/\\\./g, DOT)
    .replace(/@/g, AT)
    .replace(/:\/\//g, String.raw`(?::|\[:\])\/\/`);
}

function pattern({ type, value }: MarkedEntity): string {
  const written = body(value).replace(/^http/i, 'h(?:tt|xx)p');
  return type === 'url' ? `${written}${URL_AFTER}` : `${written}${AFTER}`;
}

export interface EntityMatch {
  start: number;
  end: number;
  /** Position in the list the matcher was built from. */
  index: number;
}

/** A function listing the indicators written in a text, leftmost and longest first. */
export function entityMatcher(entities: readonly MarkedEntity[]): (text: string) => EntityMatch[] {
  // Longest first: a URL wins over the domain it holds.
  const order = entities
    .map((entity, index) => ({ entity, index }))
    .filter(({ entity }) => entity.value !== '')
    .sort((a, b) => b.entity.value.length - a.entity.value.length);
  if (order.length === 0) return () => [];
  const all = new RegExp(
    `${BEFORE}(?:${order.map(({ entity }) => `(${pattern(entity)})`).join('|')})`,
    'giu',
  );
  return (text) =>
    Array.from(text.matchAll(all), (match) => {
      const group = match.findIndex((part, i) => i > 0 && part !== undefined);
      return {
        start: match.index,
        end: match.index + match[0].length,
        index: order[group - 1]!.index,
      };
    });
}

function mark(index: number, text: string): Node {
  return {
    type: 'link',
    url: '#entity',
    data: { hProperties: { [ENTITY_ATTRIBUTE]: String(index) } },
    children: [{ type: 'text', value: text }],
  };
}

/** A bare address turned into a link by GFM: its text is its own target. */
function autolinked(node: Node): string | null {
  const only = node.children?.length === 1 ? node.children[0] : undefined;
  if (node.type !== 'link' || only?.type !== 'text' || only.value === undefined) return null;
  const url = node.url ?? '';
  return url === only.value || url === `mailto:${only.value}` || url === `http://${only.value}`
    ? only.value
    : null;
}

export function entityPlugin(entities: readonly MarkedEntity[]) {
  const find = entityMatcher(entities);
  const visit = (node: Node): void => {
    if (!node.children) return;
    const next: Node[] = [];
    for (const child of node.children) {
      const bare = autolinked(child);
      if (bare !== null) {
        // The whole address is an indicator: open its page, never the address itself.
        const [found] = find(bare);
        if (found && found.start === 0 && found.end === bare.length) {
          next.push(mark(found.index, bare));
          continue;
        }
      }
      if (child.type !== 'text' || child.value === undefined) {
        if (child.type !== 'link' && child.type !== 'linkReference') visit(child);
        next.push(child);
        continue;
      }
      const text = child.value;
      let last = 0;
      for (const found of find(text)) {
        if (found.start > last) next.push({ type: 'text', value: text.slice(last, found.start) });
        next.push(mark(found.index, text.slice(found.start, found.end)));
        last = found.end;
      }
      if (last === 0) next.push(child);
      else if (last < text.length) next.push({ type: 'text', value: text.slice(last) });
    }
    node.children = next;
  };
  return () => (tree: Node) => visit(tree);
}
