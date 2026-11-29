
// Stable IDs belong to the current map. Source byte integrity is checked by
// each reader; prose edits do not invalidate otherwise unchanged identities.
export function matchesCurrentModuleMap(binding, { ref, modelVersion = 1 }) {
  return !!binding && binding.ref === ref
    && (binding.model_version ?? 1) === modelVersion;
}
