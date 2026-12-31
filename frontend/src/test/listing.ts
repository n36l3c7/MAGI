/** A list the way the API answers it when it is not paged. */
export const listing = <T>(items: T) => ({
  items,
  total: (items as unknown as unknown[]).length,
});
