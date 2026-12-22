import type { NotificationItem, NotificationLink } from '../../api/notifications';
import { paths } from '../../app/paths';
import { t } from '../../i18n';
import { formatDateTime } from '../../lib/format';
import { evalPaths } from '../quality/labels';
import { resourcePaths } from '../resources/paths';

export const NOTIFICATIONS_PATH = '/notifiche';

/**
 * One Italian sentence per kind, from the parameters the server computed at read time. No
 * parameters means the target cannot be read any more: a neutral line says so.
 */
export function notificationText(item: NotificationItem): string {
  const p = item.params ?? {};
  if (Object.values(p).every((value) => !value)) return t('notifications.unavailable');

  const actor = p.actor_name || t('notifications.sentences.someone');
  const title = p.session_title ?? '';
  const toSession = title
    ? t('notifications.sentences.toSession', { title })
    : t('notifications.sentences.toASession');
  const inSession = title
    ? t('notifications.sentences.inSession', { title })
    : t('notifications.sentences.inASession');
  const doc = p.document_title ?? '';
  const theDocument = doc
    ? t('notifications.sentences.theDocument', { title: doc })
    : t('notifications.sentences.aDocument');
  const ofDocument = doc
    ? t('notifications.sentences.ofDocument', { title: doc })
    : t('notifications.sentences.ofADocument');

  switch (item.kind) {
    case 'session.invited':
      return p.actor_name
        ? t('notifications.sentences.invited', { actor, session: toSession })
        : t('notifications.sentences.invitedNoActor', { session: toSession });
    case 'session.level_changed': {
      const level =
        p.level === 'read' || p.level === 'write' || p.level === 'owner'
          ? t(`sessions.chat.levels.${p.level}`)
          : null;
      return level
        ? t('notifications.sentences.levelChanged', { session: inSession, level })
        : t('notifications.sentences.levelChangedPlain', { session: inSession });
    }
    case 'document.changed':
      return t('notifications.sentences.documentChanged', { document: theDocument });
    case 'document.index_failed':
      return t('notifications.sentences.indexFailed', { document: ofDocument });
    case 'feedback.received':
      return t('notifications.sentences.feedbackReceived', { actor, session: inSession });
    case 'provider.down':
      return t('notifications.sentences.providerDown', {
        name: p.provider_name || t('notifications.sentences.aProvider'),
      });
    case 'budget.warning': {
      const name = p.provider_name || t('notifications.sentences.aProvider');
      return p.percent !== undefined && p.percent !== ''
        ? t('notifications.sentences.budgetWarningPercent', { name, percent: String(p.percent) })
        : t('notifications.sentences.budgetWarning', { name });
    }
    case 'api_key.expiring':
      return p.key_name
        ? t('notifications.sentences.apiKeyExpiring', { key_name: p.key_name })
        : t('notifications.sentences.apiKeyExpiringPlain');
    case 'evaluation.run_finished':
      return p.run_label
        ? t('notifications.sentences.runFinished', { label: p.run_label })
        : t('notifications.sentences.runFinishedPlain');
    default:
      return t('notifications.generic');
  }
}

/** Where a notification leads; null when there is nothing to open. */
export function notificationPath(link: NotificationLink | null): string | null {
  if (!link) return null;
  switch (link.type) {
    case 'session':
      return `${paths.sessions}/${encodeURIComponent(link.id)}${
        link.message_id ? `#message-${link.message_id}` : ''
      }`;
    case 'document':
      return resourcePaths.document(encodeURIComponent(link.id));
    case 'run':
      return evalPaths.run(link.id);
    case 'provider':
      return paths.models;
    case 'api_keys':
      return paths.profileKeys;
    default:
      return null;
  }
}

const RELATIVE = new Intl.RelativeTimeFormat('it-IT', { numeric: 'auto' });

/** "3 minuti fa", "ieri"; older than a week it is the date. */
export function relativeTime(iso: string, now: number = Date.now()): string {
  const then = new Date(iso).getTime();
  if (Number.isNaN(then)) return '';
  const seconds = Math.round((then - now) / 1000);
  const abs = Math.abs(seconds);
  if (abs < 45) return RELATIVE.format(0, 'second');
  if (abs < 3600) return RELATIVE.format(Math.round(seconds / 60), 'minute');
  if (abs < 86_400) return RELATIVE.format(Math.round(seconds / 3600), 'hour');
  if (abs < 7 * 86_400) return RELATIVE.format(Math.round(seconds / 86_400), 'day');
  return formatDateTime(iso);
}
