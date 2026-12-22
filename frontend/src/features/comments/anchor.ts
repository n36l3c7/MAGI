/**
 * A commented passage: the quoted text of the rendered document and what surrounds it.
 * Offsets are over the container's `textContent`, both when it is taken and when it is
 * looked for, so block boundaries cannot make the two differ.
 */
import type { CommentAnchor } from '../../api/types';

const QUOTE_MAX = 1000;
const CONTEXT = 60;

function offsetOf(container: Node, node: Node, offset: number): number {
  const range = document.createRange();
  range.setStart(container, 0);
  range.setEnd(node, offset);
  return range.toString().length;
}

/** The anchor of what is selected inside `container`, or null when nothing there is. */
export function anchorFromSelection(container: HTMLElement | null): CommentAnchor | null {
  const selection = window.getSelection();
  if (!container || !selection || selection.rangeCount === 0 || selection.isCollapsed) return null;
  const range = selection.getRangeAt(0);
  if (!container.contains(range.startContainer) || !container.contains(range.endContainer))
    return null;
  const text = container.textContent ?? '';
  let start = offsetOf(container, range.startContainer, range.startOffset);
  let end = offsetOf(container, range.endContainer, range.endOffset);
  while (start < end && /\s/.test(text.charAt(start))) start++;
  while (end > start && /\s/.test(text.charAt(end - 1))) end--;
  if (end <= start) return null;
  end = Math.min(end, start + QUOTE_MAX);
  return {
    quote: text.slice(start, end),
    prefix: text.slice(Math.max(0, start - CONTEXT), start),
    suffix: text.slice(end, end + CONTEXT),
  };
}

function shared(a: string, b: string, fromEnd: boolean): number {
  let n = 0;
  while (
    n < a.length &&
    n < b.length &&
    a.charAt(fromEnd ? a.length - 1 - n : n) === b.charAt(fromEnd ? b.length - 1 - n : n)
  ) {
    n++;
  }
  return n;
}

/** Where the quote starts in `text`: the occurrence whose surroundings fit best, or -1. */
export function findQuote(text: string, anchor: CommentAnchor): number {
  let best = -1;
  let score = -1;
  for (let at = text.indexOf(anchor.quote); at >= 0; at = text.indexOf(anchor.quote, at + 1)) {
    const value =
      shared(text.slice(0, at), anchor.prefix, true) +
      shared(text.slice(at + anchor.quote.length), anchor.suffix, false);
    if (value > score) {
      best = at;
      score = value;
    }
  }
  return best;
}

/** The elements of `container` that hold the passage; empty when it is not there any more. */
export function passageElements(container: HTMLElement, anchor: CommentAnchor): HTMLElement[] {
  const start = findQuote(container.textContent ?? '', anchor);
  if (start < 0) return [];
  const end = start + anchor.quote.length;
  const found: HTMLElement[] = [];
  const walker = document.createTreeWalker(container, NodeFilter.SHOW_TEXT);
  let at = 0;
  for (let node = walker.nextNode(); node; node = walker.nextNode()) {
    const length = node.textContent?.length ?? 0;
    const parent = node.parentElement;
    if (at + length > start && at < end && parent && node.textContent?.trim()) {
      if (!found.includes(parent)) found.push(parent);
    }
    at += length;
  }
  return found;
}
