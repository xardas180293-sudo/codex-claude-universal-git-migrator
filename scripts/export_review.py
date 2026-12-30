"""Offline reconciliation of selected exports only. No raw conversation in CLI output."""
from pathlib import Path
import hashlib, json, os, tomllib
import transfer as t
from native import require
from claude_chain import reconcile
from mcp_compare import compare
from skill_reconcile import reconcile_skills

def _unique(items):
    result=dict(items)
    require(len(result)==len(items),"duplicate JSON field")
    return result

def _json(text):
    return json.loads(text,object_pairs_hook=_unique,
                      parse_constant=lambda _: (_ for _ in ()).throw(ValueError("nonfinite JSON")))

def _root(raw,journal):
    root=t._path(raw)
    t._directory(root)
    forbidden=[journal,*(Path.home()/d for d in ('.codex','.agents','.claude','.ssh','.gemini','.config'))]
    forbidden.extend(Path(os.environ[k]).resolve() for k in ('CODEX_HOME','CLAUDE_CONFIG_DIR','GEMINI_CLI_HOME') if os.environ.get(k))
    require(not any(root.is_relative_to(p) or p.is_relative_to(root) for p in forbidden),"detached export required")
    return root

def run(p,action):
    opt=p['exportReview']
    require(action=='export-review' and type(opt)==dict,"export review only")
    kind=opt["kind"]
    keys={'claude':{'rows','index','project'},'mcp':{'source','target','available'},
          'skills':{'before','desired','actual'}}
    require(kind in keys and set(opt)==keys[kind]|{'kind','root'},"unexpected export fields")
    root=_root(opt['root'],Path(p['journal']))
    def load(key,allowed):
        spec=opt[key]
        require(type(spec)==dict and set(spec)=={'file','sha256'},"bind each export")
        name=spec['file']
        reconcile_skills({}, {name:spec['sha256']},{})
        path=root/name
        require(path.suffix.lower() in allowed,"unsupported export format")
        t._directory(path.parent)
        st=t._ordinary(path)
        require(st.st_size<=32*1024**2 and t._owned(path),"export size or owner")
        with path.open('rb') as f:
            require(os.path.samestat(st,os.fstat(f.fileno())),"replaced export")
            raw=f.read(st.st_size+1)
        require(len(raw)==st.st_size and hashlib.sha256(raw).hexdigest()==spec['sha256'],"changed export")
        try:
            text=raw.decode('utf-8-sig')
            if path.suffix.lower()=='.jsonl':
                rows=[_json(line) for line in text.split('\n') if line.strip()]
                require(len(rows)<=100000,'too many messages')
                return rows
            obj=tomllib.loads(text) if path.suffix.lower()=='.toml' else _json(text)
            require(type(obj)==dict,"object expected")
            return obj
        except (ValueError,RecursionError):
            raise ValueError('invalid export encoding, structure or duplicate field') from None
    if kind=='claude':
        result=reconcile(load('rows',{'.jsonl'}),load('index',{'.json'}),opt['project'])
        result['visiblePairs']=len(result.pop('pairs'))
    elif kind=='mcp':
        objects=[load(k,{'.json','.toml'}) for k in ('source','target')]
        for obj in objects:
            require(all(type(obj[k])==dict and len(obj[k])<=256 for k in ('mcpServers','mcp_servers') if k in obj),'invalid MCP section')
        require(type(opt['available'])==list and len(opt['available'])<=256,'invalid local tools')
        result=compare(*objects,opt['available'])
    else:
        manifests=[load(k,{'.json'}) for k in ('before','desired','actual')]
        require(all(len(x)<=10000 for x in manifests),'oversized manifest')
        result=reconcile_skills(*manifests)
    return dict(kind=kind,result=result,applied=False)
