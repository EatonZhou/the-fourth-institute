#!/usr/bin/env python3
"""Move installed site paths into the instance manifest in two reversible stages."""
from copy import deepcopy
import argparse
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from management_common.configuration_files import atomic_json
from management_common.instance_manifest import load, validate
from management_common.host_instances import replace_manifest
from scripts.tfi_instance_manager import control_lock


def plan(instance, *, colab_cli=None, drive_archive=None):
    manifest = deepcopy(instance.document)
    site = instance.site_settings()
    deployment = site.setdefault('deployment', {})
    dependencies = manifest['dependencies']
    for section, key in (('transfer_network', 'direct_rclone_program'),
                         ('google_cloud_devices', 'colab_cli'),
                         ('google_cloud_devices', 'rclone')):
        value = deployment.get(section, {}).pop(key, None)
        if value and key not in dependencies:
            dependencies[key] = str(Path(value).resolve(strict=True))
    if 'disk_resources' in deployment:
        targets = deployment.pop('disk_resources')
        if 'disk_resources' not in dependencies:
            for target in targets:
                if target.get('ssh_config'):
                    target['ssh_config'] = str(Path(target['ssh_config']).resolve())
                if target['kind'] == 'local':
                    target['paths'] = [str(Path(item).resolve()) for item in target['paths']]
            dependencies['disk_resources'] = targets
    for key, value in (('colab_cli', colab_cli), ('drive_archive', drive_archive)):
        if value:
            path = Path(value).resolve(strict=True)
            if not path.is_file():
                raise ValueError(f'{key} requires an executable file')
            dependencies[key] = instance.reference(path)
    validate(instance.root, manifest)
    return manifest, site


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('stage', choices=('prepare', 'finish'))
    parser.add_argument('--colab-cli', type=Path)
    parser.add_argument('--drive-archive', type=Path)
    args = parser.parse_args()
    root = load().root
    with control_lock(root):
        instance = load(root)
        manifest, site = plan(instance, colab_cli=args.colab_cli, drive_archive=args.drive_archive)
        if args.stage == 'prepare':
            replace_manifest(validate(root, manifest), expected=instance.document)
        else:
            if manifest != instance.document:
                raise ValueError('Prepare and activate the manifest before removing legacy site fields')
            atomic_json(root / 'site.json', site)


if __name__ == '__main__':
    main()
