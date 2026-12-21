import { useQuery } from '@tanstack/react-query';
import { queryKeys } from '../../api/keys';
import { sessionsApi } from '../../api/resources';
import type { ContextItem, MessageContext } from '../../api/types';
import {
  AtFieldMark,
  Badge,
  Button,
  DataTable,
  Dialog,
  Skeleton,
  Tag,
  type Column,
} from '../../components';
import { t } from '../../i18n';
import { formatNumber } from '../../lib/format';
import { apiErrorText } from './errors';
import { PanelBoundary } from './PanelBoundary';
import styles from './ContextView.module.css';

interface Props {
  messageId: string | null;
  onClose: () => void;
}

/** "Contesto": exactly what was sent to the model for one answer. */
export function ContextView({ messageId, onClose }: Props) {
  return (
    <Dialog
      open={messageId !== null}
      onClose={onClose}
      variant="wide"
      title={t('sessions.context.title')}
    >
      <PanelBoundary name={t('sessions.context.title')}>
        {messageId ? <ContextBody messageId={messageId} /> : null}
      </PanelBoundary>
    </Dialog>
  );
}

function ContextBody({ messageId }: { messageId: string }) {
  const query = useQuery({
    queryKey: queryKeys.messageContext(messageId),
    queryFn: ({ signal }) => sessionsApi.messageContext(messageId, { signal }),
    retry: false,
  });
  if (query.isPending) {
    return (
      <div aria-busy="true" className={styles.stack}>
        <Skeleton className={styles.skeleton} />
        <Skeleton className={styles.skeleton} />
      </div>
    );
  }
  if (query.isError) {
    return (
      <div role="alert">
        <p>{apiErrorText(query.error)}</p>
        <Button onClick={() => void query.refetch()}>{t('common.retry')}</Button>
      </div>
    );
  }
  return <ContextDetails context={query.data} />;
}

const PARTS = ['instructions', 'pinned', 'retrieved', 'history', 'question'] as const;
type Part = (typeof PARTS)[number];

interface PartRow {
  key: Part | 'total';
  label: string;
  tokens: number;
}

function formatScore(value: unknown): string {
  return typeof value === 'number' ? value.toFixed(3) : String(value);
}

function ContextDetails({ context }: { context: MessageContext }) {
  const { composition } = context;
  const rows: PartRow[] = [
    ...PARTS.map((key) => ({
      key,
      label: t(`sessions.context.parts.${key}`),
      tokens: composition[key],
    })),
    { key: 'total', label: t('sessions.context.parts.total'), tokens: composition.total },
  ];
  const total = Math.max(composition.total, 1);
  const warnings = composition.warnings ?? [];

  const columns: Column<ContextItem>[] = [
    { key: 'label', header: t('sessions.context.items.label'), mono: true, render: (i) => i.label },
    {
      key: 'origin',
      header: t('sessions.context.items.origin'),
      render: (i) =>
        i.origin === 'pinned'
          ? t('sessions.context.origin.pinned')
          : t('sessions.context.origin.retrieved'),
    },
    {
      key: 'source',
      header: t('sessions.context.items.source'),
      render: (i) => (
        <div className={styles.source}>
          <span className={styles.docTitle}>{i.title}</span>
          {i.heading_path ? <span className={styles.section}>{i.heading_path}</span> : null}
          <span className={styles.section}>
            {t('sessions.reader.version', { number: i.version })}
          </span>
          <details className={styles.details}>
            <summary>{t('sessions.context.items.showText')}</summary>
            <pre className={styles.pre}>{i.content}</pre>
          </details>
        </div>
      ),
    },
    {
      key: 'reasons',
      header: t('sessions.context.items.reasons'),
      render: (i) =>
        i.reasons.length === 0 ? (
          '—'
        ) : (
          <span className={styles.tags}>
            {i.reasons.map((reason) => (
              <Tag key={reason}>{reason}</Tag>
            ))}
          </span>
        ),
    },
    {
      key: 'scores',
      header: t('sessions.context.items.scores'),
      mono: true,
      render: (i) => {
        const entries = Object.entries(i.scores);
        return entries.length === 0 ? (
          '—'
        ) : (
          <ul className={styles.scores}>
            {entries.map(([name, value]) => (
              <li key={name}>
                {name} {formatScore(value)}
              </li>
            ))}
          </ul>
        );
      },
    },
    {
      key: 'tokens',
      header: t('sessions.context.items.tokens'),
      mono: true,
      align: 'right',
      render: (i) => formatNumber(i.token_count),
    },
    {
      key: 'cited',
      header: t('sessions.context.items.cited'),
      render: (i) =>
        i.cited ? (
          <Badge tone="solid">{t('sessions.context.cited')}</Badge>
        ) : (
          <Badge tone="muted" className={styles.notCited}>
            {t('sessions.context.notCited')}
          </Badge>
        ),
    },
  ];

  return (
    <div className={styles.stack}>
      <p className={styles.meta}>
        {t('sessions.context.meta', {
          provider: context.provider,
          model: context.model,
          budget: formatNumber(context.budget_tokens),
        })}
      </p>

      <section aria-labelledby="context-composition" className={styles.stack}>
        <h3 id="context-composition" className={styles.heading}>
          {t('sessions.context.composition')}
        </h3>
        <div className={styles.bar} aria-hidden="true">
          {PARTS.map((key) => (
            <span
              key={key}
              className={styles.segment}
              data-part={key}
              style={{ width: `${(composition[key] / total) * 100}%` }}
            />
          ))}
        </div>
        <DataTable
          caption={t('sessions.context.compositionCaption')}
          columns={[
            {
              key: 'part',
              header: t('sessions.context.part'),
              render: (r: PartRow) => (
                <span className={styles.partName}>
                  {r.key !== 'total' ? (
                    <span className={styles.swatch} data-part={r.key} aria-hidden="true" />
                  ) : null}
                  {r.label}
                </span>
              ),
            },
            {
              key: 'tokens',
              header: t('sessions.context.tokens'),
              align: 'right',
              mono: true,
              render: (r: PartRow) => formatNumber(r.tokens),
            },
          ]}
          rows={rows}
          getRowKey={(r) => r.key}
        />
      </section>

      {context.at_field_excluded.length > 0 ? (
        <section aria-labelledby="context-atfield" className={styles.stack}>
          <h3 id="context-atfield" className={styles.heading}>
            <AtFieldMark>{t('sessions.context.atField')}</AtFieldMark>
          </h3>
          <ul className={styles.plainList}>
            {context.at_field_excluded.map((c) => (
              <li key={c.id}>{c.name}</li>
            ))}
          </ul>
        </section>
      ) : null}

      {warnings.length > 0 ? (
        <section aria-labelledby="context-warnings" className={styles.stack}>
          <h3 id="context-warnings" className={styles.heading}>
            {t('sessions.context.warnings')}
          </h3>
          <ul className={styles.plainList}>
            {warnings.map((w) => (
              <li key={w}>{w}</li>
            ))}
          </ul>
        </section>
      ) : null}

      <section aria-labelledby="context-items" className={styles.stack}>
        <h3 id="context-items" className={styles.heading}>
          {t('sessions.context.itemsTitle')}
        </h3>
        <DataTable
          caption={t('sessions.context.itemsCaption')}
          columns={columns}
          rows={context.items}
          getRowKey={(i) => `${i.ordinal}`}
          empty={t('sessions.context.noItems')}
        />
      </section>

      {context.prompt_withheld && context.system_prompt === null && context.user_turn === null ? (
        <p className={styles.note}>{t('sessions.context.promptWithheld')}</p>
      ) : context.system_prompt !== null || context.user_turn !== null ? (
        <details className={styles.prompt}>
          <summary>{t('sessions.context.prompt')}</summary>
          {context.system_prompt !== null ? (
            <>
              <h4 className={styles.heading}>{t('sessions.context.systemPrompt')}</h4>
              <pre className={styles.pre}>{context.system_prompt}</pre>
            </>
          ) : null}
          {context.user_turn !== null ? (
            <>
              <h4 className={styles.heading}>{t('sessions.context.userTurn')}</h4>
              <pre className={styles.pre}>{context.user_turn}</pre>
            </>
          ) : null}
        </details>
      ) : null}
    </div>
  );
}
