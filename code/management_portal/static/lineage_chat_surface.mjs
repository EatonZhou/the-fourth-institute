// The Chat package can paint before the editor registry, canvas, navigation
// and file preview are loaded. All imports are shared with the complete page.
import { discardOpening, paintOpeningChat } from "./lineage_chat_start.mjs";
import "./portal_ui_primitives.js";
import "./portal_overlay.js";
import "./portal_ui.js";
import "./portal_resource_routes.js";
import "./portal_resource_chips.js";
import "./portal_file_links.js";
import "./portal_image_editor.js";
import "./portal_resident_runtime_controller.js";
import "./markdown.js";
import Chat from "./portal_chat_workspace.mjs";

try {
  await paintOpeningChat(Chat);
  await import("./lineage_page_shell.mjs");
  const workbench = await import("./lineage_workbench.mjs");
  await workbench.default;
} catch (error) {
  discardOpening();
  throw error;
}
