async function paperOperations(page, handlers) {
  await page.route('**/api/tools/execute', async route => {
    const call = route.request().postDataJSON();
    if (call.tool !== 'builtin:paper') return route.fallback();
    const response = await handlers[call.operation]?.(call.arguments.input || {});
    if (response?.error) return route.fulfill({status:503,json:{status:'failed',error:{message:response.error}}});
    return route.fulfill({json:{status:'committed',result:{value:response || {}}}});
  });
}

module.exports = { paperOperations };
