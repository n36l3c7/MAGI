import { usePermissions } from '../../api/auth';

/**
 * A link that came with Nik's data, or null when it must not be followed: only http and https,
 * no credentials in it, and on the origin of the Nik in use (`nik_origin` of `/auth/me`).
 */
export function safeNikUrl(
  url: string | null | undefined,
  origin: string | null | undefined,
): string | null {
  if (!url || !origin) return null;
  try {
    const parsed = new URL(url);
    if (parsed.protocol !== 'https:' && parsed.protocol !== 'http:') return null;
    if (parsed.username || parsed.password) return null;
    if (parsed.origin !== new URL(origin).origin) return null;
    return parsed.href;
  } catch {
    return null;
  }
}

export function useNikLink(url: string | null | undefined): string | null {
  const { me } = usePermissions();
  return safeNikUrl(url, me?.nik_origin);
}

export const openInNewTab = (href: string): void => {
  window.open(href, '_blank', 'noopener,noreferrer');
};
