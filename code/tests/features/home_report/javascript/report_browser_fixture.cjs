'use strict';

const {staticPath} = require('../../../support/frontend_fixture_paths.cjs');

module.exports = async function installReport(page) {
  const origin = 'http://report.fixture';
  const moduleUrl = new URL(process.env.REPORT_MODULE || '/static/home_report.js', origin).href;
  await page.route(moduleUrl, route => route.fulfill({
    path: staticPath(new URL(moduleUrl).pathname),
    contentType: 'text/javascript',
    headers: {'access-control-allow-origin': '*'},
  }));
  for (const script of ['portal_state', 'portal_text', 'portal_i18n', 'portal_ui_primitives',
    'portal_api', 'portal_instruction_client']) {
    await page.addScriptTag({path:staticPath(script + '.js')});
  }
  await page.evaluate(async url => {
    window.reportPresenter = await import(url);
    window.reportCalls = [];
    const reads = new Set(['ResolveResource', 'GetReportByOrigin', 'ValidateReportSources', 'GetReportMedia']);
    window.fetch = async (endpoint, options) => {
      const call = JSON.parse(options.body);
      const operation = call.operation || call.instruction;
      if (endpoint === '/api/instructions/execute' && operation === 'ResolveResource'
          || endpoint === '/api/tools/execute' && call.tool === 'builtin:home_report') {
        const entry = {operation, args:call.arguments, write:!reads.has(operation)};
        reportCalls.push(entry);
        const {result, status = 200, error} = await window.answerReportCall(entry);
        const body = status < 400 ? {status:'committed', result} : {status:'failed', error:{message:error}};
        return {ok:status < 400, status, text:async () => JSON.stringify(body)};
      }
      throw new Error('Unexpected report request ' + endpoint + ' ' + operation);
    };
  }, moduleUrl);
};
