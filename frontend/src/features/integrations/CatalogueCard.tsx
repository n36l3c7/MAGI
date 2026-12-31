import { keepPreviousData, useQuery, useQueryClient } from '@tanstack/react-query';
import { useState, type HTMLAttributes } from 'react';
import {
  nikApi,
  type NameList,
  type NikIntegration,
  type Operation,
  type OperationKind,
  type OperationList,
  type OperationParams,
  type RefreshResult,
} from '../../api/integrations';
import { isApiError } from '../../api/errors';
import { queryKeys } from '../../api/keys';
import {
  Badge,
  Button,
  Card,
  ContextMenu,
  DataTable,
  FormError,
  Pagination,
  Select,
  Switch,
  TextField,
  useContextMenu,
  useToast,
  type Column,
  type MenuItem,
} from '../../components';
import { t } from '../../i18n';
import { formatDateTime } from '../../lib/format';
import { useDebounced } from '../../lib/useDebounced';
import { useSubmit } from '../auth/useSubmit';
import { useCopy } from '../sessions/useCopy';
import { DestructiveMark, SafeMark, useToolMarks } from '../status/toolMarks';
import { nikCodeText, nikErrorText } from './errors';
import styles from './Integrations.module.css';

const PAGE_SIZE = 50;

interface Filters {
  tag: string;
  kind: string;
  enabled: string;
  available: string;
  review: string;
}
const NO_FILTERS: Filters = { tag: '', kind: '', enabled: '', available: '', review: '' };

/** What was shown is no longer what is there: show it again, and still say why nothing was done. */
async function reloadIfChanged(action: () => Promise<void>, reload: () => Promise<unknown>) {
  try {
    await action();
  } catch (error) {
    if (isApiError(error) && error.code === 'operation_changed') await reload();
    throw error;
  }
}

/** The operations of Nik as tools: filtered and paginated by the server, grouped by tag. */
export function CatalogueCard({ nik }: { nik: NikIntegration }) {
  const client = useQueryClient();
  const [search, setSearch] = useState('');
  const [filters, setFilters] = useState<Filters>(NO_FILTERS);
  const [offset, setOffset] = useState(0);
  const [result, setResult] = useState<RefreshResult | null>(null);
  const toast = useToast();

  const q = useDebounced(search.trim().slice(0, 200), 250);
  const params: OperationParams = {
    limit: PAGE_SIZE,
    offset,
    ...(q ? { q } : {}),
    ...(filters.tag ? { tag: filters.tag } : {}),
    ...(filters.kind ? { kind: filters.kind as OperationKind } : {}),
    ...(filters.enabled ? { enabled: filters.enabled === 'yes' } : {}),
    ...(filters.available ? { available: filters.available === 'yes' } : {}),
    ...(filters.review ? { needs_review: true } : {}),
  };
  const list = useQuery({
    queryKey: queryKeys.nikOperationList(params),
    queryFn: ({ signal }) => nikApi.operations(params, { signal }),
    placeholderData: keepPreviousData,
    retry: false,
  });

  const changed = () =>
    Promise.all([
      client.invalidateQueries({ queryKey: queryKeys.nikOperations }),
      client.invalidateQueries({ queryKey: queryKeys.tools }),
    ]);
  const bulk = useSubmit((body: BulkBody) =>
    reloadIfChanged(async () => {
      const done = await nikApi.bulk(
        body.enabled ? { ...body, definition: list.data?.definition ?? null } : body,
      );
      toast.show(
        done.needs_review
          ? t('integrations.catalogue.leftForReview', {
              changed: done.changed,
              review: done.needs_review,
            })
          : t('integrations.catalogue.changedCount', { changed: done.changed }),
      );
      await changed();
    }, changed),
  );
  const refresh = useSubmit(async () => {
    setResult(null);
    try {
      setResult(await nikApi.refresh());
    } finally {
      // Also after a failure: the settings say why.
      await client.invalidateQueries({ queryKey: queryKeys.nik, exact: true });
      await changed();
    }
  });

  const filter = (change: Partial<Filters>) => {
    setFilters((before) => ({ ...before, ...change }));
    setOffset(0);
  };
  const state = nik.catalogue;
  const failure = refresh.error ?? bulk.error;
  const data = list.data;

  return (
    <Card title={t('integrations.catalogue.title')} headingLevel={3}>
      <div className={styles.stack}>
        {state ? (
          <p className={styles.muted}>
            {t('integrations.catalogue.fetched', {
              version: state.api_version,
              date: formatDateTime(state.fetched_at),
            })}
            {data
              ? ` · ${t('integrations.catalogue.summary', {
                  enabled: data.enabled,
                  available: data.available,
                  excluded: data.excluded,
                })}${
                  data.needs_review
                    ? ` · ${t('integrations.catalogue.reviewCount', { count: data.needs_review })}`
                    : ''
                }`
              : ''}
          </p>
        ) : (
          <p>{t('integrations.catalogue.never')}</p>
        )}
        {state?.refresh_error ? (
          <p role="status">
            {t('integrations.catalogue.refreshError', {
              reason: nikCodeText(state.refresh_error),
            })}
          </p>
        ) : null}
        <div className={styles.row}>
          <Button loading={refresh.pending} onClick={() => void refresh.run()}>
            {t('integrations.catalogue.refresh')}
          </Button>
          <Button
            disabled={!state || !data}
            loading={bulk.pending}
            onClick={() => void bulk.run({ enabled: true, kind: 'read' })}
          >
            {t('integrations.catalogue.enableReads')}
          </Button>
          <Button disabled={!state} onClick={() => void bulk.run({ enabled: false })}>
            {t('integrations.catalogue.disableAll')}
          </Button>
        </div>
        <FormError>{failure ? nikErrorText(failure) : null}</FormError>
        {result ? <Difference result={result} /> : null}

        <div className={styles.row}>
          <TextField
            label={t('integrations.catalogue.search')}
            placeholder={t('integrations.catalogue.searchPlaceholder')}
            type="search"
            value={search}
            onChange={(event) => {
              setSearch(event.target.value);
              setOffset(0);
            }}
          />
          <Select
            label={t('integrations.catalogue.tag')}
            value={filters.tag}
            onValueChange={(tag) => filter({ tag })}
            options={[
              { value: '', label: t('integrations.catalogue.allTags') },
              ...(data?.tags ?? []).map((x) => ({ value: x.tag, label: x.tag })),
            ]}
          />
          <Select
            label={t('integrations.catalogue.kind')}
            value={filters.kind}
            onValueChange={(kind) => filter({ kind })}
            options={[
              { value: '', label: t('integrations.catalogue.allKinds') },
              { value: 'read', label: t('tools.kinds.read') },
              { value: 'write', label: t('tools.kinds.write') },
            ]}
          />
          <Select
            label={t('integrations.catalogue.state')}
            value={filters.enabled}
            onValueChange={(enabled) => filter({ enabled })}
            options={[
              { value: '', label: t('integrations.catalogue.allStates') },
              { value: 'yes', label: t('integrations.catalogue.onlyEnabled') },
              { value: 'no', label: t('integrations.catalogue.onlyDisabled') },
            ]}
          />
          <Select
            label={t('integrations.catalogue.availability')}
            value={filters.available}
            onValueChange={(available) => filter({ available })}
            options={[
              { value: '', label: t('integrations.catalogue.allAvailability') },
              { value: 'yes', label: t('integrations.catalogue.onlyAvailable') },
              { value: 'no', label: t('integrations.catalogue.onlyUnavailable') },
            ]}
          />
          <Select
            label={t('integrations.catalogue.review')}
            value={filters.review}
            onValueChange={(review) => filter({ review })}
            options={[
              { value: '', label: t('integrations.catalogue.allReview') },
              { value: 'yes', label: t('integrations.catalogue.onlyReview') },
            ]}
          />
        </div>

        {list.isError ? (
          <div role="alert">
            <p>
              {t('integrations.catalogue.failed')} {nikErrorText(list.error)}
            </p>
            <Button onClick={() => void list.refetch()}>{t('common.retry')}</Button>
          </div>
        ) : null}
        {data ? (
          <>
            <Groups
              data={data}
              tag={filters.tag}
              onTag={(tag) => filter({ tag })}
              onBulk={(body) => void bulk.run(body)}
              bulk={bulk}
              onChanged={changed}
            />
            <Pagination total={data.total} limit={PAGE_SIZE} offset={offset} onChange={setOffset} />
          </>
        ) : null}
      </div>
    </Card>
  );
}

function Difference({ result }: { result: RefreshResult }) {
  const lists: [string, NameList][] = (
    [
      ['added', result.added],
      ['removed', result.removed],
      ['changed', result.changed],
      ['needsReview', result.needs_review],
    ] as const
  )
    .filter(([, list]) => list.count > 0)
    .map(([key, list]) => [
      t(
        key === 'needsReview'
          ? 'integrations.catalogue.reviewList'
          : `integrations.catalogue.${key}`,
        { count: list.count },
      ),
      list,
    ]);
  return (
    <div role="status" className={styles.result}>
      <p>{t('integrations.catalogue.refreshed', { operations: result.operations })}</p>
      {lists.length === 0 && result.renamed.count === 0 ? (
        <p>{t('integrations.catalogue.noDifference')}</p>
      ) : null}
      {result.renamed.count > 0 ? <Renames renamed={result.renamed} /> : null}
      {lists.map(([title, list]) => (
        <section key={title} aria-label={title}>
          <h4>{title}</h4>
          <ul className={`${styles.list} ${styles.mono}`}>
            {list.names.map((name) => (
              <li key={name}>{name}</li>
            ))}
          </ul>
          {list.count > list.names.length ? (
            <p>{t('integrations.catalogue.more', { count: list.count - list.names.length })}</p>
          ) : null}
        </section>
      ))}
    </div>
  );
}

function Renames({ renamed }: { renamed: RefreshResult['renamed'] }) {
  const title = t('integrations.catalogue.renamed', { count: renamed.count });
  return (
    <section aria-label={title}>
      <h4>{title}</h4>
      <ul className={`${styles.list} ${styles.mono}`}>
        {renamed.names.map(({ from, to }) => (
          <li key={from}>
            {from} → {to}
          </li>
        ))}
      </ul>
      {renamed.count > renamed.names.length ? (
        <p>{t('integrations.catalogue.more', { count: renamed.count - renamed.names.length })}</p>
      ) : null}
    </section>
  );
}

type TagCount = OperationList['tags'][number];
type BulkBody = Omit<Parameters<typeof nikApi.bulk>[0], 'definition'>;

function Groups({
  data,
  tag,
  onTag,
  onBulk,
  bulk,
  onChanged,
}: {
  data: OperationList;
  tag: string;
  onTag: (tag: string) => void;
  onBulk: (body: BulkBody) => void;
  bulk: { pending: boolean };
  onChanged: () => Promise<unknown>;
}) {
  const marks = useToolMarks();
  const copy = useCopy();
  const rowMenu = useContextMenu<Operation>();
  const groupMenu = useContextMenu<TagCount>();
  const toggle = useSubmit((o: Operation, enabled: boolean) =>
    reloadIfChanged(async () => {
      await (enabled
        ? nikApi.enableOperation(o.name, o.definition)
        : nikApi.disableOperation(o.name));
      await onChanged();
    }, onChanged),
  );
  const failure = toggle.error ?? marks.update.error;

  const groups = new Map<string, Operation[]>();
  for (const operation of data.items) {
    const name = tag || (operation.tags[0] ?? '');
    groups.set(name, [...(groups.get(name) ?? []), operation]);
  }

  const columns: Column<Operation>[] = [
    {
      key: 'name',
      header: t('integrations.catalogue.operation'),
      render: (o) => (
        <>
          <strong>{o.title || o.name}</strong>
          <br />
          <code className={styles.mono}>
            {o.method} {o.path}
          </code>
          {o.pinned ? (
            <>
              <br />
              <Badge tone="muted">{t('integrations.catalogue.pinned')}</Badge>
            </>
          ) : null}
        </>
      ),
    },
    {
      key: 'description',
      header: t('integrations.catalogue.description'),
      render: (o) => (
        <>
          {o.description}
          {o.needs_review ? <p>{t('integrations.catalogue.needsReview')}</p> : null}
          {o.loosened.length > 0 ? (
            <p className={styles.muted}>
              <Badge tone="muted">{t('integrations.catalogue.nikValidated')}</Badge>{' '}
              {t('integrations.catalogue.loosened', { what: o.loosened.join(', ') })}
            </p>
          ) : null}
          {o.nik_permission.length > 0 ? (
            <p className={styles.muted}>
              {t('integrations.catalogue.permission', { what: o.nik_permission.join(', ') })}
            </p>
          ) : null}
          {o.available ? null : (
            <p>{t('integrations.catalogue.unavailable', { reason: o.unavailable_reason ?? '' })}</p>
          )}
        </>
      ),
    },
    { key: 'kind', header: t('tools.admin.kind'), render: (o) => t(`tools.kinds.${o.kind}`) },
    {
      key: 'enabled',
      header: t('tools.admin.enabled'),
      render: (o) => (
        <>
          <Switch
            label={<span className="sr-only">{t('tools.admin.enabledFor', { name: o.name })}</span>}
            checked={o.enabled}
            disabled={!o.available}
            onChange={(event) => void toggle.run(o, event.target.checked)}
          />
          {o.needs_review ? <Badge>{t('integrations.catalogue.toReview')}</Badge> : null}
        </>
      ),
    },
    {
      key: 'destructive',
      header: t('tools.admin.destructive'),
      render: (o) => (o.available ? <DestructiveMark tool={o} marks={marks} /> : '—'),
    },
    {
      key: 'safe',
      header: t('tools.admin.safe'),
      render: (o) => (o.available ? <SafeMark tool={o} marks={marks} /> : '—'),
    },
  ];

  const rowProps = (operation: Operation): HTMLAttributes<HTMLTableRowElement> => ({
    ...rowMenu.bind(operation),
    tabIndex: 0,
  });

  const rowItems = (operation: Operation): MenuItem[] => [
    {
      id: 'enabled',
      label: t(operation.enabled ? 'tools.admin.disable' : 'tools.admin.enable'),
      disabled: !operation.available,
      onSelect: () => void toggle.run(operation, !operation.enabled),
    },
    ...(operation.available ? marks.menuItems(operation) : []),
    {
      id: 'copy',
      label: t('tools.admin.copyName'),
      separated: true,
      onSelect: () => copy(operation.name),
    },
  ];

  const groupItems = (group: TagCount): MenuItem[] => [
    {
      id: 'enable',
      label: t('integrations.catalogue.enableTag'),
      onSelect: () => onBulk({ enabled: true, kind: 'read', tag: group.tag }),
    },
    {
      id: 'disable',
      label: t('integrations.catalogue.disableTag'),
      onSelect: () => onBulk({ enabled: false, tag: group.tag }),
    },
    {
      id: 'only',
      label: t('integrations.catalogue.onlyTag'),
      separated: true,
      onSelect: () => onTag(group.tag),
    },
  ];

  return (
    <>
      <FormError>{failure ? nikErrorText(failure) : null}</FormError>
      {data.items.length === 0 ? <p>{t('integrations.catalogue.empty')}</p> : null}
      {[...groups].map(([name, operations]) => {
        const count = data.tags.find((x) => x.tag === name);
        const title = name || t('integrations.catalogue.untagged');
        return (
          <section key={name} aria-label={title}>
            <div className={styles.groupHead} {...(count ? groupMenu.bind(count) : {})}>
              <h4>
                {count
                  ? t('integrations.catalogue.groupHead', {
                      tag: title,
                      enabled: count.enabled,
                      operations: count.operations,
                    })
                  : title}
              </h4>
              {count ? (
                <div className={styles.row}>
                  <Button
                    size="sm"
                    disabled={bulk.pending}
                    aria-label={t('integrations.catalogue.enableTagFor', { tag: name })}
                    onClick={() => onBulk({ enabled: true, kind: 'read', tag: name })}
                  >
                    {t('integrations.catalogue.enableTag')}
                  </Button>
                  <Button
                    size="sm"
                    disabled={bulk.pending}
                    aria-label={t('integrations.catalogue.disableTagFor', { tag: name })}
                    onClick={() => onBulk({ enabled: false, tag: name })}
                  >
                    {t('integrations.catalogue.disableTag')}
                  </Button>
                </div>
              ) : null}
            </div>
            <DataTable
              caption={`${t('integrations.catalogue.title')}: ${title}`}
              columns={columns}
              rows={operations}
              getRowKey={(o) => o.name}
              getRowProps={rowProps}
            />
          </section>
        );
      })}
      <ContextMenu menu={rowMenu} label={t('integrations.catalogue.menu')} items={rowItems} />
      <ContextMenu
        menu={groupMenu}
        label={t('integrations.catalogue.groupMenu')}
        items={groupItems}
      />
      {marks.dialog}
    </>
  );
}
