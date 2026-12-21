import { createContext } from 'react';

/** True for everything rendered inside a Dialog: keyboard shortcuts use it to know their scope. */
export const InsideDialogContext = createContext(false);
