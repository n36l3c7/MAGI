import { useQuery } from '@tanstack/react-query';
import { useId, useState } from 'react';
import { isApiError } from '../../api/errors';
import { queryKeys } from '../../api/keys';
import { providersApi } from '../../api/resources';
import type { Provider } from '../../api/types';
import { Button, Icon, Spinner } from '../../components';
import { t } from '../../i18n';
import { formatNumber } from '../../lib/format';
import styles from './Models.module.css';

/** Models of one provider, asked of the provider only when the section is opened. */
export function ProviderModels({ provider }: { provider: Provider }) {
  const [open, setOpen] = useState(false);
  const regionId = useId();
  const query = useQuery({
    queryKey: queryKeys.providerModels(provider.id),
    queryFn: ({ signal }) => providersApi.models(provider.id, { signal }),
    enabled: open,
    retry: false,
    staleTime: 60_000,
  });

  const unusable = isApiError(query.error) && query.error.status === 409;

  return (
    <div className={styles.models}>
      <button
        type="button"
        className={styles.toggle}
        aria-expanded={open}
        aria-controls={regionId}
        onClick={() => setOpen((v) => !v)}
      >
        <Icon name={open ? 'chevron-down' : 'chevron-right'} size={16} />
        {open ? t('models.models.hide') : t('models.models.show')}
      </button>
      {open ? (
        <div id={regionId}>
          {query.isLoading ? <Spinner label={t('models.models.loading')} /> : null}
          {query.isError ? (
            <div role="alert" className="stack">
              <p>{unusable ? t('models.models.unusable') : t('models.models.unreachable')}</p>
              {unusable ? null : (
                <Button onClick={() => void query.refetch()}>{t('common.retry')}</Button>
              )}
            </div>
          ) : null}
          {query.data && query.data.length === 0 ? <p>{t('models.models.empty')}</p> : null}
          {query.data && query.data.length > 0 ? (
            <ul
              className={styles.modelList}
              aria-label={t('models.models.list', { name: provider.display_name })}
            >
              {query.data.map((model) => (
                <li key={model.id}>
                  <span className={styles.mono}>{model.id}</span>
                  {model.display_name && model.display_name !== model.id ? (
                    <span> · {model.display_name}</span>
                  ) : null}
                  {model.context_window ? (
                    <span className={styles.muted}>
                      {' '}
                      · {t('models.models.context', { tokens: formatNumber(model.context_window) })}
                    </span>
                  ) : null}
                </li>
              ))}
            </ul>
          ) : null}
        </div>
      ) : null}
    </div>
  );
}
