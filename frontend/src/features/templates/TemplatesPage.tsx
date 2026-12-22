import { useQuery, useQueryClient } from '@tanstack/react-query';
import { useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { usePermissions } from '../../api/auth';
import { queryKeys } from '../../api/keys';
import { templatesApi } from '../../api/teamwork';
import { PERMISSIONS, type SessionTemplate, type TemplateScope } from '../../api/types';
import { paths } from '../../app/paths';
import {
  Badge,
  Button,
  Card,
  ConfirmDialog,
  ContextMenu,
  EmptyState,
  PageHeader,
  PageLayout,
  Pagination,
  RouteProgress,
  Tabs,
  useContextMenu,
  useToast,
  type MenuItem,
} from '../../components';
import { t } from '../../i18n';
import { personName } from '../../lib/person';
import { templateErrorText } from './errors';
import { TemplateDialog } from './TemplateDialog';
import styles from './Templates.module.css';

const PAGE = 50;

export function useTemplates(scope: TemplateScope, offset = 0) {
  const params = { scope, limit: PAGE, offset };
  return useQuery({
    queryKey: queryKeys.sessionTemplateList(params),
    queryFn: ({ signal }) => templatesApi.list(params, { signal }),
    retry: false,
  });
}

export const templateNewSessionPath = (id: string) =>
  `${paths.sessions}/nuova?modello=${encodeURIComponent(id)}`;

function TemplateList({ scope }: { scope: 'mine' | 'shared' }) {
  const navigate = useNavigate();
  const client = useQueryClient();
  const toast = useToast();
  const menu = useContextMenu<SessionTemplate>();
  const [offset, setOffset] = useState(0);
  const [editing, setEditing] = useState<SessionTemplate | null>(null);
  const [archiving, setArchiving] = useState<SessionTemplate | null>(null);
  const list = useTemplates(scope, offset);
  const { has } = usePermissions();
  const canChat = has(PERMISSIONS.sessionsUse);

  const items = (template: SessionTemplate): MenuItem[] => [
    ...(canChat
      ? [
          {
            id: 'use',
            label: t('teamwork.templates.use'),
            onSelect: () => void navigate(templateNewSessionPath(template.id)),
          },
        ]
      : []),
    ...(template.can_edit
      ? [
          {
            id: 'edit',
            label: t('teamwork.templates.edit'),
            onSelect: () => setEditing(template),
          },
          {
            id: 'archive',
            label: t('teamwork.templates.archive'),
            danger: true,
            onSelect: () => setArchiving(template),
          },
        ]
      : []),
  ];

  if (list.isPending) return <RouteProgress section={t('teamwork.templates.title')} />;
  if (list.isError) {
    return (
      <div role="alert">
        <p>{templateErrorText(list.error)}</p>
        <Button onClick={() => void list.refetch()}>{t('common.retry')}</Button>
      </div>
    );
  }
  if (list.data.items.length === 0) return <EmptyState title={t('teamwork.templates.empty')} />;
  return (
    <>
      <ul className={styles.list} aria-label={t('teamwork.templates.list')}>
        {list.data.items.map((template) => (
          <li
            key={template.id}
            // eslint-disable-next-line jsx-a11y/no-noninteractive-tabindex
            tabIndex={0}
            {...menu.bind(template)}
          >
            <Card
              title={template.name}
              actions={
                <Badge mono>
                  {t(
                    template.visibility === 'shared'
                      ? 'teamwork.templates.sharedTag'
                      : 'teamwork.templates.personalTag',
                  )}
                </Badge>
              }
              footer={
                <div className={styles.buttons}>
                  {items(template).map((row) => (
                    <Button
                      key={row.id}
                      size="sm"
                      variant={row.id === 'use' ? 'primary' : 'ghost'}
                      onClick={row.onSelect}
                    >
                      {row.label}
                    </Button>
                  ))}
                </div>
              }
            >
              {template.description ? <p>{template.description}</p> : null}
              <p className={styles.muted}>
                {t('teamwork.templates.by', {
                  name: personName(template.owner_display_name, template.owner_deleted),
                })}
              </p>
              {template.collections_unavailable || template.pins_unavailable ? (
                <p className={styles.notice}>
                  {t('teamwork.templates.unavailable', {
                    collections: template.collections_unavailable ?? 0,
                    pins: template.pins_unavailable ?? 0,
                  })}
                </p>
              ) : null}
            </Card>
          </li>
        ))}
      </ul>
      <Pagination total={list.data.total} limit={PAGE} offset={offset} onChange={setOffset} />
      <ContextMenu menu={menu} label={t('teamwork.templates.actions')} items={items} />
      {editing ? <TemplateDialog template={editing} onClose={() => setEditing(null)} /> : null}
      {archiving ? (
        <ConfirmDialog
          title={t('teamwork.templates.archiveTitle')}
          objectName={archiving.name}
          confirmLabel={t('teamwork.templates.archive')}
          danger
          errorMessage={templateErrorText}
          onClose={() => setArchiving(null)}
          onConfirm={async () => {
            await templatesApi.remove(archiving.id);
            await client.invalidateQueries({ queryKey: queryKeys.sessionTemplates });
            toast.show(t('teamwork.templates.archived'));
          }}
        >
          <p>{t('teamwork.templates.archiveBody')}</p>
        </ConfirmDialog>
      ) : null}
    </>
  );
}

export function TemplatesPage() {
  const [creating, setCreating] = useState(false);
  return (
    <PageLayout>
      <PageHeader
        title={t('teamwork.templates.title')}
        description={t('teamwork.templates.description')}
        actions={
          <Button variant="primary" onClick={() => setCreating(true)}>
            {t('teamwork.templates.new')}
          </Button>
        }
      />
      <Tabs
        label={t('teamwork.templates.tabs')}
        items={[
          {
            id: 'mine',
            label: t('teamwork.templates.mine'),
            content: <TemplateList scope="mine" />,
          },
          {
            id: 'shared',
            label: t('teamwork.templates.shared'),
            content: <TemplateList scope="shared" />,
          },
        ]}
      />
      {creating ? <TemplateDialog onClose={() => setCreating(false)} /> : null}
    </PageLayout>
  );
}
