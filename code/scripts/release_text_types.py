"""Change declared headers in editable source files with their existing line endings."""
import json
import re


def convert_text(name, source):
    if name in ('modules.yaml', 'evolution.yaml'):
        return architecture_source(name, source)
    if name == 'tau-browser-observations.jsonl':
        lines = []
        for line in source.splitlines(keepends=True):
            record = json.loads(line)
            if not isinstance(record, dict) or not {'capture_id', 'observed_at_ms'} <= record.keys():
                raise ValueError('Unexpected browser observation')
            if record.get('schema') == 'tfi.tau-browser-observation':
                lines.append(line)
                continue
            if record.get('schema') != 'tfi.tau-browser-observation.v1':
                raise ValueError('Unexpected browser observation type')
            # The producer emits its schema first; embedded observations may carry independent data.
            new, count = re.subn(rb'^(\s*\{\s*"schema"\s*:\s*")tfi\.tau-browser-observation\.v1"',
                                 rb'\g<1>tfi.tau-browser-observation"', line)
            if count != 1 or json.loads(new) != {**record, 'schema': 'tfi.tau-browser-observation'}:
                raise ValueError('Unexpected browser observation envelope')
            lines.append(new)
        return b''.join(lines)
    tags = {'analysis.md': 'tfi.paper_analysis', 'exp.md': 'tfi.paper_exp'}
    if re.fullmatch(r'paper_[0-9a-f]{12}\.md', name):
        tags[name] = 'tfi.paper_analysis'
    if name in tags:
        base = tags[name].encode()
        if not re.match(rb'^---\r?\nschema: '+re.escape(base)+rb'(?:\.v1)?\r?\npaper_id: paper_[0-9a-f]{12}\r?\n', source):
            raise ValueError('Expected generated paper front matter')
        return re.sub(rb'^(---\r?\nschema: )'+re.escape(base)+rb'\.v1(?=\r?\n)', rb'\g<1>'+base, source, count=1)
    raise ValueError('Unsupported owner text file')


def architecture_source(name, source):
    import yaml
    from yaml.nodes import MappingNode, ScalarNode

    paths = {('schema',): 'tfi.portal-architecture.v1'} if name == 'modules.yaml' else {
        ('schema',): 'tfi.portal-evolution.v2', ('module_map', 'schema'): 'tfi.portal-architecture.v1'}
    text = source.decode('utf-8')
    root = yaml.compose(text, Loader=yaml.SafeLoader)
    edits = []
    for path, old in paths.items():
        node = root
        for key in path:
            if not isinstance(node, MappingNode):
                raise ValueError('Expected an architecture mapping')
            matches = [v for k, v in node.value if isinstance(k, ScalarNode) and k.value == key]
            if len(matches) != 1:
                raise ValueError('Missing or duplicated architecture field ' + key)
            node = matches[0]
        current = old.rsplit('.v', 1)[0]
        if not isinstance(node, ScalarNode) or node.value not in (old, current):
            raise ValueError('Unexpected architecture type field')
        if node.value == old:
            start, end = node.start_mark.index, node.end_mark.index
            scalar = text[start:end]
            if scalar not in (old, '"' + old + '"', "'" + old + "'"):
                raise ValueError('Unsupported YAML scalar style')
            edits.append((start, end, scalar.replace(old, current)))
    for start, end, value in sorted(edits, reverse=True):
        text = text[:start] + value + text[end:]
    return text.encode('utf-8')
