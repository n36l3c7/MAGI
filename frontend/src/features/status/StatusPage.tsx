import { useQueryClient } from '@tanstack/react-query';
import { useState, type ReactNode } from 'react';
import { queryKeys } from '../../api/keys';
import type { ModuleStatusOut, SystemStatusResponse } from '../../api/types';
import {
  Button,
  Hexagon,
  PageHeader,
  Panel,
  Skeleton,
  StatusLabel,
  StripeBand,
  statusText,
  type StatusLevel,
} from '../../components';
import { t } from '../../i18n';
import { formatDateTime, formatNumber } from '../../lib/format';
import { MODULE_IDS, moduleLevel, useStatusQuery, type ModuleId } from '../shell/useSystemStatus';
import { readBalthasar, readCasper, readMelchior } from './details';
import { formatAge, reasonText } from './labels';
import styles from './StatusPage.module.css';

function Fact({ label, children, data }: { label: string; children: ReactNode; data?: boolean }) {
  return (
    <>
      <dt>{label}</dt>
      <dd className={data ? styles.data : undefined}>{children}</dd>
    </>
  );
}

const dash = '—';

function CasperDetails({ details }: { details: Record<string, unknown> | null }) {
  const d = readCasper(details);
  const migrations =
    d.upToDate === null
      ? t('status.details.casper.migrationsUnknown')
      : d.upToDate
        ? t('status.details.casper.migrationsUpToDate')
        : t('status.details.casper.migrationsBehind');
  return (
    <dl className={styles.facts}>
      <Fact label={t('status.details.casper.database')}>
        {d.database === 'ok'
          ? t('status.details.casper.databaseOk')
          : d.database
            ? t('status.details.casper.databaseDown')
            : dash}
      </Fact>
      <Fact label={t('status.details.casper.version')} data>
        {d.version ?? dash}
      </Fact>
      <Fact label={t('status.details.casper.migrations')}>{migrations}</Fact>
      <Fact label={t('status.details.casper.migrationsCurrent')} data>
        {d.current ?? dash}
      </Fact>
      <Fact label={t('status.details.casper.migrationsHead')} data>
        {d.head ?? dash}
      </Fact>
    </dl>
  );
}

const EMBEDDING_STATES = ['loaded', 'not_loaded', 'mismatch', 'unavailable', 'unrecorded'] as const;

function MelchiorDetails({ details }: { details: Record<string, unknown> | null }) {
  const d = readMelchior(details);
  const state = EMBEDDING_STATES.find((s) => s === d.state);
  const indexer =
    d.indexerEnabled === false
      ? t('status.details.melchior.indexerOff')
      : d.indexerAlive
        ? t('status.details.melchior.indexerRunning')
        : d.indexerAlive === false
          ? t('status.details.melchior.indexerStopped')
          : dash;
  return (
    <>
      <dl className={styles.facts}>
        <Fact label={t('status.details.melchior.embedding')} data>
          {d.model ?? dash}
          {d.dimension !== null ? ` (${d.dimension})` : ''}
        </Fact>
        <Fact label={t('status.details.melchior.embeddingState')}>
          {state ? t(`status.details.melchior.state.${state}`) : dash}
        </Fact>
        {d.recorded && d.recorded !== d.model ? (
          <Fact label={t('status.details.melchior.recorded')} data>
            {d.recorded}
          </Fact>
        ) : null}
        <Fact label={t('status.details.melchior.indexer')}>{indexer}</Fact>
      </dl>
      {d.hasCounts ? (
        <>
          <p className={styles.sub}>{t('status.details.melchior.queue')}</p>
          <dl className={styles.facts}>
            <Fact label={t('status.details.melchior.queuePending')} data>
              {d.pending === null ? dash : formatNumber(d.pending)}
            </Fact>
            <Fact label={t('status.details.melchior.queueIndexing')} data>
              {d.indexing === null ? dash : formatNumber(d.indexing)}
            </Fact>
            <Fact label={t('status.details.melchior.queueOldest')} data>
              {d.oldestPending === null ? dash : formatAge(d.oldestPending)}
            </Fact>
          </dl>
          <p className={styles.sub}>{t('status.details.melchior.documents')}</p>
          <dl className={styles.facts}>
            <Fact label={t('status.details.melchior.documentsTotal')} data>
              {d.total === null ? dash : formatNumber(d.total)}
            </Fact>
            <Fact label={t('status.details.melchior.documentsReady')} data>
              {d.ready === null ? dash : formatNumber(d.ready)}
            </Fact>
            <Fact label={t('status.details.melchior.documentsError')} data>
              {d.error === null ? dash : formatNumber(d.error)}
            </Fact>
          </dl>
          <p className={styles.note}>{t('status.details.melchior.scopeNote')}</p>
        </>
      ) : null}
    </>
  );
}

const PROVIDER_LEVEL: Record<string, StatusLevel> = {
  ok: 'operational',
  degraded: 'degraded',
  down: 'down',
};

function BalthasarDetails({ details }: { details: Record<string, unknown> | null }) {
  const rows = readBalthasar(details);
  if (rows.length === 0)
    return <p className={styles.note}>{t('status.details.balthasar.noProviders')}</p>;
  return (
    <>
      <p className={styles.sub}>{t('status.details.balthasar.providers')}</p>
      <ul className={styles.providerList}>
        {rows.map((row) => {
          const known = ['ok', 'degraded', 'down', 'unknown', 'unconfigured'].includes(row.status)
            ? (row.status as 'ok' | 'degraded' | 'down' | 'unknown' | 'unconfigured')
            : 'unknown';
          return (
            <li key={row.id} className={styles.providerItem}>
              <span className={styles.providerHead}>
                <strong>{row.name}</strong>
                <StatusLabel
                  status={PROVIDER_LEVEL[known] ?? 'unknown'}
                  text={t(`status.details.balthasar.status.${known}`)}
                />
              </span>
              <span className={styles.note}>
                {t('status.details.balthasar.lastCheck')}:{' '}
                {row.checkedAt
                  ? formatDateTime(row.checkedAt)
                  : t('status.details.balthasar.never')}
              </span>
              {row.detail ? (
                <span className={`${styles.note} ${styles.data}`}>{row.detail}</span>
              ) : null}
            </li>
          );
        })}
      </ul>
    </>
  );
}

function ModuleCard({
  id,
  module,
  level,
  detailed,
}: {
  id: ModuleId;
  module: ModuleStatusOut | undefined;
  level: StatusLevel;
  detailed: boolean;
}) {
  return (
    <section className={styles.module} data-module={id}>
      <Panel headingLevel={3}>
        <div className={styles.moduleHead}>
          <h2>
            <Hexagon status={level} label={t(`modules.${id}`)} size={96} placement="below" />
          </h2>
          <span className={styles.role}>{t(`modules.${id}Role`)}</span>
        </div>
        <p className={styles.reason}>
          {module ? (
            <>
              <span className="sr-only">{t('status.moduleReason')}: </span>
              {reasonText(module.label, module.status)}
            </>
          ) : (
            statusText('unknown')
          )}
        </p>
        {detailed && module?.details ? (
          <div className="stack" aria-label={t('status.details.title')} role="group">
            {id === 'casper' ? <CasperDetails details={module.details} /> : null}
            {id === 'melchior' ? <MelchiorDetails details={module.details} /> : null}
            {id === 'balthasar' ? <BalthasarDetails details={module.details} /> : null}
          </div>
        ) : null}
      </Panel>
    </section>
  );
}

function verdictLevel(data: SystemStatusResponse | undefined): StatusLevel {
  return data ? data.verdict : 'unknown';
}

export function StatusPage() {
  const query = useStatusQuery();
  const queryClient = useQueryClient();
  const [refreshing, setRefreshing] = useState(false);
  const data = query.data;
  const verdict = verdictLevel(data);

  const refresh = async () => {
    setRefreshing(true);
    try {
      await queryClient.invalidateQueries({ queryKey: queryKeys.status });
    } finally {
      setRefreshing(false);
    }
  };

  return (
    <>
      <PageHeader
        title={t('status.title')}
        actions={
          <Button loading={refreshing || query.isFetching} onClick={() => void refresh()}>
            {t('status.refresh')}
          </Button>
        }
      />

      <section className={styles.verdictBlock} aria-label={t('status.verdictLabel')}>
        {query.isPending ? (
          <Skeleton />
        ) : (
          <>
            <h2 className={styles.verdict}>{t(`status.verdict.${verdict}`)}</h2>
            <p className={styles.verdictBody}>{t(`status.verdictBody.${verdict}`)}</p>
          </>
        )}
        <p className={styles.meta}>
          <StatusLabel status={verdict} />
          {data ? (
            <span>{t('status.checkedAt', { time: formatDateTime(data.checked_at) })}</span>
          ) : null}
          <span>{t('status.autoRefresh')}</span>
        </p>
      </section>

      {data?.critical ? (
        <div className={styles.band}>
          <StripeBand>
            <p className={styles.bandTitle}>{t('status.critical.title')}</p>
            <p>{t('status.critical.body')}</p>
          </StripeBand>
        </div>
      ) : null}

      {query.isError ? (
        <div role="alert" className={styles.error}>
          <p>{t('status.loadFailed')}</p>
          <p className={styles.note}>{t('status.loadFailedHint')}</p>
          <Button onClick={() => void query.refetch()}>{t('common.retry')}</Button>
        </div>
      ) : null}

      <div className={styles.modules} aria-label={t('status.modulesLabel')} role="group">
        {MODULE_IDS.map((id) => (
          <ModuleCard
            key={id}
            id={id}
            module={data?.[id]}
            level={moduleLevel(data, id)}
            detailed={data?.detailed === true}
          />
        ))}
      </div>
      {data && !data.detailed ? <p className={styles.note}>{t('status.noDetails')}</p> : null}
    </>
  );
}
