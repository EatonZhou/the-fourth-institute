(() => {
  "use strict";
  if (window.PortalStructuredPreview) return;
  const t = value => window.PortalI18n.t(value);
  const strings = value => Array.isArray(value) ? value.join("") : String(value ?? "");
  const plain = value => strings(value).replace(/\x1b\[[0-9;]*m/g, "");
  const raster = ["image/png", "image/jpeg", "image/gif", "image/webp"];

  function elements(root) {
    return (tag, cls, value) => {
      const item = root.ownerDocument.createElement(tag);
      if (cls) item.className = cls;
      if (value != null) item.textContent = value;
      return item;
    };
  }

  function notebook(root, {cells, language, limited}, basePath) {
    const node = elements(root);
    const bar = node("div", "structuredBar");
    bar.append(node("strong", "", language || "Jupyter"), node("span", "", t("单元格") + " " + cells.length));
    const toggle = node("button", "", t("折叠代码"));
    toggle.type = "button";
    toggle.onclick = () => {
      const hide = root.classList.toggle("hideNotebookCode");
      toggle.textContent = t(hide ? "展开代码" : "折叠代码");
    };
    bar.append(toggle);
    const body = node("div", "notebookCells");
    root.classList.remove("hideNotebookCode");
    root.replaceChildren(bar, body);
    if (!cells.length) body.append(node("p", "", t("空笔记本")));
    const picture = data => {
      const mime = raster.find(type => data?.[type]);
      if (!mime) return "";
      const base64 = strings(data[mime]).replace(/\s/g, "");
      return /^[a-z0-9+/]+=*$/i.test(base64) ? "data:" + mime + ";base64," + base64 : "";
    };
    const markdown = (content, attachments) => {
      const template = node("template");
      const unregister = attachments && window.MD.registerImagePathResolver("notebook-attachment", path =>
        path.startsWith("attachment:") ? picture(attachments[path.slice(11)]) : "");
      try { template.innerHTML = window.MD.render(content, {basePath}); }
      finally { unregister?.(); }
      for (const img of template.content.querySelectorAll("img")) {
        const src = img.getAttribute("src") || "";
        if (!/^data:image\/(png|jpeg|gif|webp);base64,/i.test(src) && !/^\/api\/(resources\/content|agent-workbench\/link-file-raw)\?/.test(src)) {
          img.replaceWith(img.alt || t("外部图片"));
        }
      }
      const article = node("article", "markdownBody");
      article.append(template.content);
      return article;
    };
    let outputsLeft = 2500;
    for (const [i, cell] of cells.entries()) {
      const section = node("section", "notebookCell");
      const text = strings(cell?.source);
      if (cell?.cell_type === "markdown") {
        section.append(markdown(text, cell.attachments));
      } else if (cell?.cell_type === "code") {
        const input = node("div", "notebookInput");
        input.append(node("span", "notebookPrompt", "[" + (cell.execution_count ?? " ") + "]"), node("pre", "", text));
        section.append(input);
        for (const out of Array.isArray(cell.outputs) ? cell.outputs : []) {
          if (outputsLeft-- <= 0) { limited = true; break; }
          const output = node("div", "notebookOutput");
          const data = out?.data;
          const src = picture(data);
          if (out?.output_type === "error") {
            output.classList.add("isError");
            const trace = Array.isArray(out.traceback) ? out.traceback.join("\n") : "";
            output.append(node("pre", "", plain(trace || [out.ename, out.evalue].filter(Boolean).join(" · "))));
          } else if (src) {
            const img = node("img");
            img.loading = "lazy";
            img.alt = t("单元格输出") + " " + (i + 1);
            img.src = img.dataset.portalPreviewImage = src;
            output.append(img);
          } else if (data?.["text/markdown"]) {
            output.append(markdown(strings(data["text/markdown"])));
          } else if (out?.text != null || data?.["text/plain"] != null) {
            if (out.name === "stderr") output.classList.add("isError");
            output.append(node("pre", "", plain(out.text ?? data["text/plain"])));
          } else {
            output.append(node("span", "notebookSkipped", t("此输出没有可显示的静态内容。")));
          }
          section.append(output);
        }
      } else section.append(node("pre", "", text));
      body.append(section);
    }
    toggle.hidden = !body.querySelector(".notebookInput");
    if (limited) bar.after(node("p", "structuredNotice", t("仅显示部分内容，请下载原文件查看全部。")));
  }

  function patch(root, data) {
    const node = elements(root);
    const bar = node("div", "structuredBar");
    const list = node("div", "patchFiles");
    const select = node("select");
    select.setAttribute("aria-label", t("跳转到文件"));
    const lines = data.patch.split(/\r?\n/, 12001);
    const limited = data.limited || lines.length > 12000;
    if (limited) lines.length = Math.min(lines.length, 12000);
    if (!lines.at(-1)) lines.pop();
    let current, oldLine, newLine, left = 0, right = 0, added = 0, removed = 0;
    const files = [];
    function start(name) {
      const section = node("details", "patchFile");
      section.open = true;
      const title = node("summary");
      const label = node("span", "", name);
      const count = node("small");
      title.append(label, count);
      const rows = node("div", "patchLines");
      section.append(title, rows);
      list.append(section);
      current = { label, count, section, rows, add:0, remove:0, paths:false };
      files.push(current);
      left = right = 0;
    }
    for (const [i, line] of lines.entries()) {
      const git = line.match(/^diff --git (.+) (?:b\/|")(.+)$/);
      const paths = !left && !right && line.startsWith("--- ") && lines[i+1]?.startsWith("+++ ");
      if (git) start(git[2]);
      if (paths) {
        const raw = lines[i+1].slice(4).split("\t")[0];
        const name = (raw === "/dev/null" ? line.slice(4).split("\t")[0] : raw).replace(/^[ab]\//, "");
        if (!current || current.paths) start(name);
        current.label.textContent = name;
        current.paths = true;
      }
      if (!current) start(t("补丁"));
      const hunk = line.match(/^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@/);
      let type = "meta", before = "", after = "";
      if (hunk) {
        oldLine = Number(hunk[1]); newLine = Number(hunk[3]);
        left = Number(hunk[2] ?? 1); right = Number(hunk[4] ?? 1);
        type = "hunk";
      } else if (left && line.startsWith("-")) {
        type = "removed"; before = oldLine++; left--; current.remove++; removed++;
      } else if (right && line.startsWith("+")) {
        type = "added"; after = newLine++; right--; current.add++; added++;
      } else if (left && right && line.startsWith(" ")) {
        type = "context"; before = oldLine++; after = newLine++; left--; right--;
      }
      const row = node("div", "patchLine " + type);
      row.dataset.previewLine = i + 1;
      row.append(node("span", "", before), node("span", "", after), node("code", "", line));
      current.rows.append(row);
    }
    for (const [i, file] of files.entries()) {
      file.count.append(node("span", "patchPlus", "+" + file.add), node("span", "patchMinus", "−" + file.remove));
      const option = node("option", "", file.label.textContent);
      option.value = i;
      select.append(option);
    }
    select.onchange = () => {
      const section = files[select.value].section;
      section.open = true;
      root.scrollTop += section.getBoundingClientRect().top - bar.getBoundingClientRect().bottom;
    };
    bar.append(node("strong", "", t("补丁")), node("span", "patchPlus", "+" + added), node("span", "patchMinus", "−" + removed));
    if (files.length > 1) bar.append(select);
    root.replaceChildren(bar, list);
    if (!files.length) list.append(node("p", "structuredNotice", t("（空文件）")));
    if (limited) bar.after(node("p", "structuredNotice", t("仅显示部分内容，请下载原文件查看全部。")));
  }

  async function diagram(root, text, signal) {
    const node = elements(root);
    const bar = node("div", "structuredBar");
    bar.append(node("strong", "", "Mermaid"));
    const figure = node("div", "diagramFile");
    figure.innerHTML = window.MD.mermaidFigure(text);
    root.replaceChildren(bar, figure);
    const block = figure.firstElementChild;
    try {
      const {default: mermaid} = await import("/static/portal_mermaid.mjs");
      if (signal.aborted) return;
      await mermaid.renderNow(block);
    } catch {
      if (signal.aborted) return;
      block.querySelector(".portalMermaidCanvas").textContent = t("流程图渲染器加载失败，请重新打开内容重试。");
      block.querySelector("details").open = true;
    }
    if (signal.aborted) return;
    const svg = block.querySelector("svg");
    if (!svg) return;
    let zoom = 1;
    const controls = node("div", "diagramControls");
    const control = (label, name, multiplier) => {
      const button = node("button", "", label);
      button.setAttribute("aria-label", t(name));
      button.type = "button";
      button.onclick = () => {
        zoom = multiplier ? Math.max(0.5, Math.min(5, zoom * multiplier)) : 1;
        svg.style.width = (zoom * 100) + "%";
        svg.style.maxWidth = "none";
        svg.style.height = "auto";
        fit.textContent = Math.round(zoom * 100) + "%";
        minus.disabled = zoom <= 0.5;
        plus.disabled = zoom >= 5;
      };
      controls.append(button);
      return button;
    };
    const minus = control("−", "缩小", 0.8);
    const fit = control("100%", "适宽", 0);
    const plus = control("+", "放大", 1.25);
    bar.append(controls);
  }

  function mount(root, { format, content, url, truncated, signal, source, basePath }) {
    const worker = new Worker("/static/portal_sheet_worker.js");
    let timer, done, stopped = false;
    const ready = new Promise(resolve => { done = resolve; });
    function stop() {
      stopped = true;
      clearTimeout(timer);
      worker.terminate();
      done();
    }
    signal.addEventListener("abort", stop, {once:true});
    function fail(key) {
      if (stopped) return;
      stop();
      const table = !["notebook", "patch", "zip", "mermaid"].includes(format);
      const message = key === "size" ? t("文件超过预览大小限制，请下载原文件。")
        : table ? t("无法读取表格，请下载原文件查看。") : t("无法读取预览，请下载原文件查看。");
      root.textContent = message;
      if (content && !table) {
        const raw = root.ownerDocument.createElement("pre");
        raw.textContent = content.slice(0, 500000);
        root.append(raw);
      }
    }
    function request(params) {
      root.textContent = t("正在加载文档预览…");
      timer = setTimeout(fail, 20000);
      worker.postMessage(params);
    }
    worker.onerror = () => fail();
    worker.onmessage = async ({data}) => {
      clearTimeout(timer);
      if (stopped) return;
      if (data.error) return fail(data.error);
      if (truncated) data.limited = true;
      try {
        const showSource = (target, text) => {
          source(target, text);
          if (data.rawLimited) target.prepend(elements(root)("p", "structuredNotice", t("仅显示部分内容，请下载原文件查看全部。")));
        };
        if (data.plain) showSource(root, data.raw);
        else if (format === "notebook") notebook(root, data, basePath);
        else if (format === "patch") patch(root, data);
        else if (format === "mermaid") await diagram(root, data.diagram, signal);
        else {
          if (data.archive) {
            data.columns = [t("文件路径"), t("原始字节数"), t("压缩字节数")];
            data.cols = data.columns.length;
          }
          window.PortalSheetPreview.draw(root, data, index => request({index}), showSource);
        }
        done();
        if (!(data.sheets?.length > 1)) stop();
      } catch { fail(); }
    };
    request({format, content, url});
    return ready;
  }
  window.PortalStructuredPreview = {mount};
})();
