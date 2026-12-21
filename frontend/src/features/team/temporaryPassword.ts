// No look-alike characters (0/O, 1/l/I): the password is read out or typed by a person.
const ALPHABET = 'ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz23456789';
// 22 characters from 56 symbols: 22 * log2(56) = 127.8 bits.
export const TEMPORARY_PASSWORD_LENGTH = 22;

/** A random temporary password from the browser's CSPRNG (rejection sampling: no bias). */
export function generateTemporaryPassword(length = TEMPORARY_PASSWORD_LENGTH): string {
  const limit = 256 - (256 % ALPHABET.length);
  let out = '';
  while (out.length < length) {
    const bytes = crypto.getRandomValues(new Uint8Array(length * 2));
    for (const byte of bytes) {
      if (byte < limit && out.length < length) out += ALPHABET[byte % ALPHABET.length];
    }
  }
  return out;
}
