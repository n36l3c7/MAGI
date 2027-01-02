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
import { FullResult } from './FullResult';
import styles from './NikActivity.module.css';
import { CommandBox, Pairs, ResultTable, type Pair } from './ResultParts';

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

const isObject = (value: unknown): value is Record<string, unknown> =>
  typeof value === 'object' && value !== null && !Array.isArray(value);

const written = (value: unknown) => (typeof value === 'string' ? value : JSON.stringify(value));

/** The line of a playground query, and the other arguments beside it. */
function lineOf(args: Record<string, unknown>): { line: string; others: Pair[] } | null {
  const body = args['body'];
  if (!isObject(body) || typeof body['line'] !== 'string') return null;
  const others = [
    ...Object.entries(body).filter(([key]) => key !== 'line'),
    ...Object.entries(args).filter(([key]) => key !== 'body'),
  ];
  return { line: body['line'], others: others.map(([key, value]) => [key, written(value)]) };
}

/** The arguments as names and values, when none of them holds others. */
function flatOf(args: Record<string, unknown>): Pair[] | null {
  const entries = Object.entries(args);
  if (!entries.length || entries.some(([, v]) => typeof v === 'object' && v !== null)) return null;
  return entries.map(([key, value]) => [key, written(value)]);
}

/** The command box the arguments are shown with, if any. */
function boxedCommand(args: Record<string, unknown>): string | null {
  return lineOf(args)?.line ?? (flatOf(args) ? null : commandOf(args));
}

function Arguments({
  args,
  wrap,
  onWrap,
}: {
  args: Record<string, unknown>;
  wrap: boolean;
  onWrap: (wrap: boolean) => void;
}) {
  const query = lineOf(args);
  if (query) {
    return (
      <>
        <CommandBox text={query.line} wrap={wrap} onWrap={onWrap} />
        {query.others.length ? <Pairs pairs={query.others} /> : null}
      </>
    );
  }
  const flat = flatOf(args);
  if (flat) return <Pairs pairs={flat} />;
  const command = commandOf(args);
  if (command !== null) return <CommandBox text={command} wrap={wrap} onWrap={onWrap} />;
  return (
    <pre className={styles.pre} aria-label={t('tools.steps.arguments')}>
      {JSON.stringify(args)}
    </pre>
  );
}

function NikItem({ call, focused }: { call: NikCall; focused: boolean }) {
  const copy = useCopy();
  const menu = useContextMenu<NikCall>();
  const ref = useRef<HTMLElement>(null);
  const [full, setFull] = useState(false);
  const [wrap, setWrap] = useState(true);
  const name = toolLabel(call.tool, call.title);
  const nikLink = useNikLink(call.withheld ? null : call.web_url);
  const view = call.withheld ? null : call.result_view;
  const line = call.withheld ? undefined : lineOf(call.arguments)?.line;
  // A query with a line is copied whole: the line has a button of its own.
  const args =
    (line === undefined ? commandOf(call.arguments) : null) ?? JSON.stringify(call.arguments);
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
  const table = view?.kind === 'table' ? view : null;
  const items = (): MenuItem[] => [
    ...(table
      ? [{ id: 'full', label: t('tools.nik.openFull'), onSelect: () => setFull(true) }]
      : []),
    {
      id: 'arguments',
      label: t('tools.steps.copyArguments'),
      disabled: call.withheld,
      onSelect: () => copy(args),
    },
    ...(line !== undefined
      ? [{ id: 'command', label: t('tools.nik.copyCommand'), onSelect: () => copy(line) }]
      : []),
    ...(copyCsv ? [{ id: 'csv', label: t('tools.nik.copyCsv'), onSelect: copyCsv }] : []),
    ...(!call.withheld && boxedCommand(call.arguments) !== null
      ? [
          {
            id: 'wrap',
            label: t(wrap ? 'tools.nik.noWrap' : 'tools.nik.wrap'),
            onSelect: () => setWrap(!wrap),
          },
        ]
      : []),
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
        ) : (
          <Arguments args={call.arguments} wrap={wrap} onWrap={setWrap} />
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
        {view ? <Result view={view} name={name} onOpenFull={() => setFull(true)} /> : null}
        {!call.withheld && call.truncated ? (
          <p className={styles.muted}>{t('tools.steps.truncated')}</p>
        ) : null}
        <div className={styles.actions}>
          {call.withheld ? null : (
            <Button
              size="sm"
              variant="ghost"
              aria-label={t('tools.nik.copyArgumentsFor', { name })}
              onClick={() => copy(args)}
            >
              {t('tools.steps.copyArguments')}
            </Button>
          )}
          {line !== undefined ? (
            <Button
              size="sm"
              variant="ghost"
              aria-label={t('tools.nik.copyCommandFor', { name })}
              onClick={() => copy(line)}
            >
              {t('tools.nik.copyCommand')}
            </Button>
          ) : null}
          {copyCsv ? (
            <Button size="sm" aria-label={t('tools.nik.copyCsvFor', { name })} onClick={copyCsv}>
              {t('tools.nik.copyCsv')}
            </Button>
          ) : null}
          {nikLink ? <NikCallLink href={nikLink} what={name} /> : null}
        </div>
      </article>
      <ContextMenu menu={menu} label={t('tools.nik.menu')} items={items} />
      {/* Outside the card, so that its keys and clicks stay its own. */}
      {full && table ? (
        <FullResult
          name={name}
          command={line ?? commandOf(call.arguments)}
          about={[
            formatDateTime(call.time),
            t(`tools.nik.categories.${call.category}`),
            callStatusLabel(call.status),
          ]}
          view={table}
          onClose={() => setFull(false)}
        />
      ) : null}
    </li>
  );
}

/** What Nik says beside an answer. Older results have none. */
type Meta = { meta?: { name: string; value: string }[] };

function Result({
  view,
  name,
  onOpenFull,
}: {
  view: ResultView & Meta;
  name: string;
  onOpenFull: () => void;
}) {
  return (
    <>
      {view.meta?.length ? (
        <Pairs pairs={view.meta.map((pair) => [pair.name, pair.value])} />
      ) : null}
      <Answer view={view} name={name} onOpenFull={onOpenFull} />
    </>
  );
}

function Answer({
  view,
  name,
  onOpenFull,
}: {
  view: ResultView;
  name: string;
  onOpenFull: () => void;
}) {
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
  return (
    <>
      <div className={styles.tableHead}>
        <span className={styles.meta}>
          {view.columns.length === 1
            ? t('tools.nik.columnCountOne')
            : t('tools.nik.columnCount', { count: view.columns.length })}
        </span>
        <Button size="sm" aria-label={t('tools.nik.openFullFor', { name })} onClick={onOpenFull}>
          {t('tools.nik.openFull')}
        </Button>
      </div>
      <ResultTable label={t('tools.nik.table', { name })} columns={view.columns} rows={view.rows} />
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
