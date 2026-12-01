(() => {
  "use strict";

  const viewerScript = "/static/vendor/online3dviewer/0.18.0/o3dv.min.js";
  const translate = (value) => window.PortalI18n.t(value);

  function meshModel(ov, filename, data) {
    class StepAssemblyImporter extends ov.ImporterOcct {
      ImportContent(content, finish) {
        this.ImportResultJson(content, finish);
      }
    }
    const importer = new StepAssemblyImporter();
    const color = () => new ov.RGBColor(163, 176, 191);
    importer.Import(filename, "step", data, {
      getDefaultLineMaterialColor: color,
      getDefaultMaterialColor: color,
      onSuccess() {},
      onComplete() {},
      onError() { throw new Error(importer.GetErrorMessage()); },
    });
    return importer.GetModel();
  }

  function sceneModel(ov, model) {
    return new Promise(resolve => {
      ov.ConvertModelToThreeObject(model, new ov.ModelToThreeConversionParams(),
        new ov.ModelToThreeConversionOutput(), { onTextureLoaded() {}, onModelLoaded: resolve });
    });
  }

  function mount(root, { url, filename, downloadUrl }) {
    const host = root.ownerDocument;
    root.className = "previewBox portalStepPreview";
    const controls = host.createElement("div");
    controls.className = "portalStepTools";
    controls.hidden = true;
    const label = host.createElement("label");
    label.textContent = translate("定位零件");
    const select = host.createElement("select");
    label.append(select);
    const isolateLabel = host.createElement("label");
    const isolate = host.createElement("input");
    isolate.type = "checkbox";
    isolateLabel.append(isolate, translate("仅显示所选"));
    const reset = host.createElement("button");
    reset.type = "button";
    reset.className = "portalFileControl";
    reset.textContent = translate("适合窗口");
    controls.append(label, isolateLabel, reset);
    const status = host.createElement("div");
    status.className = "portalStepStatus";
    status.setAttribute("role", "status");
    status.textContent = translate("正在读取 STEP 文件…");
    const viewport = host.createElement("div");
    viewport.className = "portalStepViewport";
    const canvas = host.createElement("canvas");
    canvas.setAttribute("aria-label", translate("3D 模型"));
    viewport.append(canvas);
    viewport.hidden = true;
    root.replaceChildren(controls, status, viewport);

    let worker;
    let viewer;
    let resize;
    let settleWorker;
    let disposed = false;
    function stopWorker() {
      worker?.terminate();
      worker = null;
    }
    function releaseViewer() {
      resize?.disconnect();
      resize = null;
      viewer?.Destroy();
      viewer = null;
    }
    function readAssembly() {
      if (!url) return Promise.reject(new Error(translate("此文件没有可读取的原始地址。")));
      return new Promise((resolve, reject) => {
        settleWorker = resolve;
        worker = new Worker("/static/portal_step_worker.js");
        worker.onerror = () => reject(new Error(translate("STEP 导入进程失败。")));
        worker.onmessageerror = worker.onerror;
        worker.onmessage = ({ data }) => {
          if (data.phase === "importing") {
            status.textContent = translate("正在解析 STEP 模型…");
          } else if (data.error) {
            reject(new Error(data.error));
          } else {
            resolve(data.model);
          }
        };
        worker.postMessage({ url });
      }).finally(stopWorker);
    }

    const promise = (async () => {
      const [, assembly] = await Promise.all([
        window.PortalUIPrimitives.loadAsset(viewerScript, { ready: () => Boolean(window.OV?.Viewer) }),
        readAssembly(),
      ]);
      if (disposed) return;
      status.textContent = translate("正在绘制 3D 模型…");
      const ov = window.OV;
      viewport.hidden = false;
      const nextViewer = new ov.Viewer();
      nextViewer.Init(canvas);
      viewer = nextViewer;
      const model = meshModel(ov, filename, assembly);
      const object = await sceneModel(ov, model);
      if (disposed) {
        object.traverse(node => {
          node.geometry?.dispose();
          for (const material of [].concat(node.material || [])) material.dispose();
        });
        return;
      }
      viewer.Resize(viewport.clientWidth, viewport.clientHeight);
      viewer.SetBackgroundColor(new ov.RGBAColor(226, 233, 242, 255));
      viewer.SetUpVector(ov.Direction.Z, false);
      viewer.SetMainObject(object);
      resize = new ResizeObserver(() => viewer?.Resize(viewport.clientWidth, viewport.clientHeight));
      resize.observe(viewport);

      const parts = new Map();
      model.GetRootNode().Enumerate(node => {
        if (node.GetName() && node.GetMeshIndices().length) parts.set(String(node.GetId()), node.GetName());
      });
      select.add(new Option(translate("整个模型"), ""));
      for (const [id, name] of parts) select.add(new Option(name, id));
      label.hidden = isolateLabel.hidden = !parts.size;

      function frame() {
        if (!viewer) return;
        isolate.disabled = !select.value;
        const match = data => !select.value || String(data.originalMeshInstance.id.nodeId) === select.value;
        viewer.SetMeshesVisibility(data => !isolate.checked || match(data));
        const sphere = viewer.GetBoundingSphere(match);
        if (sphere) {
          viewer.AdjustClippingPlanesToSphere(viewer.GetBoundingSphere(data => !isolate.checked || match(data)));
          viewer.FitSphereToWindow(sphere, false);
        }
      }
      select.addEventListener("change", frame);
      isolate.addEventListener("change", frame);
      reset.addEventListener("click", () => { select.value = ""; isolate.checked = false; frame(); });
      controls.hidden = false;
      status.hidden = true;
      frame();
    })().catch(error => {
      stopWorker();
      releaseViewer();
      if (disposed) return;
      viewport.hidden = controls.hidden = true;
      status.hidden = false;
      status.textContent = translate("无法预览 STEP 文件") + " · " + (error.message || String(error));
      if (downloadUrl) {
        const download = host.createElement("a");
        download.className = "portalButton";
        download.textContent = translate("下载文件");
        window.PortalPreview.configureDownloadLink(download, { url: downloadUrl, filename });
        status.append(download);
      }
    });

    return {
      promise,
      dispose() {
        disposed = true;
        settleWorker?.();
        stopWorker();
        releaseViewer();
        root.replaceChildren();
      },
    };
  }

  window.PortalStepPreview = Object.freeze({ mount });
})();
