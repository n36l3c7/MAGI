import { describe, expect, it } from 'vitest';
import { languageFor, languageLabel, PLAIN } from './languages';
import { HIGHLIGHT_LIMIT, splitLines, tokenize, type TokenType } from './tokenize';

function run(info: string, code: string) {
  const tokens = tokenize(code, languageFor(info));
  expect(tokens.map((token) => token.text).join('')).toBe(code);
  const of = (type: TokenType) => tokens.filter((t) => t.type === type).map((t) => t.text);
  return {
    keywords: of('keyword'),
    strings: of('string'),
    comments: of('comment'),
    numbers: of('number'),
  };
}

describe('tokenize', () => {
  it('yaml and Sigma: keys, quotes, comments, numbers, apostrophes', () => {
    const got = run(
      'sigma',
      "title: l'host\n# nota\ndetection:\n  - Image|endswith: '\\cmd.exe' # qui\n  url: http://x#y\n  level: 3\n  id: 7c1e4a52-2f0b",
    );
    expect(got.keywords).toEqual(['title', 'detection', 'Image|endswith', 'url', 'level', 'id']);
    expect(got.strings).toEqual(["'\\cmd.exe'"]);
    expect(got.comments).toEqual(['# nota', '# qui']);
    expect(got.numbers).toEqual(['3']);
  });

  it('yara', () => {
    const got = run(
      'yara',
      'rule A {\n /* c\n */\n strings:\n  $a = "x\\"y" nocase // fine\n condition: any of them and filesize < 2MB }',
    );
    expect(got.keywords).toEqual([
      'rule',
      'strings',
      'nocase',
      'condition',
      'any',
      'of',
      'them',
      'and',
      'filesize',
    ]);
    expect(got.strings).toEqual(['"x\\"y"']);
    expect(got.comments).toEqual(['/* c\n */', '// fine']);
    expect(got.numbers).toEqual(['2MB']);
  });

  it('kql / kusto', () => {
    const got = run(
      'kusto',
      'T | Where Timestamp > ago(7d) // x\n| project-away A | where B has "p"',
    );
    expect(got.keywords).toEqual(['Where', 'ago', 'project-away', 'where', 'has']);
    expect(got.strings).toEqual(['"p"']);
    expect(got.comments).toEqual(['// x']);
    expect(got.numbers).toEqual(['7d']);
  });

  it('spl', () => {
    const got = run(
      'spl',
      'index=win EventCode=4688 ```nota``` | stats count by host | where x="a b"',
    );
    expect(got.keywords).toEqual(['index', 'stats', 'by', 'host', 'where']);
    expect(got.comments).toEqual(['```nota```']);
    expect(got.strings).toEqual(['"a b"']);
    expect(got.numbers).toEqual(['4688']);
  });

  it('sql', () => {
    const got = run('sql', "SELECT a FROM t WHERE b = 'it''s' -- x\n/* y */ LIMIT 10");
    expect(got.keywords).toEqual(['SELECT', 'FROM', 'WHERE', 'LIMIT']);
    expect(got.strings).toEqual(["'it'", "'s'"]);
    expect(got.comments).toEqual(['-- x', '/* y */']);
    expect(got.numbers).toEqual(['10']);
  });

  it('python', () => {
    const got = run('py', 'def f():\n  """doc\n  # no"""\n  return f"a \'b\'" # si 0x1F 1.5');
    expect(got.keywords).toEqual(['def', 'return']);
    expect(got.strings).toEqual(['"""doc\n  # no"""', '"a \'b\'"']);
    expect(got.comments).toEqual(['# si 0x1F 1.5']);
  });

  it('powershell', () => {
    const got = run('ps1', '<# a\n#>\nForEach ($x in $y) { Get-Item "a`"b" } # c\n@\'\nit\'s\n\'@');
    expect(got.keywords).toEqual(['ForEach', 'in']);
    expect(got.strings).toEqual(['"a`"b"', "@'\nit's\n'@"]);
    expect(got.comments).toEqual(['<# a\n#>', '# c']);
  });

  it('bash', () => {
    const got = run('sh', 'if [ $# -gt 1 ]; then apt-get update "$x"; fi # ok');
    expect(got.keywords).toEqual(['if', 'then', 'fi']);
    expect(got.strings).toEqual(['"$x"']);
    expect(got.comments).toEqual(['# ok']);
    expect(got.numbers).toEqual(['1']);
  });

  it('json', () => {
    const got = run('json', '{"a": "http://x", "b" : [true, 12.5]}');
    expect(got.keywords).toEqual(['"a"', '"b"', 'true']);
    expect(got.strings).toEqual(['"http://x"']);
    expect(got.comments).toEqual([]);
    expect(got.numbers).toEqual(['12.5']);
  });

  it('xml and html: tags, attribute strings, no strings in text', () => {
    const got = run('html', '<!-- c --><a href="x">l\'host "no" 1 < 2</a>');
    expect(got.keywords).toEqual(['a', 'a']);
    expect(got.strings).toEqual(['"x"']);
    expect(got.comments).toEqual(['<!-- c -->']);
  });

  it('javascript and typescript', () => {
    expect(run('js', 'const a = `x\n${y}`; // z').keywords).toEqual(['const']);
    expect(run('ts', 'interface A { b: string }').keywords).toEqual(['interface', 'string']);
  });

  it('leaves unknown languages as one plain token', () => {
    expect(languageFor('brainfuck')).toBe(PLAIN);
    expect(tokenize('if "a" # 1', PLAIN)).toEqual([{ type: 'plain', text: 'if "a" # 1' }]);
    expect(languageFor('constructor')).toBe(PLAIN);
  });

  it('maps extensions and labels', () => {
    const extensions = ['yaml', 'yara', 'kql', 'sql', 'python', 'powershell', 'bash', 'json', ''];
    expect(extensions.map((name) => languageFor(name).extension)).toEqual([
      'yml',
      'yar',
      'kql',
      'sql',
      'py',
      'ps1',
      'sh',
      'json',
      'txt',
    ]);
    expect(languageLabel('sigma')).toBe('sigma · yaml');
  });

  it('survives pathological input', () => {
    const nasty = [
      '"',
      "'''",
      '/*',
      '<!--',
      '```',
      '"\\',
      '"a\'b"c\'',
      '<',
      '</',
      '@"',
      '\n\n',
      '',
    ];
    const names = ['yaml', 'yara', 'kql', 'spl', 'sql', 'py', 'ps1', 'sh', 'json', 'xml', 'ts'];
    for (const name of names) for (const code of nasty) run(name, code);
  });

  it('stays quick on very long lines', () => {
    const inputs = [
      'a'.repeat(HIGHLIGHT_LIMIT),
      '1.'.repeat(HIGHLIGHT_LIMIT / 2),
      ': '.repeat(HIGHLIGHT_LIMIT / 2),
      '"\\'.repeat(HIGHLIGHT_LIMIT / 2),
      '- '.repeat(HIGHLIGHT_LIMIT / 2),
    ];
    const started = performance.now();
    for (const name of ['yaml', 'json', 'py', 'xml']) for (const code of inputs) run(name, code);
    expect(performance.now() - started).toBeLessThan(5000);
  });

  it('does not colour a block beyond the size limit', () => {
    const code = 'if '.repeat(HIGHLIGHT_LIMIT);
    expect(tokenize(code, languageFor('py'))).toHaveLength(1);
  });

  it('splits tokens into lines without losing text', () => {
    const lines = splitLines(tokenize('"""a\nb"""\n\nx', languageFor('py')));
    expect(lines.map((line) => line.map((t) => t.text).join(''))).toEqual([
      '"""a\n',
      'b"""\n',
      '\n',
      'x',
    ]);
  });
});
