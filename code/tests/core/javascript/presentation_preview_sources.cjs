'use strict';
const {fixtureScript} = require('../../support/native_fixture_modules.cjs');
const { fixturePath, staticPath: fixtureStaticPath } = require("../../support/frontend_fixture_paths.cjs");

// Exercise the real source boundaries. Only authorized I/O answers are fixtures.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { JSDOM } = require('jsdom');
const dom = new JSDOM('', { url: 'https://portal.test/', runScripts: 'outside-only' });
const w = dom.window;
const load = name => w.eval(fixtureScript(fixtureStaticPath(name + '.js')));
w.PortalI18n = { t: String };
load('portal_ui_primitives');
w.PortalCompatibility = { schemaMatches: (value, expected) => value === expected };
w.PortalResourceRoutes = { schema: 'tfi.resource-portal-routes.v1', text_resource_types: [],
  navigation_resource_types: [], identity_parameters: [], routes: [] };
load('portal_preview_contract');
load('portal_resource_chips');
load('portal_file_links');
w.eval(fixtureScript(fixtureStaticPath('portal_resident_service.mjs')));
load('portal_agent_preview_source');
load('markdown');

(async () => {
  const address = 'workspace_0123456789ab/file/slides.pptx';
  const resource = await w.PortalResourceChips.loadPreview(address, { reference: {
    resource_id: 'workspace_0123456789ab', filename: 'slides.pptx', content_kind: 'binary',
  } });
  const resourceUrl = new URL(resource.preview_url, w.location);
  assert.equal(resourceUrl.pathname, '/api/resources/content');
  assert.equal(resourceUrl.searchParams.get('address'), address);
  assert.equal(resourceUrl.searchParams.get('preview'), 'pdf');
  assert.equal(new URL(resource.download_url, w.location).searchParams.get('download'), '1');
  assert.equal(new URL(resource.raw_url, w.location).searchParams.has('preview'), false);
  for (const name of ['draft.docx', '合同.DOC']) {
    const word = await w.PortalResourceChips.loadPreview('workspace_0123456789ab/file/' + name, {
      reference: { filename: name, content_kind: 'binary' },
    });
    assert.equal(new URL(word.preview_url, w.location).searchParams.get('preview'), 'pdf');
    assert.equal(new URL(word.raw_url, w.location).searchParams.has('preview'), false);
  }
  const other = await w.PortalResourceChips.loadPreview('workspace_0123456789ab/file/sheet.xlsx', {
    reference: { filename: 'sheet.xlsx', content_kind: 'binary' },
  });
  assert.equal(other.preview_url, '');

  const knowledgeAddress='decision_13725a7900f6';
  w.PortalAPI={raw:async()=>({ok:true,headers:{get:()=> 'text/markdown'},text:async()=> '# Knowledge'})};
  const knowledge=await w.PortalResourceChips.loadPreview(knowledgeAddress,{reference:{resource_id:knowledgeAddress,
    resource_type:'decision',content_kind:'markdown',file_path:fixturePath('projects/example/knowledge_base/README.md')}});
  assert.equal(knowledge.basePath,fixturePath('projects/example/knowledge_base/README.md'));
  w.__PORTAL_SITE__={paths:{projects:fixturePath('projects')}};
  const knowledgeImage=w.MD.render('![design](decision_13725a7900f6/four_layers.png)',{basePath:knowledge.basePath});
  assert.match(knowledgeImage,/link-file-raw\?path=/);
  assert.match(decodeURIComponent(knowledgeImage),/knowledge_base\/decision_13725a7900f6\/four_layers\.png/);

  const metadata = { kind: 'binary', name: '幻灯片.pptx', binary: true,
    content_url: '/api/uploads/upload_0123456789abcdef01234567', preview_url: '/declared/converted.pdf?v=1' };
  w.PortalInstructionClient = { execute: async (name, args) => {
    assert.equal(name, 'ReadResource');
    assert.deepEqual(JSON.parse(JSON.stringify(args.address)), { upload_id: 'upload_0123456789abcdef01234567' });
    return metadata;
  } };
  const upload = await w.PortalFileLinks.load({ upload_id: 'upload_0123456789abcdef01234567' });
  assert.equal(upload.preview_url, metadata.preview_url);
  assert.equal(upload.raw_url, metadata.content_url);
  assert.equal(upload.download_url, metadata.content_url + '?download=1');

  const resident = w.PortalResidentService.createClient({ execute: async (name, args) => {
    assert.equal(name, 'ReadResource');
    assert.equal(args.address, address);
    return { ...metadata, content_url: resource.raw_url };
  } });
  const residentFile = await resident.file({ directoryId: 'workspace_0123456789ab', path: 'slides.pptx' });
  assert.equal(residentFile.preview_url, metadata.preview_url);

  let localPreviewUrl = '/declared/local.pdf?v=1';
  const source = w.PortalAgentPreviewSource.create({
    apiGet: assert.fail, apiPost: assert.fail, residentService: resident,
  });
  // ReadResource reports large videos as binary, with no inline file bytes.
  const directoryId = 'workspace_0123456789ab';
  for (const [path, type, expected] of [
    ['研究站_中文.mp4', 'video/mp4', 'video'],
    ['clips/REVIEW.WEBM', 'application/octet-stream', 'video'],
    ['recording', 'video/mp4', 'video'],
    ['unknown.bin', 'application/octet-stream', 'binary'],
  ]) {
    const contentUrl = '/api/resources/content?address=' + encodeURIComponent(directoryId + '/file/' + path);
    const client = w.PortalResidentService.createClient({execute: async (name, args) => {
      assert.equal(name, 'ReadResource');
      assert.equal(args.preview, true);
      return {name: path.split('/').at(-1), kind: 'binary', content_type: type,
        binary: true, truncated: true, content_url: contentUrl, text: ''};
    }});
    const doc = source.normalize(await client.file({directoryId, path}), {source: 'lineage-workspace'});
    assert.equal(doc.contentKind, expected, path);
    assert.equal(doc.rawUrl, contentUrl);
    assert.equal(doc.downloadUrl, contentUrl + '&download=1');
    assert.equal(doc.capabilities.edit, false);
  }
  const clip = await w.PortalResourceChips.loadPreview(directoryId + '/file/clip.mp4', {
    reference: {filename: 'clip.mp4', content_kind: 'binary'},
  });
  assert.equal(clip.kind, 'video');
  assert.equal(clip.preview_url, '');
  assert.equal(source.normalize({...upload, name: 'clip.mp4', preview_url: ''}).contentKind, 'video');
  assert.equal(source.normalize({kind: 'directory', path: 'clip.mp4'}).contentKind, 'directory');
  const lineageWrites = [];
  w.PortalInstructionClient = {execute: async (name, args, options) => {
    if (name === 'ReadLinkedWorkspaceFile') {
      assert.equal(args.path, '/slides.pptx');
      assert.equal(args.meta_only, false);
      return {path: args.path, kind: 'binary', raw_url: '/local-original.pptx', preview_url: localPreviewUrl};
    }
    assert.equal(name, 'ApplyLineageChanges');
    lineageWrites.push({name, args, options});
    return {revision: 8};
  }};
  const dutyMemory={source:'lineage-duty-memory',kind:'markdown',editable:true,lineage_id:'lineage_0123456789ab',
    function_block_id:'fbi_0123456789ab',revision:7,content:'before'};
  assert.equal(source.canEdit(dutyMemory),true);
  await source.save(dutyMemory,'after');
  assert.equal(lineageWrites[0].name,'ApplyLineageChanges');
  assert.equal(lineageWrites[0].args.duty_changes.prompt,'after');
  assert.equal(lineageWrites[0].options.expectedVersion,7);
  const wireTask={source:'lineage-wire-task',kind:'markdown',editable:true,lineage_id:'lineage_0123456789ab',
    wire_id:'wire_0123456789ab',revision:7,content:'old',base_config:{invoke_profiles:{agent:{arguments:{prompt:{value:'old'}}}}},
    prompt_location:'config.invoke_profiles.agent.arguments.prompt'};
  await source.save(wireTask,'new');
  assert.equal(lineageWrites[1].args.operations[0].changes.config.invoke_profiles.agent.arguments.prompt.value,'new');
  assert.equal(lineageWrites[1].options.expectedVersion,7);
  let local = await source.reload({ source: 'workspace_link', path: '/slides.pptx' });
  assert.equal(local.previewUrl, localPreviewUrl);
  assert.equal(local.rawUrl, '/local-original.pptx');
  localPreviewUrl = '/declared/local.pdf?v=2';
  local = await source.reload(local);
  assert.equal(local.previewUrl, localPreviewUrl, 'refresh uses the current source descriptor, not the previous normalized field');
  localPreviewUrl = '';
  local = await source.reload(local);
  assert.equal(local.previewUrl, '', 'withdrawn conversion capability must clear the previous URL');
  assert.equal(source.normalize(residentFile).previewUrl, metadata.preview_url);
  assert.equal(source.normalize(upload).previewUrl, metadata.preview_url);
  console.log('Resource, upload, Resident file and workspace link adapters supply explicit preview URLs; refresh and original download passed');
})().catch(error => { console.error(error); process.exitCode = 1; }).finally(() => dom.window.close());
