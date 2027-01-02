import { useQuery } from '@tanstack/react-query';
import { useId, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { queryKeys } from '../../../api/keys';
import { toolsApi, type CallDocument, type Step, type ToolCall } from '../../../api/tools';
import type { Uuid } from '../../../api/types';
import {
  AtFieldMark,
  Button,
  ContextMenu,
  Icon,
  Menu,
  Skeleton,
  StripeBand,
  TlpBadge,
  useContextMenu,
  type MenuItem,
} from '../../../components';
import { t } from '../../../i18n';
import { openInNewTab, useNikLink } from '../../integrations/links';
import { NikCallLink, NikRequest } from '../../integrations/NikCallLink';
import { AnswerMarkdown } from '../AnswerMarkdown';
import { apiErrorText } from '../errors';
import { useNikFocus } from '../nik/focus';
import { resourceDocumentPath } from '../links';
import { useCopy } from '../useCopy';
import {
  callErrorLabel,
  callSeconds,
  callStatusLabel,
  decisionLine,
  formatArguments,
  isOver,
  toolLabel,
} from './labels';
import { StepContextDialog, type StepRef } from './StepContextDialog';
import styles from './tools.module.css';

/** The version the call read, when the server says which. */
const documentPath = (document: CallDocument): string =>
  document.version
    ? `${resourceDocumentPath(document.id)}?tab=versions&version=${document.version.number}`
    : resourceDocumentPath(document.id);

interface Props {
  sessionId: Uuid;
  messageId: Uuid;
  /** Calls of the saved answer; the live one counts its own. */
  callCount?: number;
  /** The steps told by the live channel; absent for a saved answer. */
  live?: { steps: Step[]; running: boolean };
}

/** Results come only from `GET .../steps`: the live steps take them from there. */
function withResults(live: Step[], fetched: Step[] | undefined): Step[] {
  if (!fetched) return live;
  const results = new Map(fetched.flatMap((s) => s.calls.map((c) => [c.id, c] as const)));
  return live.map((step) => ({
    ...step,
    calls: step.calls.map((call) =>
      call.withheld
        ? call
        : {
            ...call,
            result: results.get(call.id)?.result ?? null,
            result_view: results.get(call.id)?.result_view ?? null,
          },
    ),
  }));
}

/** "Passi": what the model did before the answer. Open while it runs, closed once done. */
export function StepsPanel({ sessionId, messageId, callCount, live }: Props) {
  const regionId = useId();
  const [choice, setChoice] = useState<boolean | null>(null);
  const [wantsResults, setWantsResults] = useState(false);
  const [contextOf, setContextOf] = useState<StepRef | null>(null);
  const open = choice ?? live?.running ?? false;
  const calls = live ? live.steps.flatMap((s) => s.calls) : [];
  const count = live ? calls.length : (callCount ?? 0);
  const over = calls.filter((c) => isOver(c.status)).length;
  // The rows of a finished call to Nik are counted in its line, so they are asked for.
  const hasNikResult = calls.some(
    (c) => c.tool.startsWith('nik__') && c.status === 'done' && !c.withheld,
  );

  const query = useQuery({
    queryKey: queryKeys.steps(sessionId, messageId, live ? `live-${over}` : 'saved'),
    queryFn: ({ signal }) => toolsApi.steps(sessionId, messageId, { signal }),
    enabled: live ? wantsResults || (open && hasNikResult) : open,
    placeholderData: (previous) => previous,
    retry: false,
  });
  const steps = live ? withResults(live.steps, query.data?.steps) : (query.data?.steps ?? []);
  const last = steps[steps.length - 1];
  // The text of the last step is the answer itself: it is not repeated here.
  const shown = steps.filter((s) => s.calls.length > 0 || s !== last);

  if (count === 0) return null;
  return (
    <div className={styles.steps}>
      <button
        type="button"
        className={styles.toggle}
        aria-expanded={open}
        aria-controls={regionId}
        onClick={() => setChoice(!open)}
      >
        <Icon name={open ? 'chevron-down' : 'chevron-right'} size={16} />
        {t('tools.steps.title')}
        <span className={styles.muted}>
          · {count === 1 ? t('tools.steps.countOne') : t('tools.steps.count', { count })}
        </span>
      </button>
      {open ? (
        <div id={regionId}>
          {!live && query.isPending ? (
            <div role="status" aria-busy="true">
              <span className="sr-only">{t('tools.steps.loading')}</span>
              <Skeleton />
            </div>
          ) : null}
          {query.isError ? (
            <div role="alert">
              <p>
                {t('tools.steps.failed')} {apiErrorText(query.error)}
              </p>
              <Button size="sm" onClick={() => void query.refetch()}>
                {t('common.retry')}
              </Button>
            </div>
          ) : null}
          {!live && query.data?.withheld ? (
            <p className={styles.withheld}>{t('sessions.chat.redacted')}</p>
          ) : null}
          <ol className={styles.list} aria-label={t('tools.steps.title')}>
            {shown.map((step) => (
              <li key={step.step} className={styles.step}>
                <p className={styles.stepHead}>
                  <span>{t('tools.steps.number', { number: step.step })}</span>
                  <span>
                    {t(`tools.stepStatuses.${step.interrupted ? 'interrupted' : step.status}`)}
                  </span>
                  {step.closing ? <span>{t('tools.steps.closing')}</span> : null}
                </p>
                {step.text ? (
                  <div className={styles.stepText}>
                    <AnswerMarkdown>{step.text}</AnswerMarkdown>
                  </div>
                ) : null}
                <ul className={styles.plain}>
                  {step.calls.map((call) => (
                    <CallItem
                      key={call.id}
                      sessionId={sessionId}
                      messageId={messageId}
                      call={call}
                      running={live?.running ?? false}
                      onWantResult={() => setWantsResults(true)}
                      onContext={() => setContextOf({ sessionId, messageId, step: call.step })}
                    />
                  ))}
                </ul>
              </li>
            ))}
          </ol>
        </div>
      ) : null}
      <StepContextDialog target={contextOf} onClose={() => setContextOf(null)} />
    </div>
  );
}

function CallItem({
  sessionId,
  messageId,
  call,
  running,
  onWantResult,
  onContext,
}: {
  sessionId: Uuid;
  messageId: Uuid;
  call: ToolCall;
  running: boolean;
  onWantResult: () => void;
  onContext: () => void;
}) {
  const menu = useContextMenu<ToolCall>();
  const copy = useCopy();
  const navigate = useNavigate();
  const [showResult, setShowResult] = useState(false);
  const name = toolLabel(call.tool, call.title);
  const seconds = callSeconds(call);
  const decision = decisionLine(call);
  const hasResult = !call.withheld && isOver(call.status);
  const nikLink = useNikLink(call.withheld ? null : call.web_url);
  const openNik = useNikFocus();
  const table = !call.withheld && call.result_view?.kind === 'table' ? call.result_view : null;

  const copyResult = async () => {
    const result =
      call.result ??
      (await toolsApi.steps(sessionId, messageId).catch(() => null))?.steps
        .flatMap((s) => s.calls)
        .find((c) => c.id === call.id)?.result;
    if (result) copy(result);
  };

  const toggleResult = () => {
    setShowResult(!showResult);
    onWantResult();
  };

  const items = (): MenuItem[] => [
    {
      id: 'arguments',
      label: t('tools.steps.copyArguments'),
      disabled: call.withheld,
      onSelect: () => copy(formatArguments(call.arguments)),
    },
    {
      id: 'result',
      label: t('tools.steps.copyResult'),
      disabled: !hasResult,
      onSelect: () => void copyResult(),
    },
    ...(hasResult
      ? [
          {
            id: 'toggle-result',
            label: t(showResult ? 'tools.steps.hideResult' : 'tools.steps.showResult'),
            onSelect: toggleResult,
          },
        ]
      : []),
    ...call.documents.map((document) => ({
      id: `document-${document.id}`,
      label:
        call.documents.length === 1
          ? t('tools.steps.openDocument')
          : t('tools.steps.openNamed', { title: document.title }),
      onSelect: () => void navigate(documentPath(document)),
    })),
    ...(table && openNik
      ? [{ id: 'rows', label: t('tools.nik.openRows'), onSelect: () => openNik(call.id) }]
      : []),
    ...(nikLink
      ? [
          {
            id: 'nik',
            label: t('integrations.incident.open'),
            onSelect: () => openInNewTab(nikLink),
          },
        ]
      : []),
    {
      id: 'context',
      label: t('tools.steps.context'),
      separated: true,
      // Saved when the answer ends.
      disabled: running,
      onSelect: onContext,
    },
  ];

  return (
    <li>
      <article
        className={styles.call}
        aria-label={name}
        // eslint-disable-next-line jsx-a11y/no-noninteractive-tabindex
        tabIndex={0}
        {...menu.bind(call)}
      >
        <div className={styles.callHead}>
          <strong>{name}</strong>
          <span className={styles.status} data-status={call.status}>
            {callStatusLabel(call.status)}
          </span>
          {call.tlp ? <TlpBadge tlp={call.tlp} /> : null}
          {seconds ? (
            <span className={styles.muted}>{t('tools.steps.duration', { seconds })}</span>
          ) : null}
          <span className={styles.spacer} />
          <Menu
            label={t('tools.steps.actionsFor', { name })}
            trigger={<Icon name="more" size={20} />}
            alignEnd
            items={items()}
          />
        </div>
        {call.withheld ? (
          <p className={styles.withheld}>{t('tools.steps.withheld')}</p>
        ) : (
          <>
            <pre className={styles.pre} aria-label={t('tools.steps.arguments')}>
              {formatArguments(call.arguments)}
            </pre>
            {call.summary ? <p className={styles.summary}>{call.summary}</p> : null}
          </>
        )}
        {table ? (
          <p className={styles.summary}>
            {table.total === 1
              ? t('tools.nik.rowsOne')
              : t('tools.nik.rows', { count: table.total })}
            {openNik ? (
              <Button
                variant="ghost"
                size="sm"
                aria-label={t('tools.nik.openRowsFor', { name })}
                onClick={() => openNik(call.id)}
              >
                {t('tools.nik.openRows')}
              </Button>
            ) : null}
          </p>
        ) : null}
        {!call.withheld && call.http ? <NikRequest http={call.http} /> : null}
        {nikLink ? <NikCallLink href={nikLink} what={name} /> : null}
        {call.at_field_blocked ? (
          <p>
            <AtFieldMark size={24} rings={1} state="raised">
              {t('tools.steps.atField')}
            </AtFieldMark>
          </p>
        ) : null}
        {call.status === 'effect_unknown' ? (
          <StripeBand>{t('tools.effectUnknown')}</StripeBand>
        ) : null}
        {call.error ? <p className={styles.summary}>{callErrorLabel(call.error)}</p> : null}
        {decision ? <p className={styles.muted}>{decision}</p> : null}
        {call.decision_note ? (
          <p className={styles.muted}>{t('tools.steps.note', { note: call.decision_note })}</p>
        ) : null}
        {hasResult ? (
          <>
            <Button variant="ghost" size="sm" aria-expanded={showResult} onClick={toggleResult}>
              {t(showResult ? 'tools.steps.hideResult' : 'tools.steps.showResult')}
            </Button>
            {showResult ? (
              <>
                <pre className={styles.pre} aria-label={t('tools.steps.result')}>
                  {call.result ?? t('tools.steps.noResult')}
                </pre>
                {call.truncated ? (
                  <p className={styles.muted}>{t('tools.steps.truncated')}</p>
                ) : null}
              </>
            ) : null}
          </>
        ) : null}
        {call.documents.length > 0 ? (
          <ul className={styles.documents} aria-label={t('tools.steps.documents')}>
            {call.documents.map((document) => (
              <li key={document.id}>
                <Button
                  variant="ghost"
                  size="sm"
                  onClick={() => void navigate(documentPath(document))}
                >
                  {document.title}
                  {document.version
                    ? ` · ${t('resources.versions.label', { number: document.version.number })}`
                    : ''}
                </Button>
                <TlpBadge tlp={document.tlp} />
              </li>
            ))}
          </ul>
        ) : null}
      </article>
      <ContextMenu menu={menu} label={t('tools.steps.menu')} items={items} />
    </li>
  );
}
