import { useQuery } from '@tanstack/react-query';
import { useId } from 'react';
import { isApiError } from '../../api/errors';
import { queryKeys } from '../../api/keys';
import { providersApi } from '../../api/resources';
import type { Provider } from '../../api/types';
import { Button, ContextMenu, Icon, Skeleton, useContextMenu, useToast } from '../../components';
import { t } from '../../i18n';
import { formatNumber } from '../../lib/format';
import styles from './Models.module.css';

/** Models of one provider, asked of the provider only once the list is opened. */
export function useProviderModels(provider: Provider, open: boolean) {
  return useQuery({
    queryKey: queryKeys.providerModels(provider.id),
    queryFn: ({ signal }) => providersApi.models(provider.id, { signal }),
    enabled: open,
    retry: false,
    staleTime: 60_000,
  });
}

interface ProviderModelsProps {
  provider: Provider;
  open: boolean;
  onToggle: () => void;
  query: ReturnType<typeof useProviderModels>;
}

type Model = NonNullable<ReturnType<typeof useProviderModels>['data']>[number];

export function ProviderModels({ provider, open, onToggle, query }: ProviderModelsProps) {
  const regionId = useId();
  const toast = useToast();
  const menu = useContextMenu<Model>();
  const unusable = isApiError(query.error) && query.error.status === 409;

  const copy = async (model: Model) => {
    try {
      await navigator.clipboard.writeText(model.id);
      toast.show(t('models.menu.copied'));
    } catch {
      toast.show(t('models.menu.copyFailed'));
    }
  };

  return (
    <div className={styles.models}>
      <button
        type="button"
        className={styles.toggle}
        aria-expanded={open}
        aria-controls={regionId}
        onClick={onToggle}
      >
        <Icon name={open ? 'chevron-down' : 'chevron-right'} size={16} />
        {open ? t('models.models.hide') : t('models.models.show')}
      </button>
      {open ? (
        <div id={regionId}>
          {query.isLoading ? (
            <div role="status" aria-busy="true">
              <span className="sr-only">{t('models.models.loading')}</span>
              <Skeleton />
            </div>
          ) : null}
          {query.isError ? (
            <div role="alert" className="stack">
              <p>{unusable ? t('models.models.unusable') : t('models.models.unreachable')}</p>
              {unusable ? null : (
                <Button size="sm" onClick={() => void query.refetch()}>
                  {t('common.retry')}
                </Button>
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
                // A model row is a context-menu target: focusable so the keyboard reaches it.
                // eslint-disable-next-line jsx-a11y/no-noninteractive-tabindex
                <li key={model.id} tabIndex={0} className={styles.model} {...menu.bind(model)}>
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
          <ContextMenu
            menu={menu}
            label={t('models.menu.model')}
            items={(model) => [
              { id: 'copy', label: t('models.menu.copyId'), onSelect: () => void copy(model) },
            ]}
          />
        </div>
      ) : null}
    </div>
  );
}
