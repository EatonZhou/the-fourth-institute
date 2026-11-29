"""Replace inline recipe duties in the existing catalogue."""
from copy import deepcopy
from . import persistence
from .family_duty_sources import references
from .registry import now, template_id

MARKER = 'family_duty_references_v30'


def refresh_titles(rows, definitions):
    """Rename the old builtin defaults without resetting edited template fields."""
    for definition in definitions:
        if definition['kind'] != 'structure' or 'organization' not in definition['body']:
            continue
        previous = rows.get(definition['template_id'])
        if not previous or previous.get('builtin_key') != definition['builtin_key']:
            continue
        old_title = '周期组织回顾' if definition['builtin_key'] == 'family_review' else definition['description']
        if previous['title'] != old_title:
            continue
        stock = previous.get('builtin_source') == persistence.content_hash(previous)
        previous.update(title=definition['title'], version=previous['version'] + 1, updated_at=now(), updated_by='portal')
        if stock:
            previous['builtin_source'] = persistence.content_hash(previous)


def migrate(connection, rows, installed, definitions):
    if MARKER in installed:
        return
    canonical={row['body']['organization']['task']:row for row in definitions
               if row['kind']=='structure' and row['body'].get('organization')}
    stamp=now()

    def revise(row, values):
        updated={**row,**values,'version':row['version']+1,'updated_at':stamp,'updated_by':'portal'}
        for field in ('builtin_source','installed_store_hash'):
            if row.get(field) and row[field]==persistence.content_hash(row):
                updated[field]=persistence.content_hash(updated)
        return updated

    review=canonical['review']

    def review_body(row):
        draft=deepcopy(review['body'])
        old=row['body']
        draft['duty']['memory']['prompt']=old['guide']
        draft['organization']['prompt']=old['prompt']
        if old['interval_seconds']!=86400 or not row.get('builtin_key'):
            next(part for part in draft['components'] if part['key']=='periodic_review')['config']['interval_seconds']=old['interval_seconds']
        return draft

    def embedded_duty(embedded):
        default=canonical[embedded['key']]
        draft=deepcopy(default['body'])
        draft['duty']['description']=embedded['title']
        draft['duty']['memory']['prompt']=embedded['guide']
        draft['organization']['prompt']=embedded['prompt']
        return default,draft

    for identity,row in list(rows.items()):
        if row['kind']=='family_duty':
            rows[identity]=revise(row,{'kind':'structure','body':review_body(row)})
    for identity,row in list(rows.items()):
        if row['kind']=='familize' and row['body'].get('role_templates'):
            updated={**row['body'],'duty_templates':references('organization')}
            parameters=updated.setdefault('duty_parameters',{})
            for task,names in (('route',('goal','route_threshold')),('review',('review_interval_seconds',))):
                for name in names:
                    if name in updated:
                        parameters.setdefault(task,{})[name]=updated.pop(name)
            rows[identity]=revise(row,{'body':updated})
        if row['kind']!='role':
            continue
        old=row['body']
        if old['duties'] and isinstance(old['duties'][0], str):
            continue
        refs=[]
        for embedded in old['duties']:
            default,draft=embedded_duty(embedded)
            matches=draft==default['body']
            target=default['template_id'] if matches or row.get('builtin_key') else template_id(identity+':'+embedded['key'])
            if not matches:
                previous=rows.get(target)
                if previous:
                    draft['components']=deepcopy(previous['body']['components'])
                    rows[target]=revise(previous,{'body':draft})
                else:
                    rows[target]={**{key:row[key] for key in persistence.FIELDS if key in row},
                        **default,'template_id':target,'body':draft,'version':1,
                        'builtin_key':default['builtin_key'] if row.get('builtin_key') else None,
                        'builtin_source':None,'updated_at':stamp,'updated_by':'portal',
                        'installed_from_store_id':None,'installed_store_hash':None,'installed_store_version':None}
            refs.append(target)
        body={key:value for key,value in {**old,'duties':refs}.items() if key!='bindings'}
        if body!=old:
            rows[identity]=revise(row,{'body':body})

    store_items=persistence.store_items(connection)
    for item in store_items:
        body=item['body']
        if item['kind']=='family_duty':
            item.update(kind='structure',body=review_body(item))
        elif item['kind']=='role' and 'duty_snapshots' not in body:
            snapshots={}
            for embedded in body['duties']:
                default,draft=embedded_duty(embedded)
                identity=template_id(item['store_id']+':'+embedded['key'])
                snapshots[identity]={**{key:default[key] for key in persistence.CONTENT},
                                     'template_id':identity,'version':1,'body':draft}
            body.pop('bindings',None)
            body.update(duties=list(snapshots),duty_snapshots=snapshots)
        else:
            continue
        old_hash=item['content_hash']
        item['content_hash']=persistence.content_hash(item)
        for info in item['versions']:
            if info.get('content_hash')==old_hash:
                info['content_hash']=item['content_hash']
    persistence.write_store_items(connection,store_items)
    connection.execute('INSERT INTO installed_builtins(builtin_key,installed_at) VALUES (%s,%s)',(MARKER,stamp))
