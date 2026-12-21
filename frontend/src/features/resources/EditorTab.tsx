import { useMutation } from '@tanstack/react-query';
import { useState } from 'react';
import { documentsApi } from '../../api/resources';
import type { DocumentDetail } from '../../api/types';
import { Button, FormError, TextField } from '../../components';
import { t } from '../../i18n';
import styles from './Document.module.css';
import { useInvalidateDocuments } from './hooks';
import { MarkdownEditor } from './MarkdownEditor';
import { resourceErrorMessage } from './messages';

/** Same ceiling as the backend (characters of text per document). */
export const MAX_TEXT_CHARS = 2_000_000;

interface EditorTabProps {
  doc: DocumentDetail;
  canEdit: boolean;
  /** Unsaved text, kept above so it survives a change of tab. Null: no changes. */
  draft: string | null;
  onDraftChange: (draft: string | null) => void;
}

type SaveResult = { created: boolean; version: number } | null;

export function EditorTab({ doc, canEdit, draft, onDraftChange }: EditorTabProps) {
  const invalidate = useInvalidateDocuments();
  const [note, setNote] = useState('');
  const [result, setResult] = useState<SaveResult>(null);
  const text = draft ?? doc.content;
  const dirty = draft !== null && draft !== doc.content;
  const tooLong = text.length > MAX_TEXT_CHARS;

  const save = useMutation({
    mutationFn: () => documentsApi.saveContent(doc.id, text, note.trim() || null),
    onSuccess: async (saved) => {
      // Reload first, then drop the draft: the text area never flashes the old text.
      await invalidate();
      setResult({ created: saved.created, version: saved.version_number });
      onDraftChange(null);
      setNote('');
    },
  });

  if (!canEdit) {
    return (
      <p className={styles.notice}>
        {t(doc.deleted_at ? 'resources.editor.deletedReadOnly' : 'resources.editor.readOnly')}
      </p>
    );
  }

  return (
    <form
      className="stack"
      noValidate
      onSubmit={(event) => {
        event.preventDefault();
        if (!tooLong) save.mutate();
      }}
    >
      {doc.kind === 'imported' ? (
        <p className={styles.notice}>{t('resources.editor.importedNote')}</p>
      ) : null}
      <FormError id="editor-error">
        {tooLong
          ? t('resources.editor.tooLong')
          : save.error
            ? resourceErrorMessage(save.error)
            : null}
      </FormError>
      <MarkdownEditor
        value={text}
        onChange={(value) => {
          setResult(null);
          save.reset();
          onDraftChange(value === doc.content ? null : value);
        }}
        describedBy={tooLong || save.error ? 'editor-error' : undefined}
      />
      <TextField
        label={t('resources.editor.note')}
        optional
        maxLength={500}
        value={note}
        hint={t('resources.editor.noteHint')}
        onChange={(e) => setNote(e.target.value)}
      />
      <div className={styles.actionsRow}>
        <Button
          type="submit"
          variant="primary"
          loading={save.isPending}
          disabled={!dirty || tooLong}
        >
          {t('resources.editor.save')}
        </Button>
        <Button
          disabled={!dirty}
          onClick={() => {
            onDraftChange(null);
            save.reset();
          }}
        >
          {t('resources.editor.discard')}
        </Button>
        {dirty ? <span className={styles.muted}>{t('resources.editor.unsaved')}</span> : null}
      </div>
      <div role="status" aria-live="polite">
        {result ? (
          <p className={styles.notice}>
            {result.created
              ? t('resources.editor.savedNewVersion', { version: result.version })
              : t('resources.editor.savedIdentical', { version: result.version })}
          </p>
        ) : null}
      </div>
    </form>
  );
}
