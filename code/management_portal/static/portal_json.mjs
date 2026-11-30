// JSON snapshots intentionally preserve JSON serialization semantics, not the
// richer values accepted by structuredClone (Date, Map, cycles, undefined).
// @classic PortalJSON
export default (() => {
  const clone = value => JSON.parse(JSON.stringify(value));
  const cloneOptional = value => value === undefined ? undefined : clone(value);
  return Object.freeze({ clone, cloneOptional });
})();
