import { Suspense, lazy, useDeferredValue, useId, useRef, useState, type ReactNode } from 'react';
import { Button, Icon, Markdown, Skeleton } from '../../components';
import { t, type StringKey } from '../../i18n';
import styles from './Editor.module.css';
import { useEditorMode } from './editorMode';
import prose from './Prose.module.css';
import { applyFormat, type FormatKind } from './markdownFormat';

/** Loaded on demand: the visual mode carries a whole editing library. */
const VisualEditor = lazy(() => import('./visual/VisualEditor'));

interface MarkdownEditorProps {
  value: string;
  onChange: (value: string) => void;
  disabled?: boolean;
  /** Id of an element that describes the editor (for example an error). */
  describedBy?: string | undefined;
}

const TOOLS: { kind: FormatKind; glyph: ReactNode; label: StringKey }[] = [
  { kind: 'bold', glyph: 'B', label: 'resources.editor.bold' },
  { kind: 'italic', glyph: 'I', label: 'resources.editor.italic' },
  { kind: 'heading', glyph: 'H', label: 'resources.editor.heading' },
  { kind: 'link', glyph: 'Link', label: 'resources.editor.link' },
  { kind: 'code', glyph: '</>', label: 'resources.editor.code' },
  { kind: 'list', glyph: <Icon name="list" size={16} />, label: 'resources.editor.list' },
  { kind: 'quote', glyph: <Icon name="quote" size={16} />, label: 'resources.editor.quote' },
];

/**
 * The two ways of writing a document: the Markdown source and a visual editor. Behind both
 * there is only the Markdown text; the chosen mode is remembered in this browser.
 */
export function MarkdownEditor(props: MarkdownEditorProps) {
  const [mode, setMode] = useEditorMode();

  return (
    <div className="stack">
      <div role="group" aria-label={t('resources.editor.mode')} className={styles.mode}>
        <Button aria-pressed={mode === 'markdown'} onClick={() => setMode('markdown')}>
          {t('resources.editor.modeMarkdown')}
        </Button>
        <Button aria-pressed={mode === 'visual'} onClick={() => setMode('visual')}>
          {t('resources.editor.modeVisual')}
        </Button>
      </div>
      {mode === 'visual' ? (
        <Suspense fallback={<Skeleton />}>
          <VisualEditor {...props} onUseMarkdown={() => setMode('markdown')} />
        </Suspense>
      ) : (
        <SourceEditor {...props} />
      )}
    </div>
  );
}

/**
 * Markdown source with a syntax toolbar and a live preview. The preview sits beside the
 * source when the editor is wide enough; otherwise a switch shows one of the two.
 */
function SourceEditor({ value, onChange, disabled, describedBy }: MarkdownEditorProps) {
  const id = useId();
  const ref = useRef<HTMLTextAreaElement>(null);
  const preview = useDeferredValue(value);
  const [view, setView] = useState<'source' | 'preview'>('source');

  const format = (kind: FormatKind) => {
    const area = ref.current;
    if (!area) return;
    const placeholders = {
      bold: t('resources.editor.placeholder.bold'),
      italic: t('resources.editor.placeholder.italic'),
      heading: '',
      link: t('resources.editor.placeholder.link'),
      code: t('resources.editor.placeholder.code'),
      list: '',
      quote: '',
    };
    const result = applyFormat(value, area.selectionStart, area.selectionEnd, kind, placeholders);
    onChange(result.value);
    // The value is controlled: restore the selection after React has written it.
    requestAnimationFrame(() => {
      area.focus();
      area.setSelectionRange(result.selectionStart, result.selectionEnd);
    });
  };

  return (
    <div className={styles.editor}>
      <div role="group" aria-label={t('resources.editor.view')} className={styles.switch}>
        <Button size="sm" aria-pressed={view === 'source'} onClick={() => setView('source')}>
          {t('resources.editor.viewSource')}
        </Button>
        <Button size="sm" aria-pressed={view === 'preview'} onClick={() => setView('preview')}>
          {t('resources.editor.preview')}
        </Button>
      </div>
      <div className={styles.panes} data-view={view}>
        <div className={styles.source}>
          <label htmlFor={id} className={styles.label}>
            {t('resources.editor.source')}
          </label>
          <div
            role="toolbar"
            aria-label={t('resources.editor.toolbar')}
            aria-controls={id}
            className={styles.toolbar}
          >
            {TOOLS.map((tool) => (
              <Button
                key={tool.kind}
                size="sm"
                className={styles.tool}
                aria-label={t(tool.label)}
                title={t(tool.label)}
                disabled={disabled}
                onClick={() => format(tool.kind)}
              >
                <span aria-hidden="true">{tool.glyph}</span>
              </Button>
            ))}
          </div>
          <textarea
            id={id}
            ref={ref}
            className={styles.textarea}
            value={value}
            disabled={disabled}
            spellCheck={false}
            aria-describedby={describedBy}
            onChange={(e) => onChange(e.target.value)}
          />
        </div>
        <section className={styles.preview} aria-label={t('resources.editor.preview')}>
          <h3 className={styles.label}>{t('resources.editor.preview')}</h3>
          {preview.trim() ? (
            <Markdown className={prose.prose}>{preview}</Markdown>
          ) : (
            <p className={styles.empty}>{t('resources.editor.previewEmpty')}</p>
          )}
        </section>
      </div>
    </div>
  );
}
