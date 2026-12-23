import type { EditorView } from '@milkdown/kit/prose/view';
import '@milkdown/kit/prose/gapcursor/style/gapcursor.css';
import '@milkdown/kit/prose/tables/style/tables.css';
import '@milkdown/kit/prose/view/style/prosemirror.css';
import { useCallback, useEffect, useId, useRef, useState, type ReactNode } from 'react';
import { Button, ContextMenu, Icon, useContextMenu, type MenuItem } from '../../../components';
import { safeUrl } from '../../../components/Markdown';
import markdownStyles from '../../../components/Markdown.module.css';
import { t, type StringKey } from '../../../i18n';
import prose from '../Prose.module.css';
import {
  NOWHERE,
  currentLink,
  runAction,
  setLanguage,
  setLink,
  situation,
  type ActionId,
  type Situation,
} from './commands';
import { createEngine, type VisualEngine } from './engine';
import { cleanPasted, markViews, nodeViews } from './views';
import styles from './VisualEditor.module.css';

/** Beyond this the whole-document work at every key press becomes noticeable. */
export const VISUAL_MAX_CHARS = 200_000;

interface VisualEditorProps {
  value: string;
  onChange: (value: string) => void;
  disabled?: boolean | undefined;
  describedBy?: string | undefined;
  onUseMarkdown: () => void;
}

interface Tool {
  id: ActionId;
  glyph: ReactNode;
  label: StringKey;
  shortcut?: string;
  /** Shown only where it applies. */
  when?: (at: Situation) => boolean;
}

const inTable = (at: Situation) => at.inTable;

const TOOLS: Tool[] = [
  { id: 'paragraph', glyph: '¶', label: 'resources.editor.paragraph' },
  { id: 'heading1', glyph: 'H1', label: 'resources.editor.heading1' },
  { id: 'heading2', glyph: 'H2', label: 'resources.editor.heading2' },
  { id: 'heading3', glyph: 'H3', label: 'resources.editor.heading3' },
  { id: 'bold', glyph: 'B', label: 'resources.editor.bold', shortcut: 'Ctrl+B' },
  { id: 'italic', glyph: 'I', label: 'resources.editor.italic', shortcut: 'Ctrl+I' },
  { id: 'strike', glyph: 'S', label: 'resources.editor.strike' },
  { id: 'code', glyph: '</>', label: 'resources.editor.code' },
  { id: 'link', glyph: 'Link', label: 'resources.editor.link', shortcut: 'Ctrl+K' },
  { id: 'bulletList', glyph: <Icon name="list" size={16} />, label: 'resources.editor.bulletList' },
  { id: 'orderedList', glyph: '1.', label: 'resources.editor.orderedList' },
  { id: 'taskList', glyph: '[ ]', label: 'resources.editor.taskList' },
  { id: 'taskDone', glyph: '[x]', label: 'resources.editor.taskDone', when: (at) => at.inTask },
  { id: 'quote', glyph: <Icon name="quote" size={16} />, label: 'resources.editor.quote' },
  { id: 'codeBlock', glyph: '```', label: 'resources.editor.codeBlock' },
  { id: 'table', glyph: 'Tab', label: 'resources.editor.table', when: (at) => !at.inTable },
  { id: 'rowAfter', glyph: '+R', label: 'resources.editor.rowAfter', when: inTable },
  { id: 'columnAfter', glyph: '+C', label: 'resources.editor.columnAfter', when: inTable },
  { id: 'deleteRow', glyph: '−R', label: 'resources.editor.deleteRow', when: inTable },
  { id: 'deleteColumn', glyph: '−C', label: 'resources.editor.deleteColumn', when: inTable },
  { id: 'rule', glyph: '―', label: 'resources.editor.rule' },
];

export default function VisualEditor(props: VisualEditorProps) {
  if (props.value.length > VISUAL_MAX_CHARS) {
    return (
      <Notice text={t('resources.editor.tooLargeForVisual')} onUseMarkdown={props.onUseMarkdown} />
    );
  }
  return <Surface {...props} />;
}

function Notice({ text, onUseMarkdown }: { text: string; onUseMarkdown: () => void }) {
  return (
    <div role="status" className={styles.notice}>
      <p>{text}</p>
      <Button onClick={onUseMarkdown}>{t('resources.editor.useMarkdown')}</Button>
    </div>
  );
}

function Surface({ value, onChange, disabled, describedBy, onUseMarkdown }: VisualEditorProps) {
  const id = useId();
  const rootRef = useRef<HTMLDivElement>(null);
  const engineRef = useRef<VisualEngine | null>(null);
  const menu = useContextMenu<Situation>();
  const [at, setAt] = useState<Situation>(NOWHERE);
  const [state, setState] = useState<'loading' | 'ready' | 'lossy'>('loading');
  /** Address being typed; null while the link field is closed. */
  const [linkDraft, setLinkDraft] = useState<string | null>(null);
  const [linkError, setLinkError] = useState(false);
  /** Bumped when the text changes from outside (discard, save): the editor is rebuilt. */
  const [generation, setGeneration] = useState(0);

  const known = useRef(value);
  const latest = useRef({ value, onChange, disabled, describedBy });
  useEffect(() => {
    latest.current = { value, onChange, disabled, describedBy };
  });

  useEffect(() => {
    if (value === known.current) return;
    known.current = value;
    setGeneration((n) => n + 1);
  }, [value]);

  const openLink = useCallback((view: EditorView) => {
    setLinkError(false);
    setLinkDraft(currentLink(view.state) ?? '');
  }, []);

  const openMenu = menu.open;

  useEffect(() => {
    const root = document.createElement('div');
    rootRef.current!.append(root);
    let cancelled = false;
    let engine: VisualEngine | null = null;
    const starting = latest.current;
    known.current = starting.value;

    void createEngine({
      root,
      value: starting.value,
      editable: () => !latest.current.disabled,
      onChange: (next) => {
        known.current = next;
        latest.current.onChange(next);
      },
      onUpdate: (view) => setAt(situation(view.state)),
      attributes: {
        class: `${markdownStyles.root} ${prose.prose} ${styles.content}`,
        role: 'textbox',
        'aria-multiline': 'true',
        'aria-label': t('resources.editor.visual'),
        ...(starting.describedBy ? { 'aria-describedby': starting.describedBy } : {}),
      },
      viewOptions: {
        markViews,
        nodeViews,
        transformPasted: cleanPasted,
        handleKeyDown: (view, event) => {
          if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 'k') {
            // Also keeps the command palette, which shares the keys, closed.
            event.preventDefault();
            if (view.editable) openLink(view);
            return true;
          }
          if (event.key === 'ContextMenu' || (event.key === 'F10' && event.shiftKey)) {
            event.preventDefault();
            const rect = view.dom.getBoundingClientRect();
            openMenu(situation(view.state), { x: rect.left + 24, y: rect.top + 24 }, view.dom);
            return true;
          }
          return false;
        },
      },
    }).then((created) => {
      if (cancelled) {
        void created.destroy();
        return;
      }
      engine = created;
      engineRef.current = created;
      setAt(situation(created.view.state));
      setState(created.lossy ? 'lossy' : 'ready');
    });

    return () => {
      cancelled = true;
      engineRef.current = null;
      void engine?.destroy();
      root.remove();
    };
  }, [generation, openLink, openMenu]);

  // The view reads `disabled` only when asked to draw again.
  useEffect(() => {
    engineRef.current?.view.setProps({});
  }, [disabled]);

  const locked = disabled || state !== 'ready';

  const perform = (action: ActionId) => {
    const view = engineRef.current?.view;
    if (!view) return;
    if (action === 'link') {
      openLink(view);
      return;
    }
    runAction(view, action);
    view.focus();
  };

  const applyLink = (address: string) => {
    const view = engineRef.current?.view;
    if (!view) return;
    const href = address.trim();
    if (href && !safeUrl(href)) {
      setLinkError(true);
      return;
    }
    setLink(view, href);
    setLinkDraft(null);
    view.focus();
  };

  const items = (where: Situation): MenuItem[] =>
    TOOLS.filter((tool) => !tool.when || tool.when(where)).map((tool) => ({
      id: tool.id,
      label: t(tool.label),
      disabled: locked,
      ...(tool.shortcut ? { shortcut: tool.shortcut } : {}),
      onSelect: () => perform(tool.id),
    }));

  return (
    <div className={styles.editor}>
      {state === 'lossy' ? (
        <Notice text={t('resources.editor.lossy')} onUseMarkdown={onUseMarkdown} />
      ) : null}
      {state === 'loading' ? (
        <p role="status" className={styles.loading}>
          {t('resources.editor.loadingVisual')}
        </p>
      ) : null}
      <div
        role="toolbar"
        aria-label={t('resources.editor.visualToolbar')}
        className={styles.toolbar}
      >
        {TOOLS.filter((tool) => !tool.when || tool.when(at)).map((tool) => (
          <Button
            key={tool.id}
            size="sm"
            className={styles.tool}
            aria-label={t(tool.label)}
            aria-pressed={at.active.has(tool.id)}
            title={tool.shortcut ? `${t(tool.label)} (${tool.shortcut})` : t(tool.label)}
            disabled={locked}
            // The selection in the text stays while the button is used with the pointer.
            onMouseDown={(event) => event.preventDefault()}
            onClick={() => perform(tool.id)}
          >
            <span aria-hidden="true">{tool.glyph}</span>
          </Button>
        ))}
      </div>
      {linkDraft !== null ? (
        <div className={styles.bar}>
          <label htmlFor={`${id}-link`}>{t('resources.editor.linkUrl')}</label>
          <input
            id={`${id}-link`}
            // eslint-disable-next-line jsx-a11y/no-autofocus
            autoFocus
            className={styles.input}
            value={linkDraft}
            aria-invalid={linkError || undefined}
            aria-describedby={linkError ? `${id}-error` : undefined}
            onChange={(e) => {
              setLinkDraft(e.target.value);
              setLinkError(false);
            }}
            onKeyDown={(e) => {
              if (e.key === 'Enter') {
                // Not a submit of the form around the editor.
                e.preventDefault();
                applyLink(linkDraft);
              } else if (e.key === 'Escape') {
                e.preventDefault();
                setLinkDraft(null);
                engineRef.current?.view.focus();
              }
            }}
          />
          <Button onClick={() => applyLink(linkDraft)}>{t('resources.editor.linkApply')}</Button>
          <Button onClick={() => applyLink('')}>{t('resources.editor.linkRemove')}</Button>
          {linkError ? (
            <p id={`${id}-error`} role="alert" className={styles.error}>
              {t('resources.editor.linkUnsafe')}
            </p>
          ) : null}
        </div>
      ) : null}
      {at.language !== null && state === 'ready' ? (
        <div className={styles.bar}>
          <label htmlFor={`${id}-language`}>{t('resources.editor.codeLanguage')}</label>
          <input
            id={`${id}-language`}
            className={styles.input}
            value={at.language}
            disabled={disabled}
            spellCheck={false}
            onChange={(e) => {
              const view = engineRef.current?.view;
              if (view) setLanguage(view, e.target.value);
            }}
            onKeyDown={(e) => {
              if (e.key === 'Enter') e.preventDefault();
            }}
          />
        </div>
      ) : null}
      {/* The wrapper only offers the context menu; the text box inside takes the keys. */}
      <div
        ref={rootRef}
        className={styles.surface}
        onContextMenu={(event) => {
          const view = engineRef.current?.view;
          // Shift keeps the menu of the browser (copy, paste, spelling).
          if (!view || event.shiftKey) return;
          event.preventDefault();
          menu.open(situation(view.state), { x: event.clientX, y: event.clientY }, view.dom);
        }}
      />
      <ContextMenu menu={menu} label={t('resources.editor.menu')} items={items} />
    </div>
  );
}
