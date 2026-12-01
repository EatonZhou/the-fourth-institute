# STEP Preview dependencies

These files are unmodified release artifacts. Portal uses the Online 3D Viewer
model converter, camera and WebGL viewer. The STEP worker loads OCCT separately
on the Portal origin so the authorized CAD bytes stay in the browser.

| Asset | npm source | SHA-256 |
| --- | --- | --- |
| `0.18.0/o3dv.min.js` | `online-3d-viewer@0.18.0`, `build/engine/o3dv.min.js` | `3b3bf3ad87a6bb697c001db40c0640674849b20e27c7e58abf29a64691c00b08` |
| `occt-0.0.23/occt-import-js.js` | `occt-import-js@0.0.23`, `dist/occt-import-js.js` | `3fb44ce11d00611f9b3f3c5775d520ebab48930c1f08279b7b1316f05f0d3379` |
| `occt-0.0.23/occt-import-js.wasm` | `occt-import-js@0.0.23`, `dist/occt-import-js.wasm` | `33391fc9d94ea5c869a6718488bf0a9a464222bac9bdc764dfe1690cef281952` |

The viewer includes Three.js 0.176.0, fflate 0.8.2 and Pickr 1.9.0. Their license
notices come from the corresponding npm packages. The importer and OCCT license
files come from the importer package's `dist` directory.

Corresponding source and build instructions are available from
[Online 3D Viewer](https://github.com/kovacsv/Online3DViewer/tree/0.18.0) and
[occt-import-js](https://github.com/kovacsv/occt-import-js/tree/0.0.23), which
provides its [OCCT source dependency](https://github.com/kovacsv/occt-import-js/tree/0.0.23/occt).
