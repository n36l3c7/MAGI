import { useQuery, useQueryClient } from '@tanstack/react-query';
import { useState, type HTMLAttributes } from 'react';
import { Link } from 'react-router-dom';
import { usePermissions } from '../../api/auth';
import { nikApi } from '../../api/integrations';
import { queryKeys } from '../../api/keys';
import { toolsApi, type Tool } from '../../api/tools';
import { PERMISSIONS } from '../../api/types';
import { paths } from '../../app/paths';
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
import { dictionary, t } from '../../i18n';
import { copyText, governanceErrorText } from '../governance/errors';
import { toolLabel } from '../sessions/tools/labels';
import { DestructiveMark, SafeMark, useToolMarks } from './toolMarks';
import styles from './StatusPage.module.css';

const BUILTIN = 'builtin';
/** Its operations are chosen in Integrazioni. */
const NIK = 'nik';
const DESCRIPTIONS: Readonly<Record<string, string>> = dictionary.tools.descriptions;

/** What models may call: switched on or off, and which write tools run without asking. */
export function ToolsTab() {
  const queryClient = useQueryClient();
  const toast = useToast();
  const menu = useContextMenu<Tool>();
  const sourceMenu = useContextMenu<string>();
  const marks = useToolMarks();
  const { update } = marks;
  const [enabling, setEnabling] = useState<string | null>(null);
  const query = useQuery({
    queryKey: queryKeys.tools,
    queryFn: ({ signal }) => toolsApi.list({ signal }),
    retry: false,
  });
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
    ...marks.menuItems(tool),
    ...(tool.source !== BUILTIN
      ? [
          {
            id: 'enable-source',
            label: t('tools.admin.enableSource'),
            onSelect: () => setEnabling(tool.source),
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
      render: (tool) => <DestructiveMark tool={tool} marks={marks} />,
    },
    {
      key: 'safe',
      header: t('tools.admin.safe'),
      render: (tool) => <SafeMark tool={tool} marks={marks} />,
    },
  ];

  const rowProps = (tool: Tool): HTMLAttributes<HTMLTableRowElement> => ({
    ...menu.bind(tool),
    tabIndex: 0,
  });

  const listed = query.data.filter((tool) => tool.source !== NIK);
  const sources = [...new Set(listed.map((tool) => tool.source))];
  const sourceName = (source: string) =>
    source === BUILTIN ? t('tools.admin.builtin') : t('tools.admin.source', { source });

  return (
    <div className={styles.tools}>
      <FormError>{update.isError ? governanceErrorText(update.error) : null}</FormError>
      {listed.length === 0 ? <p>{t('tools.admin.empty')}</p> : null}
      {sources.map((source) => (
        <section key={source} aria-label={sourceName(source)}>
          <h3 {...(source === BUILTIN ? {} : { tabIndex: 0, ...sourceMenu.bind(source) })}>
            {sourceName(source)}
          </h3>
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
            rows={listed.filter((tool) => tool.source === source)}
            getRowKey={(tool) => tool.name}
            getRowProps={rowProps}
            empty={t('tools.admin.empty')}
          />
        </section>
      ))}
      <NikSource />
      <ContextMenu menu={menu} label={t('tools.admin.menu')} items={items} />
      <ContextMenu
        menu={sourceMenu}
        label={t('tools.admin.menu')}
        items={(source) => [
          {
            id: 'enable-source',
            label: t('tools.admin.enableSource'),
            onSelect: () => setEnabling(source),
          },
        ]}
      />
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
      {marks.dialog}
    </div>
  );
}

/** One row for the tools of Nik, for those who can open Integrazioni. */
function NikSource() {
  const { has } = usePermissions();
  const manages = has(PERMISSIONS.integrationsManage);
  const query = useQuery({
    queryKey: queryKeys.nik,
    queryFn: ({ signal }) => nikApi.get({ signal }),
    enabled: manages,
    retry: false,
  });
  const catalogue = query.data?.catalogue;
  if (!manages || !catalogue) return null;
  const name = t('tools.admin.source', { source: NIK });
  return (
    <section aria-label={name}>
      <h3>{name}</h3>
      <p>
        {t('tools.admin.nikSummary', { operations: catalogue.operations })}{' '}
        <Link to={paths.statusIntegrations}>{t('tools.admin.nikLink')}</Link>
      </p>
    </section>
  );
}
