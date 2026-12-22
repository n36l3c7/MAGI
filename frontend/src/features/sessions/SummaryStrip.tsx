import { useQuery } from '@tanstack/react-query';
import { useId, useState } from 'react';
import { Link } from 'react-router-dom';
import { queryKeys } from '../../api/keys';
import { sessionsApi } from '../../api/resources';
import type { SessionSummary, Uuid } from '../../api/types';
import { Button, ContextMenu, useContextMenu, type MenuItem } from '../../components';
import { t } from '../../i18n';
import { resourcePaths } from '../resources/paths';
import type { CitationInfo } from './AnswerMarkdown';
import styles from './Thread.module.css';

export function useSessionSummary(sessionId: Uuid, enabled: boolean) {
  return useQuery({
    queryKey: queryKeys.sessionSummary(sessionId),
    queryFn: async ({ signal }) => (await sessionsApi.summary(sessionId, { signal })).summary,
    enabled,
    retry: false,
  });
}

interface Props {
  summary: SessionSummary;
  onCopy: (text: string) => void;
  /** The context menu of a source link: the same one as a citation's. */
  bindSource: ReturnType<typeof useContextMenu<CitationInfo>>['bind'];
}

/** Where the summarized turns end: folded, and said to be written by a model. */
export function SummaryStrip({ summary, onCopy, bindSource }: Props) {
  const [open, setOpen] = useState(false);
  const body = useId();
  const menu = useContextMenu<SessionSummary>();
  const title = t('sessions.summary.title', { count: summary.turns });
  const items = (): MenuItem[] => [
    {
      id: 'toggle',
      label: t(open ? 'sessions.summary.hide' : 'sessions.summary.show'),
      onSelect: () => setOpen((value) => !value),
    },
    { id: 'copy', label: t('sessions.summary.copy'), onSelect: () => onCopy(summary.text) },
  ];
  return (
    <div className={styles.summary} {...menu.bind(summary)}>
      <Button
        variant="ghost"
        size="sm"
        aria-expanded={open}
        aria-controls={body}
        onClick={() => setOpen((value) => !value)}
      >
        {title}
      </Button>
      <div id={body} hidden={!open} className={styles.summaryBody}>
        <p className={styles.summaryNote}>
          {t('sessions.summary.byModel', { model: summary.model })}
        </p>
        <p className={styles.summaryText}>{summary.text}</p>
        {summary.sources.length > 0 ? (
          <ul className={styles.summarySources} aria-label={t('sessions.summary.sources')}>
            {summary.sources.map((source) => (
              <li key={`${source.document_id}-${source.version}`}>
                <Link
                  to={resourcePaths.document(source.document_id)}
                  {...bindSource({
                    label: '',
                    documentId: source.document_id,
                    version: source.version,
                    title: source.title,
                  })}
                >
                  {source.title} · {t('sessions.reader.version', { number: source.version })}
                </Link>
              </li>
            ))}
          </ul>
        ) : null}
      </div>
      <ContextMenu menu={menu} items={items} label={t('sessions.summary.menu')} />
    </div>
  );
}
