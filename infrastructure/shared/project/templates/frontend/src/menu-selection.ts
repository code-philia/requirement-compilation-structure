export function bindMenuSelection<Entry extends { id: string; label: string }, Target>(
  entries: readonly Entry[],
  resolve: (entry: Entry) => Target | undefined,
) {
  const items = entries.map(entry => ({ key: entry.id, label: entry.label, target: resolve(entry) }));
  const byKey = new Map(items.map(item => [item.key, item]));
  return {
    items,
    select(key: string, open: (target: Target) => void) {
      const target = byKey.get(key)?.target;
      if (target !== undefined) open(target);
    },
    activeKey(matches: (target: Target) => boolean) {
      return items.find(item => item.target !== undefined && matches(item.target))?.key;
    },
  };
}
