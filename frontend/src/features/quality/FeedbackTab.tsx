import { keepPreviousData, useMutation, useQuery } from '@tanstack/react-query';
import { useMemo, useState } from 'react';
import { Link, useNavigate, useSearchParams } from 'react-router-dom';
import { usePermissions } from '../../api/auth';
import { queryKeys } from '../../api/keys';
import { evaluationApi, feedbackApi } from '../../api/resources';
import {
  PERMISSIONS,
  type EvalCaseBody,
  type FeedbackItem,
  type FeedbackListParams,
  type FeedbackRating,
  type FeedbackReason,
} from '../../api/types';
import {
  Badge,
  Button,
  Card,
  ContextMenu,
  DataTable,
  FilterBar,
  Pagination,
  Select,
  RouteProgress,
  Skeleton,
  TextField,
  useContextMenu,
  useToast,
  type Column,
  type MenuItem,
} from '../../components';
import { t } from '../../i18n';
import { formatDateTime, formatNumber } from '../../lib/format';
import { useDebounced } from '../../lib/useDebounced';
import { Readouts } from '../governance';
import { qualityErrorText } from './errors';
import { isApiError } from '../../api/errors';
import { sessionPath } from '../sessions/links';
import { CaseDialog } from './CaseDialog';
import { FEEDBACK_REASONS, groundingLabel, reasonLabel } from './labels';
import styles from './Quality.module.css';

const PAGE_SIZE = 25;

const hasRating = (v: string | null): v is FeedbackRating => v === 'up' || v === 'down';
const hasReason = (v: string | null): v is FeedbackReason =>
  FEEDBACK_REASONS.includes(v as FeedbackReason);

function useFilters() {
  const [params, setParams] = useSearchParams();
  const rating = params.get('rating');
  const reason = params.get('reason');
  const filters: {
    rating: FeedbackRating | '';
    reason: FeedbackReason | '';
    provider: string;
    from: string;
    to: string;
    offset: number;
  } = {
    rating: hasRating(rating) ? rating : '',
    reason: hasReason(reason) ? reason : '',
    provider: params.get('provider') ?? '',
    from: params.get('from') ?? '',
    to: params.get('to') ?? '',
    offset: Math.max(0, Number(params.get('o')) || 0),
  };
  const update = (changes: Record<string, string | null>, keepOffset = false) =>
    setParams(
      (current) => {
        const next = new URLSearchParams(current);
        for (const [key, value] of Object.entries(changes)) {
          if (value === null || value === '') next.delete(key);
          else next.set(key, value);
        }
        if (!keepOffset) next.delete('o');
        return next;
      },
      { replace: true },
    );
  return { filters, update };
}

/** `Riscontri`: what people said about the answers, by model and one by one. */
export function FeedbackTab() {
  const navigate = useNavigate();
  const toast = useToast();
  const { has } = usePermissions();
  const canCreateCase = has(PERMISSIONS.evaluationManage);
  const { filters, update } = useFilters();
  const [text, setText] = useState('');
  const [draft, setDraft] = useState<Partial<EvalCaseBody> | null>(null);
  const menu = useContextMenu<FeedbackItem>();

  // The server searches every entry, not only the page shown.
  const q = useDebounced(text.trim().slice(0, 200), 250);
  const range = {
    ...(filters.from ? { from: filters.from } : {}),
    ...(filters.to ? { to: filters.to } : {}),
  };
  const summary = useQuery({
    queryKey: queryKeys.feedbackSummary(range),
    queryFn: ({ signal }) => feedbackApi.summary(range, { signal }),
    retry: false,
  });
  const params: FeedbackListParams = {
    ...(filters.rating ? { rating: filters.rating } : {}),
    ...(filters.reason ? { reason: filters.reason } : {}),
    ...(filters.provider ? { provider: filters.provider } : {}),
    ...range,
    ...(q ? { q } : {}),
    limit: PAGE_SIZE,
    offset: filters.offset,
  };
  const list = useQuery({
    queryKey: queryKeys.feedbackList(params),
    queryFn: ({ signal }) => feedbackApi.list(params, { signal }),
    retry: false,
    placeholderData: keepPreviousData,
  });

  const makeCase = useMutation({
    mutationFn: (item: FeedbackItem) => evaluationApi.caseFromFeedback(item.id),
    onSuccess: setDraft,
    onError: (error) =>
      toast.show(
        // A refusal with a reason says it; anything else is the generic failure.
        isApiError(error) && error.code === 'incident_session'
          ? qualityErrorText(error)
          : t('quality.feedback.createCaseFailed'),
      ),
  });

  const providers = useMemo(() => {
    const names = new Set((summary.data ?? []).map((row) => row.provider));
    if (filters.provider) names.add(filters.provider);
    return [...names].sort();
  }, [summary.data, filters.provider]);

  const rows = list.data?.items ?? [];

  const columns: Column<FeedbackItem>[] = [
    {
      key: 'date',
      header: t('quality.feedback.columns.date'),
      render: (item) => formatDateTime(item.created_at),
    },
    { key: 'author', header: t('quality.feedback.columns.author'), render: (i) => i.author_name },
    {
      key: 'rating',
      header: t('quality.feedback.columns.rating'),
      render: (i) => <Badge>{t(`quality.feedback.ratings.${i.rating}`)}</Badge>,
    },
    {
      key: 'reasons',
      header: t('quality.feedback.columns.reasons'),
      render: (i) =>
        i.reasons.length > 0 ? i.reasons.map(reasonLabel).join(', ') : t('quality.common.none'),
    },
    {
      key: 'session',
      header: t('quality.feedback.columns.session'),
      render: (i) => (
        <Link to={`${sessionPath(i.session_id)}#message-${encodeURIComponent(i.message_id)}`}>
          {i.session_title}
        </Link>
      ),
    },
    {
      key: 'question',
      header: t('quality.feedback.columns.question'),
      render: (i) => <span className={styles.excerpt}>{i.question_excerpt}</span>,
    },
    {
      key: 'model',
      header: t('quality.feedback.columns.model'),
      mono: true,
      render: (i) => [i.provider, i.model].filter(Boolean).join(' · ') || t('quality.common.none'),
    },
    {
      key: 'grounding',
      header: t('quality.feedback.columns.grounding'),
      render: (i) => groundingLabel(i.grounding),
    },
  ];

  const open = (item: FeedbackItem) =>
    void navigate(`${sessionPath(item.session_id)}#message-${encodeURIComponent(item.message_id)}`);

  const items = (item: FeedbackItem): MenuItem[] => [
    { id: 'open', label: t('quality.feedback.menu.open'), onSelect: () => open(item) },
    ...(canCreateCase
      ? [
          {
            id: 'case',
            label: t('quality.feedback.menu.createCase'),
            onSelect: () => makeCase.mutate(item),
          },
        ]
      : []),
    ...(item.note
      ? [
          {
            id: 'copy-note',
            label: t('quality.feedback.menu.copyNote'),
            separated: true,
            onSelect: () => {
              void navigator.clipboard
                ?.writeText(item.note ?? '')
                .then(() => toast.show(t('quality.feedback.menu.noteCopied')));
            },
          },
        ]
      : []),
  ];

  const active = [
    ...(filters.rating
      ? [
          {
            id: 'rating',
            label: `${t('quality.feedback.filters.rating')}: ${t(`quality.feedback.ratings.${filters.rating}`)}`,
            onRemove: () => update({ rating: null }),
          },
        ]
      : []),
    ...(filters.reason
      ? [
          {
            id: 'reason',
            label: `${t('quality.feedback.filters.reason')}: ${reasonLabel(filters.reason)}`,
            onRemove: () => update({ reason: null }),
          },
        ]
      : []),
    ...(filters.provider
      ? [
          {
            id: 'provider',
            label: `${t('quality.feedback.filters.provider')}: ${filters.provider}`,
            onRemove: () => update({ provider: null }),
          },
        ]
      : []),
    ...(filters.from
      ? [
          {
            id: 'from',
            label: `${t('quality.feedback.filters.from')}: ${filters.from}`,
            onRemove: () => update({ from: null }),
          },
        ]
      : []),
    ...(filters.to
      ? [
          {
            id: 'to',
            label: `${t('quality.feedback.filters.to')}: ${filters.to}`,
            onRemove: () => update({ to: null }),
          },
        ]
      : []),
  ];

  return (
    <div className={styles.stack}>
      <section aria-labelledby="feedback-summary">
        <h2 id="feedback-summary" className={styles.sectionTitle}>
          {t('quality.feedback.summaryTitle')}
        </h2>
        {summary.isPending ? (
          <Skeleton />
        ) : summary.isError ? (
          <p role="alert">{qualityErrorText(summary.error)}</p>
        ) : summary.data.length === 0 ? (
          <p className={styles.muted}>{t('quality.feedback.summaryEmpty')}</p>
        ) : (
          <ul className={styles.summary}>
            {summary.data.map((row) => (
              <li key={`${row.provider}/${row.model}`}>
                <Card title={`${row.provider} · ${row.model}`} headingLevel={3}>
                  <Readouts
                    items={[
                      { label: t('quality.feedback.up'), value: formatNumber(row.up) },
                      { label: t('quality.feedback.down'), value: formatNumber(row.down) },
                    ]}
                  />
                </Card>
              </li>
            ))}
          </ul>
        )}
      </section>

      <FilterBar
        searchLabel={t('quality.feedback.searchLabel')}
        placeholder={t('quality.feedback.searchPlaceholder')}
        search={text}
        onSearchChange={(value) => {
          setText(value);
          update({});
        }}
        filters={
          <div className={styles.filters}>
            <Select
              label={t('quality.feedback.filters.rating')}
              value={filters.rating}
              options={[
                { value: '', label: t('quality.feedback.filters.anyRating') },
                { value: 'up', label: t('quality.feedback.ratings.up') },
                { value: 'down', label: t('quality.feedback.ratings.down') },
              ]}
              onChange={(e) => update({ rating: e.target.value })}
            />
            <Select
              label={t('quality.feedback.filters.reason')}
              value={filters.reason}
              options={[
                { value: '', label: t('quality.feedback.filters.anyReason') },
                ...FEEDBACK_REASONS.map((value) => ({ value, label: reasonLabel(value) })),
              ]}
              onChange={(e) => update({ reason: e.target.value })}
            />
            <Select
              label={t('quality.feedback.filters.provider')}
              value={filters.provider}
              options={[
                { value: '', label: t('quality.feedback.filters.anyProvider') },
                ...providers.map((value) => ({ value, label: value })),
              ]}
              onChange={(e) => update({ provider: e.target.value })}
            />
            <div className={styles.dates}>
              <TextField
                type="date"
                label={t('quality.feedback.filters.from')}
                value={filters.from}
                onChange={(e) => update({ from: e.target.value })}
              />
              <TextField
                type="date"
                label={t('quality.feedback.filters.to')}
                value={filters.to}
                onChange={(e) => update({ to: e.target.value })}
              />
            </div>
          </div>
        }
        active={active}
        onClear={() => {
          setText('');
          update({ rating: null, reason: null, provider: null, from: null, to: null });
        }}
      />

      {list.isError ? (
        <div role="alert" className={styles.notice}>
          <p>{qualityErrorText(list.error)}</p>
          <Button onClick={() => void list.refetch()}>{t('common.retry')}</Button>
        </div>
      ) : list.isPending ? (
        <RouteProgress section={t('quality.tabs.feedback')} />
      ) : (
        <>
          <DataTable
            caption={t('quality.feedback.tableCaption')}
            columns={columns}
            rows={rows}
            getRowKey={(item) => item.id}
            empty={t('quality.feedback.empty')}
            getRowProps={(item) => {
              const bound = menu.bind(item);
              return {
                ...bound,
                tabIndex: 0,
                onKeyDown: (event) => {
                  bound.onKeyDown(event);
                  if (event.key === 'Enter' && event.target === event.currentTarget) open(item);
                },
              };
            }}
          />
          <Pagination
            total={list.data.total}
            limit={PAGE_SIZE}
            offset={filters.offset}
            onChange={(next) => update({ o: next > 0 ? String(next) : null }, true)}
          />
        </>
      )}
      <ContextMenu menu={menu} items={items} label={t('quality.feedback.menu.label')} />
      <CaseDialog
        target={draft ? { mode: 'create', initial: draft } : null}
        onClose={() => setDraft(null)}
        onSaved={() => toast.show(t('quality.cases.created'))}
      />
    </div>
  );
}
