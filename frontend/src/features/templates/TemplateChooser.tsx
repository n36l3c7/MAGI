import { useEffect, useRef } from 'react';
import { useNavigate } from 'react-router-dom';
import type { SessionTemplate } from '../../api/types';
import { paths } from '../../app/paths';
import { ContextMenu, LinkButton, useContextMenu } from '../../components';
import { t } from '../../i18n';
import styles from './Templates.module.css';
import { useTemplates } from './TemplatesPage';

/** Template cards of the new-session page: choosing one fills the form, nothing is sent. */
export function TemplateChooser({
  selected,
  preselect,
  onSelect,
}: {
  selected: string | null;
  /** A template to choose as soon as it is listed (`?modello=`). */
  preselect: string | null;
  onSelect: (template: SessionTemplate | null) => void;
}) {
  const navigate = useNavigate();
  const menu = useContextMenu<SessionTemplate>();
  const list = useTemplates('all');
  const templates = list.data?.items ?? [];
  const done = useRef(false);

  useEffect(() => {
    if (done.current || !preselect) return;
    const found = list.data?.items.find((item) => item.id === preselect);
    if (!found) return;
    done.current = true;
    onSelect(found);
  }, [list.data, preselect, onSelect]);

  if (templates.length === 0) return null;
  return (
    <section className={styles.chooser} aria-label={t('teamwork.templates.chooser')}>
      <p className="label">{t('teamwork.templates.chooser')}</p>
      <ul className={styles.cards}>
        {templates.map((template) => (
          <li key={template.id}>
            <button
              type="button"
              className={styles.choice}
              aria-pressed={selected === template.id}
              onClick={() => onSelect(selected === template.id ? null : template)}
              {...menu.bind(template)}
            >
              <b>{template.name}</b>
              {template.description ? (
                <span className={styles.muted}>{template.description}</span>
              ) : null}
            </button>
          </li>
        ))}
      </ul>
      <LinkButton to={paths.sessionTemplates}>{t('teamwork.templates.manage')}</LinkButton>
      <ContextMenu
        menu={menu}
        label={t('teamwork.templates.actions')}
        items={(template) => [
          { id: 'use', label: t('teamwork.templates.use'), onSelect: () => onSelect(template) },
          {
            id: 'manage',
            label: t('teamwork.templates.manage'),
            onSelect: () => void navigate(paths.sessionTemplates),
          },
        ]}
      />
    </section>
  );
}
