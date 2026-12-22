import type { ReactNode } from 'react';
import { StatusLabel, type ContextMenuHandlers, type StatusLevel } from '../../components';
import { t } from '../../i18n';
import { formatBytes, formatDateTime, formatNumber } from '../../lib/format';
import { providersFromDetails, type ProviderCell } from './board';
import { readBalthasar, readCasper, readMelchior, readRuntime, readUptime } from './details';
import { formatAge, rerankStateText, uptimeParts } from './labels';
import styles from './StatusPage.module.css';

export function Fact({
  label,
  children,
  data,
}: {
  label: string;
  children: ReactNode;
  data?: boolean;
}) {
  return (
    <>
      <dt>{label}</dt>
      <dd className={data ? styles.data : undefined}>{children}</dd>
    </>
  );
}

const dash = '—';

/** Share of time not down, per period; unknown time is written, never counted as up. */
export function UptimeDetails({ details }: { details: Record<string, unknown> | null }) {
  const periods = readUptime(details);
  if (periods.length === 0) return null;
  return (
    <div role="group" aria-label={t('status.uptime.title')}>
      <p className={styles.sub}>{t('status.uptime.title')}</p>
      <dl className={styles.facts}>
        {periods.map((u) => {
          const { main, known } = uptimeParts(u.period, u.percent, u.unknownSeconds);
          return (
            <Fact key={u.period} label={t(`status.uptime.periods.${u.period}`)} data>
              {main}
              {u.percent !== null && u.unknownSeconds >= 60 ? (
                <span className={styles.note}>
                  {' '}
                  ({known ? `${t('status.uptime.known', { value: known })}, ` : ''}
                  {t('status.uptime.gap', { time: formatAge(u.unknownSeconds) })})
                </span>
              ) : null}
            </Fact>
          );
        })}
      </dl>
    </div>
  );
}

export function CasperDetails({ details }: { details: Record<string, unknown> | null }) {
  const d = readCasper(details);
  const runtime = readRuntime(details);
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
      {runtime.answersInProgress !== null ? (
        <Fact label={t('status.details.casper.answers')} data>
          {formatNumber(runtime.answersInProgress)}
        </Fact>
      ) : null}
      {details && 'disk' in details ? (
        <Fact label={t('status.details.casper.disk')} data>
          {runtime.disk
            ? t('status.details.casper.diskValue', {
                free: formatBytes(runtime.disk.free),
                total: formatBytes(runtime.disk.total),
              })
            : dash}
        </Fact>
      ) : null}
    </dl>
  );
}

const EMBEDDING_STATES = ['loaded', 'not_loaded', 'mismatch', 'unavailable', 'unrecorded'] as const;

export function MelchiorDetails({ details }: { details: Record<string, unknown> | null }) {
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
        {d.reranker ? (
          <Fact label={t('status.details.melchior.reranker')}>
            {rerankStateText(d.reranker.state)}
            {d.reranker.enabled && d.reranker.model ? (
              <span className={`${styles.note} ${styles.data}`}> {d.reranker.model}</span>
            ) : null}
            {d.reranker.note ? <span className={styles.note}> ({d.reranker.note})</span> : null}
          </Fact>
        ) : null}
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

export function BalthasarDetails({
  details,
  bindProvider,
}: {
  details: Record<string, unknown> | null;
  bindProvider?: (cell: ProviderCell) => ContextMenuHandlers;
}) {
  const rows = readBalthasar(details);
  const cells = providersFromDetails(details);
  if (rows.length === 0)
    return <p className={styles.note}>{t('status.details.balthasar.noProviders')}</p>;
  return (
    <>
      <p className={styles.sub}>{t('status.details.balthasar.providers')}</p>
      <ul className={styles.providerList}>
        {rows.map((row, index) => {
          const known = ['ok', 'degraded', 'down', 'unknown', 'unconfigured'].includes(row.status)
            ? (row.status as 'ok' | 'degraded' | 'down' | 'unknown' | 'unconfigured')
            : 'unknown';
          const cell = cells[index] as ProviderCell;
          return (
            <li
              key={row.id}
              className={styles.providerItem}
              data-provider={row.id}
              // eslint-disable-next-line jsx-a11y/no-noninteractive-tabindex -- focusable so Shift+F10 opens the provider menu
              tabIndex={bindProvider ? 0 : undefined}
              {...(bindProvider ? bindProvider(cell) : {})}
            >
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
