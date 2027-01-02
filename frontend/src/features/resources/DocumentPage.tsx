import { useMutation } from '@tanstack/react-query';
import { useState } from 'react';
import { Link, useNavigate, useParams, useSearchParams } from 'react-router-dom';
import { usePermissions } from '../../api/auth';
import { documentsApi } from '../../api/resources';
import { PERMISSIONS, type CommentAnchor, type DocumentDetail } from '../../api/types';
import {
  Badge,
  Button,
  ContextMenu,
  EmptyState,
  Icon,
  LinkButton,
  Menu,
  PageHeader,
  PageLayout,
  RouteProgress,
  TabCount,
  Tabs,
  TlpBadge,
  useContextMenu,
  useShortcut,
  useToast,
  type MenuItem,
} from '../../components';
import { t } from '../../i18n';
import { CommentsTab } from '../comments/CommentsTab';
import { useDocumentExport } from '../export/useDocumentExport';
import { reviewNote } from '../reviews/reviewNote';
import { isStale, PendingShare, useOwnPendingRequest } from '../reviews/ShareRequestControls';
import { documentCapabilities } from './capabilities';
import { ContentTab } from './ContentTab';
import styles from './Document.module.css';
import { DocumentRail } from './DocumentRail';
import { EditorTab } from './EditorTab';
import { EntitiesTab } from './EntitiesTab';
import { useCollections, useDocument, useInvalidateDocuments } from './hooks';
import { docTypeLabel, importFormatLabel, visibilityLabel } from './labels';
import { isUnavailable, resourceErrorMessage } from './messages';
import { MetadataTab } from './MetadataTab';
import { resourcePaths } from './paths';
import { TrashDialog } from './TrashDialog';
import { UnsavedDialog, useUnsavedGuard } from './unsaved';
import { VersionsTab } from './VersionsTab';

const TABS = ['content', 'edit', 'meta', 'versions', 'entities', 'comments'] as const;
type TabId = (typeof TABS)[number];

function NotFound() {
  return (
    <PageLayout width="wide">
      <EmptyState
        title={t('resources.doc.notFoundTitle')}
        action={<LinkButton to={resourcePaths.root}>{t('resources.doc.backToList')}</LinkButton>}
      >
        {t('resources.doc.notFoundBody')}
      </EmptyState>
    </PageLayout>
  );
}

function DocumentView({ doc }: { doc: DocumentDetail }) {
  const pending = useOwnPendingRequest(doc.pending_share_request_id);
  const { has } = usePermissions();
  const toast = useToast();
  const navigate = useNavigate();
  const invalidate = useInvalidateDocuments();
  const exporter = useDocumentExport();
  const headerMenu = useContextMenu<null>();
  const [params, setParams] = useSearchParams();
  const collections = useCollections();
  const [draft, setDraft] = useState<string | null>(null);
  const [deleting, setDeleting] = useState(false);
  // The passage selected for a new comment, and the one to show in the text.
  const [anchor, setAnchor] = useState<CommentAnchor | null>(null);
  const [passage, setPassage] = useState<CommentAnchor | null>(null);

  const dirty = draft !== null && draft !== doc.content;
  const blocker = useUnsavedGuard(dirty);
  const caps = documentCapabilities(has, doc);
  const requested = params.get('tab');
  const tab: TabId = TABS.includes(requested as TabId) ? (requested as TabId) : 'content';
  const goTo = (id: TabId) => setParams({ tab: id }, { replace: true });
  const collection = collections.data?.find((c) => c.id === doc.collection_id);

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

  // "Modifica" opens the editor; the shortcut does the same.
  useShortcut('e', () => goTo('edit'), {
    description: t('resources.shortcuts.editOpen'),
    enabled: caps.edit && tab !== 'edit',
  });
  useShortcut('Delete', () => setDeleting(true), {
    description: t('resources.shortcuts.trashOpen'),
    enabled: caps.delete,
  });

  const menuItems: MenuItem[] = [
    {
      id: 'export',
      label: t('exports.action'),
      disabled: exporter.pending,
      onSelect: () => exporter.exportDocument(doc),
    },
    { id: 'print', label: t('exports.print'), onSelect: () => exporter.printDocument(doc) },
  ];
  if (caps.reindex) {
    menuItems.push({
      id: 'reindex',
      label: t('resources.doc.reindex'),
      disabled: reindex.isPending,
      onSelect: () => reindex.mutate(),
    });
  }
  if (caps.delete) {
    menuItems.push({
      id: 'delete',
      label: t('resources.doc.delete'),
      shortcut: t('resources.menu.deleteKey'),
      danger: true,
      separated: menuItems.length > 0,
      onSelect: () => setDeleting(true),
    });
  }

  // The title stands for the document: every action of the top bar.
  const headerItems = (): MenuItem[] => [
    ...(caps.restore
      ? [
          {
            id: 'restore',
            label: t('resources.trash.restore'),
            disabled: restore.isPending,
            onSelect: () => restore.mutate(),
          },
        ]
      : []),
    ...(caps.edit && tab !== 'edit'
      ? [{ id: 'edit', label: t('resources.doc.edit'), onSelect: () => goTo('edit') }]
      : []),
    ...menuItems,
  ];

  const topBar = (
    <>
      <nav aria-label={t('resources.doc.breadcrumb')} className={styles.crumbs}>
        <Link to={resourcePaths.root}>{t('resources.title')}</Link>
        {collection ? (
          <>
            <span aria-hidden="true">/</span>
            <Link to={resourcePaths.collection(collection.id)}>{collection.name}</Link>
          </>
        ) : null}
      </nav>
      <span className={styles.spacer} />
      {caps.restore ? (
        <Button
          size="sm"
          variant="primary"
          loading={restore.isPending}
          onClick={() => restore.mutate()}
        >
          {t('resources.trash.restore')}
        </Button>
      ) : null}
      {caps.edit && tab !== 'edit' ? (
        <Button size="sm" variant="primary" onClick={() => goTo('edit')}>
          {t('resources.doc.edit')}
        </Button>
      ) : null}
      {menuItems.length > 0 ? (
        <Menu
          label={t('resources.doc.moreActions')}
          alignEnd
          trigger={<Icon name="more" size={18} />}
          items={menuItems}
        />
      ) : null}
    </>
  );

  const notes = (
    <ul className={styles.badges} aria-label={t('resources.doc.properties')}>
      <li>
        <Badge mono>{docTypeLabel(doc.doc_type)}</Badge>
      </li>
      <li>
        <TlpBadge tlp={doc.tlp} />
      </li>
      <li>
        <Badge mono>{visibilityLabel(doc.visibility)}</Badge>
      </li>
      {doc.text_source === 'ocr' || doc.text_source === 'mixed' ? (
        <li>
          <Badge mono>{t('resources.rail.ocr')}</Badge>
          {doc.ocr ? (
            <span className={styles.ocrDetail}>
              {' '}
              {t('resources.rail.ocrDetail', {
                confidence: Math.round(doc.ocr.mean_confidence),
                ocr: doc.ocr.ocr_pages,
                pages: doc.ocr.pages,
              })}
            </span>
          ) : null}
        </li>
      ) : null}
      {doc.import_format ? (
        <li>
          <Badge mono>{importFormatLabel(doc.import_format)}</Badge>
        </li>
      ) : null}
      {doc.text_modified ? (
        <li>
          <Badge tone="solid">{t('resources.doc.textModified')}</Badge>
        </li>
      ) : null}
      {doc.pending_share_request_id ? (
        <li>
          <Badge mono>
            {t(isStale(pending) ? 'teamwork.sharing.stale' : 'teamwork.sharing.pending')}
          </Badge>
        </li>
      ) : null}
      {doc.review_overdue ? (
        <li>
          <Badge tone="solid">{reviewNote(doc)}</Badge>
        </li>
      ) : null}
      {doc.deleted_at ? (
        <li>
          <Badge tone="solid">{t('resources.doc.deleted')}</Badge>
        </li>
      ) : null}
    </ul>
  );

  return (
    <PageLayout width="wide" topBar={topBar}>
      <div
        role="group"
        aria-label={doc.title}
        // eslint-disable-next-line jsx-a11y/no-noninteractive-tabindex
        tabIndex={0}
        {...headerMenu.bind(null)}
      >
        <PageHeader title={doc.title} />
      </div>
      <ContextMenu menu={headerMenu} label={t('resources.menu.document')} items={headerItems} />
      <dl className={styles.dataStrip}>
        <div>
          <dt className="label">{t('resources.fields.collection')}</dt>
          <dd>{collection?.name ?? '—'}</dd>
        </div>
        {doc.current_version !== null ? (
          <div>
            <dt className="label">{t('resources.versions.number')}</dt>
            <dd>{t('resources.versions.label', { number: doc.current_version })}</dd>
          </div>
        ) : null}
        <div>
          <dt className="label">{t('resources.rail.origin')}</dt>
          <dd>
            {doc.kind === 'imported' ? t('resources.doc.imported') : t('resources.doc.native')}
          </dd>
        </div>
      </dl>
      {notes}
      {doc.pending_share_request_id ? <PendingShare doc={doc} /> : null}
      {doc.index_status === 'error' && doc.index_error && caps.edit ? (
        <p role="note" className={styles.notice}>
          {t('resources.doc.indexError')} <span className={styles.mono}>{doc.index_error}</span>
        </p>
      ) : null}

      <div className={styles.docGrid}>
        <div className={styles.docMain}>
          <Tabs
            label={t('resources.doc.sections')}
            value={tab}
            onChange={(id) => goTo(id as TabId)}
            items={[
              {
                id: 'content',
                label: t('resources.tabs.content'),
                content: (
                  <ContentTab
                    doc={doc}
                    passage={passage}
                    onComment={
                      has(PERMISSIONS.commentsWrite) && !doc.deleted_at
                        ? (selected) => {
                            setAnchor(selected);
                            goTo('comments');
                          }
                        : undefined
                    }
                  />
                ),
              },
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
              {
                id: 'comments',
                label: (
                  <>
                    {t('teamwork.comments.tab')}
                    {doc.open_threads ? (
                      <>
                        {' '}
                        <TabCount>{doc.open_threads}</TabCount>
                      </>
                    ) : null}
                  </>
                ),
                content: (
                  <CommentsTab
                    doc={doc}
                    anchor={anchor}
                    onClearAnchor={() => setAnchor(null)}
                    onShowPassage={(target) => {
                      setPassage({ ...target });
                      goTo('content');
                    }}
                    focusId={params.get('comment')}
                  />
                ),
              },
            ]}
          />
        </div>
        <DocumentRail doc={doc} onShowEntities={() => goTo('entities')} />
      </div>

      <UnsavedDialog blocker={blocker} />
      {deleting ? (
        <TrashDialog
          doc={doc}
          onClose={() => setDeleting(false)}
          onTrashed={() => {
            // The text may have unsaved changes: the user just chose to delete the document.
            setDraft(null);
            void navigate(resourcePaths.trash);
          }}
        />
      ) : null}
    </PageLayout>
  );
}

export function DocumentPage() {
  const { id = '' } = useParams();
  const document = useDocument(id);

  if (document.isPending) {
    return (
      <PageLayout width="wide">
        <RouteProgress section={t('resources.title')} />
      </PageLayout>
    );
  }
  if (document.isError) {
    // A refusal and a missing document read the same: nothing hints that it exists.
    if (isUnavailable(document.error)) return <NotFound />;
    return (
      <PageLayout width="wide">
        <div role="alert" className={styles.notice}>
          <p>{resourceErrorMessage(document.error)}</p>
          <Button onClick={() => void document.refetch()}>{t('common.retry')}</Button>
        </div>
      </PageLayout>
    );
  }
  return <DocumentView doc={document.data} />;
}
