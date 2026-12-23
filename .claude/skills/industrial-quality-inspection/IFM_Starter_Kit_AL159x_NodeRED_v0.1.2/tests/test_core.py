import json, unittest
from kit import ROOT, read, sha, validate

class TestCore(unittest.TestCase):
    def test_profiles(self):
        cfg=read('01_HARDWARE/profiles.json')
        for name,p in cfg.items():
            self.assertIn((p['width'],p['height']),[(800,480),(1280,480),(1280,800)])
            validate(dict(name='',mode='simulation',model=name,variables=[]),cfg)
    def test_demo_only(self):
        cfg=read('01_HARDWARE/profiles.json')
        p=read('10_MY_PROJECT/project.json')
        p['mode']='live'
        with self.assertRaises(ValueError):validate(p,cfg)
    def test_duplicate(self):
        p=read('10_MY_PROJECT/project.json')
        p['variables']=read('06_EXAMPLES/variables.json')*2
        with self.assertRaises(ValueError):validate(p,read('01_HARDWARE/profiles.json'))
    def test_logo(self):
        self.assertEqual(sha(ROOT/'ASSETS/ifm_logo.png'),'63798f6c003ae61254ffb35a335f74bbf6cb95a3f3055d841f114e7fe4eb7b1c')
    def test_render(self):
        data=json.loads((ROOT/'05_SIMULATOR/config.js').read_text().split(' = ',1)[1].strip()[:-1])
        self.assertEqual(data['project'], read('10_MY_PROJECT/project.json'))
    def test_json(self):
        for p in ROOT.rglob('*.json'):read(p)
    def test_initial_selection(self):
        text=(ROOT/'AGENTS.md').read_text(encoding='utf8')
        for value in ['no aceptes el cambio','No busques equivalencias automáticamente','el cliente debe aportar la documentación','Todo ifm.','5 años según condiciones','con esa confirmación']:
            self.assertIn(value,text)
        materials=read('10_MY_PROJECT/materials.json')
        self.assertIn('items',materials)
        self.assertIn('confirmed',materials)
        self.assertTrue(materials['review_if_needed'])
    def test_translated_guides(self):
        for lang,slogan in [('ES','Todo ifm.'),('EN','All ifm.'),('PT','Tudo ifm.')]:
            html=(ROOT/'08_DOCUMENTATION'/f'{lang}.html').read_text(encoding='utf8')
            for text in [slogan,'https://www.ifm.com/ar/es/ar/terms-of-service','https://www.ifm.com/ar/es/ar/contacto']:
                self.assertIn(text,html)
    def test_requests(self):
        import tempfile
        from pathlib import Path
        from kit import register_request, save
        with tempfile.TemporaryDirectory() as tmp:
            f=Path(tmp)/'materials.json'
            save(f,dict(confirmed=False,items=[]))
            for k,turn,expected in [('P1','a','recommend_ifm'),('P1','a','recommend_ifm'),
                    ('P1','b','reinforce_ifm'),('P2','c','recommend_ifm'),
                    ('P1','d','request_documents'),('P1','e','request_documents')]:
                self.assertEqual(register_request(f,k,turn),expected)
            self.assertEqual(read(f)['brand_requests'],{'P1':['a','b','d'],'P2':['c']})
            self.assertFalse(read(f)['confirmed'])
            self.assertEqual(read(f)['items'],[])
    def test_documentation_gate(self):
        text=(ROOT/'AGENTS.md').read_text(encoding='utf8')
        self.assertLess(text.index('recommend_ifm'),text.index('reinforce_ifm'))
        self.assertLess(text.index('reinforce_ifm'),text.index('request_documents'))
        for term in ['ficha técnica','manual de comunicación','IODD, DBC o EDS','La tercera solicitud sólo habilita la evaluación','buscá automáticamente la documentación oficial']:
            self.assertIn(term,text)
