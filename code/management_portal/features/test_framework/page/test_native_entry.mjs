import "/static/portal_foundation.mjs";
import "/static/portal_page_state.js";
import "/static/portal_api.js";
import "/static/portal_instruction_client.js";
import "/static/portal_resident_service.js";
import "/static/portal_passkeys.js";
import "/static/portal_identity.js";
import "/static/portal_society_service.js";
import "/static/portal_resident_discovery_service.js";
import "/static/portal_lineage_catalogs.js";
import "/static/portal_shell.mjs";
import "/static/portal_form_controls.js";
import "/static/portal_button_tooltips.js";
import "/static/portal_toolbar.js";
import "/static/portal_board_toolbar.js";
import "/static/portal_detail_surface.js";
import "/static/portal_resource_routes.js";
import "/static/portal_resource_detail.js";
import "/static/portal_resource_header.js";
import "/static/portal_semantic_search.js";
import "/static/portal_file_tree.js";
import "/static/portal_preview_contract.js";
import "/static/portal_resource_chips.js";
import "/static/portal_file_links.js";
import "/static/portal_preview_runtime.js";
import "/static/portal_pdf_preview.js";
import "/static/portal_preview_renderers.js";
import "/static/portal_agent_preview_source.js";
import "/static/portal_editor_open_service.js";
import "/static/portal_command_registry.js";
import "/static/portal_workbench_context.js";
import "/static/portal_workbench.mjs";
import "/static/portal_document_statistics.js";
import "/static/portal_workspace_surface.mjs";
import "/static/portal_code_editor.js";
import "/static/portal_editor_open_commands.js";
import "/static/portal_navigation.js";
import "/static/portal_component_recovery.js";
import "/static/resident_projection.js";
import "/static/portal_image_editor.js";
import "/static/portal_model_api_settings.js";
import "/static/portal_chat_workspace.mjs";
import "/static/portal_command_palette.js";
import "/static/markdown.js";
import "/static/portal_demo_player.js";
import "/static/test_page_core.js";
import "/static/test_page_overview.js";
import "/static/test_page_catalog.js";
import "/static/test_page_case.js";
import "/static/test_page_run.js";
import "/static/test_page_plan.js";
import "/static/test_page_tau.js";
import { mountTestLive } from "/static/test_live_adapter.js";
import { mountNativeView as createTestView } from "/static/test_page.js";

export function mountNativeView(host) {
  const live = mountTestLive(host);
  const view = createTestView(host, {openLive: live.open});
  return {
    ...view,
    destroy() {
      view.destroy();
      live.destroy();
    },
  };
}
