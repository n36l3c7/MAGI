/** The Milkdown setup of the visual mode: presets, safety and the fidelity check. */
import {
  Editor,
  defaultValueCtx,
  editorViewCtx,
  editorViewOptionsCtx,
  preserveSourceCtx,
  remarkCtx,
  remarkStringifyOptionsCtx,
  rootCtx,
  serializerCtx,
} from '@milkdown/kit/core';
import { history } from '@milkdown/kit/plugin/history';
import {
  commonmark,
  remarkPreserveEmptyLinePlugin,
  syncHeadingIdPlugin,
} from '@milkdown/kit/preset/commonmark';
import { gfm } from '@milkdown/kit/preset/gfm';
import { gapCursor } from '@milkdown/kit/prose/gapcursor';
import { Plugin } from '@milkdown/kit/prose/state';
import type { EditorView } from '@milkdown/kit/prose/view';
import { $prose, getMarkdown } from '@milkdown/kit/utils';

/**
 * Left out: the empty-line placeholder (it would write `<br />`, raw HTML, into the text)
 * and the heading ids (they change the document by themselves).
 */
const LEFT_OUT: ReadonlySet<unknown> = new Set(
  [remarkPreserveEmptyLinePlugin, syncHeadingIdPlugin].flat(),
);

interface MdNode {
  type: string;
  children?: MdNode[];
  [key: string]: unknown;
}

/** Constructs the visual editor cannot show or keep as written. */
const UNSUPPORTED = new Set([
  'html',
  'footnoteDefinition',
  'footnoteReference',
  'definition',
  'linkReference',
  'imageReference',
]);

/** A tree without positions and layout details, so that two spellings compare equal. */
function normalize(node: MdNode): unknown {
  const result: Record<string, unknown> = {};
  for (const [key, value] of Object.entries(node)) {
    if (key === 'position' || key === 'data' || key === 'children') continue;
    if (key === 'spread' || value === null || value === undefined) continue;
    result[key] = value;
  }
  if (node.children) {
    const children: Record<string, unknown>[] = [];
    for (const child of node.children) {
      const next = normalize(child) as Record<string, unknown>;
      const last = children[children.length - 1];
      if (next.type === 'text' && last?.type === 'text') {
        last.value = `${String(last.value)}${String(next.value)}`;
      } else children.push(next);
    }
    result.children = children;
  }
  return result;
}

const hasUnsupported = (node: MdNode): boolean =>
  UNSUPPORTED.has(node.type) || (node.children?.some(hasUnsupported) ?? false);

export interface VisualEngine {
  view: EditorView;
  /** True when saving from here would drop or rewrite something of the original. */
  lossy: boolean;
  destroy: () => Promise<void>;
}

export interface EngineOptions {
  root: HTMLElement;
  value: string;
  /** Called with the new Markdown, only for changes to the document. */
  onChange: (markdown: string) => void;
  editable: () => boolean;
  /** Called whenever the content or the selection may have changed. */
  onUpdate?: (view: EditorView) => void;
  attributes: Record<string, string>;
  viewOptions?: Partial<ConstructorParameters<typeof EditorView>[1]>;
}

export async function createEngine({
  root,
  value,
  onChange,
  editable,
  onUpdate,
  attributes,
  viewOptions,
}: EngineOptions): Promise<VisualEngine> {
  let ready = false;
  let lossy = false;
  let baseline = '';
  let last = '';
  let editor: Editor | null = null;

  const changes = $prose(
    () =>
      new Plugin({
        view: () => ({
          update: (view, previous) => {
            if (!ready) return;
            onUpdate?.(view);
            if (lossy || !editor || view.state.doc.eq(previous.doc)) return;
            const current = editor.action(getMarkdown());
            // Undoing back to the start gives the stored text again, byte for byte.
            const next = current === baseline ? value : current;
            if (next === last) return;
            last = next;
            onChange(next);
          },
        }),
      }),
  );

  editor = await Editor.make()
    .config((ctx) => {
      ctx.set(rootCtx, root);
      ctx.set(defaultValueCtx, value);
      // Untouched blocks keep the text they had: only what was edited is written again.
      ctx.set(preserveSourceCtx, true);
      ctx.update(remarkStringifyOptionsCtx, (options) => ({
        ...options,
        bullet: '-' as const,
        rule: '-' as const,
      }));
      ctx.set(editorViewOptionsCtx, {
        ...viewOptions,
        editable: () => editable() && !lossy,
        attributes,
      });
    })
    .use(commonmark.filter((plugin) => !LEFT_OUT.has(plugin)))
    .use(gfm)
    .use(history)
    .use($prose(() => gapCursor()))
    .use(changes)
    .create();

  const created = editor;
  lossy = created.action((ctx) => {
    const parse = (markdown: string) => {
      const remark = ctx.get(remarkCtx);
      return remark.parse(markdown) as unknown as MdNode;
    };
    const view = ctx.get(editorViewCtx);
    const original = parse(value.replace(/\r\n?/g, '\n'));
    // Front matter is read as a rule and a heading: it would not survive.
    if (/^---\r?\n[\s\S]*?\r?\n---\s*(\r?\n|$)/.test(value) || hasUnsupported(original)) {
      return true;
    }
    const rewritten = parse(ctx.get(serializerCtx)(view.state.doc));
    return JSON.stringify(normalize(original)) !== JSON.stringify(normalize(rewritten));
  });
  const view = created.action((ctx) => ctx.get(editorViewCtx));
  // The view was built before `lossy` was known.
  view.setProps({ editable: () => editable() && !lossy });
  baseline = created.action(getMarkdown());
  last = value;
  ready = true;

  return {
    view,
    lossy,
    destroy: async () => {
      ready = false;
      await created.destroy();
    },
  };
}
