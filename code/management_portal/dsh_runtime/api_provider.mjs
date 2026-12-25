// Portal supplies the connection; DSH owns the Messages transport and catalog.
import * as credentials from '@deepseek-ai/dsh-credentials';
import * as llm from '@deepseek-ai/dsh-llm';
import {registerDeepSeekProvider, resolveAdapterOptions, catalogModelInfo} from '@deepseek-ai/dsh-llm-deepseek';

export const name = 'portal-api';
export const inject = ['llm'];
// DSH 0.3 moved key validation out of the LLM package.
const normalizeApiKey = credentials.normalizeApiKey ?? llm.normalizeApiKey;
function key() {
  const checked = normalizeApiKey(process.env.DEEPSEEK_API_KEY ?? '');
  if (!checked.ok) throw new Error('Invalid DEEPSEEK_API_KEY for portal-api');
  return checked.value;
}

export function apply(ctx, config) {
  const connection = resolveAdapterOptions(config);
  registerDeepSeekProvider(ctx, 'deepseek-official', {
    options: () => connection,
    providerName: 'Portal Model API',
    resolveAuth: async () => ({headers: {
      ...JSON.parse(process.env.PORTAL_DSH_API_HEADERS || '{}'),
      ...(config.auth === 'bearer' ? {Authorization: `Bearer ${key()}`} : {'x-api-key': key()}),
    }}),
    discoverModels: async provider => {
      key();
      return connection.models.map(model => catalogModelInfo(provider, model));
    },
  });
}
