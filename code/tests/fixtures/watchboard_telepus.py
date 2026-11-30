"""A view-only Telepus board with synthetic local state to exclude on export."""
import json


def write_board(root):
    root.mkdir(parents=True)
    definitions = {
        'agent.yaml': {'schema': 'tfi.resident_watchboard_script.v1', 'title': 'Telepus',
                       'commands': {}, 'configs': []},
        'watchboard.yaml': {'schema': 'tfi.resident_watchboard.v1', 'title': 'Telepus',
                            'layout': 'telepus-channels'},
    }
    for name, value in definitions.items():
        (root / name).write_text(json.dumps(value), encoding='utf-8')
    (root / 'state').mkdir()
    (root / 'state/private.json').write_text('{"local_contact":"fixture-only"}', encoding='utf-8')
    return root
