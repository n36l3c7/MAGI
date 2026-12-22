import { useId, type SVGProps } from 'react';
import type { ContextMenuHandlers } from '../../components';
import { t } from '../../i18n';
import { MODULE_IDS, type ModuleId } from '../shell/useSystemStatus';
import { clip, formatClock, LEVEL_CLASS, type BoardModel, type ModuleView } from './board';
import { keepByPriority } from './consoleLayout';
import styles from './Drawing.module.css';
import { StateAlternative } from './StateAlternative';

interface Props {
  model: BoardModel;
  /** Handlers of the context menu for one module panel (mouse only: the card is the keyboard path). */
  bindModule?: (id: ModuleId) => ContextMenuHandlers;
}

const cx = (...names: (string | false | undefined)[]) => names.filter(Boolean).join(' ');

/** Rough advance of one upper-case glyph, in em, for each of the three faces. */
const ADVANCE = { se: 0.78, sa: 0.7, mo: 0.62 } as const;

/**
 * Keeps a line inside its frame: when the estimated width passes `max`, the browser is told
 * to squeeze the text to exactly `max`. Nothing is set for a line that already fits.
 */
export function fit(
  text: string,
  face: keyof typeof ADVANCE,
  size: number,
  spacing: number,
  max: number,
): Pick<SVGProps<SVGTextElement>, 'textLength' | 'lengthAdjust'> {
  const estimate = text.length * (size * ADVANCE[face] + spacing);
  return estimate > max ? { textLength: max, lengthAdjust: 'spacingAndGlyphs' } : {};
}

const PANEL_PATH: Readonly<Record<ModuleId, string>> = {
  balthasar: 'M362 40H638V262L588 314H412L362 262Z',
  casper: 'M72 336H312L412 404V566H72Z',
  melchior: 'M928 336H688L588 404V566H928Z',
};

/** Where the text of each panel sits: anchor, the x it hangs from, the usable width. */
const PANEL_TEXT: Readonly<
  Record<
    ModuleId,
    {
      anchor: 'start' | 'middle' | 'end';
      x: number;
      width: number;
      top: number;
      rule: [number, number];
      index: { x: number; anchor: 'start' | 'end' };
    }
  >
> = {
  balthasar: {
    anchor: 'middle',
    x: 500,
    width: 232,
    top: 40,
    rule: [384, 616],
    index: { x: 620, anchor: 'end' },
  },
  casper: {
    anchor: 'start',
    x: 100,
    width: 290,
    top: 336,
    rule: [100, 390],
    index: { x: 300, anchor: 'end' },
  },
  melchior: {
    anchor: 'end',
    x: 900,
    width: 290,
    top: 336,
    rule: [610, 900],
    index: { x: 700, anchor: 'start' },
  },
};

function Panel({
  module,
  bind,
  clipId,
}: {
  module: ModuleView;
  bind: Props['bindModule'];
  clipId: string;
}) {
  const klass = LEVEL_CLASS[module.level];
  const place = PANEL_TEXT[module.id];
  const unknown = module.level === 'unknown';
  const y = place.top;
  const number = String(MODULE_IDS.indexOf(module.id) + 1).padStart(2, '0');
  return (
    <g
      className={cx(styles.target, styles.hex)}
      data-module={module.id}
      {...(bind
        ? { tabIndex: 0, role: 'group', 'aria-label': `${module.name}: ${module.word}` }
        : {})}
      {...bind?.(module.id)}
    >
      <clipPath id={clipId}>
        <path d={PANEL_PATH[module.id]} />
      </clipPath>
      <path
        d={PANEL_PATH[module.id]}
        data-shape=""
        className={cx(styles[klass], module.level === 'down' && styles.alarm)}
      />
      {/* A dark line just inside the edge: the panel reads as a plate with a rim. */}
      {unknown ? null : (
        <g clipPath={`url(#${clipId})`} fill="none">
          <path d={PANEL_PATH[module.id]} className={styles.rimDark} strokeWidth={18} />
          <path d={PANEL_PATH[module.id]} className={styles[`${klass}Stroke`]} strokeWidth={10} />
        </g>
      )}
      <path d={PANEL_PATH[module.id]} data-rim="" className={styles.themeStroke} strokeWidth={2} />
      <g className={unknown ? styles.onPanelUnknown : styles.onPanel}>
        <text
          x={place.index.x}
          y={y + 58}
          textAnchor={place.index.anchor}
          className={cx(styles.mo, styles.ghost)}
          fontSize="40"
          fontWeight="700"
        >
          {number}
        </text>
        <g textAnchor={place.anchor}>
          <text
            x={place.x}
            y={y + 40}
            className={styles.sa}
            fontSize="12"
            fontWeight="600"
            letterSpacing="3"
          >
            {module.role}
          </text>
          <text
            x={place.x}
            y={y + 112}
            className={styles.sa}
            fontSize="34"
            fontWeight="700"
            letterSpacing="1"
            {...fit(module.name, 'sa', 34, 1, place.width)}
          >
            {module.name}
          </text>
          <text
            x={place.x}
            y={y + 154}
            className={styles.se}
            fontSize="26"
            letterSpacing="3"
            {...fit(module.word, 'se', 26, 3, place.width)}
          >
            {module.word}
          </text>
          {module.facts.map((fact, i) => (
            <text
              key={fact}
              x={place.x}
              y={y + 192 + i * 19}
              className={styles.mo}
              fontSize="13"
              {...fit(clip(fact, 30), 'mo', 13, 0, place.width)}
            >
              {clip(fact, 30)}
            </text>
          ))}
        </g>
        <g className={styles.panelRule} strokeWidth={1.5}>
          <path d={`M${place.rule[0]} ${y + 66}H${place.rule[1]}`} />
          <path d={`M${place.rule[0]} ${y + 170}H${place.rule[1]}`} />
        </g>
      </g>
    </g>
  );
}

const STAMP = { x: 673, y: 160, width: 268, height: 66 } as const;
const CHECKS = { x: 62, y: 276, width: 262, height: 12, gap: 3 } as const;
const STRIP = { x: 56, y: 590, width: 888, slots: 8 } as const;

/** Variante A: the board of the Stato page, drawn from the live status. */
export function DeliberationBoard({ model, bindModule }: Props) {
  const uid = useId().replace(/[^a-zA-Z0-9_-]/g, '');
  const stampWord = t(`statusLevel.${model.verdict.level}`);
  const label =
    model.state === 'ready'
      ? t('status.board.label', {
          verdict: model.verdict.title.toLowerCase(),
          count: model.verdict.operational,
        })
      : t('status.board.labelUnknown');
  const clock = formatClock(model.checkedAt);
  const readout: string[] = [];
  if (model.version) readout.push(`${t('status.board.readVersion')} : ${model.version}`);
  readout.push(
    model.state === 'loading'
      ? t('app.loading')
      : model.state === 'error'
        ? t('status.board.unavailable')
        : `${t('status.board.readCheck')} : ${clock}`,
  );
  readout.push(`${t('status.board.readEvery')} : ${t('status.board.readEveryValue')}`);

  const checks = model.indicators;
  const checksOk = checks.filter((c) => c.level === 'operational').length;
  const segment =
    checks.length > 0
      ? (CHECKS.width - CHECKS.gap * (checks.length - 1)) / checks.length
      : CHECKS.width;
  const shown = keepByPriority(checks, STRIP.slots);
  const slot = STRIP.width / STRIP.slots;

  return (
    <figure className={styles.figure}>
      <svg
        viewBox="0 0 1000 640"
        // With menus on its panels the drawing is a group: an image would hide them.
        role={bindModule ? 'group' : 'img'}
        aria-label={label}
        className={styles.svg}
      >
        <defs>
          <pattern
            id={`${uid}-hz`}
            width="16"
            height="16"
            patternUnits="userSpaceOnUse"
            patternTransform="rotate(45)"
          >
            <rect width="16" height="16" fill="#000" />
            <rect width="8" height="16" className={styles.degraded} />
          </pattern>
        </defs>
        <rect width="1000" height="640" fill="#000" />

        {/* Corner brackets and the line of small print along the top edge. */}
        <g className={styles.themeStroke} strokeWidth={2}>
          <path d="M20 44V20H44M956 20H980V44M980 596V620H956M44 620H20V596" />
        </g>
        <g className={cx(styles.mo, styles.themeText)} fontSize="10" letterSpacing="2">
          <text x="60" y="42">
            {t('status.board.smallLeft')}
          </text>
          <text x="940" y="42" textAnchor="end">
            {t('status.board.smallRight')}
          </text>
        </g>

        <g className={styles.teal} strokeWidth={2}>
          <path d="M56 58H330M56 64H330M56 132H330M56 138H330" />
          <path d="M670 58H944M670 64H944M670 132H944M670 138H944" />
        </g>
        <text
          x="60"
          y="112"
          className={cx(styles.se, styles.themeText)}
          fontSize="38"
          letterSpacing="3"
          {...fit(t('status.board.heading'), 'se', 38, 3, 266)}
        >
          {t('status.board.heading')}
        </text>
        <text
          x="940"
          y="112"
          textAnchor="end"
          className={cx(styles.se, styles.themeText)}
          fontSize="38"
          letterSpacing="3"
          {...fit(t('status.board.headingRight'), 'se', 38, 3, 266)}
        >
          {t('status.board.headingRight')}
        </text>

        {/* Left column: the instance read-out, then one segment per check. */}
        <text
          x="62"
          y="176"
          className={cx(styles.sa, styles.themeText)}
          fontSize="20"
          letterSpacing="2"
          fontWeight="600"
        >
          {t('status.board.instance')}
        </text>
        <path d="M62 186H324" className={styles.themeStroke} strokeWidth={1} />
        <g className={cx(styles.mo, styles.themeText)} fontSize="13" letterSpacing="1.5">
          {readout.map((line, i) => (
            <text key={line} x="62" y={208 + i * 17} {...fit(clip(line, 30), 'mo', 13, 1.5, 262)}>
              {clip(line, 30)}
            </text>
          ))}
        </g>
        {checks.length > 0 ? (
          <g>
            <text
              x={CHECKS.x}
              y={CHECKS.y - 8}
              className={cx(styles.mo, styles.themeText)}
              fontSize="11"
              letterSpacing="1.5"
            >
              {t('status.board.checks', { ok: checksOk, total: checks.length })}
            </text>
            {checks.map((check, i) => (
              <rect
                key={check.id}
                x={CHECKS.x + i * (segment + CHECKS.gap)}
                y={CHECKS.y}
                width={segment}
                height={CHECKS.height}
                className={cx(
                  styles[LEVEL_CLASS[check.level]],
                  check.level === 'unknown' && styles.themeStroke,
                )}
              />
            ))}
            <path
              d={`M${CHECKS.x} ${CHECKS.y + 20}H${CHECKS.x + CHECKS.width}`}
              className={styles.themeStroke}
              strokeWidth={1}
              strokeDasharray="2 6"
            />
          </g>
        ) : null}

        {/* Right column: the stamp, then how each module voted. */}
        <g transform={`translate(${STAMP.x} ${STAMP.y})`}>
          <rect
            width={STAMP.width}
            height={STAMP.height}
            fill="none"
            className={styles.themeStroke}
            strokeWidth={2}
          />
          <rect
            x="6"
            y="6"
            width={STAMP.width - 12}
            height={STAMP.height - 12}
            fill="none"
            className={styles.themeStroke}
            strokeWidth={1}
          />
          <text
            x={STAMP.width / 2}
            y={STAMP.height / 2 + 10}
            textAnchor="middle"
            className={cx(styles.se, styles.themeText)}
            fontSize="28"
            letterSpacing="4"
            {...fit(stampWord, 'se', 28, 4, STAMP.width - 44)}
          >
            {stampWord}
          </text>
        </g>
        {model.verdict.count ? (
          <text
            x={STAMP.x + STAMP.width / 2}
            y="248"
            textAnchor="middle"
            className={cx(styles.mo, styles.themeText)}
            fontSize="12"
            letterSpacing="1.5"
          >
            {model.verdict.count}
          </text>
        ) : null}
        {model.modules.map((module, i) => {
          const y = 276 + i * 18;
          return (
            <g key={module.id}>
              <rect
                x={STAMP.x + 3}
                y={y - 9}
                width="10"
                height="10"
                className={cx(
                  styles[LEVEL_CLASS[module.level]],
                  module.level === 'unknown' && styles.themeStroke,
                )}
              />
              <text
                x={STAMP.x + 22}
                y={y}
                className={cx(styles.sa, styles.light)}
                fontSize="11"
                fontWeight="600"
                letterSpacing="2"
              >
                {module.name}
              </text>
              <path
                d={`M${STAMP.x + 112} ${y - 4}H${STAMP.x + 168}`}
                className={styles.themeStroke}
                strokeWidth={1}
                strokeDasharray="1 5"
              />
              <text
                x={STAMP.x + STAMP.width}
                y={y}
                textAnchor="end"
                className={cx(styles.mo, styles.light)}
                fontSize="11"
                letterSpacing="1"
                {...fit(module.word, 'mo', 11, 1, 92)}
              >
                {module.word}
              </text>
            </g>
          );
        })}

        {/* The centre: the three plates meet around the name. */}
        <g className={styles.themeStroke} strokeWidth={7}>
          <path d="M424 318L398 352" />
          <path d="M576 318L602 352" />
          <path d="M412 476H588" />
        </g>
        <g className={styles.themeStroke}>
          <path d="M436 400L468 345H532L564 400L532 455H468Z" strokeWidth={2} />
          <path d="M446 400L473 353H527L554 400L527 447H473Z" strokeWidth={1} />
          <path d="M500 318V345M500 455V476" strokeWidth={3} />
        </g>
        <text
          x="500"
          y="410"
          textAnchor="middle"
          className={cx(styles.se, styles.themeText)}
          fontSize="26"
          letterSpacing="4"
          {...fit('MAGI', 'se', 26, 4, 92)}
        >
          MAGI
        </text>

        {model.modules.map((module) => (
          <Panel key={module.id} module={module} bind={bindModule} clipId={`${uid}-${module.id}`} />
        ))}

        {/* Foot: stripes only for a critical condition, then the checks one by one. */}
        {model.critical ? (
          <rect x={STRIP.x} y="574" width={STRIP.width} height="10" fill={`url(#${uid}-hz)`} />
        ) : null}
        <path
          d={`M${STRIP.x} ${STRIP.y}H${STRIP.x + STRIP.width}`}
          className={styles.themeStroke}
          strokeWidth={1}
        />
        {shown.map((check, i) => {
          const x = STRIP.x + i * slot;
          const caption = `${String(i + 1).padStart(2, '0')} ${clip(check.label, 13)}`;
          return (
            <g key={check.id}>
              <path d={`M${x} ${STRIP.y}V${STRIP.y + 6}`} className={styles.themeStroke} />
              <text
                x={x + 2}
                y={STRIP.y + 17}
                className={cx(styles.mo, styles.themeText)}
                fontSize="10"
                letterSpacing="1"
                {...fit(caption, 'mo', 10, 1, slot - 12)}
              >
                {caption}
              </text>
              <rect
                x={x + 2}
                y={STRIP.y + 23}
                width="7"
                height="7"
                className={cx(
                  styles[LEVEL_CLASS[check.level]],
                  check.level === 'unknown' && styles.themeStroke,
                )}
              />
              <text
                x={x + 14}
                y={STRIP.y + 30}
                className={cx(styles.mo, styles.dim)}
                fontSize="9"
                letterSpacing="1"
              >
                {check.word}
              </text>
            </g>
          );
        })}
      </svg>
      <StateAlternative model={model} />
    </figure>
  );
}
