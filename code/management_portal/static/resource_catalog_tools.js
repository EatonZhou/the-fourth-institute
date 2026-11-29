(function () {
  "use strict";

  const t = value => window.PortalI18n.t(value);
  const definitionLimit = 256 * 1024;
  const encoder = new TextEncoder();
  const definitionBytes = (description, usage) =>
    encoder.encode(description || "").length + encoder.encode(usage || "").length;
  const estimate = bytes => window.PortalI18n.text`说明和使用方式约 ${(bytes / 1024).toFixed(1)} KiB`;
  const create = (tag, text, className) => {
    const element = document.createElement(tag);
    if (text !== undefined) element.textContent = text;
    if (className) element.className = className;
    return element;
  };
  function button(label, action) {
    const element = create("button", t(label), "portalButton");
    element.type = "button";
    element.addEventListener("click", action);
    return element;
  }
  function field(parent, label, value = "", tag = "input") {
    const wrapper = create("label", t(label), "portalField");
    const input = create(tag);
    input.value = value;
    wrapper.append(input); parent.append(wrapper);
    return input;
  }
  function select(parent, label, values, value) {
    const input = field(parent, label, "", "select");
    input.setAttribute("aria-label", t(label));
    for (const [key, title] of values) {
      const option = create("option", t(title));
      option.value = key;
      input.append(option);
    }
    input.value = value;
    return input;
  }

  function mount({register, modal, form, heading, identity, body, get, reference, write, onSaved, onDeleted, onRetry}) {
    let busy = false, type, typeRequest, current, confirmDelete = false;
    const message = error => String(error?.message || error);
    const status = () => {
      const element = create("p");
      element.setAttribute("role", "status");
      return element;
    };
    const dialog = window.PortalUI.createDialogController({
      modal, escapeClose: true, backdropClose: true,
      requestClose: () => { if (!busy) dialog.close({force: true}); },
    });
    const permits = operation => type?.installed && type?.enabled && type[operation];

    function loadType({refresh = false} = {}) {
      if (typeRequest) return typeRequest;
      if (type && !refresh) return Promise.resolve(type);
      typeRequest = get("GetResourceType", {resource_type: "tool"}).then(result => {
        type = result;
        register.disabled = !permits("registerable");
        return type;
      }).catch(error => {
        type = null;
        register.disabled = true;
        throw error;
      }).finally(() => { typeRequest = null; });
      return typeRequest;
    }
    register.addEventListener("click", () => { if (permits("registerable")) openForm(null); });

    function renderDetail(record) {
      current = record;
      const document = record.document;
      identity(document.title, document.resource_id);
      const summary = create("div", undefined, "toolDetailSummary");
      const identifier = create("div", undefined, "toolDetailIdentity");
      const id = create("code", document.resource_id);
      const copy = button("复制 Tool ID", () => window.PortalUI.copyText(document.resource_id, t("Tool ID")));
      copy.classList.add("is-compact");
      identifier.append(create("span", t("Tool ID"), "toolDetailLabel"), id, copy);
      const actions = create("div", undefined, "toolSettingsActions");
      if (document.tool_key) actions.append(create("span", t("Portal 维护，只读"), "toolDetailBadge"));
      else if (permits("updatable")) {
        const edit = button("编辑", () => openForm(record));
        edit.classList.add("is-primary");
        actions.append(edit);
      }
      const receipt = status();
      let deleteKey;
      if (!document.tool_key && permits("unregisterable")) actions.append(button("删除", async event => {
        if (busy || confirmDelete) return;
        const control = event.currentTarget;
        confirmDelete = true;
        try {
          if (!await window.PortalUI.confirm({
            title: t("删除工具？"), message: document.title, confirmLabel: t("删除"), tone: "danger",
          }) || current !== record || busy) return;
          busy = true; control.disabled = true; receipt.textContent = "";
          try {
            deleteKey ||= window.PortalUIPrimitives.randomUUID();
            await write("UnregisterResource", {resource_id: document.resource_id}, deleteKey);
            onDeleted(document.resource_id);
          } catch (error) {
            if (error.status >= 400 && error.status < 500) deleteKey = "";
            receipt.textContent = message(error);
          } finally { busy = false; control.disabled = false; }
        } finally { confirmDelete = false; }
      }));
      summary.append(identifier, actions);
      if (document.name) {
        const name = create("div", undefined, "toolDetailIdentity");
        name.append(create("span", t("工具名"), "toolDetailLabel"), create("code", document.name));
        summary.append(name);
      }
      body.replaceChildren(summary, receipt,
        detailSection("说明", create("p", document.description || t("未填写"), "toolDetailProse")),
        detailSection("使用方式", create("p", document.usage || t("未填写"), "toolDetailProse")),
        create("small", estimate(definitionBytes(document.description, document.usage)), "toolDetailLabel"));
      const mount = document.mount;
      const transport = mount?.connection?.transport;
      const mounting = create("div", undefined, "toolMountSummary");
      mounting.append(create("span", mount?.type === "builtin" ? "Portal" : mount?.type === "mcp" ? "MCP" : t("未挂载"), "toolDetailBadge"));
      if (mount?.type === "builtin") mounting.append(create("code", mount.name));
      if (transport) {
        mounting.append(create("span", transport.type, "toolDetailBadge"),
          create("code", transport.command || transport.url));
        const connection = mount.connection;
        if (transport.cwd) mounting.append(create("code", transport.cwd));
        if (connection.startup_timeout_seconds != null) {
          mounting.append(create("span", window.PortalI18n.text`启动超时：${connection.startup_timeout_seconds} 秒`));
        }
        if (connection.tool_timeout_seconds != null) {
          mounting.append(create("span", window.PortalI18n.text`调用超时：${connection.tool_timeout_seconds} 秒`));
        }
        const names = Object.keys(transport.env || transport.headers || {});
        if (names.length) {
          mounting.append(create("p", window.PortalI18n.text`凭据引用名称：${names.join("、")}`, "toolDetailLabel"));
        }
      }
      body.append(detailSection("接入方式", mounting));
      if (mount?.type === "builtin" && document.capabilities?.length) {
        const list = create("ul");
        for (const capability of document.capabilities) list.append(create("li", capability));
        body.append(detailSection("能力", list));
      }
    }

    function detailSection(label, ...content) {
      const section = create("section", undefined, "toolDetailSection");
      section.append(create("h3", t(label)), ...content);
      return section;
    }

    function credentialEditor(parent, refs) {
      const controls = create("fieldset");
      const list = create("div");
      controls.append(create("legend", t("凭据引用")), list);
      const entries = new Map(Object.entries(refs || {}));
      function draw() {
        list.replaceChildren();
        for (const [name, {ref}] of entries) {
          const row = create("div");
          row.append(create("code", `${name}: ${ref}`), button("移除", () => { entries.delete(name); draw(); }));
          list.append(row);
        }
      }
      const name = field(controls, "变量或请求头名称");
      const address = field(controls, "凭据资源地址");
      address.autocomplete = "off";
      const receipt = status();
      const pick = button("选择资源引用", async () => {
        if (!name.value.trim() || !address.value.trim()) return;
        const selectedName = name.value.trim();
        const candidate = address.value.trim();
        pick.disabled = true;
        receipt.textContent = "";
        try {
          const result = await reference(candidate);
          const ref = result.address;
          if (!ref || result.capabilities?.download !== true) {
            throw new Error(t("无法读取该资源引用。"));
          }
          entries.set(selectedName, {ref});
          if (name.value.trim() === selectedName) name.value = "";
          if (address.value.trim() === candidate) address.value = "";
          draw();
        } catch (error) { receipt.textContent = message(error); }
        finally { pick.disabled = false; }
      });
      controls.append(pick, receipt);
      parent.append(controls);
      draw();
      return {busy: () => pick.disabled, values: () => Object.fromEntries(entries)};
    }

    function openForm(record) {
      if (busy) return;
      const original = record?.document;
      form.replaceChildren();
      if (original?.tool_key) return;
      if (original) {
        const identity = create("div", undefined, "toolDetailIdentity");
        identity.append(create("span", t("Tool ID"), "toolDetailLabel"), create("code", original.resource_id));
        form.append(identity);
      }
      const connection = original?.mount?.connection;
      const transport = connection?.transport;
      const title = field(form, "名称", original?.title);
      title.required = true;
      const name = field(form, "工具名", original?.name);
      name.maxLength = 20;
      name.pattern = "[A-Za-z0-9_]{1,20}";
      name.autocomplete = "off";
      const description = field(form, "说明", original?.description, "textarea");
      const usage = field(form, "使用方式", original?.usage, "textarea");
      const size = status();
      const updateSize = () => {
        const bytes = definitionBytes(description.value, usage.value);
        size.textContent = bytes > definitionLimit
          ? t("说明和使用方式合计不得超过 256 KiB。") : estimate(bytes);
      };
      description.addEventListener("input", updateSize);
      usage.addEventListener("input", updateSize);
      form.append(size);
      updateSize();
      const kind = select(form, "接入方式", [["", "仅说明"], ["mcp", "MCP"]], connection ? "mcp" : "");
      const connectionFields = create("fieldset", undefined, "toolEditorConnection");
      const protocol = select(connectionFields, "传输类型", [["stdio", "stdio"], ["streamable_http", "streamable_http"]], transport?.type || "stdio");
      const startup = field(connectionFields, "启动超时（秒，可选）", connection?.startup_timeout_seconds);
      const timeout = field(connectionFields, "调用超时（秒，可选）", connection?.tool_timeout_seconds);
      for (const input of [startup, timeout]) {
        input.type = "number";
        input.min = "0";
        input.step = "any";
      }
      const stdio = create("fieldset");
      const command = field(stdio, "启动命令", transport?.command);
      const args = field(stdio, "参数（每行一项）", transport?.args?.join("\n"), "textarea");
      const cwd = field(stdio, "工作目录（可选）", transport?.cwd);
      const env = credentialEditor(stdio, transport?.env);
      const http = create("fieldset");
      const url = field(http, "服务器 URL", transport?.url);
      const headers = credentialEditor(http, transport?.headers);
      connectionFields.append(stdio, http);
      form.append(connectionFields);
      function update() {
        connectionFields.hidden = kind.value !== "mcp";
        name.required = !connectionFields.hidden || Boolean(original?.name);
        connectionFields.disabled = connectionFields.hidden;
        stdio.hidden = protocol.value !== "stdio"; stdio.disabled = stdio.hidden;
        http.hidden = !stdio.hidden; http.disabled = http.hidden;
        command.required = !connectionFields.hidden && !stdio.hidden;
        url.required = !connectionFields.hidden && !http.hidden;
      }
      kind.addEventListener("change", update);
      protocol.addEventListener("change", update);
      update();
      const receipt = status();
      const actions = create("div", undefined, "toolSettingsActions");
      const cancel = button("取消", () => dialog.close({force: true}));
      const submit = create("button", t("保存"), "portalButton is-primary");
      submit.type = "submit";
      actions.append(cancel, submit);
      form.append(receipt, actions);
      heading.textContent = t(original ? "编辑工具" : "登记工具");
      const lines = value => value ? value.split("\n") : [];
      function readMount() {
        if (kind.value !== "mcp") return null;
        const stdioSelected = protocol.value === "stdio";
        return {type: "mcp", connection: {
          ...(startup.value ? {startup_timeout_seconds: startup.valueAsNumber} : {}),
          ...(timeout.value ? {tool_timeout_seconds: timeout.valueAsNumber} : {}),
          transport: stdioSelected
            ? {type: "stdio", command: command.value.trim(), args: lines(args.value),
              ...(cwd.value.trim() ? {cwd: cwd.value.trim()} : {}), env: env.values()}
            : {type: "streamable_http", url: url.value.trim(), headers: headers.values()},
        }};
      }
      const initialMount = JSON.stringify(readMount());
      // Reuse the key when retrying identical arguments after a transport failure.
      let writeKey = "", lastArguments = "";
      form.onsubmit = async event => {
        event.preventDefault();
        if (busy || (!connectionFields.hidden && (stdio.hidden ? headers : env).busy())) return;
        receipt.textContent = "";
        try {
          const fields = {title: title.value.trim(), description: description.value, usage: usage.value};
          if (!fields.title) throw new Error(t("请输入工具名称。"));
          if (definitionBytes(fields.description, fields.usage) > definitionLimit) {
            throw new Error(t("说明和使用方式合计不得超过 256 KiB。"));
          }
          if (name.value) fields.name = name.value;
          const mount = readMount();
          if (mount && [startup, timeout].some(input => input.value && !(input.valueAsNumber > 0))) {
            throw new Error(t("超时必须大于 0。"));
          }
          if (original ? JSON.stringify(mount) !== initialMount : mount) fields.mount = mount;
          const arguments_ = original ? {
            resource_id: original.resource_id,
            changes: {...Object.fromEntries(Object.entries(fields).filter(([key, value]) => JSON.stringify(value) !== JSON.stringify(original[key]))), expected_version: String(original.version)},
          } : {resource_type: "tool", fields};
          if (original && Object.keys(arguments_.changes).length === 1) { dialog.close({force: true}); return; }
          const encoded = JSON.stringify(arguments_);
          if (encoded !== lastArguments) writeKey = window.PortalUIPrimitives.randomUUID();
          lastArguments = encoded;
          busy = true; submit.disabled = true; cancel.disabled = true;
          const saved = await write(original ? "UpdateResource" : "RegisterResource", arguments_, writeKey);
          const id = original?.resource_id || saved.resource_id;
          dialog.close({force: true});
          onSaved(id, !!original);
        } catch (error) {
          if (error.status >= 400 && error.status < 500) lastArguments = "";
          receipt.textContent = message(error);
        } finally { busy = false; submit.disabled = false; cancel.disabled = false; }
      };
      dialog.open();
      title.focus();
    }

    return {
      loadType,
      loading(record) {
        current = null;
        identity(record.title, record.resource_id);
        body.replaceChildren(create("p", t("正在加载工具…")));
      },
      renderDetail,
      error(error, id) {
        body.replaceChildren(create("p", message(error)), button("重试", () => onRetry(id)));
      },
      close() { current = null; },
    };
  }

  window.PortalCatalogTools = Object.freeze({mount});
})();
