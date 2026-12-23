import { createContext } from 'react';

/** Set on sheets that are printed: code is shown whole, wrapped and without its toolbar. */
export const StaticCodeContext = createContext(false);

/**
 * The answer whose blocks are drawn, so that what the reader opened survives the answer
 * being drawn again (the saved message taking the place of the streaming one).
 */
export interface CodeScope {
  id: string;
  /** The text is still arriving: a block is never closed under the reader. */
  streaming: boolean;
  /** Blocks by `<id>:<offset in the text>`: open or closed. */
  expanded: Map<string, boolean>;
}

export const CodeScopeContext = createContext<CodeScope | null>(null);
