import "./portal_page_state.js";
import "./portal_society_service.js";
import "./portal_resident_discovery_service.mjs";
import "./portal_lineage_catalogs.js";
import "./portal_signed_in_shell.mjs";
import "./portal_form_controls.js";
import "./portal_button_tooltips.js";
import "./portal_toolbar.js";
import "./portal_detail_surface.mjs";
import "./portal_resource_header.js";
import "./portal_file_tree.js";
import "./portal_resource_routes.js";
import "./portal_preview_contract.js";
import "./portal_resource_chips.js";
import "./portal_file_links.js";
import "./portal_preview_runtime.js";
import "./portal_pdf_preview.js";
import "./portal_preview_renderers.js";
import "./portal_agent_preview_source.js";
import "./portal_editor_open_service.js";
import "./portal_command_registry.js";
import "./portal_workbench_context.js";
import "./portal_workbench.mjs";
import "./projection_host.mjs";
import "./portal_terminal.js";
import "./portal_workspace_surface.mjs";
import "./portal_editor_open_commands.js";
import "./portal_navigation.js";
import "./portal_component_recovery.js";
import "./resident_projection.js";
import "./portal_image_editor.js";
import "./portal_model_api_settings.js";
import "./portal_resident_runtime_controller.js";
import Chat from "./portal_chat_workspace.mjs";
import "./portal_command_palette.js";
import "./markdown.js";
import "./principal_navigation.js";

// A direct conversation can mount its own panel before the editor registry exists.
if (!window.PortalWorkbench.registeredPanelPackages().some(pkg => pkg.type === "chat")) {
  window.PortalWorkbench.registerPanelPackage(Chat.panelPackage);
}
