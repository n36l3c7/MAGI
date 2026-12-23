import type { DragEvent } from 'react';
import type { Uuid } from '../../../api/types';
import type { MoveItem } from './folderModel';

const TYPE = 'application/x-magi-move';

/** Native drag and drop. Every move also has a keyboard way: the "Sposta in…" dialog. */
export function dragProps(item: MoveItem) {
  return {
    draggable: true,
    onDragStart: (event: DragEvent<Element>) => {
      event.stopPropagation();
      event.dataTransfer.setData(TYPE, JSON.stringify(item));
      event.dataTransfer.effectAllowed = 'move';
    },
  };
}

/** A place things can be dropped on. `target` null is the top of the collection. */
export function dropProps(
  target: Uuid | null,
  onDrop: (item: MoveItem, target: Uuid | null) => void,
) {
  const mark = (node: Element, over: boolean) => {
    if (over) node.setAttribute('data-drop', 'over');
    else node.removeAttribute('data-drop');
  };
  return {
    onDragOver: (event: DragEvent<Element>) => {
      // Files dragged from the desktop and plain links are not ours.
      if (!Array.from(event.dataTransfer.types).includes(TYPE)) return;
      event.preventDefault();
      event.stopPropagation();
      mark(event.currentTarget, true);
    },
    onDragLeave: (event: DragEvent<Element>) => mark(event.currentTarget, false),
    onDrop: (event: DragEvent<Element>) => {
      const data = event.dataTransfer.getData(TYPE);
      if (!data) return;
      event.preventDefault();
      event.stopPropagation();
      mark(event.currentTarget, false);
      onDrop(JSON.parse(data) as MoveItem, target);
    },
  };
}
