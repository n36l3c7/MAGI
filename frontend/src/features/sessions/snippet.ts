/** The server wraps the matched terms of a snippet in these two control characters. */
export const MARK_START = '\u0001';
export const MARK_END = '\u0002';

export interface SnippetPart {
  text: string;
  marked: boolean;
}

/**
 * Splits a snippet at its markers. The text stays text: the caller draws the marked parts with
 * `<mark>` and everything else as plain strings, so nothing in a snippet is ever read as HTML.
 * Unbalanced markers are tolerated and never shown.
 */
export function snippetParts(snippet: string): SnippetPart[] {
  const parts: SnippetPart[] = [];
  let marked = false;
  let buffer = '';
  const flush = () => {
    if (buffer) parts.push({ text: buffer, marked });
    buffer = '';
  };
  for (const char of snippet) {
    if (char === MARK_START) {
      flush();
      marked = true;
    } else if (char === MARK_END) {
      flush();
      marked = false;
    } else {
      buffer += char;
    }
  }
  flush();
  return parts;
}
