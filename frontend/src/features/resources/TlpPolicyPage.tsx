import { useQueryClient } from '@tanstack/react-query';
import { useState } from 'react';
import { Link } from 'react-router-dom';
import { usePermissions } from '../../api/auth';
import { tlpApi, type TlpPolicy, type TlpReach } from '../../api/governance';
import { queryKeys } from '../../api/keys';
import { PERMISSIONS, TLP_LEVELS, type Tlp } from '../../api/types';
import {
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
import styles from '../governance/Governance.module.css';
import { resourcePaths } from './paths';
import { useTlpPolicy } from './tlp';

const REACHES: readonly TlpReach[] = ['local', 'trusted', 'any'];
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
      <div className={styles.tlpGrid}>
        {TLP_LEVELS.map((level) => (
          <Select
            key={level}
            label={<TlpBadge tlp={level} />}
            value={draft[level]}
            options={REACHES.map((r) => ({ value: r, label: reachLabel(r) }))}
            onValueChange={(value) => setDraft((d) => ({ ...d, [level]: value as TlpReach }))}
          />
        ))}
      </div>
      <div className={styles.footerRow}>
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
    { key: 'level', header: t('governance.tlp.level'), render: (level) => <TlpBadge tlp={level} /> },
    {
      key: 'reach',
      header: t('governance.tlp.reach'),
      render: (level) => reachLabel(policy[level]),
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
        actions={<Link to={resourcePaths.root}>{t('governance.tlp.lead')}</Link>}
      />
      <Card title={t('governance.tlp.title')} headingLevel={2} className={styles.tlpCard}>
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
