import { createContext, useContext } from 'react';
import type { Uuid } from '../../../api/types';

/** Opens the Nik tab of the session on one call; null where there is no such panel. */
const NikFocus = createContext<((callId: Uuid) => void) | null>(null);

export const NikFocusProvider = NikFocus.Provider;
export const useNikFocus = () => useContext(NikFocus);
