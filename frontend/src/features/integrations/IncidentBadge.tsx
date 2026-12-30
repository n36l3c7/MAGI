import type { ChatSession } from '../../api/types';
import { Badge, ContextMenu, TlpBadge, useContextMenu, type MenuItem } from '../../components';
import { dictionary, t } from '../../i18n';
import { useCopy } from '../sessions/useCopy';
import { openInNewTab, useNikLink } from './links';
import styles from './Integrations.module.css';

const SEVERITIES: Readonly<Record<string, string>> = dictionary.tools.verdict.severities;

/** The incident a session is about, linked to its screen in Nik when the link is safe. */
export function IncidentBadge({ session }: { session: ChatSession }) {
  const { incident, integration } = session;
  const href = useNikLink(incident?.web_url ?? integration?.incident_url);
  const menu = useContextMenu<ChatSession>();
  const copy = useCopy();
  if (!incident && !integration) return null;
  const number = incident?.number ?? integration?.incident_number ?? integration?.incident_id ?? '';
  const label = t('integrations.incident.badge', { number });
  const severity = incident?.severity ? (SEVERITIES[incident.severity] ?? incident.severity) : null;
  const marks = (
    <>
      <Badge mono>{label}</Badge>
      {severity ? (
        <Badge tone="muted">{t('integrations.incident.severity', { severity })}</Badge>
      ) : null}
      {incident ? <TlpBadge tlp={incident.tlp} /> : null}
    </>
  );

  const items = (): MenuItem[] => [
    ...(href
      ? [
          {
            id: 'open',
            label: t('integrations.incident.open'),
            onSelect: () => openInNewTab(href),
          },
          {
            id: 'link',
            label: t('integrations.incident.copyLink'),
            onSelect: () => copy(href),
          },
        ]
      : []),
    { id: 'number', label: t('integrations.incident.copyNumber'), onSelect: () => copy(number) },
  ];

  return (
    <>
      {href ? (
        <a
          {...menu.bind(session)}
          className={styles.incident}
          href={href}
          target="_blank"
          rel="noopener noreferrer"
        >
          {marks}
        </a>
      ) : (
        // Focusable so that the menu is reachable from the keyboard.
        // eslint-disable-next-line jsx-a11y/no-noninteractive-tabindex
        <span {...menu.bind(session)} className={styles.incident} tabIndex={0}>
          {marks}
        </span>
      )}
      <ContextMenu menu={menu} label={t('integrations.incident.menu')} items={items} />
    </>
  );
}
