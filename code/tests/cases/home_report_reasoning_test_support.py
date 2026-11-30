"""Shared test fixtures for home report reasoning."""



def report():
    return {'target':{'kind':'project','id':'fixture','focus':'a'},'warnings':[],
            'rows':[{'id':key,'title':key,'sources':['map'],'status':'执行失败'} for key in 'abcde'],
            'relations':[{'from':a,'to':b,'kind':kind} for a,b,kind in [
                ('b','a','depends_on'),('c','b','depends_on'),('d','a','depends_on'),('e','a','builds_on')]]}
