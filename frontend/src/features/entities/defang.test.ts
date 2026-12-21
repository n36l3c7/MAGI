import { describe, expect, it } from 'vitest';
import { defang } from './defang';

describe('defang', () => {
  it.each([
    ['ip', '10.0.0.5', '10[.]0[.]0[.]5'],
    ['domain', 'evil.example.com', 'evil[.]example[.]com'],
    ['url', 'http://evil.example.com/a.php', 'hxxp://evil[.]example[.]com/a[.]php'],
    ['url', 'https://evil.example.com/x', 'hxxps://evil[.]example[.]com/x'],
    ['email', 'bad.guy@evil.example.com', 'bad[.]guy[at]evil[.]example[.]com'],
    ['hash', 'd41d8cd98f00b204e9800998ecf8427e', 'd41d8cd98f00b204e9800998ecf8427e'],
    ['cve', 'CVE-2024-3094', 'CVE-2024-3094'],
    ['asn', 'AS13335', 'AS13335'],
    ['mitre', 'T1059.001', 'T1059.001'],
    ['filename', 'payload.exe', 'payload.exe'],
  ])('%s: %s', (type, value, expected) => {
    expect(defang(type, value)).toBe(expected);
  });
});
