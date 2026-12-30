import { useMutation, useQueryClient } from '@tanstack/react-query';
import { useCallback, useEffect, useRef, useState } from 'react';
import { useNavigate, useSearchParams } from 'react-router-dom';
import { queryKeys } from '../../api/keys';
import { useMe } from '../../api/auth';
import { sessionsApi } from '../../api/resources';
import type { SessionTemplate, ReasoningMode } from '../../api/types';
import { TemplateChooser } from '../templates/TemplateChooser';
import {
  AtFieldMark,
  Button,
  Checkbox,
  FormError,
  PageLayout,
  Skeleton,
  useToast,
} from '../../components';
import { t } from '../../i18n';
import { ChipPopover } from './ChipPopover';
import { KnowledgeChip } from './KnowledgeChip';
import { ComposerRow, ComposerSpacer, ComposerSurface, SendButton } from './ComposerParts';
import { apiErrorText } from './errors';
import { AnswerSettingsFields, type LanguageChoice } from './settings/AnswerSettingsFields';
import { sessionPath } from './links';
import { MESSAGE_MAX_LENGTH } from './limits';
import { ProviderModelPicker, useAutoSelect } from './ProviderModelPicker';
import { useCollections, useProviderModels, useUsableProviders } from './queries';
import styles from './NewSessionPage.module.css';

/** What the cards put in the field: plain starting sentences, nothing is sent. */
const STARTERS = ['triage', 'report', 'postIncident'] as const;
const TITLE_MAX = 80;

/** The session title the first question gives: its first line, shortened. */
function titleFrom(text: string): string {
  const line = text.trim().split('\n')[0] ?? '';
  if (!line) return t('sessions.new.defaultTitle');
  return line.length > TITLE_MAX ? `${line.slice(0, TITLE_MAX - 1).trimEnd()}…` : line;
}

/** Empty state of the Sessions section: a title, one composer, the first question starts it. */
export function NewSessionPage() {
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const toast = useToast();
  const collections = useCollections();
  const providers = useUsableProviders();
  // `?q=` pre-fills the field (used by "New session on this entity"); nothing is sent.
  const [params] = useSearchParams();
  const [text, setText] = useState(() => params.get('q') ?? '');
  const [providerId, setProviderId] = useState('');
  const [modelId, setModelId] = useState('');
  // Untouched: the server's default applies and nothing is sent; the chip shows that default.
  const defaultKnowledge = useMe()?.model_knowledge_default ?? true;
  const [knowledge, setKnowledge] = useState<boolean | null>(null);
  const [language, setLanguage] = useState<LanguageChoice>(null);
  const [reasoning, setReasoning] = useState<ReasoningMode>('off');
  const [selected, setSelected] = useState<ReadonlySet<string>>(new Set());
  const fieldRef = useRef<HTMLTextAreaElement>(null);
  const models = useProviderModels(providerId || null);
  const [template, setTemplate] = useState<SessionTemplate | null>(null);
  // Until the user touches the collections, the server applies the template's own.
  const [touched, setTouched] = useState(false);

  const chooseTemplate = useCallback((next: SessionTemplate | null) => {
    setTemplate(next);
    setTouched(false);
    setSelected(new Set(next?.collection_ids ?? []));
    setKnowledge(next?.model_knowledge ?? null);
    if (next?.provider_id && next.model) {
      setProviderId(next.provider_id);
      setModelId(next.model);
    }
  }, []);

  // The page is one field: start typing right away.
  useEffect(() => {
    fieldRef.current?.focus();
  }, []);

  const changeProvider = useCallback((id: string) => {
    setProviderId(id);
    setModelId('');
  }, []);
  useAutoSelect({
    providerId,
    modelId,
    onProviderChange: changeProvider,
    onModelChange: setModelId,
  });

  const allowedIn = (allowed: readonly string[]) => allowed.includes(providerId);
  /** Collections chosen that the provider may read (the others cannot be relied on). */
  function allowedSelection(): string[] {
    return (collections.data ?? [])
      .filter((c) => selected.has(c.id) && allowedIn(c.allowed_providers))
      .map((c) => c.id);
  }

  const canReason = models.data?.find((m) => m.id === modelId)?.reasoning === true;

  const create = useMutation({
    mutationFn: async (question: string) => {
      const session = await sessionsApi.create({
        title: question.trim() || !template ? titleFrom(question) : template.name,
        provider: providerId,
        model: modelId,
        ...(knowledge === null ? {} : { model_knowledge: knowledge }),
        ...(template ? { template_id: template.id } : {}),
        ...(language === null ? {} : { answer_language: language }),
        ...(reasoning !== 'off' && canReason ? { reasoning } : {}),
      });
      // A failed selection must not lose the session: report it and carry on.
      let selectionFailed = false;
      const ids = allowedSelection();
      // With a template an empty choice made by hand means "all": it must be sent too.
      if (template ? touched : ids.length > 0) {
        try {
          await sessionsApi.setCollections(session.id, ids);
        } catch {
          selectionFailed = true;
        }
      }
      return { session, selectionFailed, question };
    },
    onSuccess: ({ session, selectionFailed, question }) => {
      void queryClient.invalidateQueries({ queryKey: queryKeys.sessions });
      if (selectionFailed) toast.show(t('sessions.new.collectionsFailed'));
      // The chat sends the first question as soon as it opens. A template's proposed
      // question only goes into the field.
      const applied = session.template ?? null;
      const asked = question.trim() !== '';
      void navigate(sessionPath(session.id), {
        state: {
          ...(asked ? { firstMessage: question } : { draft: applied?.first_message ?? '' }),
          ...(applied ? { template: applied } : {}),
        },
      });
    },
  });

  const blank = text.trim() === '';
  const over = text.length > MESSAGE_MAX_LENGTH;
  const complete = providerId !== '' && modelId !== '' && !over;
  const ready = complete && !blank;
  const submit = () => {
    if (ready && !create.isPending) create.mutate(text);
  };

  const providerName = providers.data?.find((p) => p.id === providerId)?.display_name ?? providerId;
  const modelName = models.data?.find((m) => m.id === modelId)?.display_name ?? modelId;
  const modelChip =
    providerId && modelId ? `${providerName} · ${modelName}` : t('sessions.new.chooseModel');
  const chosen = allowedSelection().length;
  const collectionsChip =
    chosen === 0
      ? t('sessions.new.collectionsAll')
      : t('sessions.new.collectionsSome', { count: chosen });
  const noProviders = providers.isSuccess && providers.data.length === 0;

  return (
    <PageLayout width="default">
      <div className={styles.hero}>
        <div className={styles.box}>
          <h1 className={styles.title}>
            {t('sessions.new.heroBefore')} <em>{t('sessions.new.heroEm')}</em>{' '}
            {t('sessions.new.heroAfter')}
          </h1>
          <p className={styles.lead}>{t('sessions.new.lead')}</p>

          <ComposerSurface
            onSubmit={(event) => {
              event.preventDefault();
              submit();
            }}
          >
            <label htmlFor="new-session-question" className="sr-only">
              {t('sessions.composer.label')}
            </label>
            <textarea
              id="new-session-question"
              ref={fieldRef}
              className={styles.field}
              rows={3}
              value={text}
              placeholder={t('sessions.new.placeholder')}
              aria-invalid={over || undefined}
              onChange={(event) => setText(event.target.value)}
              onKeyDown={(event) => {
                if (event.key === 'Enter' && !event.shiftKey && !event.nativeEvent.isComposing) {
                  event.preventDefault();
                  submit();
                }
              }}
            />
            <ComposerRow>
              <ChipPopover label={t('sessions.new.modelChip')} chip={modelChip}>
                <ProviderModelPicker
                  providerId={providerId}
                  modelId={modelId}
                  onProviderChange={changeProvider}
                  onModelChange={setModelId}
                />
                <AnswerSettingsFields
                  language={language}
                  onLanguage={setLanguage}
                  reasoning={reasoning}
                  onReasoning={setReasoning}
                  model={`${providerId} · ${modelId}`}
                  canReason={canReason}
                />
              </ChipPopover>
              <ChipPopover label={t('sessions.new.collections')} chip={collectionsChip}>
                <p className={styles.hint}>{t('sessions.new.collectionsHint')}</p>
                {collections.isPending ? (
                  <Skeleton className={styles.skeleton} />
                ) : collections.isError ? (
                  <div role="alert" className={styles.error}>
                    <p>{apiErrorText(collections.error)}</p>
                    <Button onClick={() => void collections.refetch()}>{t('common.retry')}</Button>
                  </div>
                ) : collections.data.length === 0 ? (
                  <p>{t('sessions.new.noCollections')}</p>
                ) : (
                  <ul className={styles.collections} aria-label={t('sessions.new.collections')}>
                    {collections.data.map((c) => {
                      const allowed = providerId === '' || allowedIn(c.allowed_providers);
                      return (
                        <li key={c.id} className={styles.collection}>
                          <Checkbox
                            label={c.name}
                            hint={c.description || undefined}
                            checked={allowed && selected.has(c.id)}
                            disabled={!allowed}
                            onChange={(event) => {
                              setTouched(true);
                              setSelected((current) => {
                                const next = new Set(current);
                                if (event.target.checked) next.add(c.id);
                                else next.delete(c.id);
                                return next;
                              });
                            }}
                          />
                          {allowed ? null : (
                            <p className={styles.blocked}>
                              <AtFieldMark>{t('sessions.new.blocked')}</AtFieldMark>
                            </p>
                          )}
                        </li>
                      );
                    })}
                  </ul>
                )}
              </ChipPopover>
              <KnowledgeChip value={knowledge ?? defaultKnowledge} onChange={setKnowledge} />
              <ComposerSpacer />
              <SendButton
                type="submit"
                label={t('sessions.composer.send')}
                loading={create.isPending}
                disabled={!ready}
              />
            </ComposerRow>
          </ComposerSurface>

          <FormError>
            {create.isError
              ? apiErrorText(create.error)
              : over
                ? t('sessions.composer.tooLong', { over: text.length - MESSAGE_MAX_LENGTH })
                : null}
          </FormError>
          {noProviders ? (
            <p className={styles.state} role="status">
              {t('sessions.picker.noProviders')}
            </p>
          ) : models.isError && providerId ? (
            <div className={styles.state} role="alert">
              <p>{t('sessions.picker.modelsUnreachable')}</p>
              <p className={styles.detail}>{apiErrorText(models.error)}</p>
              <Button onClick={() => void models.refetch()}>{t('common.retry')}</Button>
            </div>
          ) : null}

          {template ? (
            <div>
              <Button
                variant="primary"
                loading={create.isPending}
                disabled={!complete || !blank}
                onClick={() => create.mutate('')}
              >
                {t('teamwork.templates.createFrom')}
              </Button>
            </div>
          ) : null}
          <TemplateChooser
            selected={template?.id ?? null}
            preselect={params.get('model')}
            onSelect={chooseTemplate}
          />

          <ul className={styles.starters} aria-label={t('sessions.new.startersLabel')}>
            {STARTERS.map((key) => (
              <li key={key}>
                <button
                  type="button"
                  className={styles.starter}
                  onClick={() => {
                    setText(t(`sessions.new.starters.${key}.prompt`));
                    fieldRef.current?.focus();
                  }}
                >
                  <b>{t(`sessions.new.starters.${key}.title`)}</b>
                  <span>{t(`sessions.new.starters.${key}.body`)}</span>
                </button>
              </li>
            ))}
          </ul>
        </div>
      </div>
    </PageLayout>
  );
}
