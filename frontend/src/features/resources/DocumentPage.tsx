import { useMutation } from '@tanstack/react-query';
import { useState } from 'react';
import { Link, useNavigate, useParams, useSearchParams } from 'react-router-dom';
import { usePermissions } from '../../api/auth';
import { documentsApi } from '../../api/resources';
import type { DocumentDetail } from '../../api/types';
import {
  Badge,
  Button,
  EmptyState,
  PageHeader,
  Skeleton,
  StatusLabel,
  Tabs,
  TlpBadge,
  useToast,
  LinkButton,
} from '../../components';
import { t } from '../../i18n';
import { documentCapabilities } from './capabilities';
import { ConfirmDialog } from './ConfirmDialog';
import { ContentTab } from './ContentTab';
import styles from './Document.module.css';
import { EditorTab } from './EditorTab';
import { EntitiesTab } from './EntitiesTab';
import { useDocument, useInvalidateDocuments } from './hooks';
import { docTypeLabel, indexStatus, visibilityLabel } from './labels';
import { isUnavailable, resourceErrorMessage } from './messages';
import { MetadataTab } from './MetadataTab';
import { resourcePaths } from './paths';
import { UnsavedDialog, useUnsavedGuard } from './unsaved';
import { VersionsTab } from './VersionsTab';

const TABS = ['content', 'edit', 'meta', 'versions', 'entities'] as const;
type TabId = (typeof TABS)[number];

function NotFound() {
  return (
    <EmptyState
      title={t('resources.doc.notFoundTitle')}
      action={<LinkButton to={resourcePaths.root}>{t('resources.doc.backToList')}</LinkButton>}
    >
      {t('resources.doc.notFoundBody')}
    </EmptyState>
  );
}

function DocumentView({ doc }: { doc: DocumentDetail }) {
  const { has } = usePermissions();
  const toast = useToast();
  const navigate = useNavigate();
  const invalidate = useInvalidateDocuments();
  const [params, setParams] = useSearchParams();
  const [draft, setDraft] = useState<string | null>(null);
  const [deleting, setDeleting] = useState(false);

  const dirty = draft !== null && draft !== doc.content;
  const blocker = useUnsavedGuard(dirty);
  const caps = documentCapabilities(has, doc);
  const status = indexStatus(doc.index_status);
  const requested = params.get('tab');
  const tab: TabId = TABS.includes(requested as TabId) ? (requested as TabId) : 'content';

  const reindex = useMutation({
    mutationFn: () => documentsApi.reindex(doc.id),
    onSuccess: async () => {
      await invalidate();
      toast.show(t('resources.doc.reindexRequested'));
    },
    onError: (error) => toast.show(resourceErrorMessage(error)),
  });
  const restore = useMutation({
    mutationFn: () => documentsApi.restore(doc.id),
    onSuccess: async () => {
      await invalidate();
      toast.show(t('resources.trash.restored', { title: doc.title }));
    },
    onError: (error) => toast.show(resourceErrorMessage(error)),
  });

  const actions = (
    <>
      {caps.restore ? (
        <Button variant="primary" loading={restore.isPending} onClick={() => restore.mutate()}>
          {t('resources.trash.restore')}
        </Button>
      ) : null}
      {caps.reindex ? (
        <Button loading={reindex.isPending} onClick={() => reindex.mutate()}>
          {t('resources.doc.reindex')}
        </Button>
      ) : null}
      {caps.delete ? (
        <Button variant="danger" onClick={() => setDeleting(true)}>
          {t('resources.doc.delete')}
        </Button>
      ) : null}
    </>
  );

  return (
    <>
      <p>
        <Link to={resourcePaths.root} className={styles.back}>
          {t('resources.doc.back')}
        </Link>
      </p>
      <PageHeader title={doc.title} actions={actions} />
      <ul className={styles.badges} aria-label={t('resources.doc.properties')}>
        <li>
          <Badge>
            {doc.kind === 'imported' ? t('resources.doc.imported') : t('resources.doc.native')}
          </Badge>
        </li>
        <li>
          <Badge>{docTypeLabel(doc.doc_type)}</Badge>
        </li>
        <li>
          <TlpBadge tlp={doc.tlp} />
        </li>
        <li>
          <Badge>{visibilityLabel(doc.visibility)}</Badge>
        </li>
        {doc.text_modified ? (
          <li>
            <Badge tone="solid">{t('resources.doc.textModified')}</Badge>
          </li>
        ) : null}
        <li>
          <StatusLabel status={status.level} text={status.text} />
        </li>
        {doc.deleted_at ? (
          <li>
            <Badge tone="solid">{t('resources.doc.deleted')}</Badge>
          </li>
        ) : null}
        {doc.current_version !== null ? (
          <li>
            <Badge tone="muted" mono>
              {t('resources.versions.label', { number: doc.current_version })}
            </Badge>
          </li>
        ) : null}
      </ul>
      {doc.index_status === 'error' && doc.index_error && caps.edit ? (
        <p role="note" className={styles.notice}>
          {t('resources.doc.indexError')} <span className={styles.mono}>{doc.index_error}</span>
        </p>
      ) : null}

      <Tabs
        label={t('resources.doc.sections')}
        value={tab}
        onChange={(id) => setParams({ tab: id }, { replace: true })}
        items={[
          { id: 'content', label: t('resources.tabs.content'), content: <ContentTab doc={doc} /> },
          {
            id: 'edit',
            label: dirty ? t('resources.tabs.editDirty') : t('resources.tabs.edit'),
            content: (
              <EditorTab doc={doc} canEdit={caps.edit} draft={draft} onDraftChange={setDraft} />
            ),
          },
          {
            id: 'meta',
            label: t('resources.tabs.meta'),
            content: <MetadataTab doc={doc} caps={caps} />,
          },
          {
            id: 'versions',
            label: t('resources.tabs.versions'),
            content: <VersionsTab doc={doc} />,
          },
          {
            id: 'entities',
            label: t('resources.tabs.entities'),
            content: <EntitiesTab doc={doc} canEdit={caps.editEntities} />,
          },
        ]}
      />

      <UnsavedDialog blocker={blocker} />
      {deleting ? (
        <ConfirmDialog
          title={t('resources.doc.deleteTitle')}
          confirmLabel={t('resources.doc.delete')}
          danger
          onClose={() => setDeleting(false)}
          onConfirm={async () => {
            await documentsApi.remove(doc.id);
            // The text may have unsaved changes: the user just chose to delete the document.
            setDraft(null);
            await invalidate();
            toast.show(t('resources.doc.deletedToast', { title: doc.title }));
            void navigate(resourcePaths.trash);
          }}
        >
          <p>{t('resources.doc.deleteBody')}</p>
        </ConfirmDialog>
      ) : null}
    </>
  );
}

export function DocumentPage() {
  const { id = '' } = useParams();
  const document = useDocument(id);

  if (document.isPending) {
    return (
      <div role="status" aria-busy="true">
        <span className="sr-only">{t('common.loading')}</span>
        <Skeleton className={styles.titleSkeleton} />
        <Skeleton className={styles.blockSkeleton} />
      </div>
    );
  }
  if (document.isError) {
    // A refusal and a missing document read the same: nothing hints that it exists.
    if (isUnavailable(document.error)) return <NotFound />;
    return (
      <div role="alert" className={styles.notice}>
        <p>{resourceErrorMessage(document.error)}</p>
        <Button onClick={() => void document.refetch()}>{t('common.retry')}</Button>
      </div>
    );
  }
  return <DocumentView doc={document.data} />;
}
