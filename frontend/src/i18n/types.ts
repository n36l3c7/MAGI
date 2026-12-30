/** The same keys as `T`, each leaf any string: what a translation of `T` must provide. */
export type Translation<T> = {
  [K in keyof T]: T[K] extends string ? string : Translation<T[K]>;
};
