import { useQuery } from '@tanstack/react-query';
import { useState } from 'react';
import { useSearchParams } from 'react-router-dom';
import { usePermissions } from '../../api/auth';
import { queryKeys } from '../../api/keys';
import { documentsApi } from '../../api/resources';
import type { DocumentDetail, DocumentVersion } from '../../api/types';
import {
  Badge,
  Button,
  Checkbox,
  ConfirmDialog,
  ContextMenu,
  DataTable,
  Markdown,
  Pagination,
  Skeleton,
  useContextMenu,
  useToast,
  type Column,
} from '../../components';
import { useDocumentExport } from '../export/useDocumentExport';
import { formatBytes, formatDateTime } from '../../lib/format';
import { t } from '../../i18n';
import { personName } from '../../lib/person';
import { documentCapabilities } from './capabilities';
import { DiffView } from './DiffView';
import styles from './Document.module.css';
import { useInvalidateDocuments } from './hooks';
import { resourceErrorMessage } from './messages';
import prose from './Prose.module.css';

const LIMIT = 20;

function useVersion(id: string, number: number | null) {
  return useQuery({
    queryKey: queryKeys.documentVersion(id, number ?? 0),
    queryFn: ({ signal }) => documentsApi.version(id, number!, { signal }),
    enabled: number !== null,
    retry: false,
  });
}

function VersionView({
  doc,
  number,
  onClose,
}: {
  doc: DocumentDetail;
  number: number;
  onClose: () => void;
}) {
  const docId = doc.id;
  const version = useVersion(docId, number);
  const exporter = useDocumentExport();
  return (
    <section className={styles.panelBox} aria-labelledby="version-view-title">
      <div className={`${styles.actionsRow} ${styles.panelHead}`}>
        <h3 id="version-view-title" className={styles.subTitle}>
          {t('resources.versions.viewTitle', { number })}
        </h3>
        <Badge tone="muted">{t('resources.versions.readOnly')}</Badge>
        <Button
          aria-label={t('exports.exportVersion', { number })}
          loading={exporter.pending}
          onClick={() => exporter.exportDocument(doc, number)}
        >
          {t('exports.action')}
        </Button>
        <Button
          aria-label={t('exports.printVersion', { number })}
          onClick={() => exporter.printDocument(doc, number)}
        >
          {t('exports.print')}
        </Button>
        <Button onClick={onClose}>{t('common.close')}</Button>
      </div>
      {version.isPending ? (
        <Skeleton className={styles.blockSkeleton} />
      ) : version.isError ? (
        <p role="alert">{resourceErrorMessage(version.error)}</p>
      ) : version.data.content.trim() ? (
        <Markdown className={prose.prose}>{version.data.content}</Markdown>
      ) : (
        <p className={styles.muted}>{t('resources.content.empty')}</p>
      )}
    </section>
  );
}

function Compare({
  docId,
  from,
  to,
  onClose,
}: {
  docId: string;
  from: number;
  to: number;
  onClose: () => void;
}) {
  const older = useVersion(docId, from);
  const newer = useVersion(docId, to);
  const failed = older.error ?? newer.error;
  return (
    <section className={styles.panelBox} aria-labelledby="version-compare-title">
      <div className={`${styles.actionsRow} ${styles.panelHead}`}>
        <h3 id="version-compare-title" className={styles.subTitle}>
          {t('resources.versions.compareTitle', { from, to })}
        </h3>
        <Button onClick={onClose}>{t('common.close')}</Button>
      </div>
      {failed ? (
        <p role="alert">{resourceErrorMessage(failed)}</p>
      ) : older.data && newer.data ? (
        <DiffView
          oldText={older.data.content}
          newText={newer.data.content}
          oldLabel={t('resources.versions.label', { number: from })}
          newLabel={t('resources.versions.label', { number: to })}
        />
      ) : (
        <Skeleton className={styles.blockSkeleton} />
      )}
    </section>
  );
}

export function VersionsTab({ doc }: { doc: DocumentDetail }) {
  const { me, has } = usePermissions();
  const toast = useToast();
  const invalidate = useInvalidateDocuments();
  const [restoring, setRestoring] = useState<number | null>(null);
  const [offset, setOffset] = useState(0);
  // A link to one version (`?version=2`) opens it.
  const [params] = useSearchParams();
  const linked = Number(params.get('version'));
  const [viewing, setViewing] = useState<number | null>(
    Number.isInteger(linked) && linked > 0 ? linked : null,
  );
  const [picked, setPicked] = useState<number[]>([]);
  const [comparing, setComparing] = useState<[number, number] | null>(null);
  const menu = useContextMenu<DocumentVersion>();
  const exporter = useDocumentExport();
  const view = (number: number) => {
    setComparing(null);
    setViewing(number);
  };

  const list = useQuery({
    queryKey: queryKeys.documentVersions(doc.id, { limit: LIMIT, offset }),
    queryFn: ({ signal }) => documentsApi.versions(doc.id, { limit: LIMIT, offset }, { signal }),
    retry: false,
  });

  // Shown to whoever may edit; the server checks again.
  const canEdit = documentCapabilities(has, doc).edit;
  const restorable = (v: DocumentVersion) => canEdit && v.id !== doc.current_version_id;

  const restore = async (number: number) => {
    const saved = await documentsApi.restoreVersion(doc.id, number);
    await invalidate();
    setViewing(null);
    setComparing(null);
    setPicked([]);
    setOffset(0);
    toast.show(t('resources.versions.restored', { number, created: saved.version_number }));
  };

  const author = (version: DocumentVersion): string => {
    if (version.created_by === null) return t('resources.versions.unknownAuthor');
    if (version.created_by === me?.user.id) return t('resources.versions.you');
    if (version.created_by === doc.author_id)
      return personName(doc.author_display_name, doc.author_deleted);
    return t('resources.versions.teamMember');
  };

  const toggle = (number: number, checked: boolean) =>
    setPicked((current) =>
      checked ? [...current, number].slice(-2) : current.filter((n) => n !== number),
    );

  const columns: Column<DocumentVersion>[] = [
    {
      key: 'pick',
      header: <span className="sr-only">{t('resources.versions.pick')}</span>,
      headerText: t('resources.versions.pick'),
      render: (v) => (
        <Checkbox
          label={
            <span className="sr-only">
              {t('resources.versions.pickNamed', { number: v.number })}
            </span>
          }
          checked={picked.includes(v.number)}
          onChange={(e) => toggle(v.number, e.target.checked)}
        />
      ),
    },
    {
      key: 'number',
      header: t('resources.versions.number'),
      mono: true,
      render: (v) => (
        <span>
          {v.number}{' '}
          {v.id === doc.current_version_id ? (
            <Badge tone="solid">{t('resources.versions.current')}</Badge>
          ) : null}
        </span>
      ),
    },
    { key: 'author', header: t('resources.versions.author'), render: author },
    {
      key: 'date',
      header: t('resources.versions.date'),
      align: 'right',
      mono: true,
      render: (v) => formatDateTime(v.created_at),
    },
    {
      key: 'note',
      header: t('resources.versions.note'),
      render: (v) =>
        v.note ?? <span className={styles.muted}>{t('resources.versions.noNote')}</span>,
    },
    {
      key: 'size',
      header: t('resources.versions.size'),
      align: 'right',
      mono: true,
      render: (v) => formatBytes(v.size),
    },
    {
      key: 'actions',
      header: <span className="sr-only">{t('resources.trash.actions')}</span>,
      headerText: t('resources.trash.actions'),
      render: (v) => (
        <span className={styles.actionsRow}>
          <Button
            aria-label={t('resources.versions.viewNamed', { number: v.number })}
            onClick={() => view(v.number)}
          >
            {t('resources.versions.view')}
          </Button>
          {restorable(v) ? (
            <Button
              aria-label={t('resources.versions.restoreNamed', { number: v.number })}
              onClick={() => setRestoring(v.number)}
            >
              {t('resources.versions.restore')}
            </Button>
          ) : null}
        </span>
      ),
    },
  ];

  return (
    <div className="stack">
      {list.isPending ? (
        <Skeleton className={styles.blockSkeleton} />
      ) : list.isError ? (
        <div role="alert">
          <p>{resourceErrorMessage(list.error)}</p>
          <Button onClick={() => void list.refetch()}>{t('common.retry')}</Button>
        </div>
      ) : (
        <>
          <p className={styles.muted}>{t('resources.versions.intro')}</p>
          <DataTable
            caption={t('resources.versions.caption')}
            columns={columns}
            rows={list.data.items}
            getRowKey={(v) => v.id}
            getRowProps={(v) => {
              const bound = menu.bind(v);
              return {
                ...bound,
                tabIndex: 0,
                'aria-selected': menu.state?.target.id === v.id || undefined,
                onKeyDown: (event) => {
                  bound.onKeyDown(event);
                  if (event.key === 'Enter' && event.target === event.currentTarget) view(v.number);
                },
              };
            }}
          />
          <Pagination total={list.data.total} limit={LIMIT} offset={offset} onChange={setOffset} />
          <div className={styles.actionsRow}>
            <Button
              variant="primary"
              disabled={picked.length !== 2}
              onClick={() => {
                const [a, b] = [...picked].sort((x, y) => x - y) as [number, number];
                setViewing(null);
                setComparing([a, b]);
              }}
            >
              {t('resources.versions.compare')}
            </Button>
            <span className={styles.muted}>{t('resources.versions.compareHint')}</span>
          </div>
        </>
      )}
      <ContextMenu
        menu={menu}
        label={t('resources.menu.version')}
        items={(v) => [
          {
            id: 'view',
            label: t('resources.menu.versionView'),
            shortcut: t('resources.menu.enterKey'),
            onSelect: () => view(v.number),
          },
          {
            id: 'export',
            label: t('exports.exportVersion', { number: v.number }),
            onSelect: () => exporter.exportDocument(doc, v.number),
          },
          {
            id: 'print',
            label: t('exports.printVersion', { number: v.number }),
            onSelect: () => exporter.printDocument(doc, v.number),
          },
          ...(doc.current_version !== null && v.number !== doc.current_version
            ? [
                {
                  id: 'compare',
                  label: t('resources.menu.versionCompareCurrent'),
                  onSelect: () => {
                    setViewing(null);
                    setComparing(
                      [v.number, doc.current_version as number].sort((a, b) => a - b) as [
                        number,
                        number,
                      ],
                    );
                  },
                },
              ]
            : []),
          {
            id: 'pick',
            label: t(
              picked.includes(v.number)
                ? 'resources.menu.versionUnpick'
                : 'resources.menu.versionPick',
            ),
            onSelect: () => toggle(v.number, !picked.includes(v.number)),
          },
          ...(restorable(v)
            ? [
                {
                  id: 'restore',
                  label: t('resources.versions.restore'),
                  separated: true,
                  onSelect: () => setRestoring(v.number),
                },
              ]
            : []),
        ]}
      />
      {restoring !== null ? (
        <ConfirmDialog
          title={t('resources.versions.restoreTitle', { number: restoring })}
          objectName={`${doc.title} · ${t('resources.versions.label', { number: restoring })}`}
          confirmLabel={t('resources.versions.restoreConfirm')}
          errorMessage={resourceErrorMessage}
          onConfirm={() => restore(restoring)}
          onClose={() => setRestoring(null)}
        >
          <p>{t('resources.versions.restoreBody', { number: restoring })}</p>
        </ConfirmDialog>
      ) : null}
      {viewing !== null ? (
        <VersionView doc={doc} number={viewing} onClose={() => setViewing(null)} />
      ) : null}
      {comparing ? (
        <Compare
          docId={doc.id}
          from={comparing[0]}
          to={comparing[1]}
          onClose={() => setComparing(null)}
        />
      ) : null}
    </div>
  );
}
