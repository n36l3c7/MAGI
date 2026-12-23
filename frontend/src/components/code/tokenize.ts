/**
 * A small highlighter for untrusted code. One left-to-right pass: every step consumes at
 * least one character and nothing is rescanned, so the time grows linearly with the text.
 * The tokens put back together are exactly the input.
 */
import type { Language, StringRule } from './languages';

export type TokenType = 'plain' | 'keyword' | 'string' | 'comment' | 'number';

export interface Token {
  type: TokenType;
  text: string;
}

/** Beyond this size a block is shown without colours. */
export const HIGHLIGHT_LIMIT = 200_000;

const SPACE = /\s/;
const WORD = /[\p{L}\p{N}_]/u;
const DIGIT = /[0-9]/;
// Dots are separated by literal characters, so this cannot backtrack badly.
const NUMBER = /^(?:0x[0-9a-f]+|\d+(?:\.\d+)*(?:e\d+)?(?:ms|kb|mb|gb|[smhdwlu])?)$/i;
const TAG_NAME = /[\p{L}\p{N}_:.-]*/uy;

/** Where the string opened at `from` ends (exclusive). */
function stringEnd(code: string, from: number, rule: StringRule): number {
  let i = from + rule.open.length;
  while (i < code.length) {
    const char = code[i];
    if (char === rule.escape) i += 2;
    else if (code.startsWith(rule.close, i)) return i + rule.close.length;
    else if (char === '\n' && !rule.multiline) return i;
    else i += 1;
  }
  return code.length;
}

/** The end of a `key` written before `:` on the line starting at `from`, or -1. */
function keyEnd(code: string, from: number): number {
  for (let i = from; i < code.length; i += 1) {
    const char = code[i]!;
    if (char === '\n') return -1;
    if (char === '#' && (i === from || SPACE.test(code[i - 1]!))) return -1;
    if (char === ':' && (i + 1 >= code.length || SPACE.test(code[i + 1]!))) {
      return i > from ? i : -1;
    }
  }
  return -1;
}

function followedByColon(code: string, from: number): boolean {
  let i = from;
  while (i < code.length && SPACE.test(code[i]!)) i += 1;
  return code[i] === ':';
}

export function tokenize(code: string, language: Language): Token[] {
  if (code.length > HIGHLIGHT_LIMIT) return [{ type: 'plain', text: code }];
  const tokens: Token[] = [];
  let plainFrom = 0;
  let i = 0;
  let inTag = false;
  let lineStart = true;

  const push = (type: TokenType, end: number) => {
    if (i > plainFrom) tokens.push({ type: 'plain', text: code.slice(plainFrom, i) });
    tokens.push({ type, text: code.slice(i, end) });
    i = end;
    plainFrom = end;
  };
  const isWord = (char: string) => WORD.test(char) || (language.wordExtra?.includes(char) ?? false);

  while (i < code.length) {
    const char = code[i]!;

    if (language.lineKeys && lineStart) {
      // Indentation and list dashes come before the key.
      if (char === ' ' || char === '\t' || (char === '-' && code[i + 1] === ' ')) {
        i += 1;
        continue;
      }
      lineStart = false;
      if (char !== '"' && char !== "'" && char !== '\n') {
        const end = keyEnd(code, i);
        if (end !== -1) {
          push('keyword', end);
          continue;
        }
      }
    }
    if (char === '\n') {
      lineStart = true;
      i += 1;
      continue;
    }

    const block = language.blockComments.find(([open]) => code.startsWith(open, i));
    if (block) {
      const found = code.indexOf(block[1], i + block[0].length);
      push('comment', found === -1 ? code.length : found + block[1].length);
      continue;
    }
    if (
      language.lineComments.some((mark) => code.startsWith(mark, i)) &&
      (!language.commentNeedsSpace || i === 0 || SPACE.test(code[i - 1]!))
    ) {
      const found = code.indexOf('\n', i);
      push('comment', found === -1 ? code.length : found);
      continue;
    }

    if (language.markup) {
      if (char === '<') {
        const at = i + (code[i + 1] === '/' || code[i + 1] === '?' ? 2 : 1);
        TAG_NAME.lastIndex = at;
        const name = TAG_NAME.exec(code)?.[0] ?? '';
        if (name) {
          inTag = true;
          i = at;
          push('keyword', at + name.length);
          continue;
        }
      } else if (char === '>') {
        inTag = false;
      }
    }

    if (!language.markup || inTag) {
      const rule = language.strings.find(
        (candidate) =>
          code.startsWith(candidate.open, i) &&
          !(language.quoteNeedsBoundary && i > 0 && WORD.test(code[i - 1]!)),
      );
      if (rule) {
        const end = stringEnd(code, i, rule);
        push(language.stringKeys && followedByColon(code, end) ? 'keyword' : 'string', end);
        continue;
      }
    }

    if (!language.markup && isWord(char)) {
      const numeric = language.numbers && DIGIT.test(char);
      let end = i + 1;
      while (end < code.length) {
        const next = code[end]!;
        if (isWord(next)) end += 1;
        else if (numeric && next === '.' && DIGIT.test(code[end + 1] ?? '')) end += 1;
        else break;
      }
      const word = code.slice(i, end);
      if (numeric) {
        if (NUMBER.test(word)) push('number', end);
        else i = end;
      } else if (language.keywords.has(language.caseInsensitive ? word.toLowerCase() : word)) {
        push('keyword', end);
      } else {
        i = end;
      }
      continue;
    }

    i += 1;
  }
  if (code.length > plainFrom) tokens.push({ type: 'plain', text: code.slice(plainFrom) });
  return tokens;
}

/** The tokens of each line; every line but the last keeps its `\n`. */
export function splitLines(tokens: readonly Token[]): Token[][] {
  const lines: Token[][] = [[]];
  for (const { type, text } of tokens) {
    let from = 0;
    for (let at = text.indexOf('\n'); at !== -1; at = text.indexOf('\n', from)) {
      lines[lines.length - 1]!.push({ type, text: text.slice(from, at + 1) });
      lines.push([]);
      from = at + 1;
    }
    if (from < text.length) lines[lines.length - 1]!.push({ type, text: text.slice(from) });
  }
  return lines;
}
