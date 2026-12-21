import { useQuery, useQueryClient } from '@tanstack/react-query';
import { useState } from 'react';
import { queryKeys } from '../../api/keys';
import { settingsApi } from '../../api/resources';
import { Button, FormError, Panel, Skeleton, Switch, useToast } from '../../components';
import { t } from '../../i18n';
import { useSubmit } from '../auth/useSubmit';
import { teamErrorMessage } from './messages';
import styles from './Team.module.css';

function SecurityForm({ initial }: { initial: boolean }) {
  const client = useQueryClient();
  const toast = useToast();
  const [mfaAll, setMfaAll] = useState(initial);
  const save = useSubmit(async () => {
    const saved = await settingsApi.putSecurity({ mfa_required_for_all: mfaAll });
    client.setQueryData(queryKeys.securitySettings, saved);
    setMfaAll(saved.mfa_required_for_all);
    toast.show(t('team.security.saved'));
  });

  return (
    <form
      className="stack"
      onSubmit={(event) => {
        event.preventDefault();
        void save.run();
      }}
    >
      <Switch
        label={t('team.security.mfaAll')}
        hint={t('team.security.mfaAllHint')}
        checked={mfaAll}
        onChange={(e) => setMfaAll(e.target.checked)}
      />
      <FormError>{save.error ? teamErrorMessage(save.error) : null}</FormError>
      <div className={styles.row}>
        <Button type="submit" variant="primary" loading={save.pending}>
          {t('team.security.save')}
        </Button>
      </div>
    </form>
  );
}

export function SecurityTab() {
  const settings = useQuery({
    queryKey: queryKeys.securitySettings,
    queryFn: ({ signal }) => settingsApi.getSecurity({ signal }),
    retry: false,
  });

  return (
    <Panel title={t('team.security.title')}>
      {settings.isLoading ? <Skeleton className={styles.skeleton} /> : null}
      {settings.isError ? (
        <div role="alert" className="stack">
          <p>{t('team.security.loadFailed')}</p>
          <div className={styles.row}>
            <Button onClick={() => void settings.refetch()}>{t('common.retry')}</Button>
          </div>
        </div>
      ) : null}
      {settings.data ? (
        <SecurityForm
          key={String(settings.data.mfa_required_for_all)}
          initial={settings.data.mfa_required_for_all}
        />
      ) : null}
    </Panel>
  );
}
