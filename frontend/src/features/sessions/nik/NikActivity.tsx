import type { UseQueryResult } from '@tanstack/react-query';
import { useEffect, useRef, useState } from 'react';
import type { NikCall, NikCategory, ResultView } from '../../../api/tools';
import {
  AtFieldMark,
  Button,
  ContextMenu,
  EmptyState,
  Skeleton,
  TlpBadge,
  useContextMenu,
  type MenuItem,
} from '../../../components';
import { t } from '../../../i18n';
import { formatDateTime } from '../../../lib/format';
import { openInNewTab, useNikLink } from '../../integrations/links';
import { NikCallLink } from '../../integrations/NikCallLink';
import { apiErrorText } from '../errors';
import { callErrorLabel, callStatusLabel, decisionLine, toolLabel } from '../tools/labels';
import { useCopy } from '../useCopy';
import { toCsv } from './csv';
import styles from './NikActivity.module.css';

const FILTERS = ['query', 'incident', 'search', 'action'] as const;
type Filter = 'all' | (typeof FILTERS)[number];

interface Props {
  activity: UseQueryResult<NikCall[]>;
  /** A call to bring into view. */
  focus: string | null;
}

/** What MAGI did through Nik in this session. Everything from Nik is shown as plain text. */
export function NikActivity({ activity, focus }: Props) {
  const [filter, setFilter] = useState<Filter>('all');
  if (activity.isPending) {
    return (
      <div aria-busy="true">
        <Skeleton />
      </div>
    );
  }
  if (activity.isError && !activity.data) {
    return (
      <div role="alert">
        <p>{apiErrorText(activity.error)}</p>
        <Button onClick={() => void activity.refetch()}>{t('common.retry')}</Button>
      </div>
    );
  }
  const calls = activity.data ?? [];
  const count = (category: NikCategory) => calls.filter((c) => c.category === category).length;
  const shown = filter === 'all' ? calls : calls.filter((c) => c.category === filter);
  return (
    <section aria-label={t('tools.nik.listLabel')} className={styles.section}>
      <div role="group" aria-label={t('tools.nik.filterLabel')} className={styles.filters}>
        {(['all', ...FILTERS] as const).map((id) => (
          <button
            key={id}
            type="button"
            className={styles.filter}
            aria-pressed={filter === id}
            onClick={() => setFilter(id)}
          >
            {t('tools.nik.filtered', {
              label: id === 'all' ? t('tools.nik.all') : t(`tools.nik.filters.${id}`),
              count: id === 'all' ? calls.length : count(id),
            })}
          </button>
        ))}
      </div>
      {shown.length === 0 ? (
        <EmptyState title={t('tools.nik.emptyTitle')} headingLevel={3}>
          {t('tools.nik.empty')}
        </EmptyState>
      ) : (
        <ol className={styles.list}>
          {shown.map((call) => (
            <NikItem key={call.call_id} call={call} focused={call.call_id === focus} />
          ))}
        </ol>
      )}
    </section>
  );
}

/** The command line of a query, wherever the arguments of the operation hold it. */
function commandOf(args: Record<string, unknown>): string | null {
  const body = args['body'];
  const places = [body, args].filter(
    (place): place is Record<string, unknown> => typeof place === 'object' && place !== null,
  );
  for (const place of places) {
    for (const key of ['command', 'query', 'q']) {
      const value = place[key];
      if (typeof value === 'string' && value) return value;
    }
  }
  return null;
}

function NikItem({ call, focused }: { call: NikCall; focused: boolean }) {
  const copy = useCopy();
  const menu = useContextMenu<NikCall>();
  const ref = useRef<HTMLElement>(null);
  const name = toolLabel(call.tool, call.title);
  const nikLink = useNikLink(call.withheld ? null : call.web_url);
  const view = call.withheld ? null : call.result_view;
  const command = call.withheld ? null : commandOf(call.arguments);
  const args = JSON.stringify(call.arguments);
  const decision = decisionLine(call);

  useEffect(() => {
    if (!focused) return;
    // After the drawer has placed its own focus.
    const timer = setTimeout(() => {
      ref.current?.scrollIntoView?.({ block: 'start' });
      ref.current?.focus();
    });
    return () => clearTimeout(timer);
  }, [focused]);

  const copyCsv = view?.kind === 'table' ? () => copy(toCsv(view.columns, view.rows)) : undefined;
  const items = (): MenuItem[] => [
    {
      id: 'arguments',
      label: t('tools.steps.copyArguments'),
      disabled: call.withheld,
      onSelect: () => copy(command ?? args),
    },
    ...(copyCsv ? [{ id: 'csv', label: t('tools.nik.copyCsv'), onSelect: copyCsv }] : []),
    ...(nikLink
      ? [
          {
            id: 'nik',
            label: t('integrations.incident.open'),
            onSelect: () => openInNewTab(nikLink),
          },
        ]
      : []),
  ];

  return (
    <li>
      <article
        ref={ref}
        className={styles.item}
        aria-label={name}
        // eslint-disable-next-line jsx-a11y/no-noninteractive-tabindex
        tabIndex={0}
        {...menu.bind(call)}
      >
        <p className={styles.head}>
          <time className={styles.meta} dateTime={call.time}>
            {formatDateTime(call.time)}
          </time>
          <strong>{name}</strong>
        </p>
        <p className={styles.head}>
          <span className={styles.meta}>{t(`tools.nik.categories.${call.category}`)}</span>
          <span className={styles.meta}>{callStatusLabel(call.status)}</span>
          {call.tlp ? <TlpBadge tlp={call.tlp} /> : null}
        </p>
        {call.withheld ? (
          <p className={styles.muted}>{t('tools.steps.withheld')}</p>
        ) : command !== null ? (
          <pre className={styles.pre} aria-label={t('tools.nik.command')}>
            {command}
          </pre>
        ) : (
          <pre className={styles.pre} aria-label={t('tools.steps.arguments')}>
            {args}
          </pre>
        )}
        {call.summary ? <p className={styles.muted}>{call.summary}</p> : null}
        {call.error ? <p className={styles.muted}>{callErrorLabel(call.error)}</p> : null}
        {decision ? <p className={styles.muted}>{decision}</p> : null}
        {call.at_field_blocked ? (
          <p>
            <AtFieldMark size={24} rings={1} state="raised">
              {t('tools.steps.atField')}
            </AtFieldMark>
          </p>
        ) : null}
        {view ? <Result view={view} name={name} /> : null}
        {!call.withheld && call.truncated ? (
          <p className={styles.muted}>{t('tools.steps.truncated')}</p>
        ) : null}
        <div className={styles.actions}>
          {call.withheld ? null : (
            <Button
              size="sm"
              variant="ghost"
              aria-label={t('tools.nik.copyArgumentsFor', { name })}
              onClick={() => copy(command ?? args)}
            >
              {t('tools.steps.copyArguments')}
            </Button>
          )}
          {copyCsv ? (
            <Button size="sm" aria-label={t('tools.nik.copyCsvFor', { name })} onClick={copyCsv}>
              {t('tools.nik.copyCsv')}
            </Button>
          ) : null}
          {nikLink ? <NikCallLink href={nikLink} what={name} /> : null}
        </div>
      </article>
      <ContextMenu menu={menu} label={t('tools.nik.menu')} items={items} />
    </li>
  );
}

/** What Nik says beside an answer. Older results have none. */
type Meta = { meta?: { name: string; value: string }[] };

function Result({ view, name }: { view: ResultView & Meta; name: string }) {
  return (
    <>
      {view.meta?.length ? (
        <p className={styles.pairs}>
          {view.meta.map((pair, index) => (
            <span key={index}>
              {pair.name}: {pair.value}
            </span>
          ))}
        </p>
      ) : null}
      <Answer view={view} name={name} />
    </>
  );
}

function Answer({ view, name }: { view: ResultView; name: string }) {
  if (view.kind === 'text') {
    return (
      <pre className={styles.pre} aria-label={t('tools.steps.result')}>
        {view.text}
      </pre>
    );
  }
  if (view.kind === 'record') {
    return (
      <dl className={styles.record}>
        {view.fields.map((field, index) => (
          <div key={index}>
            <dt>{field.name}</dt>
            <dd>{field.value}</dd>
          </div>
        ))}
      </dl>
    );
  }
  const label = t('tools.nik.table', { name });
  return (
    <>
      {/* Focusable, so that the keyboard can scroll it. */}
      {/* eslint-disable-next-line jsx-a11y/no-noninteractive-tabindex */}
      <div className={styles.scroll} role="region" aria-label={label} tabIndex={0}>
        <table className={styles.table}>
          <caption className="sr-only">{label}</caption>
          <thead>
            <tr>
              {view.columns.map((column, index) => (
                <th key={index} scope="col">
                  {column}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {view.rows.map((row, index) => (
              <tr key={index}>
                {row.map((cell, at) => (
                  <td key={at}>{cell}</td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <p className={styles.muted}>
        {view.shown < view.total
          ? t('tools.nik.shown', { shown: view.shown, total: view.total })
          : view.total === 1
            ? t('tools.nik.rowsOne')
            : t('tools.nik.rows', { count: view.total })}
      </p>
    </>
  );
}
