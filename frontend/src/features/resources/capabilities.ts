import { PERMISSIONS } from '../../api/types';
import type { DocumentSummary } from '../../api/types';

type Has = (permission: string) => boolean;

/**
 * What the current user may do with a document. This only decides what to show: the
 * backend checks every action again and its refusals are handled where they happen.
 */
export interface DocumentCapabilities {
  edit: boolean;
  delete: boolean;
  restore: boolean;
  reindex: boolean;
  /** Author with `documents.share_own`. */
  share: boolean;
  /** Author: may make the document personal again (and change visibility at all). */
  changeVisibility: boolean;
  editEntities: boolean;
  /** May expose the document to providers its current list does not include. */
  widenProviders: boolean;
}

export function documentCapabilities(has: Has, doc: DocumentSummary): DocumentCapabilities {
  const shared = doc.visibility === 'shared';
  const sharedEdit = shared && has(PERMISSIONS.documentsEditShared);
  const edit = doc.owned ? has(PERMISSIONS.documentsWriteOwn) || sharedEdit : sharedEdit;
  const trashed = doc.deleted_at !== null;
  return {
    edit: edit && !trashed,
    delete: edit && !trashed,
    restore: trashed && edit,
    reindex: edit && !trashed,
    share: doc.owned && has(PERMISSIONS.documentsShareOwn),
    changeVisibility: doc.owned && !trashed,
    editEntities: has(PERMISSIONS.entitiesEdit) && !trashed,
    widenProviders: doc.owned || has(PERMISSIONS.collectionsManage),
  };
}
