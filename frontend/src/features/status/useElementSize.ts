import { useLayoutEffect, useState, type RefObject } from 'react';

export interface Size {
  width: number;
  height: number;
}

/** Height of the console's bottom strip, assumed only until the element can be measured. */
const STRIP = 48;

const fallback = (): Size => ({ width: window.innerWidth, height: window.innerHeight - STRIP });

/** The measured size of an element, kept current with ResizeObserver and window resizes. */
export function useElementSize(ref: RefObject<HTMLElement | null>): Size {
  const [size, setSize] = useState<Size>(fallback);
  useLayoutEffect(() => {
    const measure = () => {
      const rect = ref.current?.getBoundingClientRect();
      const next =
        rect && rect.width > 0 && rect.height > 0
          ? { width: Math.floor(rect.width), height: Math.floor(rect.height) }
          : fallback();
      setSize((old) => (old.width === next.width && old.height === next.height ? old : next));
    };
    measure();
    window.addEventListener('resize', measure);
    const observer = typeof ResizeObserver === 'undefined' ? null : new ResizeObserver(measure);
    if (observer && ref.current) observer.observe(ref.current);
    return () => {
      window.removeEventListener('resize', measure);
      observer?.disconnect();
    };
  }, [ref]);
  return size;
}
