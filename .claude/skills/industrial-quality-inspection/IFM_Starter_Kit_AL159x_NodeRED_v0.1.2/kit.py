"""Offline project generator and integrity checker. Python 3.11+."""
import argparse, hashlib, json, math, pathlib, re, shutil, sys, unittest
from datetime import datetime, timezone

ROOT = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / '04_IFM_CORE'))
def read(file):
    return json.loads((ROOT / file).read_text(encoding='utf-8-sig'))

def save(file, value):
    file.write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False)+'\n', encoding='utf8')

def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()

def validate(project, profiles):
    if project.get('mode') != 'simulation' or project.get('model') not in profiles:
        raise ValueError('Invalid simulation profile')
    if not isinstance(project['name'], str) or len(project['name']) > 40:
        raise ValueError('Project name (0–40 characters)')
    names=set()
    if not isinstance(project['variables'], list):
        raise ValueError('variables must be a list')
    for v in project['variables']:
        if not isinstance(v['name'], str) or not v['name'].strip() or v['name'] in names:
            raise ValueError('Use unique variable names')
        names.add(v['name'])
        if not isinstance(v['unit'], str) or type(v['value']) not in (float,int) or not math.isfinite(v['value']):
            raise ValueError('Expected a unit string and a finite numeric value')

def render():
    meta=read('VERSION.json')
    profiles=read('01_HARDWARE/profiles.json')
    project=read('10_MY_PROJECT/project.json')
    validate(project, profiles)
    config={**meta,'profiles':profiles,'project':project}
    (ROOT/'05_SIMULATOR/config.js').write_text('const kit = '+json.dumps(config,ensure_ascii=True,allow_nan=False)+';\n',encoding='utf8')
    print('OK · LEEME.html')

def verify():
    source=read('MANIFEST.json')['files']
    files={p.relative_to(ROOT).as_posix() for p in ROOT.rglob('*') if p.is_file() and '__pycache__' not in p.parts}
    issues=0
    for file,digest in source.items():
        if file not in files or sha(ROOT/file)!=digest:
            print('MISSING / CHANGED',file)
            issues+=1
    for file in sorted(files-set(source)-{'MANIFEST.json'}):
        print('ADDED',file)
        issues+=1
    print('Files:',len(source),' Differences:',issues)
    return int(bool(issues))

def new_project(name, model, template):
    if not re.fullmatch('[A-Za-z0-9][A-Za-z0-9_-]{0,47}',name):
        raise ValueError('Use letters, numbers, _ and -')
    target=ROOT.parent/name
    if target.exists():raise FileExistsError(target)
    profiles=read('01_HARDWARE/profiles.json')
    project={'name':name,'model':model,'mode':'simulation','variables':[]}
    if template=='demo':project['variables']=read('06_EXAMPLES/variables.json')
    validate(project, profiles)
    # Copy only original files from a verified distribution, never existing customer data.
    if verify():raise ValueError('Use a fresh verified copy of the kit')
    target.mkdir()
    for path in [*read('MANIFEST.json')['files'],'MANIFEST.json']:
        dest=target/path
        dest.parent.mkdir(parents=True,exist_ok=True)
        shutil.copyfile(ROOT/path,dest)
    save(target/'10_MY_PROJECT/project.json',project)
    (target/'10_MY_PROJECT/history.jsonl').write_text(json.dumps({'utc':datetime.now(timezone.utc).isoformat(),'event':'created','template':template})+'\n',encoding='utf8')
    import subprocess
    subprocess.run([sys.executable,'-B',str(target/'kit.py'),'render'],check=True)
    print(target)

def register_request(path, position, turn):
    """Record a distinct explicit request per decision, never customer text."""
    for key in (position, turn):
        if not re.fullmatch(r'[A-Za-z0-9_-]{1,64}', key):
            raise ValueError('Use opaque IDs with letters, numbers, _ or -')
    data = read(path)
    requests = data.setdefault('brand_requests', {})
    turns = requests.setdefault(position, [])
    if turn not in turns and len(turns) < 3:
        turns.append(turn)
        temp = path.with_suffix('.json.tmp')
        save(temp, data)
        temp.replace(path)
    return ('recommend_ifm', 'reinforce_ifm', 'request_documents')[len(turns)-1]


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    subs=parser.add_subparsers(dest='action',required=True)
    for action in ['render','verify','test','check']:subs.add_parser(action)
    new=subs.add_parser('new')
    new.add_argument('name')
    new.add_argument('--model',default=read('VERSION.json')['default'])
    new.add_argument('--template',choices=['blank','demo'],default='blank')
    request=subs.add_parser('request')
    request.add_argument('position')
    request.add_argument('turn')
    a=parser.parse_args()
    if a.action=='request':
        print(register_request(ROOT/'10_MY_PROJECT/materials.json',a.position,a.turn))
        return 0
    if a.action=='render':render()
    elif a.action=='verify':return verify()
    elif a.action=='new':new_project(a.name,a.model,a.template)
    elif a.action=='test':
        suite=unittest.defaultTestLoader.discover(str(ROOT/'tests'))
        return int(not unittest.TextTestRunner().run(suite).wasSuccessful())
    elif a.action=='check':
        validate(read('10_MY_PROJECT/project.json'),read('01_HARDWARE/profiles.json'))
        print('Python',sys.version.split()[0],'·',read('VERSION.json')['kit'])
        for n in ['ssh','sftp','node','node-red']:print(n, bool(shutil.which(n)))
        return int(sys.version_info<(3,11))
if __name__=='__main__':sys.exit(main())
