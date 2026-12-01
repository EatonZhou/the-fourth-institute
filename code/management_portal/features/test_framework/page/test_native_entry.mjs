import "/static/portal_native_workspace_foundation.mjs";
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
