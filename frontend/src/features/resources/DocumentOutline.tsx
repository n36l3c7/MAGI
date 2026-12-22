import { Link, useHref, useNavigate } from 'react-router-dom';
import type { DocumentHeading, Uuid } from '../../api/types';
import { Card, ContextMenu, useContextMenu, useToast } from '../../components';
import { t } from '../../i18n';
import styles from './Document.module.css';
import { resourcePaths } from './paths';

/** "Indice": the sections of the current text, each with a link that leads to it. */
export function DocumentOutline({
  documentId,
  headings,
  index,
}: {
  documentId: Uuid;
  headings: readonly DocumentHeading[];
  index: number;
}) {
  const navigate = useNavigate();
  const toast = useToast();
  const menu = useContextMenu<DocumentHeading>();
  const base = useHref(resourcePaths.document(documentId));
  const top = Math.min(...headings.map((h) => h.level));
  // No query: the section is in the content tab, the default one.
  const target = (heading: DocumentHeading) => ({
    pathname: resourcePaths.document(documentId),
    hash: `#${heading.id}`,
  });

  const copy = async (heading: DocumentHeading) => {
    try {
      await navigator.clipboard.writeText(
        new URL(`${base}#${heading.id}`, window.location.origin).href,
      );
      toast.show(t('resources.outline.copied'));
    } catch {
      toast.show(t('resources.outline.copyFailed'));
    }
  };

  return (
    <Card
      index={index}
      title={t('resources.outline.title')}
      aria-label={t('resources.outline.title')}
    >
      <nav aria-label={t('resources.outline.title')}>
        <ul className={styles.outline}>
          {headings.map((heading) => (
            <li
              key={heading.id}
              style={{ paddingInlineStart: `calc(var(--space-3) * ${heading.level - top})` }}
            >
              <Link to={target(heading)} className={styles.outlineLink} {...menu.bind(heading)}>
                {heading.title || heading.path}
              </Link>
            </li>
          ))}
        </ul>
      </nav>
      <ContextMenu
        menu={menu}
        label={t('resources.outline.menu')}
        items={(heading) => [
          {
            id: 'open',
            label: t('resources.outline.open'),
            onSelect: () => void navigate(target(heading)),
          },
          {
            id: 'copy',
            label: t('resources.outline.copy'),
            onSelect: () => void copy(heading),
          },
        ]}
      />
    </Card>
  );
}
