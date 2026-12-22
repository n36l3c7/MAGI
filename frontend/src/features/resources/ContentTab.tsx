import { useEffect, useRef } from 'react';
import { useLocation } from 'react-router-dom';
import { documentsApi } from '../../api/resources';
import type { CommentAnchor, DocumentDetail } from '../../api/types';
import { Button, ContextMenu, Markdown, useContextMenu, useToast } from '../../components';
import { anchorFromSelection, passageElements } from '../comments/anchor';
import { formatBytes } from '../../lib/format';
import { t } from '../../i18n';
import styles from './Document.module.css';
import prose from './Prose.module.css';

interface Props {
  doc: DocumentDetail;
  /** Absent for who may not comment. */
  onComment?: ((anchor: CommentAnchor) => void) | undefined;
  /** A commented passage to bring into view. */
  passage?: CommentAnchor | null | undefined;
}

/** The current text, rendered as untrusted Markdown, and the original file of an import. */
export function ContentTab({ doc, onComment, passage }: Props) {
  const imported = doc.kind === 'imported';
  // `#h-…` of a search result, of the outline or of a copied link.
  const { hash, key: visit } = useLocation();
  const toast = useToast();
  const menu = useContextMenu<CommentAnchor>();
  const text = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!passage || !text.current) return;
    const found = passageElements(text.current, passage);
    for (const node of found) node.setAttribute('data-passage', '');
    found[0]?.scrollIntoView?.({ block: 'center' });
    return () => {
      for (const node of found) node.removeAttribute('data-passage');
    };
  }, [passage, doc.content]);

  useEffect(() => {
    if (!hash || !text.current) return;
    const id = hash.slice(1);
    const heading = [...text.current.querySelectorAll<HTMLElement>('[id]')].find(
      (node) => node.id === id,
    );
    if (!heading) return;
    heading.setAttribute('data-section', '');
    heading.scrollIntoView?.({ block: 'start' });
    heading.focus({ preventScroll: true });
    return () => heading.removeAttribute('data-section');
  }, [hash, visit, doc.content]);

  const comment = () => {
    const anchor = anchorFromSelection(text.current);
    if (anchor) onComment?.(anchor);
    else toast.show(t('teamwork.comments.selectionMissing'));
  };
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
        <>
          {onComment ? (
            <div>
              <Button
                size="sm"
                // Pressing it must not drop the selection it is about.
                onMouseDown={(event) => event.preventDefault()}
                onClick={comment}
              >
                {t('teamwork.comments.selection')}
              </Button>
            </div>
          ) : null}
          {/* The right click only adds a menu to a selection; the button does the same. */}
          {/* eslint-disable-next-line jsx-a11y/no-static-element-interactions */}
          <div
            ref={text}
            onContextMenu={(event) => {
              const anchor = onComment ? anchorFromSelection(text.current) : null;
              if (!anchor || event.shiftKey) return;
              menu.bind(anchor).onContextMenu(event);
            }}
            onKeyDown={(event) => {
              const anchor = onComment ? anchorFromSelection(text.current) : null;
              if (anchor) menu.bind(anchor).onKeyDown(event);
            }}
          >
            <Markdown className={prose.prose} headings={doc.headings}>
              {doc.content}
            </Markdown>
          </div>
          <ContextMenu
            menu={menu}
            label={t('teamwork.comments.selectionMenu')}
            items={(anchor) => [
              {
                id: 'comment',
                label: t('teamwork.comments.selection'),
                onSelect: () => onComment?.(anchor),
              },
            ]}
          />
        </>
      ) : (
        <p className={styles.muted}>{t('resources.content.empty')}</p>
      )}
    </div>
  );
}
