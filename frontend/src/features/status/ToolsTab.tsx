import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useState, type HTMLAttributes } from 'react';
import { queryKeys } from '../../api/keys';
import { toolsApi, type Tool } from '../../api/tools';
import {
  Button,
  ConfirmDialog,
  ContextMenu,
  DataTable,
  FormError,
  RouteProgress,
  Switch,
  useContextMenu,
  useToast,
  type Column,
  type MenuItem,
} from '../../components';
import { it, t } from '../../i18n';
import { copyText, governanceErrorText } from '../governance/errors';
import { toolLabel } from '../sessions/tools/labels';
import styles from './StatusPage.module.css';

const BUILTIN = 'builtin';
const DESCRIPTIONS: Readonly<Record<string, string>> = it.tools.descriptions;

/** What models may call: switched on or off, and which write tools run without asking. */
export function ToolsTab() {
  const queryClient = useQueryClient();
  const toast = useToast();
  const menu = useContextMenu<Tool>();
  const [marking, setMarking] = useState<Tool | null>(null);
  const [enabling, setEnabling] = useState<string | null>(null);
  const query = useQuery({
    queryKey: queryKeys.tools,
    queryFn: ({ signal }) => toolsApi.list({ signal }),
    retry: false,
  });
  const update = useMutation({
    mutationFn: ({
      name,
      ...body
    }: {
      name: string;
      enabled?: boolean;
      safe?: boolean;
      destructive?: boolean;
    }) => toolsApi.update(name, body),
    onSettled: () => queryClient.invalidateQueries({ queryKey: queryKeys.tools }),
  });

  // Removing the confirmation is asked first; asking again is not.
  const setSafe = (tool: Tool, safe: boolean) => {
    if (safe) setMarking(tool);
    else update.mutate({ name: tool.name, safe: false });
  };

  if (query.isPending) return <RouteProgress section={t('tools.admin.tab')} />;
  if (query.isError) {
    return (
      <div role="alert">
        <p>
          {t('tools.admin.failed')} {governanceErrorText(query.error)}
        </p>
        <Button onClick={() => void query.refetch()}>{t('common.retry')}</Button>
      </div>
    );
  }

  const items = (tool: Tool): MenuItem[] => [
    {
      id: 'enabled',
      label: t(tool.enabled ? 'tools.admin.disable' : 'tools.admin.enable'),
      onSelect: () => update.mutate({ name: tool.name, enabled: !tool.enabled }),
    },
    ...(tool.kind !== 'interaction' && !tool.declared_destructive
      ? [
          {
            id: 'destructive',
            label: t(
              tool.destructive ? 'tools.admin.unmarkDestructive' : 'tools.admin.markDestructive',
            ),
            onSelect: () => update.mutate({ name: tool.name, destructive: !tool.destructive }),
          },
        ]
      : []),
    ...(tool.source !== BUILTIN
      ? [
          {
            id: 'enable-source',
            label: t('tools.admin.enableSource'),
            onSelect: () => setEnabling(tool.source),
          },
        ]
      : []),
    ...(tool.kind === 'write' && !tool.destructive
      ? [
          {
            id: 'safe',
            label: t(tool.safe ? 'tools.admin.unmarkSafe' : 'tools.admin.markSafe'),
            onSelect: () => setSafe(tool, !tool.safe),
          },
        ]
      : []),
    {
      id: 'copy',
      label: t('tools.admin.copyName'),
      separated: true,
      onSelect: () => {
        void copyText(tool.name).then((done) =>
          toast.show(t(done ? 'common.copied' : 'models.menu.copyFailed')),
        );
      },
    },
  ];

  const columns: Column<Tool>[] = [
    {
      key: 'name',
      header: t('tools.admin.name'),
      render: (tool) => (
        <>
          <strong>{toolLabel(tool.name, tool.title)}</strong>
          <br />
          <code>{tool.name}</code>
        </>
      ),
    },
    {
      key: 'description',
      header: t('tools.admin.description'),
      render: (tool) => DESCRIPTIONS[tool.name] ?? tool.description,
    },
    { key: 'kind', header: t('tools.admin.kind'), render: (tool) => t(`tools.kinds.${tool.kind}`) },
    {
      key: 'enabled',
      header: t('tools.admin.enabled'),
      render: (tool) => (
        <Switch
          label={
            <span className="sr-only">{t('tools.admin.enabledFor', { name: tool.name })}</span>
          }
          checked={tool.enabled}
          onChange={(event) => update.mutate({ name: tool.name, enabled: event.target.checked })}
        />
      ),
    },
    {
      key: 'destructive',
      header: t('tools.admin.destructive'),
      render: (tool) =>
        tool.kind === 'interaction' ? (
          '—'
        ) : (
          <Switch
            label={
              <span className="sr-only">
                {t('tools.admin.destructiveFor', { name: tool.name })}
              </span>
            }
            checked={tool.destructive}
            disabled={tool.declared_destructive}
            onChange={(event) =>
              update.mutate({ name: tool.name, destructive: event.target.checked })
            }
          />
        ),
    },
    {
      key: 'safe',
      header: t('tools.admin.safe'),
      render: (tool) =>
        tool.kind === 'write' ? (
          <>
            <Switch
              label={
                <span className="sr-only">{t('tools.admin.safeFor', { name: tool.name })}</span>
              }
              checked={tool.safe && !tool.destructive}
              disabled={tool.destructive}
              onChange={(event) => setSafe(tool, event.target.checked)}
            />
            {tool.destructive ? <p>{t('tools.admin.noSafeDestructive')}</p> : null}
            {tool.safe_outdated ? <p>{t('tools.admin.safeOutdated')}</p> : null}
          </>
        ) : (
          '—'
        ),
    },
  ];

  const rowProps = (tool: Tool): HTMLAttributes<HTMLTableRowElement> => ({
    ...menu.bind(tool),
    tabIndex: 0,
  });

  const sources = [...new Set(query.data.map((tool) => tool.source))];
  const sourceName = (source: string) =>
    source === BUILTIN ? t('tools.admin.builtin') : t('tools.admin.source', { source });

  return (
    <div className={styles.tools}>
      <FormError>{update.isError ? governanceErrorText(update.error) : null}</FormError>
      {query.data.length === 0 ? <p>{t('tools.admin.empty')}</p> : null}
      {sources.map((source) => (
        <section key={source} aria-label={sourceName(source)}>
          <h3>{sourceName(source)}</h3>
          {source === BUILTIN ? null : (
            <>
              <p>{t('tools.admin.externalNote')}</p>
              <Button size="sm" onClick={() => setEnabling(source)}>
                {t('tools.admin.enableSource')}
              </Button>
            </>
          )}
          <DataTable
            caption={`${t('tools.admin.caption')}: ${sourceName(source)}`}
            columns={columns}
            rows={query.data.filter((tool) => tool.source === source)}
            getRowKey={(tool) => tool.name}
            getRowProps={rowProps}
            empty={t('tools.admin.empty')}
          />
        </section>
      ))}
      <ContextMenu menu={menu} label={t('tools.admin.menu')} items={items} />
      {enabling !== null ? (
        <ConfirmDialog
          title={t('tools.admin.enableSourceTitle', { source: enabling })}
          objectName={enabling}
          confirmLabel={t('tools.admin.enableSourceConfirm')}
          onClose={() => setEnabling(null)}
          onConfirm={async () => {
            await toolsApi.updateSource(enabling, { enabled: true });
            await queryClient.invalidateQueries({ queryKey: queryKeys.tools });
          }}
          errorMessage={governanceErrorText}
        >
          <p>{t('tools.admin.enableSourceBody')}</p>
        </ConfirmDialog>
      ) : null}
      {marking ? (
        <ConfirmDialog
          title={t('tools.admin.safeTitle', { name: toolLabel(marking.name, marking.title) })}
          objectName={marking.name}
          confirmLabel={t('tools.admin.safeConfirm')}
          danger
          onClose={() => setMarking(null)}
          onConfirm={async () => {
            await update.mutateAsync({ name: marking.name, safe: true });
          }}
          errorMessage={governanceErrorText}
        >
          <p>{t('tools.admin.safeBody')}</p>
        </ConfirmDialog>
      ) : null}
    </div>
  );
}
