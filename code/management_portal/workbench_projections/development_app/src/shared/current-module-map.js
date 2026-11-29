// Stable IDs belong to the current map. Source byte integrity is checked by
// each reader; prose edits do not invalidate otherwise unchanged identities.
export function matchesCurrentModuleMap(binding, { ref }) {
  return typeof ref === 'string' && !!ref && binding?.ref === ref;
}
