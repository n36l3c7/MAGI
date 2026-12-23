import {
  createContext,
  useCallback,
  useContext,
  useId,
  useMemo,
  useState,
  type ComponentProps,
  type ReactNode,
} from 'react';
import { Link, useLocation, useResolvedPath } from 'react-router-dom';
import { createPortal } from 'react-dom';
import styles from './Sidebar.module.css';

interface SlotContextValue {
  node: HTMLElement | null;
  setNode: (node: HTMLElement | null) => void;
}

const SidebarSlotContext = createContext<SlotContextValue | null>(null);

/** Owns the place in the sidebar where pages put their contextual list. Mounted by AppShell. */
export function SidebarSlotProvider({ children }: { children: ReactNode }) {
  const [node, setNodeState] = useState<HTMLElement | null>(null);
  const setNode = useCallback((next: HTMLElement | null) => setNodeState(next), []);
  const value = useMemo(() => ({ node, setNode }), [node, setNode]);
  return <SidebarSlotContext.Provider value={value}>{children}</SidebarSlotContext.Provider>;
}

/** Ref callback for the element of the sidebar that receives the slot content. */
export function useSidebarSlotTarget(): (node: HTMLElement | null) => void {
  return useContext(SidebarSlotContext)?.setNode ?? (() => undefined);
}

interface SidebarSlotProps {
  /** Heading of the list, for example "Sessioni recenti" or "Collezioni". */
  label: string;
  /** The list itself: links with the `slotLink` look are plain `<a>`/`<Link>` in a `<ul>`. */
  children: ReactNode;
  /** Keeps its place without showing: a section that appears later stays in order. */
  hidden?: boolean;
}

/**
 * Renders its children in the sidebar, under the navigation, with a small caps label. A page
 * mounts it while it is on screen; leaving the page removes the list. Outside the shell
 * (unit tests of a page) it renders nothing.
 *
 *   <SidebarSlot label="Sessioni recenti"><ul>{recent.map(...)}</ul></SidebarSlot>
 */
export function SidebarSlot({ label, children, hidden }: SidebarSlotProps) {
  const slot = useContext(SidebarSlotContext);
  const headingId = useId();
  if (!slot?.node) return null;
  return createPortal(
    <section aria-labelledby={headingId} className={styles.slotSection} hidden={hidden}>
      <h2 id={headingId} className={styles.label}>
        {label}
      </h2>
      {children}
    </section>,
    slot.node,
  );
}

/** A list for the slot: `<SidebarSlotList><li><SidebarSlotLink to=…>…</SidebarSlotLink></li></SidebarSlotList>`. */
export function SidebarSlotList({ children }: { children: ReactNode }) {
  return <ul className={styles.slotList}>{children}</ul>;
}

/**
 * A row of the slot list: one line, ellipsis. It is the current page when the path matches
 * and the query string says so too: a link with parameters needs all of them in the address,
 * a link without any needs an address without a query (unless `anyQuery`).
 */
export function SidebarSlotLink({
  to,
  children,
  end = true,
  anyQuery = false,
  ...rest
}: {
  to: string;
  children: ReactNode;
  /** False: also the current page on the paths below `to`. */
  end?: boolean;
  /** True: whatever the query string, for a link that stands for the whole page. */
  anyQuery?: boolean;
} & Omit<ComponentProps<typeof Link>, 'to' | 'children' | 'className'>) {
  const location = useLocation();
  const path = useResolvedPath(to);
  const wanted = [...new URLSearchParams(path.search)];
  const current = new URLSearchParams(location.search);
  const samePath =
    location.pathname === path.pathname ||
    (!end && location.pathname.startsWith(`${path.pathname}/`));
  const sameQuery =
    wanted.length > 0
      ? wanted.every(([key, value]) => current.get(key) === value)
      : anyQuery || current.size === 0;
  return (
    <Link
      to={to}
      className={styles.slotLink}
      aria-current={samePath && sameQuery ? 'page' : undefined}
      {...rest}
    >
      {children}
    </Link>
  );
}
