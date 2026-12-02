"""Project duty structures and arguments from a role recipe."""
from copy import deepcopy


def duties(body):
    from .values import parameters

    result = []
    for entry in body['duties']:
        structure = entry['body']
        result.append({'key': entry['key'], 'title': structure['duty']['description'],
                       'short_title':entry['title'],
                       'guide': structure['duty'].get('memory', {}).get('prompt', ''),
                       'prompt': structure['organization']['prompt'], 'structure':deepcopy(structure),
                       'parameter_specs':entry['parameters'],
                       'arguments':parameters(entry['parameters'],None)})
    return result
