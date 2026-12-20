(() => {
  "use strict";
  if (window.PortalSheetPreview) return;

  const t = value => window.PortalI18n.t(value);
  const collator = new Intl.Collator(undefined, { numeric: true, sensitivity: "base" });
  const numeric = /^-?(?:0|[1-9]\d*)(?:\.\d+)?%?$/;
  const columnName = index => index < 26 ? String.fromCharCode(65 + index)
    : columnName(Math.floor(index / 26) - 1) + columnName(index % 26);

  function draw(root, data, selectSheet, source) {
    const { rows, cols, sheets = [], index, limited, columns, lineNumbers } = data;
    const doc = root.ownerDocument;
    const node = (tag, cls, text) => {
      const element = doc.createElement(tag);
      if (cls) element.className = cls;
      if (text != null) element.textContent = text;
      return element;
    };
    const button = (label, action) => {
      const item = node("button", "", label);
      item.type = "button";
      item.onclick = action;
      return item;
    };
    const bar = node("div", "sheetBar");
    const dimensions = node("strong", "sheetDimensions", rows.length.toLocaleString() + " × " + cols);
    dimensions.title = t("行数 × 列数");
    const search = node("input", "sheetSearch");
    search.type = "search";
    search.placeholder = t(data.archive ? "筛选文件路径" : "筛选当前表");
    search.setAttribute("aria-label", search.placeholder);
    const header = node("input");
    header.type = "checkbox";
    header.checked = !columns && rows.length > 1 && (!sheets.length || rows[0].filter(Boolean).length > 1);
    const label = node("label");
    label.append(header, t("首行作表头"));
    if (data.archive) bar.append(node("strong", "", t("压缩包目录")));
    bar.append(dimensions);
    if (!columns) bar.append(label);
    bar.append(search);
    const viewport = node("div", "sheetGrid");
    viewport.tabIndex = 0;
    const table = node("table");
    table.setAttribute("aria-label", data.archive ? t("压缩包目录") : t("数据表格"));
    viewport.append(table);
    const foot = node("div", "sheetFoot");
    const tabs = node("div", "sheetTabs");
    for (const [i, name] of sheets.entries()) {
      const tab = button(name, () => { if (i !== index) selectSheet(i); });
      tab.title = name;
      tab.setAttribute("aria-pressed", String(i === index));
      tabs.append(tab);
    }
    const range = node("span", "sheetRange");
    range.setAttribute("aria-live", "polite");
    const prev = button("‹", () => { page--; paint(); });
    const next = button("›", () => { page++; paint(); });
    prev.setAttribute("aria-label", t("上一页"));
    next.setAttribute("aria-label", t("下一页"));
    foot.append(tabs, range, prev, next);
    const value = node("div", "sheetValue");
    value.hidden = true;
    root.replaceChildren(bar, viewport, value, foot);

    // The fixed controls are siblings of the scroller. Only consume wheel
    // motion they can pass to the visible grid, leaving page scroll and zoom native.
    function scrollFromControls(event) {
      if (event.defaultPrevented || !event.cancelable || event.ctrlKey || event.metaKey
        || event.shiftKey || Math.abs(event.deltaY) <= Math.abs(event.deltaX)) return;
      const target = viewport.hidden ? root.querySelector(".sheetSource") : viewport;
      if (!target || target.scrollHeight <= target.clientHeight) return;
      const unit = event.deltaMode === 1 ? (table.rows[0]?.offsetHeight || 32)
        : event.deltaMode === 2 ? target.clientHeight : 1;
      const before = target.scrollTop;
      target.scrollTop += event.deltaY * unit;
      if (target.scrollTop !== before) event.preventDefault();
    }
    bar.addEventListener("wheel", scrollFromControls, {passive:false});
    foot.addEventListener("wheel", scrollFromControls, {passive:false});
    if (data.raw != null) {
      const raw = node("div", "sheetSource");
      raw.hidden = true;
      const toggle = button(t("查看原文"), () => {
        raw.hidden = !raw.hidden;
        viewport.hidden = foot.hidden = search.hidden = !raw.hidden;
        value.hidden = true;
        table.querySelector(".isSelected")?.classList.remove("isSelected");
        toggle.textContent = t(raw.hidden ? "查看原文" : "查看表格");
        if (!raw.hidden && !raw.firstChild) {
          const content = node("div");
          raw.append(content);
          source(content, data.raw);
        }
      });
      root.append(raw);
      bar.append(toggle);
    }
    if (limited) bar.after(node("div", "sheetLimit", t("仅显示部分数据，下载原文件可查看完整表格。")));
    if (!rows.length) {
      viewport.append(node("p", "sheetNotice", t("空表格")));
      bar.hidden = prev.hidden = next.hidden = true;
    }
    const currentTab = tabs.children[index];
    if (currentTab) tabs.scrollLeft = currentTab.offsetLeft - tabs.offsetLeft;
    if (!rows.length) return;
    // Keep the DOM bounded even for wide sheets. Filtering and sorting operate
    // over all previewed rows, with row numbers referring to the source.
    const pageSize = Math.min(100, Math.floor(6000 / cols));
    let order, page = 0, sort = -1, direction = 1;
    const widths = Array.from({ length: cols }, (_, c) => {
      let width = columns ? columns[c].replace(/[^\x00-\xff]/g, "aa").length + 4 : 0;
      for (let i = 0; i < Math.min(rows.length, 120); i++) {
        const sample = (rows[i][c] || "").slice(0, 48);
        width = Math.max(width, sample.replace(/[^\x00-\xff]/g, "aa").length);
      }
      return Math.max(68, Math.min(300, 18 + width * 6.5));
    });
    const gutter = (lineNumbers?.at(-1) ?? rows.length) > 9999 ? 62 : 48;
    const fitTable = () => {
      table.style.minWidth = widths.reduce((sum, width) => sum + width, gutter) + "px";
    };
    fitTable();
    function divider(th, c, label) {
      const grip = node("span", "sheetDivider");
      grip.tabIndex = 0;
      grip.role = "separator";
      grip.setAttribute("aria-orientation", "vertical");
      grip.setAttribute("aria-label", label || columnName(c));
      grip.setAttribute("aria-valuemin", "64");
      grip.setAttribute("aria-valuemax", "1200");
      grip.setAttribute("aria-valuenow", Math.round(widths[c]));
      grip.title = t("拖动调整列宽，双击适应本页内容");
      function resize(width) {
        widths[c] = Math.max(64, Math.min(1200, Math.round(width)));
        th.style.width = widths[c] + "px";
        grip.setAttribute("aria-valuenow", widths[c]);
        fitTable();
      }
      function fit() {
        const canvas = node("canvas").getContext("2d");
        const measure = cell => {
          const style = doc.defaultView.getComputedStyle(cell);
          canvas.font = style.fontWeight + " " + style.fontSize + " " + style.fontFamily;
          return canvas.measureText(cell.textContent).width;
        };
        resize(Math.max(38 + measure(th), ...Array.from(table.tBodies[0].rows, tr => 22 + measure(tr.cells[c+1]))));
      }
      let start, width;
      grip.onpointerdown = event => {
        if (event.button !== 0) return;
        grip.setPointerCapture(event.pointerId);
        start = event.clientX;
        width = th.offsetWidth;
        // Freeze the browser's spare space distribution before dragging one column.
        Array.from(th.parentNode.cells).slice(1).forEach((cell, i) => { widths[i] = cell.getBoundingClientRect().width; });
        Array.from(th.parentNode.cells).slice(1).forEach((cell, i) => { cell.style.width = widths[i] + "px"; });
        fitTable();
      };
      grip.onpointermove = event => {
        if (grip.hasPointerCapture(event.pointerId)) resize(width + event.clientX - start);
      };
      grip.ondblclick = fit;
      grip.onkeydown = event => {
        if (event.key === "Enter") fit();
        else if (event.key === "ArrowLeft" || event.key === "ArrowRight") resize(th.offsetWidth + (event.key === "ArrowLeft" ? -18 : 18));
        else return;
        event.preventDefault();
      };
      return grip;
    }
    function paint() {
      const start = page * pageSize;
      const end = Math.min(start + pageSize, order.length);
      prev.disabled = !page;
      next.disabled = end >= order.length;
      range.textContent = order.length ? (start + 1) + "–" + end + " / " + order.length.toLocaleString() : t("没有匹配结果");
      value.hidden = true;
      table.replaceChildren();
      const head = table.createTHead().insertRow();
      const corner = node("th", "", header.checked ? "1" : "#");
      corner.style.width = gutter + "px";
      head.append(corner);
      for (let c = 0; c < cols; c++) {
        const text = columns ? columns[c] || columnName(c) : header.checked ? rows[0][c] : columnName(c);
        const th = node("th");
        th.scope = "col";
        th.style.width = widths[c] + "px";
        const item = button(text || "", () => {
          if (sort !== c) { sort = c; direction = 1; }
          else if (direction === 1) direction = -1;
          else sort = -1;
          update();
          headButton(c)?.focus({preventScroll: true});
        });
        item.title = text || columnName(c);
        if (!text) item.setAttribute("aria-label", columnName(c));
        if (sort === c) th.setAttribute("aria-sort", direction === 1 ? "ascending" : "descending");
        th.append(item, divider(th, c, text));
        head.append(th);
      }
      const body = table.createTBody();
      for (const r of order.slice(start, end)) {
        const tr = body.insertRow();
        const id = node("th", "", lineNumbers?.[r] ?? r + 1);
        id.scope = "row";
        tr.append(id);
        for (let c = 0; c < cols; c++) {
          const text = rows[r][c] ?? "";
          const td = tr.insertCell();
          td.textContent = text.replace(/\r\n?|\n/g, " ↵ ");
          td.title = text;
          if (numeric.test(text)) td.className = "sheetNumber";
        }
      }
      viewport.scrollTop = 0;
    }
    function headButton(c) {
      return table.tHead.rows[0].cells[c + 1].firstChild;
    }
    function update() {
      page = 0;
      const query = search.value.trim().toLowerCase();
      order = [];
      for (let r = Number(header.checked); r < rows.length; r++) {
        if (!query || (data.archive ? rows[r][0].toLowerCase().includes(query) : rows[r].some(v => v.toLowerCase().includes(query)))) order.push(r);
      }
      if (sort >= 0) order.sort((a, b) => {
        const x = rows[a][sort] || "", y = rows[b][sort] || "";
        return direction * (numeric.test(x) && numeric.test(y) && x.endsWith("%") === y.endsWith("%")
          ? parseFloat(x) - parseFloat(y) : collator.compare(x, y));
      });
      paint();
    }
    table.onclick = event => {
      const cell = event.target.closest("td");
      if (!cell) return;
      const selected = table.querySelector(".isSelected");
      selected?.classList.remove("isSelected");
      value.hidden = selected === cell;
      if (value.hidden) return;
      cell.classList.add("isSelected");
      value.replaceChildren(node("b", "", columnName(cell.cellIndex - 1) + cell.parentElement.cells[0].textContent),
        node("span", "", cell.title));
    };
    search.oninput = update;
    header.onchange = update;
    update();
  }

  window.PortalSheetPreview = { draw };
})();
