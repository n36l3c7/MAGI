/** The formatting actions of the visual editor: only what Markdown can express. */
import { lift, setBlockType, toggleMark, wrapIn } from '@milkdown/kit/prose/commands';
import type { Attrs, Node, NodeType, ResolvedPos } from '@milkdown/kit/prose/model';
import { liftListItem, wrapInList } from '@milkdown/kit/prose/schema-list';
import { TextSelection, type Command, type EditorState } from '@milkdown/kit/prose/state';
import {
  addColumnAfter,
  addRowAfter,
  deleteColumn,
  deleteRow,
  isInTable,
} from '@milkdown/kit/prose/tables';
import type { EditorView } from '@milkdown/kit/prose/view';

export type ActionId =
  | 'paragraph'
  | 'heading1'
  | 'heading2'
  | 'heading3'
  | 'bold'
  | 'italic'
  | 'strike'
  | 'code'
  | 'link'
  | 'bulletList'
  | 'orderedList'
  | 'taskList'
  | 'taskDone'
  | 'quote'
  | 'codeBlock'
  | 'table'
  | 'rowAfter'
  | 'columnAfter'
  | 'deleteRow'
  | 'deleteColumn'
  | 'rule';

const MARKS: Partial<Record<ActionId, string>> = {
  bold: 'strong',
  italic: 'emphasis',
  strike: 'strike_through',
  code: 'inlineCode',
  link: 'link',
};

interface Found {
  node: Node;
  pos: number;
}

function ancestor($pos: ResolvedPos, match: (node: Node) => boolean): Found | null {
  for (let depth = $pos.depth; depth > 0; depth--) {
    const node = $pos.node(depth);
    if (match(node)) return { node, pos: $pos.before(depth) };
  }
  return null;
}

const nodeType = (state: EditorState, name: string): NodeType => state.schema.nodes[name]!;

const currentList = (state: EditorState) =>
  ancestor(state.selection.$from, (n) => /_list$/.test(n.type.name));

const currentItem = (state: EditorState) =>
  ancestor(state.selection.$from, (n) => n.type.name === 'list_item');

const isTaskList = (list: Node): boolean => {
  let task = list.childCount > 0;
  list.forEach((item) => {
    if (item.attrs.checked === null || item.attrs.checked === undefined) task = false;
  });
  return task;
};

/** Rewrites the attributes of every item of the list at `pos`. */
function setItems(view: EditorView, pos: number, attrs: (item: Node, index: number) => Attrs) {
  const list = view.state.doc.nodeAt(pos);
  if (!list) return;
  const tr = view.state.tr;
  list.forEach((item, offset, index) => {
    tr.setNodeMarkup(pos + 1 + offset, undefined, { ...item.attrs, ...attrs(item, index) });
  });
  view.dispatch(tr);
}

const run = (view: EditorView, command: Command) => command(view.state, view.dispatch, view);

function toggleList(view: EditorView, ordered: boolean, task: boolean) {
  const name = ordered ? 'ordered_list' : 'bullet_list';
  const list = currentList(view.state);
  if (list && list.node.type.name === name && isTaskList(list.node) === task) {
    run(view, liftListItem(nodeType(view.state, 'list_item')));
    return;
  }
  if (!list) run(view, wrapInList(nodeType(view.state, name)));
  const found = currentList(view.state);
  if (!found) return;
  if (found.node.type.name !== name) {
    view.dispatch(view.state.tr.setNodeMarkup(found.pos, nodeType(view.state, name)));
  }
  setItems(view, found.pos, (item, index) => ({
    listType: ordered ? 'ordered' : 'bullet',
    label: ordered ? `${index + 1}.` : '•',
    checked: task ? (item.attrs.checked ?? false) : null,
  }));
}

function insertTable(view: EditorView) {
  const { state } = view;
  const row = (rowName: string, cellName: string) =>
    nodeType(state, rowName).create(
      null,
      [0, 1].map(() => nodeType(state, cellName).createAndFill()!),
    );
  const table = nodeType(state, 'table').create(null, [
    row('table_header_row', 'table_header'),
    row('table_row', 'table_cell'),
  ]);
  view.dispatch(state.tr.replaceSelectionWith(table).scrollIntoView());
}

/** Extent of the link around the cursor, when the selection is empty and inside one. */
function linkRange(state: EditorState): { from: number; to: number; href: string } | null {
  const type = state.schema.marks.link!;
  const { $from } = state.selection;
  const parent = $from.parent;
  let start = $from.start();
  let found: { from: number; to: number; href: string } | null = null;
  parent.forEach((child) => {
    const end = start + child.nodeSize;
    const mark = type.isInSet(child.marks);
    if (mark) {
      const href = String(mark.attrs.href);
      if (found && found.to === start && found.href === href) found.to = end;
      else if (!found || !(found.from <= $from.pos && $from.pos <= found.to)) {
        found = { from: start, to: end, href };
      }
    }
    start = end;
  });
  const range = found as { from: number; to: number; href: string } | null;
  return range && range.from <= $from.pos && $from.pos <= range.to ? range : null;
}

/** The address of the link at the selection, if there is one. */
export function currentLink(state: EditorState): string | null {
  const { from, to, empty } = state.selection;
  if (empty) return linkRange(state)?.href ?? null;
  let href: string | null = null;
  state.doc.nodesBetween(from, to, (node) => {
    const mark = state.schema.marks.link!.isInSet(node.marks);
    if (mark) href ??= String(mark.attrs.href);
  });
  return href;
}

/** Sets, changes or (with an empty address) removes the link. The caller checks the address. */
export function setLink(view: EditorView, href: string) {
  const { state } = view;
  const type = state.schema.marks.link!;
  let { from, to } = state.selection;
  if (state.selection.empty) {
    const range = linkRange(state);
    if (range) ({ from, to } = range);
  }
  const tr = state.tr;
  if (from === to) {
    if (!href) return;
    tr.insertText(href, from);
    to = from + href.length;
  }
  tr.removeMark(from, to, type);
  if (href) tr.addMark(from, to, type.create({ href }));
  view.dispatch(tr.setSelection(TextSelection.create(tr.doc, to)).scrollIntoView());
}

export function runAction(view: EditorView, action: Exclude<ActionId, 'link'>) {
  const { state } = view;
  const block = state.selection.$from.parent;
  switch (action) {
    case 'bold':
    case 'italic':
    case 'strike':
    case 'code':
      run(view, toggleMark(state.schema.marks[MARKS[action]!]!));
      break;
    case 'paragraph':
      run(view, setBlockType(nodeType(state, 'paragraph')));
      break;
    case 'heading1':
    case 'heading2':
    case 'heading3': {
      const level = Number(action.slice(-1));
      const same = block.type.name === 'heading' && block.attrs.level === level;
      run(
        view,
        same
          ? setBlockType(nodeType(state, 'paragraph'))
          : setBlockType(nodeType(state, 'heading'), { level }),
      );
      break;
    }
    case 'codeBlock':
      run(
        view,
        setBlockType(
          nodeType(state, block.type.name === 'code_block' ? 'paragraph' : 'code_block'),
        ),
      );
      break;
    case 'quote': {
      const quoted = ancestor(state.selection.$from, (n) => n.type.name === 'blockquote');
      run(view, quoted ? lift : wrapIn(nodeType(state, 'blockquote')));
      break;
    }
    case 'bulletList':
      toggleList(view, false, false);
      break;
    case 'orderedList':
      toggleList(view, true, false);
      break;
    case 'taskList':
      toggleList(view, false, true);
      break;
    case 'taskDone': {
      const item = currentItem(state);
      if (item && typeof item.node.attrs.checked === 'boolean') {
        view.dispatch(
          state.tr.setNodeMarkup(item.pos, undefined, {
            ...item.node.attrs,
            checked: !item.node.attrs.checked,
          }),
        );
      }
      break;
    }
    case 'table':
      insertTable(view);
      break;
    case 'rowAfter':
      run(view, addRowAfter);
      break;
    case 'columnAfter':
      run(view, addColumnAfter);
      break;
    case 'deleteRow':
      run(view, deleteRow);
      break;
    case 'deleteColumn':
      run(view, deleteColumn);
      break;
    case 'rule':
      view.dispatch(state.tr.replaceSelectionWith(nodeType(state, 'hr').create()).scrollIntoView());
      break;
  }
}

export interface Situation {
  active: ReadonlySet<ActionId>;
  inTable: boolean;
  inTask: boolean;
  /** Language of the code block at the cursor; null outside one. */
  language: string | null;
}

export const NOWHERE: Situation = {
  active: new Set(),
  inTable: false,
  inTask: false,
  language: null,
};

export function situation(state: EditorState): Situation {
  const active = new Set<ActionId>();
  const { from, to, empty, $from } = state.selection;
  for (const [action, name] of Object.entries(MARKS)) {
    const type = state.schema.marks[name]!;
    const on = empty
      ? Boolean(type.isInSet(state.storedMarks ?? $from.marks()))
      : state.doc.rangeHasMark(from, to, type);
    if (on) active.add(action as ActionId);
  }
  const block = $from.parent;
  if (block.type.name === 'heading') active.add(`heading${block.attrs.level}` as ActionId);
  if (block.type.name === 'code_block') active.add('codeBlock');
  if (ancestor($from, (n) => n.type.name === 'blockquote')) active.add('quote');
  const list = currentList(state);
  if (list) {
    if (isTaskList(list.node)) active.add('taskList');
    else active.add(list.node.type.name === 'ordered_list' ? 'orderedList' : 'bulletList');
  }
  return {
    active,
    inTable: isInTable(state),
    inTask: typeof currentItem(state)?.node.attrs.checked === 'boolean',
    language: block.type.name === 'code_block' ? String(block.attrs.language ?? '') : null,
  };
}

/** Writes the language of the code block at the cursor. */
export function setLanguage(view: EditorView, language: string) {
  const { $from } = view.state.selection;
  if ($from.parent.type.name !== 'code_block') return;
  view.dispatch(
    view.state.tr.setNodeMarkup($from.before(), undefined, {
      ...$from.parent.attrs,
      // A language is one word on the fence line.
      language: language.replace(/[\s`]/g, ''),
    }),
  );
}
