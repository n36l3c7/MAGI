/** Which editor the writer prefers, kept in this browser. */
import { useState } from 'react';

export type EditorMode = 'markdown' | 'visual';

const KEY = 'magi.editor.mode';

function read(): EditorMode {
  try {
    return window.localStorage.getItem(KEY) === 'visual' ? 'visual' : 'markdown';
  } catch {
    return 'markdown';
  }
}

export function useEditorMode(): [EditorMode, (mode: EditorMode) => void] {
  const [mode, setMode] = useState(read);
  const choose = (next: EditorMode) => {
    setMode(next);
    try {
      window.localStorage.setItem(KEY, next);
    } catch {
      /* the choice still holds while the editor is open */
    }
  };
  return [mode, choose];
}
