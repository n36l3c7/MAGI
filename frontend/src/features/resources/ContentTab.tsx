import { documentsApi } from '../../api/resources';
import type { DocumentDetail } from '../../api/types';
import { Markdown } from '../../components';
import { formatBytes } from '../../lib/format';
import { t } from '../../i18n';
import styles from './Document.module.css';
import prose from './Prose.module.css';

/** The current text, rendered as untrusted Markdown, and the original file of an import. */
export function ContentTab({ doc }: { doc: DocumentDetail }) {
  const imported = doc.kind === 'imported';
  return (
    <div className="stack">
      {doc.deleted_at ? (
        <p role="note" className={styles.notice}>
          {t('resources.doc.deletedNotice')}
        </p>
      ) : null}
      {imported ? (
        <div className={styles.originalBox}>
          <span className={`label ${styles.stripLabel}`}>{t('resources.doc.imported')}</span>
          <p>
            {t('resources.content.importedNote')}
            {doc.text_modified ? ` ${t('resources.content.textModifiedNote')}` : ''}
          </p>
          {doc.original_size !== null ? (
            <p className={styles.muted}>
              {doc.original_mime ?? ''} · {formatBytes(doc.original_size)}
            </p>
          ) : null}
          <a className={styles.downloadLink} href={documentsApi.originalUrl(doc.id)} download>
            {t('resources.content.downloadOriginal')}
          </a>
        </div>
      ) : null}
      {doc.import_note ? (
        <p role="note" className={styles.notice}>
          <strong>{t('resources.content.importNote')}</strong> {t('resources.content.noTextNote')}
        </p>
      ) : null}
      {doc.content.trim() ? (
        <Markdown className={prose.prose}>{doc.content}</Markdown>
      ) : (
        <p className={styles.muted}>{t('resources.content.empty')}</p>
      )}
    </div>
  );
}
