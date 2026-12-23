/** How untrusted content is shown inside the visual editor, and what pasting may bring. */
import { Fragment, Slice, type Node } from '@milkdown/kit/prose/model';
import type { MarkViewConstructor, NodeViewConstructor } from '@milkdown/kit/prose/view';
import { safeUrl } from '../../../components/Markdown';
import { t } from '../../../i18n';

/** A link in the editor never navigates, and an unsafe address is not even written. */
const link: MarkViewConstructor = (mark) => {
  const dom = document.createElement('a');
  const href = safeUrl(String(mark.attrs.href));
  if (href) dom.setAttribute('href', href);
  dom.setAttribute('rel', 'noopener noreferrer');
  dom.title = String(mark.attrs.href);
  dom.addEventListener('click', (event) => event.preventDefault());
  return { dom, contentDOM: dom };
};

/** Images are never fetched, as in the rendered view: their alternative text stands for them. */
const image: NodeViewConstructor = (node) => {
  const dom = document.createElement('span');
  const alt = String(node.attrs.alt ?? '');
  dom.textContent = alt ? t('markdown.image', { alt }) : t('markdown.imageNoAlt');
  return { dom };
};

export const markViews = { link };
export const nodeViews = { image };

function cleanFragment(fragment: Fragment): Fragment {
  const nodes: Node[] = [];
  fragment.forEach((node) => {
    if (node.isText) {
      nodes.push(
        node.mark(
          node.marks.filter(
            (mark) => mark.type.name !== 'link' || safeUrl(String(mark.attrs.href)) !== '',
          ),
        ),
      );
    } else if (node.type.name !== 'html') nodes.push(node.copy(cleanFragment(node.content)));
  });
  return Fragment.fromArray(nodes);
}

/** Pasted rich text loses raw HTML and links with unsafe addresses. */
export const cleanPasted = (slice: Slice): Slice =>
  new Slice(cleanFragment(slice.content), slice.openStart, slice.openEnd);
