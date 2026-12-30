import { useQuery } from '@tanstack/react-query';
import { useEffect } from 'react';
import { useParams, useSearchParams } from 'react-router-dom';
import { isApiError } from '../../api/errors';
import { queryKeys } from '../../api/keys';
import { documentsApi } from '../../api/resources';
import { Markdown } from '../../components';
import { t } from '../../i18n';
import { formatDateTime } from '../../lib/format';
import { useCollections, useDocument } from '../resources/hooks';
import { personName } from '../../lib/person';
import { PrintFrame, PrintStatus } from './PrintFrame';

/**
 * `/resources/documents/:id/print`: the current text, or the version in `?version=`, from the
 * same queries the document page uses.
 */
export function DocumentPrintPage() {
  const { id = '' } = useParams();
  const [params] = useSearchParams();
  const requested = Number.parseInt(params.get('version') ?? '', 10);
  const version = Number.isFinite(requested) && requested > 0 ? requested : null;

  const document_ = useDocument(id);
  const collections = useCollections();
  const versionDetail = useQuery({
    queryKey: queryKeys.documentVersion(id, version ?? 0),
    queryFn: ({ signal }) => documentsApi.version(id, version!, { signal }),
    enabled: version !== null,
    retry: false,
  });

  const title = document_.data?.title;
  useEffect(() => {
    if (title) window.document.title = `${title} · MAGI`;
  }, [title]);

  if (document_.isPending || (version !== null && versionDetail.isPending)) {
    return <PrintStatus>{t('exports.printPage.loading')}</PrintStatus>;
  }
  if (document_.isError || versionDetail.isError) {
    const error = document_.error ?? versionDetail.error;
    const missing = isApiError(error) && (error.status === 404 || error.status === 403);
    return (
      <PrintStatus alert>
        {t(missing ? 'exports.printPage.documentNotFound' : 'exports.printPage.loadFailed')}
      </PrintStatus>
    );
  }

  const doc = document_.data;
  const content = version !== null && versionDetail.data ? versionDetail.data.content : doc.content;
  const shownVersion = version ?? doc.current_version;
  const collection = collections.data?.find((c) => c.id === doc.collection_id);
  const meta = [
    {
      label: t('exports.printPage.owner'),
      value: personName(doc.author_display_name, doc.author_deleted),
    },
    ...(collection ? [{ label: t('exports.printPage.collection'), value: collection.name }] : []),
    ...(shownVersion !== null
      ? [{ label: t('exports.printPage.version'), value: String(shownVersion) }]
      : []),
    {
      label: t('exports.printPage.date'),
      value: formatDateTime(versionDetail.data?.created_at ?? doc.updated_at),
    },
  ];

  return (
    <PrintFrame title={doc.title} tlp={doc.tlp} meta={meta}>
      {content.trim() ? (
        <Markdown>{content}</Markdown>
      ) : (
        <p>{t('exports.printPage.emptyDocument')}</p>
      )}
    </PrintFrame>
  );
}
