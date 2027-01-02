import { useContext, useEffect, useMemo, useRef, useState, type MouseEvent } from 'react';
import { saveExport } from '../../features/export/download';
import { t } from '../../i18n';
import { ContextMenu, useContextMenu } from '../ContextMenu';
import { Icon } from '../icons';
import { VisuallyHidden } from '../VisuallyHidden';
import styles from './CodeBlock.module.css';
import { languageFor, languageLabel } from './languages';
import { useCodePreference } from './prefs';
import { CodeScopeContext, StaticCodeContext } from './staticCode';
import { splitLines, tokenize, type TokenType } from './tokenize';

/** A block longer than this starts closed, showing `PREVIEW` lines. */
const LONG = 30;
const PREVIEW = 16;
const COPIED_MS = 2000;

const TOKEN_CLASS: Record<TokenType, string | undefined> = {
  plain: undefined,
  keyword: styles.keyword,
  string: styles.string,
  comment: styles.comment,
  number: styles.number,
};

/** The Clipboard API, or the old command where it is missing or refused (plain HTTP). */
async function copyText(text: string): Promise<boolean> {
  try {
    await navigator.clipboard.writeText(text);
    return true;
  } catch {
    const focused = document.activeElement;
    const field = document.createElement('textarea');
    field.value = text;
    field.readOnly = true;
    field.style.position = 'fixed';
    field.style.opacity = '0';
    document.body.appendChild(field);
    field.select();
    let done = false;
    try {
      done = document.execCommand('copy');
    } catch {
      done = false;
    }
    field.remove();
    if (focused instanceof HTMLElement) focused.focus();
    return done;
  }
}

/**
 * A fenced block of untrusted code. The words of the header are drawn by CSS from
 * `data-label`, so the text of the rendered document stays the code alone (comment anchors
 * are offsets into it); the accessible names come from `aria-label`.
 */
export function CodeBlock({
  code,
  info,
  position = 0,
}: {
  code: string;
  info: string;
  /** Where the block starts in its text: tells the blocks of one answer apart. */
  position?: number;
}) {
  const isStatic = useContext(StaticCodeContext);
  const [wrap, toggleWrap] = useCodePreference('wrap');
  const [numbers, toggleNumbers] = useCodePreference('numbers');
  const scope = useContext(CodeScopeContext);
  const key = scope ? `${scope.id}:${position}` : null;
  const [expanded, setExpanded] = useState(
    () => (key ? scope?.expanded.get(key) : undefined) ?? scope?.streaming ?? false,
  );
  const [copied, setCopied] = useState(false);
  const timer = useRef<number | undefined>(undefined);
  const menu = useContextMenu<null>();
  useEffect(() => () => window.clearTimeout(timer.current), []);

  const language = languageFor(info);
  const body = code.endsWith('\n') ? code.slice(0, -1) : code;
  const lines = useMemo(() => splitLines(tokenize(code, language)), [code, language]);
  // A final newline ends the last line, it does not start another.
  const total = body.split('\n').length;
  const long = !isStatic && total > LONG;
  const collapsed = long && !expanded;
  // A long block read while it streamed stays open in the saved message.
  useEffect(() => {
    if (long && scope?.streaming && key) scope.expanded.set(key, expanded);
  }, [long, scope, key, expanded]);
  const label = info.trim() ? languageLabel(info) : t('markdown.code.plain');

  const copy = () =>
    void copyText(body).then((done) => {
      if (!done) return;
      setCopied(true);
      window.clearTimeout(timer.current);
      timer.current = window.setTimeout(() => setCopied(false), COPIED_MS);
    });
  const download = () =>
    void saveExport(
      {
        blob: new Blob([code], { type: 'text/plain;charset=utf-8' }),
        filename: `${t('markdown.code.fileName')}.${language.extension}`,
      },
      '',
    );

  const toggleExpanded = () => {
    if (key) scope?.expanded.set(key, !expanded);
    setExpanded(!expanded);
  };

  const content = (
    <code>
      {lines
        .filter((line) => line.length > 0)
        .map((line, index) => (
          <span
            key={index}
            className={styles.line}
            data-extra={long && index >= PREVIEW ? '' : undefined}
          >
            {line.map((token, at) =>
              token.type === 'plain' ? (
                token.text
              ) : (
                <span key={at} className={TOKEN_CLASS[token.type]} data-token={token.type}>
                  {token.text}
                </span>
              ),
            )}
          </span>
        ))}
    </code>
  );

  if (isStatic) {
    return (
      <pre className={styles.static} data-static="">
        {content}
      </pre>
    );
  }

  const handlers = menu.bind(null);
  const bound = {
    ...handlers,
    onContextMenu: (event: MouseEvent<Element>) => {
      // With text selected here the browser menu stays, so that it can be copied natively.
      const selection = window.getSelection();
      if (
        selection &&
        !selection.isCollapsed &&
        selection.anchorNode &&
        event.currentTarget.contains(selection.anchorNode)
      ) {
        event.stopPropagation();
        return;
      }
      handlers.onContextMenu(event);
    },
  };
  const toggle = (name: string, pressed: boolean, onClick: () => void) => (
    <button
      type="button"
      className={styles.action}
      aria-label={name}
      aria-pressed={pressed}
      data-label={name}
      onClick={onClick}
    />
  );
  const copyLabel = copied ? t('common.copied') : t('common.copy');
  const moreLabel = expanded
    ? t('markdown.code.collapse')
    : t('markdown.code.expand', { count: total });

  return (
    <figure
      className={styles.block}
      aria-label={t('markdown.code.block', { language: label })}
      tabIndex={-1}
      {...bound}
    >
      <figcaption className={styles.bar}>
        <span className={styles.language} data-label={label} />
        {toggle(t('markdown.code.wrap'), wrap, toggleWrap)}
        {toggle(t('markdown.code.numbers'), numbers, toggleNumbers)}
        <button
          type="button"
          className={styles.action}
          aria-label={t('common.download')}
          data-label={t('common.download')}
          onClick={download}
        >
          <Icon name="download" size={14} />
        </button>
        <button
          type="button"
          className={styles.action}
          aria-label={copyLabel}
          data-label={copyLabel}
          onClick={copy}
        >
          <Icon name="copy" size={14} />
        </button>
        <VisuallyHidden>
          <span role="status">{copied ? t('common.copied') : ''}</span>
        </VisuallyHidden>
      </figcaption>
      {/* Focusable: the keyboard scrolls long lines and opens the menu from here. */}
      <pre
        className={styles.code}
        // eslint-disable-next-line jsx-a11y/no-noninteractive-tabindex
        tabIndex={0}
        data-wrap={wrap ? '' : undefined}
        data-numbers={numbers ? '' : undefined}
        data-collapsed={collapsed ? '' : undefined}
        {...bound}
      >
        {content}
      </pre>
      {long ? (
        <button
          type="button"
          className={styles.more}
          aria-expanded={expanded}
          aria-label={moreLabel}
          data-label={moreLabel}
          onClick={toggleExpanded}
        />
      ) : null}
      <ContextMenu
        menu={menu}
        label={t('markdown.code.menu')}
        items={() => [
          { id: 'copy', label: t('common.copy'), onSelect: copy },
          ...(long ? [{ id: 'expand', label: moreLabel, onSelect: toggleExpanded }] : []),
          {
            id: 'wrap',
            label: t('markdown.code.wrap'),
            ...(wrap ? { shortcut: t('markdown.code.on') } : {}),
            onSelect: toggleWrap,
          },
          {
            id: 'numbers',
            label: t('markdown.code.numbers'),
            ...(numbers ? { shortcut: t('markdown.code.on') } : {}),
            onSelect: toggleNumbers,
          },
          { id: 'download', label: t('common.download'), onSelect: download },
        ]}
      />
    </figure>
  );
}
