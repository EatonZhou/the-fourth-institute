import PortalWorkbench from "./portal_workbench.mjs";
import "./portal_template_workshop_loader.mjs";
(() => {
  'use strict';
  async function start() {
    const root = document.querySelector('#workshopPage');
    try {
      await window.PortalIdentity.load();
      const params = new URLSearchParams(location.search);
      const panel = PortalWorkbench.createPanel('workshop', {root,id:'standaloneWorkshop',
        target:{template_id:params.get('template') || '',store_id:params.get('store') || '',lineage_id:params.get('lineage') || '',function_block_id:params.get('duty') || ''},
        emit(event,detail) {
          if (event !== 'workshop-saved') return;
          const url = new URL(location.href);
          if (detail.template_id) url.searchParams.set('template',detail.template_id);
          else url.searchParams.delete('template');
          url.searchParams.delete('duty');
          url.searchParams.delete('store');
          history.replaceState(null,'',url);
        }});
      await panel.connect();
      window.addEventListener('pagehide',() => panel.destroy(),{once:true});
    } catch (error) { root.textContent = window.PortalI18n.message(error.message || error); }
  }
  document.addEventListener('DOMContentLoaded',() => void start(),{once:true});
})();
