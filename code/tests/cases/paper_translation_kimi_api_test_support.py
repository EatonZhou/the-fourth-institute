"""Shared test fixtures for paper translation kimi api."""

from copy import deepcopy


ENTRY = dict(id='kimi_primary', provider='moonshot', kind='openai_compatible_chat',
    enabled=True, base_url='https://api.moonshot.cn/v1', default_model='kimi-k2.6',
    models=[{'id':'kimi-k2.6','enabled':True}], version=4)


class Registry:
    def __init__(self): self.entry=deepcopy(ENTRY); self.wire=[]
    def get(self, key): assert key=='kimi_primary'; return self.entry
    def configuration_revision(self, key): assert key=='kimi_primary'; return self.entry['version']
    def request(self, key, endpoint, body, **kwargs):
        self.wire.append((key,endpoint,body))
        return {'model':'actual-moonshot-wire','choices':[{'message':{'content':'译文'},'finish_reason':'stop'}]}
