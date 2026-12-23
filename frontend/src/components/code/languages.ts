/**
 * What the tokenizer needs to know about each language, plus the extension of a downloaded
 * block. The info string of a fence is untrusted: it only selects one of these entries.
 */

export interface StringRule {
  open: string;
  close: string;
  /** Character that takes the next one literally. */
  escape?: string;
  /** Without it, an unterminated string ends with its line. */
  multiline?: boolean;
}

export interface Language {
  id: string;
  extension: string;
  lineComments: readonly string[];
  blockComments: readonly (readonly [string, string])[];
  /** A line comment starts only at the beginning of the text or after white space. */
  commentNeedsSpace?: boolean;
  /** Longest openers first. */
  strings: readonly StringRule[];
  /** A quote in the middle of a word is an apostrophe, not a string. */
  quoteNeedsBoundary?: boolean;
  keywords: ReadonlySet<string>;
  caseInsensitive?: boolean;
  /** Characters that continue a word besides letters, digits and `_`. */
  wordExtra?: string;
  numbers: boolean;
  /** `key:` at the start of a line is drawn as a keyword (YAML). */
  lineKeys?: boolean;
  /** A string followed by `:` is a key, drawn as a keyword (JSON). */
  stringKeys?: boolean;
  /** Tags and attribute strings instead of words (XML, HTML). */
  markup?: boolean;
}

const words = (text: string): ReadonlySet<string> => new Set(text.split(' ').filter(Boolean));

const DOUBLE: StringRule = { open: '"', close: '"', escape: '\\' };
const SINGLE: StringRule = { open: "'", close: "'", escape: '\\' };
const NONE: ReadonlySet<string> = new Set();

function define(id: string, extension: string, rules: Partial<Language>): Language {
  return {
    id,
    extension,
    lineComments: [],
    blockComments: [],
    strings: [DOUBLE, SINGLE],
    keywords: NONE,
    numbers: true,
    ...rules,
  };
}

export const PLAIN: Language = define('text', 'txt', { strings: [], numbers: false });

const yaml = define('yaml', 'yml', {
  lineComments: ['#'],
  commentNeedsSpace: true,
  strings: [DOUBLE, { open: "'", close: "'" }],
  quoteNeedsBoundary: true,
  keywords: words('true false null yes no True False Null'),
  wordExtra: '-',
  lineKeys: true,
});

const yara = define('yara', 'yar', {
  lineComments: ['//'],
  blockComments: [['/*', '*/']],
  keywords: words(
    'rule meta strings condition import include private global and or not any all none of them ' +
      'for in at filesize entrypoint true false ascii wide nocase fullword xor base64 base64wide ' +
      'matches contains startswith endswith icontains iequals defined',
  ),
});

const kql = define('kql', 'kql', {
  lineComments: ['//'],
  strings: [{ open: '```', close: '```', multiline: true }, DOUBLE, SINGLE],
  keywords: words(
    'where summarize extend project project-away project-rename project-keep join union let by ' +
      'on kind order sort top take limit count distinct parse mv-expand make-series render and or ' +
      'not in contains has has_any has_all startswith endswith matches regex between ago now bin ' +
      'asc desc inner leftouter innerunique true false',
  ),
  caseInsensitive: true,
  wordExtra: '-',
});

const spl = define('spl', 'spl', {
  blockComments: [['```', '```']],
  strings: [DOUBLE],
  keywords: words(
    'search index sourcetype source host where eval stats eventstats streamstats table fields ' +
      'sort dedup rex rename by as and or not in join append lookup inputlookup outputlookup ' +
      'timechart chart top rare head tail bin span tstats from datamodel transaction fillnull',
  ),
  caseInsensitive: true,
});

const sql = define('sql', 'sql', {
  lineComments: ['--'],
  blockComments: [['/*', '*/']],
  strings: [
    { open: "'", close: "'", multiline: true },
    { open: '"', close: '"' },
  ],
  keywords: words(
    'select from where insert into values update set delete create table view index alter drop ' +
      'join inner left right full outer cross on group by order having limit offset union all ' +
      'distinct as and or not in is null like ilike between exists case when then else end with ' +
      'returning primary key foreign references grant revoke begin commit rollback asc desc true false',
  ),
  caseInsensitive: true,
});

const python = define('python', 'py', {
  lineComments: ['#'],
  strings: [
    { open: '"""', close: '"""', escape: '\\', multiline: true },
    { open: "'''", close: "'''", escape: '\\', multiline: true },
    DOUBLE,
    SINGLE,
  ],
  keywords: words(
    'False None True and as assert async await break class continue def del elif else except ' +
      'finally for from global if import in is lambda nonlocal not or pass raise return try ' +
      'while with yield match case',
  ),
});

const powershell = define('powershell', 'ps1', {
  lineComments: ['#'],
  blockComments: [['<#', '#>']],
  commentNeedsSpace: true,
  strings: [
    { open: '@"', close: '\n"@', multiline: true },
    { open: "@'", close: "\n'@", multiline: true },
    { open: '"', close: '"', escape: '`', multiline: true },
    { open: "'", close: "'", multiline: true },
  ],
  keywords: words(
    'begin break catch class continue do dynamicparam else elseif end exit filter finally for ' +
      'foreach from function if in param process return switch throw trap try until using while',
  ),
  caseInsensitive: true,
  wordExtra: '-',
});

const bash = define('bash', 'sh', {
  lineComments: ['#'],
  commentNeedsSpace: true,
  strings: [
    { open: '"', close: '"', escape: '\\', multiline: true },
    { open: "'", close: "'", multiline: true },
  ],
  keywords: words(
    'if then else elif fi for while until do done case esac in function select return exit ' +
      'local export readonly declare unset shift set source trap',
  ),
  wordExtra: '-',
});

const json = define('json', 'json', {
  lineComments: ['//'],
  commentNeedsSpace: true,
  strings: [DOUBLE],
  keywords: words('true false null'),
  stringKeys: true,
});

const xml = define('xml', 'xml', {
  blockComments: [['<!--', '-->']],
  strings: [
    { open: '"', close: '"', multiline: true },
    { open: "'", close: "'", multiline: true },
  ],
  markup: true,
  numbers: false,
});

const SCRIPT_KEYWORDS =
  'async await break case catch class const continue debugger default delete do else export ' +
  'extends false finally for from function if import in instanceof let new null of return ' +
  'static super switch this throw true try typeof undefined var void while yield';

const script = {
  lineComments: ['//'],
  blockComments: [['/*', '*/']] as const,
  strings: [{ open: '`', close: '`', escape: '\\', multiline: true }, DOUBLE, SINGLE],
  wordExtra: '$',
};

const javascript = define('javascript', 'js', { ...script, keywords: words(SCRIPT_KEYWORDS) });

const typescript = define('typescript', 'ts', {
  ...script,
  keywords: words(
    `${SCRIPT_KEYWORDS} abstract any as boolean declare enum implements interface keyof never ` +
      'number private protected public readonly string type unknown',
  ),
});

const ALIASES: ReadonlyMap<string, Language> = new Map<string, Language>([
  ...(
    [
      [yaml, 'yaml yml sigma'],
      [yara, 'yara yar'],
      [kql, 'kql kusto'],
      [spl, 'spl splunk'],
      [sql, 'sql postgresql mysql'],
      [python, 'python py'],
      [powershell, 'powershell ps1 ps pwsh'],
      [bash, 'bash sh shell zsh'],
      [json, 'json jsonc'],
      [xml, 'xml svg xhtml'],
      [{ ...xml, extension: 'html' }, 'html htm'],
      [javascript, 'javascript js'],
      [{ ...javascript, extension: 'jsx' }, 'jsx'],
      [typescript, 'typescript ts'],
      [{ ...typescript, extension: 'tsx' }, 'tsx'],
    ] as const
  ).flatMap(([language, names]) => names.split(' ').map((name) => [name, language] as const)),
]);

export function languageFor(info: string): Language {
  return ALIASES.get(info.trim().toLowerCase()) ?? PLAIN;
}

/** What the header shows: the fence's own word, with the syntax it stands for. */
export function languageLabel(info: string): string {
  const name = info.trim();
  return name.toLowerCase() === 'sigma' ? `${name} · yaml` : name;
}
