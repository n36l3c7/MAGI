import { Markdown } from '../../components';

/** No citations: the Markdown component then also refuses in-page anchors. */
const SAFEST = { labels: [], render: () => null };

/** Text written by a person: limited Markdown, never HTML, no images, no jumps. */
export function CommentText({ children }: { children: string }) {
  return <Markdown citations={SAFEST}>{children}</Markdown>;
}
