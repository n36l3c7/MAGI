import { useCallback, useMemo, type ReactNode } from 'react';
import { Link } from 'react-router-dom';
import type { AnswerEntity } from '../../api/types';
import type { ContextMenuHandlers } from '../../components';
import { Markdown, Tooltip } from '../../components';
import { t } from '../../i18n';
import { entityPaths } from '../entities/paths';
import styles from './AnswerMarkdown.module.css';

/** A source cited by an answer, as the thread knows it. */
export interface CitationInfo {
  label: string;
  documentId: string;
  version: number;
  title: string;
  /** Section of the document (heading path), when the server knows it. */
  section?: string | undefined;
  /** Set when the document is past its review date. */
  review?: string | undefined;
}

interface AnswerMarkdownProps {
  /** Untrusted model output. */
  children: string;
  citations?: readonly CitationInfo[];
  onOpenCitation?: (citation: CitationInfo) => void;
  /** Context-menu handlers for a chip (right click, Shift+F10). */
  bindCitation?: (citation: CitationInfo) => ContextMenuHandlers;
  /** Indicators of the cited documents: where the text writes one, it links to its page. */
  entities?: readonly AnswerEntity[] | undefined;
  bindEntity?: (entity: { type: string; value: string }) => ContextMenuHandlers;
}

/**
 * Renders an answer with the shared Markdown (same sanitising rules) and draws `[S1]`
 * markers as chips tied to that answer's citations. A marker without a matching
 * citation stays plain text.
 */
export function AnswerMarkdown({
  children,
  citations = [],
  onOpenCitation,
  bindCitation,
  entities,
  bindEntity,
}: AnswerMarkdownProps) {
  const byLabel = useMemo(() => new Map(citations.map((c) => [c.label, c])), [citations]);
  const labels = useMemo(() => [...byLabel.keys()], [byLabel]);
  const render = useCallback(
    (label: string) => {
      const citation = byLabel.get(label);
      if (!citation) return `[${label}]`;
      const where = citation.section ? `${citation.title} — ${citation.section}` : citation.title;
      return (
        <Tooltip text={where}>
          <button
            type="button"
            className={styles.chip}
            aria-label={t('sessions.chat.citationChip', {
              label: citation.label,
              title: citation.title,
            })}
            onClick={() => onOpenCitation?.(citation)}
            {...bindCitation?.(citation)}
          >
            [{citation.label}]
          </button>
        </Tooltip>
      );
    },
    [byLabel, onOpenCitation, bindCitation],
  );
  const marks = useMemo(
    () =>
      entities && entities.length > 0
        ? {
            items: entities,
            render: (entity: { type: string; value: string }, content: ReactNode) => (
              <Link
                to={entityPaths.entity(entity.type, entity.value)}
                className={styles.entity}
                {...bindEntity?.(entity)}
              >
                {content}
              </Link>
            ),
          }
        : null,
    [entities, bindEntity],
  );
  return (
    <Markdown citations={{ labels, render }} {...(marks ? { entities: marks } : {})}>
      {children}
    </Markdown>
  );
}
