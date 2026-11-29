/** Activate the selected control bridge after the launcher settles the profile plugins. */
import * as bridge from './bridge.mjs';

export const name = 'portal-ready-control';

export function apply(ctx, config) {
  const ready = ctx.get('appReady');
  if (typeof ready?.onReady !== 'function') {
    throw new Error('portal-ready-control requires the DSH launcher to provide appReady.onReady');
  }
  ctx.on('dispose', ready.onReady(() => ctx.plugin(bridge, config)));
}
