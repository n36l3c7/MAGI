import { useQuery } from '@tanstack/react-query';
import { useEffect, useState } from 'react';
import { attachmentsApi } from '../../../api/attachments';
import { isApiError } from '../../../api/errors';
import { queryKeys } from '../../../api/keys';
import type { Uuid } from '../../../api/types';
import { previewOf, revoke } from './shared';

/**
 * The content of an attachment as an object URL, asked for when `enabled` and revoked when
 * no longer shown.
 */
export function useBlobUrl(sessionId: Uuid, id: Uuid | null, enabled: boolean) {
  const content = useQuery({
    queryKey: queryKeys.attachment(sessionId, id ?? ''),
    queryFn: ({ signal }) => attachmentsApi.content(sessionId, id!, signal),
    enabled: enabled && id !== null,
    staleTime: Infinity,
    gcTime: 60_000,
    retry: false,
  });
  const [made, setMade] = useState<{ blob: Blob; url: string | null } | null>(null);
  const blob = content.data;
  useEffect(() => {
    if (!blob) return;
    const url = previewOf(blob);
    // An object URL is made and revoked with the effect, so it can only be stored from it.
    // eslint-disable-next-line react-hooks/set-state-in-effect
    setMade({ blob, url });
    return () => revoke(url);
  }, [blob]);
  return {
    url: blob && made?.blob === blob ? made.url : null,
    missing:
      isApiError(content.error) &&
      (content.error.code === 'attachment_file_missing' ||
        content.error.code === 'attachment_removed'),
    failed: content.isError,
  };
}

/** True once the element has been on screen (at once where that cannot be told). */
export function useSeen<T extends Element>() {
  const [node, setNode] = useState<T | null>(null);
  const [seen, setSeen] = useState(() => typeof IntersectionObserver === 'undefined');
  useEffect(() => {
    if (seen || !node) return;
    const observer = new IntersectionObserver((entries) => {
      if (entries.some((entry) => entry.isIntersecting)) setSeen(true);
    });
    observer.observe(node);
    return () => observer.disconnect();
  }, [seen, node]);
  return [setNode, seen] as const;
}
