# 全屏论文阅读组件

Paper 的“全屏阅读”按需加载 React 外壳。入口 `reader.jsx` 通过 `zotero_adapter.js` 将同源 Zotero Reader 挂载到 iframe。阅读器资源由 `/paper/reader-assets/` 提供，PDF 通过原有文件入口读取。

`reader_operations.js` 通过 `builtin:paper` 打开文档、读取和提交批注，以及请求和查询翻译。每次操作都携带打开阅读器时的主体，由后端与当前调用者核对。批注提交失败时，阅读器保留待保存的修改，用户可以重试。

在本目录运行 `npm ci --ignore-scripts` 和 `npm run build`，构建输出为 `../static/paper_fullscreen_reader.js`。部署使用仓库内的静态资源。阅读器操作的浏览器用例在 `tests/features/paper/javascript/paper_reader_operations.browser.cjs`。
