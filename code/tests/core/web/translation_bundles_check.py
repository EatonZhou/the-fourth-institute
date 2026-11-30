"""Direct generated-language and selected-feature contract regression."""
from pathlib import Path
import json
import sys
import tempfile
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(ROOT), str(ROOT/'scripts')]
from management_portal.web import localization
import build_portal_translations as builder
import portal_translation_bundles as bundles


def run():
    builder.build()  # the unchanged conflict/language/placeholder validator
    first = bundles.outputs(ROOT)
    assert first == bundles.outputs(ROOT)
    assert all(path.read_bytes() == content for path, content in first.items())
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        core = root/'core.json'; feature = root/'feature/translations.json'
        feature.parent.mkdir()
        core.write_text(json.dumps({'保存':{'zh-CN':'保存','en':'Save'},'Login':{'zh-CN':'登录','en':'Login'}}))
        feature.write_text(json.dumps({'功能词':{'zh-CN':'功能词','en':'Feature only'}}))
        with patch.object(bundles,'catalog_paths',return_value=[core]):
            pruned = bundles.outputs(root)
            manifest = json.loads(pruned[root/'management_portal/static/portal_translation_manifest.json'])
            assert set(manifest['catalogs']) == {'core','public'}
            assert all(b'Feature only' not in value for value in pruned.values())
            zh = next(value for path,value in pruned.items() if path.name.startswith('core.zh-CN'))
            assert '登录'.encode() in zh and '保存'.encode() not in zh
        # A public template and its imported module use two core
        # words. Other installed words belong only in their owner catalogs.
        template = root/'management_portal/web/templates/login.html'
        template.parent.mkdir(parents=True)
        template.write_text('<script type="module" src="/static/login.mjs"></script>Login')
        module = root/'management_portal/static/login.mjs'
        module.parent.mkdir(parents=True)
        module.write_text('import "./form.mjs";')
        (module.parent/'form.mjs').write_text('export const label = "保存";')
        with patch.object(bundles,'catalog_paths',return_value=[core,feature]):
            installed = bundles.outputs(root)
            catalog = json.loads(installed[root/'management_portal/static/portal_translation_manifest.json'])['catalogs']
            def payload(scope, language):
                return installed[root/'management_portal'/catalog[scope][language].removeprefix('/')]
            assert b'Save' in payload('public', 'en')
            assert '登录'.encode() in payload('public', 'zh-CN')
            assert b'Feature only' not in payload('public', 'en')
            assert b'Feature only' in payload('feature', 'en')
        for path, content in installed.items():
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content)
        try: bundles.prune(root, pruned, check=True)
        except ValueError: pass
        else: raise AssertionError('stale feature output accepted')
        bundles.prune(root, pruned, check=False)
        assert not any(path.exists() for path in installed.keys() - pruned.keys())
        feature.write_text(json.dumps({'保存':{'zh-CN':'保存','en':'Other meaning'}}))
        with patch.object(builder,'catalog_paths',return_value=[core,feature]):
            try: builder.build()
            except ValueError: pass
            else: raise AssertionError('conflict accepted')
        core.write_text(json.dumps({'Hello {p0}':{'zh-CN':'你好 {p0}','en':'Hello {p1}'}}))
        with patch.object(builder,'catalog_paths',return_value=[core]):
            try: builder.build()
            except ValueError: pass
            else: raise AssertionError('placeholder mismatch accepted')
    print(json.dumps({'generated_match':True,'deterministic':True,'selected_features':True,'stale_feature_pruned':True,'identity_omitted':True,'conflict_rejected':True,'placeholder_rejected':True}))


if __name__ == '__main__': run()
