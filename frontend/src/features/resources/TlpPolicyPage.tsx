import { useQueryClient } from '@tanstack/react-query';
import { useState } from 'react';
import { Link } from 'react-router-dom';
import { usePermissions } from '../../api/auth';
import { tlpApi, type TlpPolicy, type TlpReach } from '../../api/governance';
import { queryKeys } from '../../api/keys';
import { PERMISSIONS, TLP_LEVELS, type Tlp } from '../../api/types';
import {
  AtFieldEmblem,
  Button,
  Card,
  ConfirmDialog,
  DataTable,
  PageHeader,
  PageLayout,
  Select,
  Skeleton,
  TlpBadge,
  useToast,
  type Column,
} from '../../components';
import { t } from '../../i18n';
import { governanceErrorText } from '../governance/errors';
import { resourcePaths } from './paths';
import styles from './Tlp.module.css';
import { useTlpPolicy } from './tlp';

const REACHES: readonly TlpReach[] = ['local', 'trusted', 'any'];
function ReachBar({ reach }: { reach: TlpReach }) {
  const lit = REACHES.indexOf(reach);
  return (
    <span className={styles.reach} aria-hidden="true">
      {REACHES.map((step, i) => (
        <i key={step} data-on={i <= lit || undefined} />
      ))}
    </span>
  );
}

const reachLabel = (reach: string) =>
  reach === 'local' || reach === 'trusted' || reach === 'any'
    ? t(`governance.tlp.${reach}`)
    : reach;

function PolicyEditor({ policy }: { policy: TlpPolicy }) {
  const client = useQueryClient();
  const toast = useToast();
  const [draft, setDraft] = useState<TlpPolicy>(policy);
  const [confirming, setConfirming] = useState(false);
  const dirty = TLP_LEVELS.some((level) => draft[level] !== policy[level]);

  return (
    <>
      <div className={styles.board}>
        {TLP_LEVELS.map((level) => (
          <div key={level} className={styles.level}>
            <Select
              label={<TlpBadge tlp={level} />}
              value={draft[level]}
              options={REACHES.map((r) => ({ value: r, label: reachLabel(r) }))}
              onValueChange={(value) => setDraft((d) => ({ ...d, [level]: value as TlpReach }))}
            />
            <ReachBar reach={draft[level]} />
          </div>
        ))}
      </div>
      <div className={styles.footer}>
        <Button variant="primary" disabled={!dirty} onClick={() => setConfirming(true)}>
          {t('governance.tlp.save')}
        </Button>
      </div>
      {confirming ? (
        <ConfirmDialog
          title={t('governance.tlp.confirmTitle')}
          confirmLabel={t('governance.tlp.confirmLabel')}
          errorMessage={governanceErrorText}
          onClose={() => setConfirming(false)}
          onConfirm={async () => {
            const saved = await tlpApi.put(draft);
            client.setQueryData(queryKeys.tlpPolicy, saved);
            toast.show(t('governance.tlp.saved'));
          }}
        >
          <p>{t('governance.tlp.confirmBody')}</p>
        </ConfirmDialog>
      ) : null}
    </>
  );
}

function PolicyTable({ policy }: { policy: TlpPolicy }) {
  const columns: Column<Tlp>[] = [
    {
      key: 'level',
      header: t('governance.tlp.level'),
      render: (level) => <TlpBadge tlp={level} />,
    },
    {
      key: 'reach',
      header: t('governance.tlp.reach'),
      render: (level) => (
        <span className={styles.cell}>
          <ReachBar reach={policy[level]} />
          {reachLabel(policy[level])}
        </span>
      ),
    },
  ];
  return (
    <DataTable
      caption={t('governance.tlp.caption')}
      columns={columns}
      rows={TLP_LEVELS}
      getRowKey={(level) => level}
    />
  );
}

/**
 * The TLP policy: which providers may read documents of each classification. Everybody sees
 * it (it explains why a provider is excluded); `collections.manage` edits it.
 */
export function TlpPolicyPage() {
  const { has } = usePermissions();
  const canEdit = has(PERMISSIONS.collectionsManage);
  const policy = useTlpPolicy();
  return (
    <PageLayout width="default">
      <PageHeader
        title={t('governance.tlp.title')}
        description={t('governance.tlp.pageDescription')}
        actions={
          <span className={styles.head}>
            <Link to={resourcePaths.root}>{t('governance.tlp.lead')}</Link>
            <AtFieldEmblem size={48} rings={TLP_LEVELS.length} />
          </span>
        }
      />
      <Card title={t('governance.tlp.title')} headingLevel={2}>
        {policy.isError ? (
          <div role="alert" className={styles.notice}>
            <p>{t('governance.tlp.loadFailed')}</p>
            <p className={styles.muted}>{governanceErrorText(policy.error)}</p>
            <Button onClick={() => void policy.refetch()}>{t('common.retry')}</Button>
          </div>
        ) : !policy.data ? (
          <div role="status" aria-busy="true">
            <span className="sr-only">{t('common.loading')}</span>
            <Skeleton />
          </div>
        ) : canEdit ? (
          <PolicyEditor policy={policy.data} />
        ) : (
          <>
            <PolicyTable policy={policy.data} />
            <p className={styles.note}>{t('governance.tlp.readOnly')}</p>
          </>
        )}
      </Card>
    </PageLayout>
  );
}
