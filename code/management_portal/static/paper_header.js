/* Paper-only header presentation. No shared Chat state or renderer changes. */
(() => {
  'use strict';
  const titleSelector='.paneTitle,.readerHeadTitle,.reviewCard h3,.apiCard h3,.refTitle';
  const inPaper=element=>element.closest('#paperPageFrame,.paperResearchChatHost,.paperReadingDialog,.paperResearchTitleMenu');
  const tooltipSelector = 'button,a.portalButton,[data-portal-tooltip]';
  function trimTooltip(element) {
    if (!inPaper(element) || element.closest('.message,.markdownBody,.composerRichInput')) return;
    if (element.dataset.portalTooltipOptOut !== '1') element.dataset.portalTooltipOptOut = '1';
    element.removeAttribute('data-portal-tooltip');
    element.removeAttribute('data-portal-generated-tooltip');
    element.removeAttribute('title');
  }

  function refresh(root) {
    if (root instanceof Element && root.matches(tooltipSelector)) trimTooltip(root);
    root.querySelectorAll(tooltipSelector).forEach(trimTooltip);
  }

  const inserted = new Set();
  let frame = 0;
  function coveredByInsertedAncestor(root) {
    for (let parent = root.parentElement; parent; parent = parent.parentElement) {
      if (inserted.has(parent)) return true;
    }
    return false;
  }

  const observer = new MutationObserver(records => {
    for (const record of records) {
      for (const node of record.addedNodes) {
        if (node instanceof Element) inserted.add(node);
      }
    }
    if (!frame) frame = requestAnimationFrame(() => {
      frame = 0;
      for (const root of inserted) {
        if (root.isConnected && !coveredByInsertedAncestor(root)) refresh(root);
      }
      inserted.clear();
      document.getElementById('workspaceTitle')?.removeAttribute('title');
    });
  });
  observer.observe(document.body, {subtree:true, childList:true});
  // Native title only when a heading is actually clipped. The paper title is
  // deliberately excluded, including the resource-header generated title.
  document.addEventListener('pointerover',event=>{
    const element=event.target.closest?.(titleSelector);
    if(!element||!inPaper(element)||element.id==='workspaceTitle')return;
    const text=element.textContent.trim();
    if(element.scrollWidth>element.clientWidth+1)element.title=text;
    else element.removeAttribute('title');
  },true);
  function refreshDocument() {
    refresh(document);
    document.getElementById('workspaceTitle')?.removeAttribute('title');
  }
  window.addEventListener('portal:language-changed', refreshDocument);
  refreshDocument();
})();
