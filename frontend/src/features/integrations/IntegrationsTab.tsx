import { useQuery } from '@tanstack/react-query';
import { nikApi } from '../../api/integrations';
import { queryKeys } from '../../api/keys';
import { Button, RouteProgress } from '../../components';
import { t } from '../../i18n';
import { AccountsCard } from './AccountsCard';
import { CatalogueCard } from './CatalogueCard';
import { nikErrorText } from './errors';
import { NikCard } from './NikCard';
import styles from './Integrations.module.css';

/** Status, "Integrations": the Nik card, then what depends on it. */
export function IntegrationsTab() {
  const query = useQuery({
    queryKey: queryKeys.nik,
    queryFn: ({ signal }) => nikApi.get({ signal }),
    retry: false,
  });

  if (query.isPending) return <RouteProgress section={t('integrations.tab')} />;
  if (query.isError) {
    return (
      <div role="alert">
        <p>
          {t('integrations.failed')} {nikErrorText(query.error)}
        </p>
        <Button onClick={() => void query.refetch()}>{t('common.retry')}</Button>
      </div>
    );
  }
  const nik = query.data;
  return (
    <div className={styles.tab}>
      <NikCard nik={nik} />
      {nik ? (
        <>
          {/* Another address is another catalogue and other accounts. */}
          <CatalogueCard key={`c-${nik.base_url}`} nik={nik} />
          <AccountsCard key={`a-${nik.base_url}`} />
        </>
      ) : null}
    </div>
  );
}
