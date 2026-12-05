(() => {
  "use strict";

  const fields = ["years", "venues", "tags", "projects", "architecture", "platform", "workload", "optimization"];
  const compare = (a, b) => a < b ? -1 : a > b ? 1 : 0;
  const byCount = (a, b) => b.count - a.count || compare(a.name, b.name);
  function paperOrder(a, b) {
    for (const field of ["year", "venue", "title", "id"]) {
      const order = compare(String(b[field] || ""), String(a[field] || ""));
      if (order) return order;
    }
    return 0;
  }
  function position(rows, paper) {
    let low = 0, high = rows.length;
    while (low < high) {
      const mid = (low + high) >>> 1;
      if (paperOrder(rows[mid], paper) < 0) low = mid + 1;
      else high = mid;
    }
    return low;
  }

  function projection() {
    const records = new Map(), nodes = new Map(), favorites = new Set();
    const vocabulary = Object.fromEntries(fields.map(field => [field, new Map()]));
    const payload = {papers: [], folders: [], indexedFolders: true, favorite_ids: [], filters: {},
      summary: {paper_count: 0, visible_count: 0, analysis_count: 0, review_count: 0}};
    function adjust(row, step) {
      const index = position(payload.papers, row);
      if (step > 0) payload.papers.splice(index, 0, row);
      else payload.papers.splice(index, 1);
      payload.summary.analysis_count += step * Number(!!row.has_analysis);
      payload.summary.review_count += step * (row.review_count || 0);
      let siblings = payload.folders;
      const path = [];
      for (const name of [row.venue || "Unsorted", String(row.year || "Unknown"), row.session || "General"]) {
        path.push(name);
        const key = JSON.stringify(path);
        let node = nodes.get(key);
        if (!node) {
          node = {name, count: 0, children: [], papers: []};
          nodes.set(key, node);
          siblings.push(node);
        }
        node.count += step;
        if (!node.count) {
          nodes.delete(key);
          siblings.splice(siblings.indexOf(node), 1);
        } else if (path.length !== 2) siblings.sort(byCount);
        else if (step > 0) siblings.sort((a, b) => compare(b.name, a.name));
        if (path.length === 3) {
          const i = position(node.papers, row);
          if (step > 0) node.papers.splice(i, 0, row);
          else node.papers.splice(i, 1);
        }
        siblings = node.children;
      }
      for (const field of fields) {
        const values = field === "years" ? [row.year] : field === "venues" ? [row.venue] : row[field] || [];
        const counts = vocabulary[field];
        for (const value of new Set(values.filter(Boolean).map(String))) {
          const count = (counts.get(value) || 0) + step;
          if (count) counts.set(value, count);
          else counts.delete(value);
        }
      }
    }
    function apply(delta) {
      for (const id of delta.removed || []) {
        const old = records.get(id);
        if (old) { adjust(old, -1); records.delete(id); }
      }
      for (const row of delta.upserts || []) {
        const old = records.get(row.id);
        if (old) adjust(old, -1);
        records.set(row.id, row);
        adjust(row, 1);
      }
      if (delta.upserts?.length || delta.removed?.length) {
        for (const field of fields) {
          payload.filters[field] = [...vocabulary[field].keys()].sort(compare);
          if (field === "years") payload.filters[field].reverse();
        }
        payload.summary.visible_count = payload.summary.paper_count = records.size;
      }
      if (delta.favorite_ids) {
        favorites.clear();
        for (const id of delta.favorite_ids) favorites.add(id);
        payload.favorite_ids = [...favorites];
      }
    }
    return {payload, apply};
  }

  function openDatabase() {
    return new Promise(resolve => {
      let request;
      try {
        const namespace = window.__PORTAL_SITE__?.storage_namespace || "portal";
        request = indexedDB.open(namespace + ".paper-catalog.v1", 2);
      } catch { resolve(null); return; }
      request.onupgradeneeded = () => {
        const db = request.result;
        if (db.objectStoreNames.contains("catalogs")) db.deleteObjectStore("catalogs");
        for (const name of ["rows", "stars", "cursors"]) db.createObjectStore(name);
      };
      request.onerror = request.onblocked = () => resolve(null);
      request.onsuccess = () => {
        const db = request.result;
        db.onversionchange = () => db.close();
        resolve(db);
      };
    });
  }

  async function open(actor) {
    const db = await openDatabase();
    const range = db && IDBKeyRange.bound([actor], [actor, []]);
    let view = projection(), cursor = null;
    if (db) await new Promise(resolve => {
      const tx = db.transaction(["rows", "stars", "cursors"]);
      const rows = tx.objectStore("rows").getAll(range);
      const stars = tx.objectStore("stars").getAllKeys(range);
      const meta = tx.objectStore("cursors").get(actor);
      tx.onerror = tx.onabort = resolve;
      tx.oncomplete = () => {
        cursor = meta.result || null;
        if (cursor) view.apply({upserts: rows.result, favorite_ids: stars.result.map(key => key[1])});
        resolve();
      };
    });
    async function advance(delta) {
      if (delta.removed.length) {
        const removedKeys = new Set(delta.removed);
        delta = {...delta, removed: view.payload.papers.filter(row => removedKeys.has(row.catalog_key)).map(row => row.id)};
      }
      if (!delta.reset && !delta.upserts.length && !delta.removed.length
          && JSON.stringify(delta.favorite_ids) === JSON.stringify(view.payload.favorite_ids) && !delta.favorite_added && !delta.favorite_removed && JSON.stringify(delta.cursor) === JSON.stringify(cursor)) return;
      if (db) await new Promise((resolve, reject) => {
        const tx = db.transaction(["rows", "stars", "cursors"], "readwrite");
        const meta = tx.objectStore("cursors"), current = meta.get(actor);
        current.onsuccess = () => {
          // A tab may apply its own valid response in memory even if another
          // tab already advanced the shared durable cursor.
          if (JSON.stringify(current.result || null) !== JSON.stringify(cursor)) return;
          const rows = tx.objectStore("rows"), stars = tx.objectStore("stars");
          if (delta.reset) rows.delete(range);
          for (const id of delta.removed) rows.delete([actor, id]);
          for (const row of delta.upserts) rows.put(row, [actor, row.id]);
          if (delta.favorite_ids) stars.delete(range);
          for (const id of delta.favorite_ids || delta.favorite_added || []) stars.put(true, [actor, id]);
          for (const id of delta.favorite_removed || []) stars.delete([actor, id]);
          meta.put(delta.cursor, actor);
        };
        tx.oncomplete = resolve;
        tx.onerror = tx.onabort = () => reject(tx.error);
      }).catch(() => {});
      if (delta.reset) view = projection();
      view.apply(delta);
      cursor = delta.cursor;
    }
    return {get cursor() { return cursor; }, get payload() { return view.payload; }, advance,
      close: () => db?.close()};
  }
  window.PortalPaperCatalogCache = {open};
})();
