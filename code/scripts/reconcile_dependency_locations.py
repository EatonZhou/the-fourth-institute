#!/usr/bin/env python3
"""Reconcile obsolete Article aliases and fixed artifact declarations via owners."""
import argparse
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from management_common.directory.retention import migrate_fixed_artifacts
from management_portal.features.article.registry import reconcile_legacy_project_roots, reconcile_moved_article_root


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--old-projects', type=Path)
    parser.add_argument('--project-rename', action='append', default=[], metavar='OLD=NEW')
    parser.add_argument('--article-root', action='append', nargs=3, default=[], metavar=('ARTICLE_ID', 'OLD', 'NEW'))
    parser.add_argument('--apply', action='store_true')
    args = parser.parse_args()
    report = {}
    if args.old_projects:
        renames = dict(value.split('=', 1) for value in args.project_rename)
        if any(Path(item).name != item or item in {'.', '..'} for pair in renames.items() for item in pair):
            parser.error('Project names must be single path components')
        report['articles'] = reconcile_legacy_project_roots(args.old_projects, renames, apply=args.apply)
    report['article_moves'] = [reconcile_moved_article_root(article_id, Path(source), Path(target), apply=args.apply)
                               for article_id, source, target in args.article_root]
    report['fixed_artifact_locations'] = migrate_fixed_artifacts(apply=args.apply)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return bool(report.get('articles', {}).get('unresolved'))


if __name__ == '__main__':
    raise SystemExit(main())
