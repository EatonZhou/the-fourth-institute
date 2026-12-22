'use strict';
const {fixtureScript} = require('../../support/native_fixture_modules.cjs');
const { fixturePath, staticPath: fixtureStaticPath } = require("../../support/frontend_fixture_paths.cjs");

const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { JSDOM } = require('jsdom');
const dom = new JSDOM('<div id="preview"></div>', { url: 'https://portal.test/', runScripts: 'outside-only' });
const w = dom.window;
const template = (parts, ...args) => parts.reduce((s, part, i) => s + part + (args[i] ?? ''), '');
w.PortalI18n = { t: text => text, html: template, text: template };
w.PortalUIPrimitives = { escapeHtml: value => String(value).replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('"', '&quot;') };
const renderers = [];
w.PortalPreview = {
  registerPresentation: () => {},
  registerRenderer: renderer => { renderers.push(renderer); return () => {}; },
  mountZoom: () => ({ setEnabled() {}, dispose() {} }),
};
let pdfOptions;
w.PortalPdfPreview = { render: options => { pdfOptions = options; return { promise: Promise.resolve({}), cancel() {} }; } };
for (const name of ['portal_preview_contract.js', 'portal_preview_renderers.js']) {
  w.eval(fixtureScript(fixtureStaticPath(name)));
}
const contract = w.PortalPreviewContract;
const slides = fixturePath('slides.PPTX');
const rawSlides = '/api/agent-workbench/link-file-raw?path=' + encodeURIComponent(slides);
const cases = [
  { kind: 'binary', filename: '合同.DOCX', raw_url: '/api/uploads/upload_word' },
  { kind: 'binary', path: 'notes/report.doc', raw_url: '/api/articles/article_0123456789ab/raw?path=notes%2Freport.doc' },
  { kind: 'binary', mime_type: 'application/msword', raw_url: '/api/uploads/upload_legacy_word' },
  { content_type: 'application/vnd.openxmlformats-officedocument.wordprocessingml.document', raw_url: '/api/uploads/upload_word' },
  { kind: 'binary', path: slides, raw_url: rawSlides, download_url: rawSlides + '&download=1' },
  { kind: 'office', path: 'workspace_0123456789ab/file/slides.ppt', raw_url: '/api/resources/content?address=workspace_0123456789ab%2Ffile%2Fslides.ppt' },
  { kind: 'binary', filename: '幻灯片.pptx', raw_url: '/api/uploads/upload_0123456789abcdef01234567' },
  { content_type: 'application/vnd.ms-powerpoint', raw_url: '/api/resources/content?address=upload_0123456789ab' },
  { name: '幻灯片.PPTX', path: 'notes/幻灯片.PPTX', binary: true,
    raw_url: '/api/articles/article_0123456789ab/raw?path=notes%2F%E5%B9%BB%E7%81%AF%E7%89%87.PPTX',
    download_url: '/api/articles/article_0123456789ab/raw?path=notes%2F%E5%B9%BB%E7%81%AF%E7%89%87.PPTX&download=1' },
  { path: 'notes/slides.ppt', raw_url: '/api/articles/article_0123456789ab/raw?path=notes%2Fslides.ppt&download=1' },
];
for (const input of cases) {
  // Raw routes, even known Portal routes, never imply a conversion capability.
  assert.equal(contract.normalizeDocument(input).previewUrl, '');
  const doc = contract.normalizeDocument({ ...input, preview_url: '/converter/slides.pdf?version=7' });
  assert.equal(doc.contentKind, 'office');
  assert.equal(doc.previewUrl, '/converter/slides.pdf?version=7');
  assert.equal(doc.rawUrl, input.raw_url);
  assert.equal(doc.downloadUrl, input.download_url || '');
  assert.equal(contract.isTextDocument(doc), false);
  const renderer = renderers.find(item => item.accepts(doc) && item.id === 'pdf');
  assert.ok(renderer);
  renderer.render(w.document.getElementById('preview'), doc, {});
  assert.equal(pdfOptions.url, doc.previewUrl);
  assert.equal(pdfOptions.loadingMessage, '正在加载文档预览…');
  assert.match(pdfOptions.errorMessage, /下载/);
  assert.match(pdfOptions.timeoutMessage, /转换超时/);
}
for (const input of [
  { path: '/slides.docx', raw_url: '/api/resources/content?address=doc' },
  { path: '/slides.pptx', raw_url: 'https://external.test/api/resources/content?address=ppt' },
  { path: '/slides.pptx', raw_url: '/unsupported-endpoint' },
  { path: '/slides.pptx', raw_url: 'http://[' },
  { path: '/slides.pptx', raw_url: 'https://external.test/api/articles/article_0123456789ab/raw?path=slides.pptx' },
  { path: '/slides.pptx', raw_url: '/api/articles/article_0123456789ab/file?path=slides.pptx' },
  { path: '/slides.pptx', raw_url: '/api/articles/invalid/raw?path=slides.pptx' },
]) assert.equal(contract.normalizeDocument(input).previewUrl, '');
assert.equal(contract.normalizeDocument({ kind: 'pdf', raw_url: '/slides.pdf' }).contentKind, 'pdf');
assert.equal(contract.normalizeDocument({ path: 'slides.pptx', previewUrl: '  /declared-preview.pdf  ' }).previewUrl, '/declared-preview.pdf');
// Conversion failures stay in Preview and do not load the error URL in an iframe.
w.eval(fs.readFileSync(path.resolve(__dirname, '../../../management_portal/static/portal_pdf_preview.js'), 'utf8').replace('if (window.PortalPdfPreview) return;', ''));
(async () => {
  const root = w.document.getElementById('preview');
  const viewer = w.PortalPdfPreview.render({ root, url: '/failed.pptx?preview=pdf', errorMessage: 'Download original',
    ensurePdfJs: () => Promise.reject(new Error('conversion failed')) });
  await viewer.promise;
  assert.equal(root.dataset.pdfStatus, 'error');
  assert.equal(root.querySelector('iframe'), null);
  assert.equal(root.querySelector('[role="alert"]').textContent, 'Download original');
  viewer.cancel();
  const timeout = w.PortalPdfPreview.render({ root, url: '/slow.pptx?preview=pdf',
    errorMessage: 'Download original', timeoutMessage: 'Conversion timed out',
    ensurePdfJs: () => Promise.reject(Object.assign(new Error('request failed'), {status: 504})) });
  await timeout.promise;
  assert.equal(root.querySelector('[role="alert"]').textContent, 'Conversion timed out');
  timeout.cancel();
  dom.window.close();
  console.log('Presentation contract, renderer selection and failure UI passed');
})().catch(error => { console.error(error); process.exitCode = 1; });
