// Selection changes only bind an identity. The file tree and explicit links
// share a root lookup, never a directory listing or a preview document.
export default function createWorkspaceBinding({ residentService, visible, available }) {
  let controller = null;
  let selection = null;

  function read() {
    const current = selection;
    if (!current) return Promise.resolve({ roots: [] });
    const { id, lineageId } = current;
    if (!available(id, lineageId)) return Promise.resolve(null);
    if (!current.request) {
      current.request = residentService.workspaces(id).then(
        result => current === selection && available(id, lineageId) ? result : null,
        error => {
          current.request = null;
          if (current !== selection) return null;
          throw error;
        },
      );
    }
    return current.request;
  }

  async function display() {
    const current = selection;
    const tree = controller;
    if (!tree || !current || !visible() || current.tree === tree) return;
    current.tree = tree;
    try {
      const workspace = await read();
      if (workspace && current === selection && tree === controller && visible()) {
        tree.setResident({ id: current.id, roots: workspace.roots });
        return;
      }
    } catch (error) {
      if (current === selection && tree === controller && visible()) {
        tree.setResident({ id: current.id, error: String(error.message || error) });
      }
    }
    if (current.tree === tree) current.tree = null;
  }

  function select(target) {
    const id = target?.id || "";
    const lineageId = target?.lineage_id || "";
    if (id && selection?.id === id && selection.lineageId === lineageId) return;
    selection = id ? { id, lineageId } : null;
    controller?.setResident({ id });
    void display();
  }

  return {
    read, select,
    show(tree) {
      if (tree !== controller) {
        controller = tree;
        tree.setResident({ id: selection?.id || "" });
      }
      return display();
    },
    refresh() {
      if (selection) selection = { id: selection.id, lineageId: selection.lineageId };
      return display();
    },
    destroy() {
      selection = controller = null;
    },
  };
}
