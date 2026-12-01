import { default as PortalLineageProgram } from "/static/lineage_program.mjs";
import { default as PortalCodeEditor } from "/static/portal_code_editor.mjs";
export const LineageTemplatesEditorDraft = (() => {
  // The draft of the template editor: the code editor for JSON and script
  // bodies, reading the dialog's fields back into the draft, and checking
  // the draft with a preview shortly after each change.

  const DEPENDENCIES = Object.freeze([
    'behaviorHtml', 'bodyPage', 'clone', 'draft', 'editorState', 'parametersPage', 'readField', 'request', 'status',
    't', 'templatePayload', 'view',
  ]);
  // Fields of mount's config, which a caller may leave out.
  const OPTIONAL = Object.freeze(['request']);

  function createEditorDraft(dependencies) {
    const missing = DEPENDENCIES.filter(name => !OPTIONAL.includes(name) && dependencies?.[name] === undefined);
    if (missing.length) throw new Error(`LineageTemplatesEditorDraft is missing: ${missing.join(', ')}`);
    const {
      behaviorHtml, bodyPage, clone, draft, editorState, parametersPage, readField, request, status, t,
      templatePayload, view,
    } = dependencies;

    let codeText = '';
    let codeActive = false;
    const inputs = () => [...view.root.querySelectorAll('[data-meta],[data-body-field],[data-row-field],[data-parameter-field]')];
    const inputKey = input => JSON.stringify([input.dataset.meta,input.dataset.bodyField,input.dataset.rowField,input.dataset.parameterField,
      input.closest('[data-structure-list]')?.dataset.structureList,input.closest('[data-structure-row]')?.dataset.structureRow,input.closest('[data-parameter-row]')?.dataset.parameterRow]);
    function restoreInputs(values) {
      const byKey = new Map(inputs().map(input=>[inputKey(input),input]));
      for(const value of values || []) {const input=byKey.get(value.key);if(input){input.value=value.value;if(input.type==='checkbox')input.checked=value.checked;}}
    }
    const initialRowFields = new WeakMap(['roles', 'components', 'wires', 'match'].flatMap(list =>
      (draft.body[list] || []).map(row => [row, new Set(Object.keys(row))])));

    const disposeCode = () => { editorState.codeGeneration += 1; editorState.codeEditor?.destroy(); editorState.codeEditor = null; codeActive = false; };

    async function mountCode(root, value, language) {
      disposeCode(); codeActive = true; codeText = value;
      const generation = editorState.codeGeneration;
      try {
        const instance = await PortalCodeEditor.mount({ root, value, language, ariaLabel: language === 'json' ? t('结构 JSON') : t('Effect 脚本'),
          onChange: value => { codeText = value; schedulePreview(); } });
        if (generation !== editorState.codeGeneration || !root.isConnected) instance.destroy();
        else editorState.codeEditor = instance;
      } catch (error) { view.error(error); }
    }

    function readDraft() {
      view.root.querySelectorAll('[data-meta]').forEach(input => { draft[input.dataset.meta] = input.value; });
      if (editorState.invalidElement) throw new Error(t('请修正检查器中的 JSON'));
      if (editorState.invalidTemplateMenu) throw new Error(t('请修正模板 Resident 配置中的 JSON'));
      if (!view.workshop) draft.targets = [...view.root.querySelectorAll('[data-target]:checked')].map(input => input.dataset.target);
      if (editorState.roleSettings) draft.body.resident_settings = clone(editorState.roleSettings);
      if (codeActive) {
        if (draft.kind === 'structure') {
          const value = JSON.parse(codeText);
          if (!value || typeof value !== 'object' || Array.isArray(value)) throw new Error(t('结构 JSON 必须是对象'));
          PortalLineageProgram.validateComponentKinds(value);
          draft.body = value;
        }
      }
      bodyPage.querySelectorAll('[data-body-field]').forEach(input => {
        draft.body[input.dataset.bodyField] = readField(input, input.dataset.fieldType || 'text');
      });
      if(draft.body.organization){
        for(const input of parametersPage.querySelectorAll('[data-own-duty]')){
          const key=input.dataset.ownDuty;
          if(key==='description')draft.body.duty.description=input.value;
          if(key==='prompt')draft.body.organization.prompt=input.value;
          if(key==='guide' && (input.value || draft.body.duty.memory)){
            draft.body.duty.memory={level:'on_demand',prompt:input.value};
          }
        }
      }
      bodyPage.querySelectorAll('[data-row-field]').forEach(input => {
        const row = input.closest('[data-structure-row]');
        const list = row.closest('[data-structure-list]').dataset.structureList;
        const value = readField(input, input.dataset.fieldType || 'text');
        const item = draft.body[list][Number(row.dataset.structureRow)];
        if (!initialRowFields.has(item)) initialRowFields.set(item, new Set(Object.keys(item)));
        // Inspecting an omitted optional field, or undoing its edit, keeps it
        // omitted rather than adding an empty value to the authored content.
        if (value === undefined || (Object.hasOwn(input.dataset,'rowInitial') && input.value === input.dataset.rowInitial)
          || (value === '' && !initialRowFields.get(item).has(input.dataset.rowField))) delete item[input.dataset.rowField];
        else item[input.dataset.rowField] = value;
      });
      if (draft.kind === 'structure') for (const role of draft.body.roles || []) {
        if (role.from !== 'fork' || role.fork_mode !== 'recent') delete role.recent_rounds;
      }
      parametersPage.querySelectorAll('[data-parameter-row]').forEach(row => {
        const parameter = draft.parameters[Number(row.dataset.parameterRow)];
        row.querySelectorAll('[data-parameter-field]').forEach(input => {
          const key = input.dataset.parameterField;
          if (key === 'required') parameter.required = input.checked;
          else if (key === 'options') parameter.options = input.value.split('\n').map(item => item.trim()).filter(Boolean);
          else if (key !== 'default') parameter[key] = input.value;
        });
        const value = row.querySelector('[data-parameter-field="default"]').value;
        if (parameter.type === 'boolean') parameter.default = value === 'true';
        else if (['integer', 'number', 'duration'].includes(parameter.type)) {
          if (value.trim()) { parameter.default = Number(value); if (!Number.isFinite(parameter.default)) throw new Error(t('请输入有效数值')); }
          else delete parameter.default;
        } else parameter.default = value;
      });
      return view.workshop ? view.draftCodec.payload(draft) : templatePayload(draft);
    }
    function snapshot() {
      try { return {content:clone(readDraft())}; }
      catch (_) {
        return {content:clone(view.draftCodec.payload(draft)),invalidCode:codeActive ? codeText : undefined,
          ...(editorState.invalidElement ? {invalidElement:clone(editorState.invalidElement)} : {}),
          ...(editorState.invalidTemplateMenu ? {invalidTemplateMenu:clone(editorState.invalidTemplateMenu)} : {}),
          invalidMode:editorState.structureMode,invalidSelection:editorState.graph?.selected(),
          invalidInputs:inputs().map(input=>({key:inputKey(input),value:input.value,checked:input.checked}))};
      }
    }

    async function preview() {
      const serial = ++editorState.revision;
      try {
        const payload = readDraft();
        const result = await request(draft.template_id ? 'GetTemplateUpdatePreview' : 'GetTemplateCreatePreview',
          { ...(draft.template_id ? { template_id: draft.template_id } : {}), template: payload });
        if (serial !== editorState.revision || !view.root.isConnected) return;
        draft.application_parameters = result.template.application_parameters;
        editorState.refreshRecipeGraph?.(result.template.editor?.graph);
        view.root.querySelector('[data-template-behavior]').innerHTML = behaviorHtml(result.template.behavior, Object.fromEntries(draft.parameters.map(p=>[p.name,p.default ?? `〈${p.description || p.name}〉`])), result.template.kind);
        status.textContent = t('预览已更新'); status.dataset.state = 'valid';
      } catch (error) {
        if (serial !== editorState.revision || !view.root.isConnected) return;
        status.textContent = String(error.message || error); status.dataset.state = 'error';
      }
    }

    function schedulePreview(event) {
      const control = event?.target || document.activeElement;
      const row = control?.closest?.('[data-row-key],[data-parameter-row]');
      view.onChange?.(control?.dataset?.templateHistoryKey || (control?.matches?.('input,textarea') ? `${row?.dataset.rowKey || row?.dataset.parameterRow || ''}:${control.dataset.meta || control.dataset.rowField || control.dataset.parameterField || control.dataset.bodyField || control.getAttribute('aria-label') || 'text'}` : codeActive ? 'code' : ''));
      editorState.revision += 1; clearTimeout(editorState.timer);
      status.textContent = t('正在校验…'); status.dataset.state = 'pending';
      editorState.timer = setTimeout(preview, 320);
    }

    return {
      disposeCode, mountCode, readDraft, schedulePreview, snapshot, restoreInputs,
    };
  }

  return Object.freeze({ createEditorDraft, dependencies: DEPENDENCIES });
})();
