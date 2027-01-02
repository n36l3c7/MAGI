import { useQuery } from '@tanstack/react-query';
import { useState } from 'react';
import { queryKeys } from '../../api/keys';
import { sessionsApi } from '../../api/resources';
import type { ContextItem, MessageContext } from '../../api/types';
import {
  AtFieldMark,
  Badge,
  Button,
  Card,
  ContextMenu,
  DataTable,
  Dialog,
  Skeleton,
  Tag,
  useContextMenu,
  type Column,
} from '../../components';
import { t } from '../../i18n';
import { formatNumber } from '../../lib/format';
import { reviewNote } from '../reviews/reviewNote';
import { apiErrorText } from './errors';
import { PanelBoundary } from './PanelBoundary';
import { toolLabel } from './tools/labels';
import {
  attachmentExclusionText,
  isAttachmentExclusion,
  isTlpExclusion,
  isToolExclusion,
  tlpExclusionText,
} from './atField';
import styles from './ContextView.module.css';

interface Props {
  sessionId: string;
  messageId: string | null;
  onClose: () => void;
}

/** "Contesto": exactly what was sent to the model for one answer. */
export function ContextView({ sessionId, messageId, onClose }: Props) {
  return (
    <Dialog
      open={messageId !== null}
      onClose={onClose}
      variant="wide"
      title={t('sessions.context.title')}
    >
      <PanelBoundary name={t('sessions.context.title')}>
        {messageId ? <ContextBody sessionId={sessionId} messageId={messageId} /> : null}
      </PanelBoundary>
    </Dialog>
  );
}

function ContextBody({ sessionId, messageId }: { sessionId: string; messageId: string }) {
  const query = useQuery({
    queryKey: queryKeys.messageContext(messageId),
    queryFn: ({ signal }) => sessionsApi.messageContext(sessionId, messageId, { signal }),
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

const PARTS = [
  'instructions',
  'template_instructions',
  'personal_instructions',
  'pinned',
  'retrieved',
  'summary',
  'history',
  'question',
  'attachments',
  'tools',
  'tool_results',
] as const;
type Part = (typeof PARTS)[number];

/** Shown only when something of the kind was sent. */
const OPTIONAL_PARTS: ReadonlySet<Part> = new Set([
  'summary',
  'template_instructions',
  'personal_instructions',
  'attachments',
  'tools',
  'tool_results',
]);

interface PartRow {
  key: Part | 'total';
  label: string;
  tokens: number;
}

function formatScore(value: unknown): string {
  return typeof value === 'number' ? value.toFixed(3) : String(value);
}

export function ContextDetails({ context }: { context: MessageContext }) {
  const { composition } = context;
  const menu = useContextMenu<number>();
  // The sources whose text is shown, by position.
  const [shownText, setShownText] = useState<ReadonlySet<number>>(new Set());
  const showText = (ordinal: number, open: boolean) =>
    setShownText((current) => {
      if (current.has(ordinal) === open) return current;
      const next = new Set(current);
      if (open) next.add(ordinal);
      else next.delete(ordinal);
      return next;
    });
  // The summary is a part only when one was sent.
  const parts = PARTS.filter((key) => !OPTIONAL_PARTS.has(key) || (composition[key] ?? 0) > 0);
  const summary = context.summary ?? null;
  const excluded = context.at_field_excluded.length > 0 ? 1 : 0;
  const cardsBefore = 1 + excluded + ((composition.warnings ?? []).length > 0 ? 1 : 0);
  const rows: PartRow[] = [
    ...parts.map((key) => ({
      key,
      label:
        key === 'tools' || key === 'tool_results'
          ? t(`tools.context.parts.${key}`)
          : t(`sessions.context.parts.${key}`),
      tokens: composition[key] ?? 0,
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
            {(i.step ?? 1) > 1 ? ` · ${t('tools.context.step', { number: i.step ?? 1 })}` : ''}
          </span>
          {i.review_overdue ? <Badge tone="solid">{reviewNote(i)}</Badge> : null}
          <details
            className={styles.details}
            open={shownText.has(i.ordinal)}
            onToggle={(event) => showText(i.ordinal, event.currentTarget.open)}
          >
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
                {name === 'rerank_score' ? 'rerank' : name} {formatScore(value)}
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
          provider: context.provider ?? '—',
          model: context.model ?? '—',
          budget: context.budget_tokens === null ? '—' : formatNumber(context.budget_tokens),
        })}
      </p>
      {context.personal_instructions === true ? (
        <p className={styles.note}>{t('sessions.context.personalInstructions')}</p>
      ) : null}

      <Card index={1} title={t('sessions.context.composition')} className={styles.card}>
        <div className={styles.bar} aria-hidden="true">
          {parts.map((key) => (
            <span
              key={key}
              className={styles.segment}
              data-part={key}
              style={{ width: `${((composition[key] ?? 0) / total) * 100}%` }}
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
      </Card>

      {context.at_field_excluded.length > 0 ? (
        <Card
          index={2}
          title={
            <AtFieldMark size={24} rings={context.at_field_excluded.length} state="raised">
              {t('sessions.context.atField')}
            </AtFieldMark>
          }
          className={styles.card}
        >
          <ul className={styles.plainList}>
            {context.at_field_excluded.map((c) => (
              <li key={`${c.reason ?? 'collection'}-${c.id}`}>
                {isTlpExclusion(c)
                  ? tlpExclusionText(c)
                  : isAttachmentExclusion(c)
                    ? attachmentExclusionText(c)
                    : isToolExclusion(c)
                      ? t('tools.context.toolExcluded', { name: toolLabel(c.id, c.name) })
                      : c.name}
              </li>
            ))}
          </ul>
        </Card>
      ) : null}

      {warnings.length > 0 ? (
        <Card
          index={context.at_field_excluded.length > 0 ? 3 : 2}
          title={t('sessions.context.warnings')}
          className={styles.card}
        >
          <ul className={styles.plainList}>
            {warnings.map((w) => (
              <li key={w}>{w}</li>
            ))}
          </ul>
        </Card>
      ) : null}

      {summary ? (
        <Card
          index={cardsBefore + 1}
          title={t('sessions.context.summaryTitle')}
          className={styles.card}
        >
          <p className={styles.note}>
            {t('sessions.context.summaryNote', { model: summary.model, count: summary.turns })}
          </p>
          <pre className={styles.pre}>{summary.text}</pre>
        </Card>
      ) : null}

      <Card
        index={cardsBefore + (summary ? 2 : 1)}
        title={t('sessions.context.itemsTitle')}
        className={styles.card}
      >
        <DataTable
          caption={t('sessions.context.itemsCaption')}
          columns={columns}
          rows={context.items}
          getRowKey={(i) => `${i.ordinal}`}
          getRowProps={(i) => ({ ...menu.bind(i.ordinal), tabIndex: 0 })}
          empty={t('sessions.context.noItems')}
        />
        <ContextMenu
          menu={menu}
          label={t('sessions.menu.sourceLabel')}
          items={(ordinal) => [
            {
              id: 'text',
              label: t(
                shownText.has(ordinal)
                  ? 'sessions.context.items.hideText'
                  : 'sessions.context.items.showText',
              ),
              onSelect: () => showText(ordinal, !shownText.has(ordinal)),
            },
          ]}
        />
      </Card>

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
