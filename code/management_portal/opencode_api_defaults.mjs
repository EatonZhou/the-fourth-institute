// Loaded only for registered model APIs. OpenCode infers sampling and reasoning
// controls from model names, even for gateways that do not accept those controls.
export const PortalApiDefaults = async () => ({
  "chat.params": async ({ model, message }, params) => {
    if (!model.providerID.startsWith("portal-")) return
    delete params.maxOutputTokens
    delete params.temperature
    delete params.topP
    delete params.topK

    const variant = model.variants?.[message.model?.variant] ?? {}
    for (const key of ["reasoningEffort", "reasoningSummary", "textVerbosity", "thinking", "thinkingConfig"]) {
      if (!Object.hasOwn(model.options ?? {}, key) && !Object.hasOwn(variant, key)) {
        delete params.options[key]
      }
    }
  },
})
