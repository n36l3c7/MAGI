import type { NotificationItem, NotificationLink } from '../../api/notifications';
import { paths } from '../../app/paths';
import { locale, t } from '../../i18n';
import { formatDate, formatDateTime } from '../../lib/format';
import { evalPaths, formatMetric, METRIC_KEYS } from '../quality/labels';
import { resourcePaths } from '../resources/paths';

export const NOTIFICATIONS_PATH = '/notifications';

/**
 * One localised sentence per kind, from the parameters the server computed at read time. No
 * parameters means the target cannot be read any more: a neutral line says so.
 */
export function notificationText(item: NotificationItem): string {
  const p = item.params ?? {};
  if (Object.values(p).every((value) => !value)) return t('notifications.unavailable');

  const actor = item.actor_deleted
    ? t('common.deletedUser')
    : p.actor_name || t('notifications.sentences.someone');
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
      if (p.scope === 'team') {
        return p.actor_name
          ? t('notifications.sentences.teamShared', { actor, session: title ? `«${title}»` : '' })
          : t('notifications.sentences.teamSharedNoActor', {
              session: title ? `«${title}»` : '',
            });
      }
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
    case 'session.owner_changed':
      return t('notifications.sentences.ownerChanged', { session: title ? `«${title}»` : '' });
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
    case 'provider.model_without_tools':
      return t('notifications.sentences.providerModelWithoutTools', {
        model: p.model ?? '',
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
      return runText(p);
    case 'comment.mention':
    case 'comment.reply':
    case 'comment.on_my_document': {
      const where = doc
        ? t('notifications.sentences.onDocument', { title: doc })
        : t('notifications.sentences.onADocument');
      if (item.kind === 'comment.mention') {
        return t('notifications.sentences.commentMention', { actor, document: where });
      }
      if (item.kind === 'comment.reply') {
        return t('notifications.sentences.commentReply', { actor, document: where });
      }
      return t('notifications.sentences.commentOnMine', {
        actor,
        document: doc ? t('notifications.sentences.named', { title: doc }) : '',
      });
    }
    case 'share_request.created':
      return doc
        ? t('notifications.sentences.shareCreatedTitled', { actor, title: doc })
        : t('notifications.sentences.shareCreated', { actor });
    case 'share_request.decided':
      if (p.status === 'approved') {
        return t('notifications.sentences.shareApproved', { actor, document: ofDocument });
      }
      return p.status === 'rejected'
        ? t('notifications.sentences.shareRejected', { actor, document: ofDocument })
        : t('notifications.sentences.shareDecided');
    case 'document.review_due': {
      const date = p.review_by ? formatDate(p.review_by) : '';
      if (!date) return t('notifications.sentences.reviewPlain', { document: theDocument });
      return t(
        p.stage === 'due'
          ? 'notifications.sentences.reviewDue'
          : 'notifications.sentences.reviewSoon',
        { document: theDocument, date },
      );
    }
    case 'run.confirmation_wanted':
      return t('notifications.sentences.confirmationWanted', { session: inSession });
    case 'run.answer_wanted':
      return t('notifications.sentences.answerWanted', { session: inSession });
    case 'run.finished':
      return t(
        p.status === 'error'
          ? 'notifications.sentences.playbookFailed'
          : p.status === 'cancelled'
            ? 'notifications.sentences.playbookStopped'
            : 'notifications.sentences.playbookDone',
        { session: inSession },
      );
    case 'user_restore.requested':
      return t('notifications.sentences.restoreRequested', { actor, name: p.user_name ?? '' });
    case 'user_restore.decided': {
      const account = p.user_name
        ? t('notifications.sentences.accountOf', { name: p.user_name })
        : t('notifications.sentences.anAccount');
      switch (p.status) {
        case 'approved':
          return t('notifications.sentences.restoreApproved', { actor, account });
        case 'rejected':
          return t('notifications.sentences.restoreRejected', { actor, account });
        case 'expired':
          return t('notifications.sentences.restoreExpired', { account });
        default:
          return t('notifications.sentences.restoreVoid', { account });
      }
    }
    case 'user_restore.rule_changed':
      return t(
        p.status === 'off'
          ? 'notifications.sentences.restoreRuleOff'
          : 'notifications.sentences.restoreRuleOn',
        { actor },
      );
    default:
      return t('notifications.generic');
  }
}

/** The outcome of an evaluation run: how it ended and the figures that were measured. */
function runText(p: NotificationItem['params']): string {
  const label = p.run_label;
  const outcome = p.outcome ?? p.status;
  if (outcome === 'stopped_budget') {
    return label
      ? t('notifications.sentences.runStopped', { label })
      : t('notifications.sentences.runStoppedPlain');
  }
  if (outcome === 'failed') {
    return label
      ? t('notifications.sentences.runFailed', { label })
      : t('notifications.sentences.runFailedPlain');
  }
  const head = label
    ? t('notifications.sentences.runFinished', { label })
    : t('notifications.sentences.runFinishedPlain');
  const facts: string[] = [];
  if (p.cases !== undefined) facts.push(t('notifications.sentences.cases', { count: p.cases }));
  if (p.failed_cases !== undefined) {
    facts.push(t('notifications.sentences.failedCases', { count: p.failed_cases }));
  }
  for (const key of METRIC_KEYS) {
    const value = Number(p[key]);
    if (p[key] === undefined || Number.isNaN(value)) continue;
    facts.push(`${t(`notifications.metrics.${key}`)} ${formatMetric(key, value)}`);
  }
  return facts.length > 0 ? `${head} ${facts.join(' · ')}.` : head;
}

/** Where a notification leads; null when there is nothing to open. */
export function notificationPath(link: NotificationLink | null): string | null {
  if (!link) return null;
  switch (link.type) {
    case 'session':
      return `${paths.sessions}/${encodeURIComponent(link.id)}${
        link.message_id ? `#message-${link.message_id}` : ''
      }`;
    case 'document': {
      const id = encodeURIComponent(link.id);
      return link.comment_id
        ? `${resourcePaths.document(id, 'comments')}&comment=${encodeURIComponent(link.comment_id)}`
        : resourcePaths.document(id);
    }
    case 'share_request':
      return resourcePaths.review(encodeURIComponent(link.id));
    case 'run':
      return evalPaths.run(link.id);
    case 'provider':
      return paths.models;
    case 'api_keys':
      return paths.profileKeys;
    case 'user_deletion':
      return `${paths.team}?tab=deleted`;
    default:
      return null;
  }
}

const RELATIVE = new Intl.RelativeTimeFormat(locale, { numeric: 'auto' });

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
