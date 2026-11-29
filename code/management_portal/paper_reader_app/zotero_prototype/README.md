# Zotero Reader Web 集成

Portal 全屏 Reader 通过 `/paper/reader-assets/` 加载 `upstream/`，运行在同源 iframe 内。宿主、持久化和 HTTP 适配器源码由此目录维护。阶段过程报告已随 A4 交付归档，Git 历史保留原文件。

固定上游：

| 来源 | 提交 | 许可证 |
|---|---|---|
| https://github.com/zotero/reader | 04795bfbafd55600e042d62e05f9a4147458ae53 | COPYING: AGPLv3 |
| https://github.com/zotero/pdf.js | 5f95f712bc629ac11159cb4859ed8091fdffa87b | Apache-2.0（构建内保留 LICENSE） |
| https://github.com/zotero/epub.js | e68c8b9c868be6ccb5b9684213117e95e52ef880 | 随子模块保留许可 |
| https://github.com/zotero/structured-document-text | 7963c11faac4595be3bbe86b7574704a22c67bed | 随子模块保留许可 |
| https://github.com/windingwind/zotero-pdf-translate | 4e9ca763b9d8f07604aceb7671b5e0c29c3b5a3a | LICENSE: AGPL-3.0 |

从固定提交的干净递归克隆执行 `bash build.sh /path/to/reader-checkout`。脚本应用 `save-contract.patch`、安装锁定依赖、构建 Reader 并同步上游产物和许可证。上游的 PDF.js 子模块与 Portal 通用预览器不同，Reader 的入口、Worker、脚本和样式保持成套。

发布准备在暂存代码树运行 `python3 scripts/build_frontend_assets.py`。它从受控的 PDF.js Viewer 读取已逐字节确认相同的资源，生成 Reader 路径下的副本，保留 Reader 本身的 URL。构建后用同一命令的 `--check` 核对再启动 Web。不要把生成出的副本重新提交。
