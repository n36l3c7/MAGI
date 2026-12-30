import { useQuery } from '@tanstack/react-query';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import { useId, useState } from 'react';
import { isApiError } from '../../api/errors';
import { queryKeys } from '../../api/keys';
import { providerModelsApi, providersApi } from '../../api/resources';
import type { Provider } from '../../api/types';
import {
  Badge,
  Button,
  ConfirmDialog,
  ContextMenu,
  Icon,
  Menu,
  Skeleton,
  useContextMenu,
  useToast,
  type MenuItem,
} from '../../components';
import { t } from '../../i18n';
import { formatNumber } from '../../lib/format';
import { modelsErrorMessage } from './messages';
import { ModelDialog, type ModelTarget } from './ModelDialog';
import styles from './Models.module.css';

/** Models of one provider, asked of the provider only while `wanted`. */
export function useProviderModels(provider: Provider, wanted: boolean) {
  return useQuery({
    queryKey: queryKeys.providerModels(provider.id),
    queryFn: ({ signal }) => providersApi.models(provider.id, { signal }),
    enabled: wanted,
    retry: false,
    staleTime: 60_000,
  });
}

interface ProviderModelsProps {
  provider: Provider;
  open: boolean;
  onToggle: () => void;
  query: ReturnType<typeof useProviderModels>;
  /** `providers.manage`: add models, override capabilities, delete the manual ones. */
  canManage: boolean;
}

type Model = NonNullable<ReturnType<typeof useProviderModels>['data']>[number];

export function ProviderModels({
  provider,
  open,
  onToggle,
  query,
  canManage,
}: ProviderModelsProps) {
  const regionId = useId();
  const toast = useToast();
  const menu = useContextMenu<Model>();
  const unusable = isApiError(query.error) && query.error.status === 409;
  const queryClient = useQueryClient();
  const [editing, setEditing] = useState<ModelTarget>(null);
  const [deleting, setDeleting] = useState<Model | null>(null);
  const remove = useMutation({
    mutationFn: (model: Model) => providerModelsApi.remove(provider.id, model.id),
    onSettled: () =>
      queryClient.invalidateQueries({ queryKey: queryKeys.providerModels(provider.id) }),
  });

  const copy = async (model: Model) => {
    try {
      await navigator.clipboard.writeText(model.id);
      toast.show(t('models.menu.copied'));
    } catch {
      toast.show(t('models.menu.copyFailed'));
    }
  };

  const items = (model: Model): MenuItem[] => [
    { id: 'copy', label: t('models.menu.copyId'), onSelect: () => void copy(model) },
    ...(canManage
      ? [{ id: 'edit', label: t('common.edit'), onSelect: () => setEditing({ model }) }]
      : []),
    ...(canManage && model.manual
      ? [
          {
            id: 'delete',
            label: t('common.delete'),
            separated: true,
            danger: true,
            onSelect: () => setDeleting(model),
          },
        ]
      : []),
  ];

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
          {canManage && !unusable ? (
            <div className={styles.row}>
              <Button size="sm" onClick={() => setEditing({})}>
                <Icon name="plus" size={14} /> {t('models.manual.add')}
              </Button>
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
                  <span className={styles.caps}>
                    {model.manual ? <Badge tone="solid">{t('models.manual.mark')}</Badge> : null}
                    {model.vision ? <Badge>{t('models.manual.visionMark')}</Badge> : null}
                    {model.reasoning ? <Badge>{t('models.manual.reasoningMark')}</Badge> : null}
                    <Badge tone={model.tools === true ? 'outline' : 'muted'}>
                      {t(
                        model.tools === true
                          ? 'models.manual.toolsMark'
                          : model.tools === false
                            ? 'models.manual.noToolsMark'
                            : 'models.manual.toolsUndeclaredMark',
                      )}
                    </Badge>
                  </span>
                  {canManage ? (
                    <div className={styles.modelActions}>
                      <Menu
                        label={t('models.manual.actionsFor', { name: model.id })}
                        trigger={<Icon name="more" size={20} />}
                        alignEnd
                        items={items(model)}
                      />
                    </div>
                  ) : null}
                </li>
              ))}
            </ul>
          ) : null}
          <ContextMenu menu={menu} label={t('models.menu.model')} items={items} />
        </div>
      ) : null}
      <ModelDialog providerId={provider.id} target={editing} onClose={() => setEditing(null)} />
      {deleting ? (
        <ConfirmDialog
          title={t('models.manual.deleteTitle')}
          objectName={deleting.id}
          confirmLabel={t('common.delete')}
          danger
          onClose={() => setDeleting(null)}
          onConfirm={async () => {
            await remove.mutateAsync(deleting);
          }}
          errorMessage={modelsErrorMessage}
        >
          <p>{t('models.manual.deleteBody')}</p>
        </ConfirmDialog>
      ) : null}
    </div>
  );
}
