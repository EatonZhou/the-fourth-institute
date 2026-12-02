// Local pixel coordinates shared by the SVG, interactive pins and edge anchors.
export function gateGeometry(node) {
  const settings = node.control_settings || {};
  const inputs = settings.input_count ?? (["filter", "reducer"].includes(node.control_kind) ? 2 : 1);
  const outputs = settings.branches?.length || (["selector", "loop"].includes(node.control_kind) ? 2 : 1);
  const height = Math.max(52, (Math.max(inputs, outputs) - 1) * 16 + 22);
  const inset = n => n < Math.max(inputs, outputs) ? 9 : 2;
  const left = inset(inputs), right = inputs === outputs ? 7 : inset(outputs);
  const pins = (count, margin) => Array.from({length:count}, (_, i) =>
    count === 1 ? height / 2 : margin + 6 + i * (height - 2 * margin - 12) / (count - 1));
  return {width:144, height, left, right, inputs:pins(inputs, left), outputs:pins(outputs, right)};
}
