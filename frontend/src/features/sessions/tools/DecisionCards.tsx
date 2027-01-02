/** The boxes of a call that waits for a person: a confirmation, or a question of the model. */
import { useMutation } from '@tanstack/react-query';
import { useEffect, useRef, useState, type KeyboardEvent, type RefObject } from 'react';
import { toolsApi, type DecisionBody, type ReplyBody, type ToolCall } from '../../../api/tools';
import type { Uuid } from '../../../api/types';
import {
  Button,
  ContextMenu,
  FormError,
  StripeBand,
  TextArea,
  useContextMenu,
} from '../../../components';
import { t } from '../../../i18n';
import { openInNewTab, useNikLink } from '../../integrations/links';
import { NikCallLink, NikRequest } from '../../integrations/NikCallLink';
import { apiErrorText } from '../errors';
import { formatStamp } from '../stamps';
import { useCopy } from '../useCopy';
import { decisionLine, formatArguments, personLabel, toolLabel } from './labels';
import styles from './tools.module.css';

const NOTE_MAX = 2000;

/** Moves the focus to the box when it appears, for who can decide, never out of a dialog. */
function useArrivalFocus(ref: RefObject<HTMLElement | null>, wanted: boolean) {
  useEffect(() => {
    if (wanted && !document.querySelector('[role="dialog"][aria-modal="true"]')) {
      ref.current?.focus();
    }
  }, [ref, wanted]);
}

/** The number key pressed on the box itself, not while typing or with a modifier. */
function pressedNumber(event: KeyboardEvent): number | null {
  if (event.repeat || event.ctrlKey || event.metaKey || event.altKey) return null;
  if (event.target instanceof Element && event.target.closest('textarea, input')) return null;
  return /^[1-9]$/.test(event.key) ? Number(event.key) : null;
}

interface ConfirmationProps {
  sessionId: Uuid;
  call: ToolCall;
  /** Why the reader cannot decide, or null when they can. */
  blocked: string | null;
  model: string;
  /** Who asked, or null when it is the reader. */
  asker: string | null;
}

export function ConfirmationCard({ sessionId, call, blocked, model, asker }: ConfirmationProps) {
  const ref = useRef<HTMLElement>(null);
  const [note, setNote] = useState('');
  const copy = useCopy();
  const menu = useContextMenu<ToolCall>();
  const decide = useMutation({
    mutationFn: (body: DecisionBody) => toolsApi.decide(sessionId, call.id, body),
  });
  // The live event may arrive after the answer to the request: show what is known first.
  const shown = call.status === 'awaiting_confirmation' ? (decide.data ?? call) : call;
  const waiting = shown.status === 'awaiting_confirmation' && !shown.withheld;
  const usable = waiting && blocked === null && !decide.isPending;
  const name = toolLabel(call.tool, call.title);
  useArrivalFocus(ref, waiting && blocked === null);
  const nikLink = useNikLink(shown.withheld ? null : shown.web_url);

  const send = (decision: DecisionBody['decision']) => {
    if (!usable) return;
    const text = note.trim();
    decide.mutate({
      decision,
      arguments_hash: call.arguments_hash,
      ...(decision === 'deny' && text ? { note: text } : {}),
    });
  };
  const choices = [
    { decision: 'once', label: t('tools.confirm.once'), variant: 'primary' } as const,
    // A destructive action is confirmed call by call.
    ...(shown.destructive
      ? []
      : [
          {
            decision: 'session',
            label: t('tools.confirm.session'),
            variant: 'secondary',
          } as const,
        ]),
    { decision: 'deny', label: t('tools.confirm.deny'), variant: 'danger' } as const,
  ];

  return (
    <>
      {/* The number keys are a shortcut for the buttons inside. */}
      {/* eslint-disable-next-line jsx-a11y/no-noninteractive-element-interactions */}
      <section
        ref={ref}
        className={styles.card}
        aria-label={t('tools.confirm.label', { name })}
        // eslint-disable-next-line jsx-a11y/no-noninteractive-tabindex
        tabIndex={0}
        onKeyDown={(event) => {
          menu.bind(shown).onKeyDown(event);
          const number = pressedNumber(event);
          const choice = number === null ? undefined : choices[number - 1];
          if (!choice) return;
          event.preventDefault();
          send(choice.decision);
        }}
        onContextMenu={menu.bind(shown).onContextMenu}
      >
        <p className={styles.cardTitle}>{t('tools.confirm.title')}</p>
        <p>
          <strong>{name}</strong>
        </p>
        <p className={styles.muted}>
          {asker === null
            ? t('tools.confirm.requestedOwn', { model })
            : t('tools.confirm.requested', { model, asker })}
        </p>
        {call.asked ? <p>{t('tools.confirm.askedAgain')}</p> : null}
        {shown.destructive && waiting ? (
          <StripeBand>{t('tools.confirm.destructive')}</StripeBand>
        ) : null}
        {shown.status === 'effect_unknown' ? (
          <StripeBand>{t('tools.effectUnknown')}</StripeBand>
        ) : null}
        {shown.withheld ? (
          <p className={styles.withheld}>{t('tools.steps.withheld')}</p>
        ) : (
          <pre className={styles.pre} aria-label={t('tools.steps.arguments')}>
            {formatArguments(shown.arguments)}
          </pre>
        )}
        {!shown.withheld && shown.http ? <NikRequest http={shown.http} /> : null}
        {nikLink ? <NikCallLink href={nikLink} what={name} /> : null}
        {waiting ? (
          <>
            <TextArea
              label={t('tools.confirm.note')}
              value={note}
              maxLength={NOTE_MAX}
              rows={2}
              disabled={blocked !== null}
              onChange={(event) => setNote(event.target.value)}
            />
            <div className={styles.buttons}>
              {choices.map((choice, index) => (
                <Button
                  key={choice.decision}
                  variant={choice.variant}
                  disabled={!usable}
                  aria-keyshortcuts={String(index + 1)}
                  onClick={() => send(choice.decision)}
                >
                  <span className={styles.key} aria-hidden="true">
                    {index + 1}
                  </span>
                  {choice.label}
                </Button>
              ))}
            </div>
            <p className={styles.muted}>
              {blocked ??
                t(shown.destructive ? 'tools.confirm.keysDestructive' : 'tools.confirm.keys')}
            </p>
          </>
        ) : (
          <p role="status">{decisionLine(shown)}</p>
        )}
        {!waiting && shown.decision_note ? (
          <p className={styles.muted}>
            {t('tools.confirm.noteShown', { note: shown.decision_note })}
          </p>
        ) : null}
        <FormError>{decide.isError ? apiErrorText(decide.error) : null}</FormError>
      </section>
      <ContextMenu
        menu={menu}
        label={t('tools.confirm.menu')}
        items={(target) => [
          {
            id: 'arguments',
            label: t('tools.steps.copyArguments'),
            disabled: target.withheld,
            onSelect: () => copy(formatArguments(target.arguments)),
          },
          ...(nikLink
            ? [
                {
                  id: 'nik',
                  label: t('integrations.incident.open'),
                  onSelect: () => openInNewTab(nikLink),
                },
              ]
            : []),
          ...(usable
            ? choices.map((choice) => ({
                id: choice.decision,
                label: choice.label,
                separated: choice.decision === 'once',
                danger: choice.decision === 'deny',
                onSelect: () => send(choice.decision),
              }))
            : []),
        ]}
      />
    </>
  );
}

export function QuestionCard({
  sessionId,
  call,
  blocked,
}: {
  sessionId: Uuid;
  call: ToolCall;
  blocked: string | null;
}) {
  const ref = useRef<HTMLElement>(null);
  const [text, setText] = useState('');
  const copy = useCopy();
  const menu = useContextMenu<ToolCall>();
  const reply = useMutation({
    mutationFn: (body: ReplyBody) => toolsApi.answer(sessionId, call.id, body),
  });
  const shown = call.status === 'awaiting_answer' ? (reply.data ?? call) : call;
  const waiting = shown.status === 'awaiting_answer' && !shown.withheld;
  const usable = waiting && blocked === null && !reply.isPending;
  const question = shown.question;
  useArrivalFocus(ref, waiting && blocked === null);

  const choose = (option: number) => {
    if (!usable || !question?.options[option]) return;
    reply.mutate({ option, ...(text.trim() ? { text: text.trim() } : {}) });
  };

  const sendOwn = () => reply.mutate({ text: text.trim() });

  const answered = () => {
    if (shown.decision === 'expired') return t('tools.question.expired');
    if (shown.decision === 'playbook') {
      return t('tools.question.byPlaybook', { time: formatStamp(shown.decided_at) });
    }
    const name = personLabel(shown.decided_by);
    return name
      ? t('tools.question.answered', { name, time: formatStamp(shown.decided_at) })
      : (decisionLine(shown) ?? t('tools.question.answeredAnonymous'));
  };

  return (
    <>
      {/* The number keys are a shortcut for the option buttons inside. */}
      {/* eslint-disable-next-line jsx-a11y/no-noninteractive-element-interactions */}
      <section
        ref={ref}
        className={styles.card}
        aria-label={t('tools.question.label')}
        // eslint-disable-next-line jsx-a11y/no-noninteractive-tabindex
        tabIndex={0}
        onKeyDown={(event) => {
          menu.bind(shown).onKeyDown(event);
          const number = pressedNumber(event);
          if (number === null || !question?.options[number - 1]) return;
          event.preventDefault();
          choose(number - 1);
        }}
        onContextMenu={menu.bind(shown).onContextMenu}
      >
        <p className={styles.cardTitle}>{t('tools.question.title')}</p>
        {shown.withheld || !question ? (
          <p className={styles.withheld}>{t('tools.steps.withheld')}</p>
        ) : (
          <p className={styles.question}>{question.question}</p>
        )}
        {waiting && question ? (
          <>
            <div className={styles.options}>
              {question.options.map((option, index) => (
                <Button
                  key={`${index}-${option}`}
                  disabled={!usable}
                  aria-keyshortcuts={String(index + 1)}
                  onClick={() => choose(index)}
                >
                  <span className={styles.key} aria-hidden="true">
                    {index + 1}
                  </span>
                  {option}
                </Button>
              ))}
            </div>
            <TextArea
              label={t('tools.question.own')}
              value={text}
              maxLength={NOTE_MAX}
              rows={2}
              disabled={blocked !== null}
              onChange={(event) => setText(event.target.value)}
            />
            <div className={styles.buttons}>
              <Button variant="primary" disabled={!usable || text.trim() === ''} onClick={sendOwn}>
                {t('tools.question.send')}
              </Button>
            </div>
            {blocked ? <p className={styles.muted}>{blocked}</p> : null}
          </>
        ) : shown.status !== 'awaiting_answer' ? (
          <div role="status">
            <p>{answered()}</p>
            {shown.decision_note ? <p className={styles.question}>{shown.decision_note}</p> : null}
          </div>
        ) : null}
        <FormError>{reply.isError ? apiErrorText(reply.error) : null}</FormError>
      </section>
      <ContextMenu
        menu={menu}
        label={t('tools.question.menu')}
        items={(target) => [
          {
            id: 'copy',
            label: t('tools.question.copy'),
            disabled: !target.question,
            onSelect: () => copy(target.question?.question ?? ''),
          },
          ...(usable
            ? (question?.options ?? []).map((option, index) => ({
                id: `option-${index}`,
                label: option,
                separated: index === 0,
                onSelect: () => choose(index),
              }))
            : []),
          ...(usable && question
            ? [
                {
                  id: 'send',
                  label: t('tools.question.send'),
                  separated: true,
                  disabled: text.trim() === '',
                  onSelect: sendOwn,
                },
              ]
            : []),
        ]}
      />
    </>
  );
}
