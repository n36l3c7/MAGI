/**
 * The "neutralised" form of an indicator, safe to paste in a chat or a ticket: dots become
 * `[.]` for IP, domain, URL and email, `http` becomes `hxxp`, `@` becomes `[at]`. Other types
 * (hash, CVE, ASN, MITRE, file name) are not clickable and stay as they are.
 */
export function defang(type: string, value: string): string {
  switch (type) {
    case 'ip':
    case 'domain':
      return value.replace(/\./g, '[.]');
    case 'url':
      return value
        .replace(/^http/i, (m) => (m === m.toLowerCase() ? 'hxxp' : 'HXXP'))
        .replace(/\./g, '[.]');
    case 'email':
      return value.replace(/@/g, '[at]').replace(/\./g, '[.]');
    default:
      return value;
  }
}
