"""Relink installed duties to the independent catalogue without changing program IDs."""
from copy import deepcopy
import hashlib

from . import family_role_composition, family_roles
from .templates.family_duty_sources import definitions, task_owner


def upgrade(body):
    defaults={row['body']['organization']['task']:{**row,'version':1} for row in definitions()}
    for parent in list(body.get('function_blocks', [])):
        family=parent.get('family')
        if not family or family.get('personal_ama_id'):
            continue
        roles=family_roles.role_blocks(body,parent)
        for role in roles:
            for record in family_roles.duties(body,role):
                parameters=record['duty']['parameters']
                task=parameters.get('family_task')
                if task not in defaults or 'family_structure' in parameters:
                    continue
                source=defaults[task]
                record['template_id']=source['template_id']
                parameters['source']={'template_id':source['template_id'],'version':source['version']}
                parameters['family_structure']=deepcopy(source['body'])
                if source['parameters']:
                    from .templates.values import parameters as resolve_parameters
                    parameters['family_arguments']=resolve_parameters(source['parameters'],None)
        if roles and 'duty_bindings' not in family:
            for task in ('summary_registration','role_intake_assurance'):
                source=defaults[task]
                record=family_role_composition.install_organization_duty(body,parent,source,'portal')
                stable='fbi_'+hashlib.sha256((parent['id']+':'+task).encode()).hexdigest()[:12]
                entry=next(element for element in parent['elements'] if element['id']==record['id'])
                record['id']=entry['id']=family['duty_bindings'][task]=stable
                record['elements']=[element for scope in [parent,*[d for role in roles for d in family_roles.duties(body,role)]]
                                    for element in scope['elements'] if task_owner(element.get('key') or '')==('organization',task)]
                for scope in [parent,*[d for role in roles for d in family_roles.duties(body,role)]]:
                    scope['elements']=[element for element in scope['elements'] if element not in record['elements']]
