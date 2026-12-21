import { useMutation, useQueries, useQuery, useQueryClient } from '@tanstack/react-query';
import { useEffect, useState } from 'react';
import { queryKeys } from '../../api/keys';
import { collectionsApi, documentsApi, evaluationApi } from '../../api/resources';
import type { EvalCase, EvalCaseBody, EvalKind } from '../../api/types';
import {
  Button,
  Checkbox,
  Dialog,
  FormError,
  Select,
  Spinner,
  Switch,
  Tag,
  TextArea,
  TextField,
} from '../../components';
import { t } from '../../i18n';
import { qualityErrorText } from './errors';
import { EVAL_KINDS, kindLabel } from './labels';
import styles from './Quality.module.css';

/** What the dialog starts from: a new case (maybe a draft or a copy) or an existing one. */
export type CaseDialogTarget =
  { mode: 'create'; initial?: Partial<EvalCaseBody> } | { mode: 'edit'; value: EvalCase };

interface Props {
  target: CaseDialogTarget | null;
  onClose: () => void;
  onSaved?: (saved: EvalCase) => void;
}

export function CaseDialog({ target, onClose, onSaved }: Props) {
  return (
    <Dialog
      open={target !== null}
      onClose={onClose}
      variant="wide"
      title={t(
        target?.mode === 'edit'
          ? 'quality.cases.dialog.editTitle'
          : 'quality.cases.dialog.createTitle',
      )}
    >
      {target ? <CaseForm target={target} onClose={onClose} onSaved={onSaved} /> : null}
    </Dialog>
  );
}

const normal = (list: readonly string[] | undefined) => [...(list ?? [])];

function CaseForm({
  target,
  onClose,
  onSaved,
}: {
  target: CaseDialogTarget;
  onClose: () => void;
  onSaved: Props['onSaved'];
}) {
  const queryClient = useQueryClient();
  const start: Partial<EvalCaseBody> =
    target.mode === 'edit' ? target.value : (target.initial ?? {});
  const [question, setQuestion] = useState(start.question ?? '');
  const [kind, setKind] = useState<EvalKind>(start.kind ?? 'semantic');
  const [collectionIds, setCollectionIds] = useState<string[]>(normal(start.collection_ids));
  const [documentIds, setDocumentIds] = useState<string[]>(normal(start.expected_document_ids));
  const [phrases, setPhrases] = useState<string[]>(normal(start.expected_phrases));
  const [notes, setNotes] = useState(start.notes ?? '');
  const [enabled, setEnabled] = useState(start.enabled ?? true);

  const collections = useQuery({
    queryKey: queryKeys.collections,
    queryFn: ({ signal }) => collectionsApi.list({ signal }),
  });

  const save = useMutation({
    mutationFn: () => {
      const body: EvalCaseBody = {
        question: question.trim(),
        kind,
        collection_ids: collectionIds,
        expected_document_ids: offTopic ? [] : documentIds,
        expected_phrases: offTopic ? [] : phrases,
        notes: notes.trim(),
        enabled,
      };
      return target.mode === 'edit'
        ? evaluationApi.updateCase(target.value.id, body)
        : evaluationApi.createCase(body);
    },
    onSuccess: (saved) => {
      void queryClient.invalidateQueries({ queryKey: queryKeys.evalCases });
      onSaved?.(saved);
      onClose();
    },
  });

  const offTopic = kind === 'off_topic';
  // The server's rule: a case looks for something, an off-topic one looks for nothing.
  const lacksExpected = !offTopic && documentIds.length === 0 && phrases.length === 0;
  const ready = question.trim() !== '' && !lacksExpected;
  return (
    <form
      className={styles.form}
      onSubmit={(event) => {
        event.preventDefault();
        if (ready && !save.isPending) save.mutate();
      }}
    >
      <TextArea
        label={t('quality.cases.dialog.question')}
        hint={t('quality.cases.dialog.questionHint')}
        value={question}
        rows={3}
        maxLength={2000}
        onChange={(event) => setQuestion(event.target.value)}
      />
      <Select
        label={t('quality.cases.dialog.kind')}
        value={kind}
        options={EVAL_KINDS.map((value) => ({ value, label: kindLabel(value) }))}
        onChange={(event) => setKind(event.target.value as EvalKind)}
      />

      <fieldset className={styles.fieldset}>
        <legend>{t('quality.cases.dialog.collections')}</legend>
        <p className={styles.muted}>{t('quality.cases.dialog.collectionsHint')}</p>
        {collections.isPending ? (
          <Spinner />
        ) : collections.isError ? (
          <p role="alert">{qualityErrorText(collections.error)}</p>
        ) : (
          collections.data.map((c) => (
            <Checkbox
              key={c.id}
              label={c.name}
              checked={collectionIds.includes(c.id)}
              onChange={(event) =>
                setCollectionIds((current) =>
                  event.target.checked ? [...current, c.id] : current.filter((id) => id !== c.id),
                )
              }
            />
          ))
        )}
      </fieldset>

      {offTopic ? (
        <p className={styles.muted}>{t('quality.cases.dialog.offTopicNote')}</p>
      ) : (
        <>
          <DocumentPicker value={documentIds} onChange={setDocumentIds} />
          <PhrasesInput value={phrases} onChange={setPhrases} />
          {lacksExpected ? (
            <p role="status" className={styles.muted}>
              {t('quality.cases.dialog.needsExpected')}
            </p>
          ) : null}
        </>
      )}

      <TextArea
        label={t('quality.cases.dialog.notes')}
        optional
        value={notes}
        rows={2}
        onChange={(event) => setNotes(event.target.value)}
      />
      <Switch
        label={t('quality.cases.dialog.enabled')}
        checked={enabled}
        onChange={(event) => setEnabled(event.target.checked)}
      />

      <FormError>{save.isError ? qualityErrorText(save.error) : null}</FormError>
      <div className={styles.buttons}>
        <Button onClick={onClose}>{t('common.cancel')}</Button>
        <Button type="submit" variant="primary" disabled={!ready} loading={save.isPending}>
          {t('quality.cases.dialog.save')}
        </Button>
      </div>
    </form>
  );
}

/** Titles of documents known only by id (an existing case); cached with the documents. */
function useTitles(ids: readonly string[]) {
  const results = useQueries({
    queries: ids.map((id) => ({
      queryKey: queryKeys.document(id),
      queryFn: ({ signal }: { signal: AbortSignal }) => documentsApi.get(id, { signal }),
      retry: false,
      staleTime: 60_000,
    })),
  });
  return new Map(ids.map((id, index) => [id, results[index]?.data?.title ?? id]));
}

/** Finds shared documents by title; the chosen ones stay as removable chips. */
function DocumentPicker({
  value,
  onChange,
}: {
  value: string[];
  onChange: (ids: string[]) => void;
}) {
  const [text, setText] = useState('');
  const [query, setQuery] = useState('');
  const titles = useTitles(value);

  useEffect(() => {
    const timer = setTimeout(() => setQuery(text.trim()), 250);
    return () => clearTimeout(timer);
  }, [text]);

  const found = useQuery({
    queryKey: queryKeys.documentList({ q: query, scope: 'shared', limit: 8 }),
    queryFn: ({ signal }) => documentsApi.list({ q: query, scope: 'shared', limit: 8 }, { signal }),
    enabled: query.length >= 2,
  });
  const options = (found.data?.items ?? []).filter((d) => !value.includes(d.id));

  return (
    <fieldset className={styles.fieldset}>
      <legend>{t('quality.cases.dialog.documents')}</legend>
      <p className={styles.muted}>{t('quality.cases.dialog.documentsHint')}</p>
      {value.length > 0 ? (
        <ul className={styles.chips} aria-label={t('quality.cases.dialog.expectedList')}>
          {value.map((id) => (
            <li key={id}>
              <Tag onRemove={() => onChange(value.filter((x) => x !== id))}>
                {titles.get(id) ?? id}
              </Tag>
            </li>
          ))}
        </ul>
      ) : (
        <p className={styles.muted}>{t('quality.cases.dialog.documentsNone')}</p>
      )}
      <TextField
        type="search"
        label={t('quality.cases.dialog.documentsSearch')}
        value={text}
        onChange={(event) => setText(event.target.value)}
      />
      {query.length >= 2 && found.isSuccess ? (
        options.length > 0 ? (
          <ul className={styles.results}>
            {options.map((doc) => (
              <li key={doc.id}>
                <Button
                  size="sm"
                  aria-label={t('quality.cases.dialog.documentAdd', { title: doc.title })}
                  onClick={() => onChange([...value, doc.id])}
                >
                  {doc.title}
                </Button>
              </li>
            ))}
          </ul>
        ) : (
          <p className={styles.muted}>{t('quality.cases.dialog.documentsNoResults')}</p>
        )
      ) : null}
    </fieldset>
  );
}

/** Expected phrases as removable tags; Enter or comma adds the typed one. */
function PhrasesInput({ value, onChange }: { value: string[]; onChange: (v: string[]) => void }) {
  const [draft, setDraft] = useState('');
  const add = () => {
    const phrase = draft.replace(/,/g, ' ').trim();
    setDraft('');
    if (phrase && !value.includes(phrase)) onChange([...value, phrase]);
  };
  return (
    <fieldset className={styles.fieldset}>
      <legend>{t('quality.cases.dialog.phrases')}</legend>
      {value.length > 0 ? (
        <ul className={styles.chips} aria-label={t('quality.cases.dialog.phrasesList')}>
          {value.map((phrase) => (
            <li key={phrase}>
              <Tag onRemove={() => onChange(value.filter((x) => x !== phrase))}>{phrase}</Tag>
            </li>
          ))}
        </ul>
      ) : null}
      <div className={styles.pickRow}>
        <TextField
          label={t('quality.cases.dialog.phraseField')}
          hint={t('quality.cases.dialog.phrasesHint')}
          value={draft}
          onChange={(event) => setDraft(event.target.value)}
          onKeyDown={(event) => {
            if (event.key === 'Enter' || event.key === ',') {
              event.preventDefault();
              add();
            }
          }}
        />
        <Button onClick={add} disabled={!draft.trim()}>
          {t('quality.cases.dialog.phraseAdd')}
        </Button>
      </div>
    </fieldset>
  );
}
