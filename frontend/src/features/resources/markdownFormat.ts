export type FormatKind = 'bold' | 'italic' | 'heading' | 'link' | 'code' | 'list' | 'quote';

export interface FormatResult {
  value: string;
  selectionStart: number;
  selectionEnd: number;
}

function wrap(
  value: string,
  start: number,
  end: number,
  before: string,
  after: string,
  placeholder: string,
): FormatResult {
  const selected = value.slice(start, end) || placeholder;
  const next = value.slice(0, start) + before + selected + after + value.slice(end);
  return {
    value: next,
    selectionStart: start + before.length,
    selectionEnd: start + before.length + selected.length,
  };
}

/** Puts `prefix` at the start of every line touched by the selection. */
function prefixLines(
  value: string,
  start: number,
  end: number,
  prefix: (index: number) => string,
): FormatResult {
  const lineStart = value.lastIndexOf('\n', start - 1) + 1;
  const lineEndIndex = value.indexOf('\n', end);
  const lineEnd = lineEndIndex === -1 ? value.length : lineEndIndex;
  const block = value.slice(lineStart, lineEnd);
  const changed = block
    .split('\n')
    .map((line, index) => prefix(index) + line)
    .join('\n');
  return {
    value: value.slice(0, lineStart) + changed + value.slice(lineEnd),
    selectionStart: lineStart,
    selectionEnd: lineStart + changed.length,
  };
}

/** Basic Markdown syntax around the selection of a text area. Pure, so it can be tested. */
export function applyFormat(
  value: string,
  start: number,
  end: number,
  kind: FormatKind,
  placeholders: Record<FormatKind, string>,
): FormatResult {
  switch (kind) {
    case 'bold':
      return wrap(value, start, end, '**', '**', placeholders.bold);
    case 'italic':
      return wrap(value, start, end, '_', '_', placeholders.italic);
    case 'code':
      return wrap(value, start, end, '`', '`', placeholders.code);
    case 'link': {
      const result = wrap(value, start, end, '[', '](https://)', placeholders.link);
      return result;
    }
    case 'heading':
      return prefixLines(value, start, end, () => '## ');
    case 'list':
      return prefixLines(value, start, end, () => '- ');
    case 'quote':
      return prefixLines(value, start, end, () => '> ');
  }
}
