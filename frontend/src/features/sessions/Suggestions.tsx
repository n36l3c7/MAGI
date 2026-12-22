import { ContextMenu, useContextMenu, type MenuItem } from '../../components';
import { t } from '../../i18n';
import styles from './Thread.module.css';

interface Props {
  items: readonly string[];
  /** Puts the text in the composer; nothing is sent. */
  onUse: (text: string) => void;
  onCopy: (text: string) => void;
}

/** Follow-up questions written by a model, under the last answer: plain text on buttons. */
export function Suggestions({ items, onUse, onCopy }: Props) {
  const menu = useContextMenu<string>();
  const actions = (text: string): MenuItem[] => [
    { id: 'use', label: t('sessions.suggestions.use'), onSelect: () => onUse(text) },
    { id: 'copy', label: t('sessions.suggestions.copy'), onSelect: () => onCopy(text) },
  ];
  return (
    <>
      <ul className={styles.suggestions} aria-label={t('sessions.suggestions.label')}>
        {items.map((text) => (
          <li key={text}>
            <button
              type="button"
              className={styles.suggestion}
              onClick={() => onUse(text)}
              {...menu.bind(text)}
            >
              {text}
            </button>
          </li>
        ))}
      </ul>
      <ContextMenu menu={menu} items={actions} label={t('sessions.suggestions.menu')} />
    </>
  );
}
