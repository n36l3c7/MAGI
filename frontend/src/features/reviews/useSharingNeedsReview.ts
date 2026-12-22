import { useMe } from '../../api/auth';
import { PERMISSIONS } from '../../api/types';

/** Whether this user shares only through a review. Who decides reviews shares directly. */
export function useSharingNeedsReview(): boolean {
  const me = useMe();
  return (
    me?.sharing_review_required === true && !me.permissions.includes(PERMISSIONS.documentsReview)
  );
}
