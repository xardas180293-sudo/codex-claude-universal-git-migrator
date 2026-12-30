"""Bounded txcript reads. Only projections, registry names and ordinal counts leave Node."""
import json
import re
import unicodedata

import txcript_chat

from native import require

PACKAGE = "skillsynchq/txcript"
OPERATIONS = ("txcript-corpus", "txcript-harness", "txcript-search", "txcript-index", "txcript-release")

# Keep the release fixture independent of private input. Validate the package and
# exports against the API we actually consume, without invoking npm or build hooks.
WORKER = r"""
const tx = require(process.argv[1]);
const {operation, docs, targets, query} = JSON.parse(require('node:fs').readFileSync(0,'utf8'));
const registry = tx.harnesses();
if (!registry.length || new Set(registry).size !== registry.length ||
    !registry.every(id=>/^[a-z][a-z0-9_]{0,40}$/.test(id))) throw Error('registry');
const project = common => common.messages.filter(m=>['user','assistant'].includes(m.role))
 .map(m=>[m.role,m.content.filter(p=>p.type==='text' && typeof p.text==='string')
 .map(p=>p.text).join('\n')]).filter(m=>m[1].length);
const same = (a,b) => JSON.stringify(a)===JSON.stringify(b);
function corpus({raw,format,expected}, selected) {
 const start = process.hrtime.bigint();
 const source = JSON.parse(tx.toCommon(raw,format));
 const parsed = project(source);
 if (!registry.includes(format)) throw Error('missing reader');
 const results = {};
 for (const target of selected) {
  if (!registry.includes(target)) throw Error('unknown target');
  try {
   const serialized = tx.fromCommon(JSON.stringify(source),target);
   const restored = JSON.parse(tx.toCommon(serialized,target));
   const visible = project(restored);
   const direct = project(JSON.parse(tx.toCommon(tx.convert(raw,format,target),target)));
   results[target]={messages:visible.length,orderedTextEqual:same(visible,expected),
                    directTextEqual:same(direct,expected),
                    contentEqual:same(source.messages.map(m=>[m.role,m.content]),
                                      restored.messages.map(m=>[m.role,m.content]))};
  } catch {
   results[target]={unsupported:true};
  }
 }
 return {registered:registry.length,parsed:parsed.length,expected:expected.length,
         orderedTextEqual:same(parsed,expected),roundtrip:results,
         elapsedMicros:Number((process.hrtime.bigint()-start)/1000n)};
}
function index(docs,query) {
 const s = new tx.Searcher();
 try {
  docs.forEach(({format,raw},i)=>s.insert(format,String(i),raw));
  const size=s.len();
  if (size!==docs.length) throw Error('index cardinality');
  const matches=JSON.parse(s.query(JSON.stringify(query))).map(({key,hits})=>{
   const ordinal=Number(key.id);
   if (!Number.isInteger(ordinal) || docs[ordinal].format!==key.harness ||
       !Array.isArray(hits)) throw Error('result identity');
   return {ordinal,hits:hits.length};
  });
  docs.forEach(({format},i)=>{if(!s.remove(format,String(i))) throw Error('remove')});
  if (s.len() || JSON.parse(s.query(JSON.stringify(query))).length) throw Error('residual');
  return {indexed:size,matches,remaining:s.len()};
 } finally {s.free()}
}
function run() {
 if (operation==='txcript-index') return index(docs,query);
 if (operation==='txcript-release') {
  const pkg=require(process.argv[2]);
  if(pkg.name!=='txcript'||pkg.version!=='0.14.4'||pkg.license!=='Apache-2.0'||
     pkg.main!=='pkg/txcript.js') throw Error('version');
  const doc={format:'simple',expected:[['user','probe'],['assistant','ok']],
   raw:JSON.stringify({id:'local',messages:[{role:'user',content:'probe'},{role:'assistant',content:'ok'}]})};
  const check=corpus(doc,registry);
  const hits=JSON.parse(tx.searchTranscript(doc.raw,'simple','{"pattern":"probe"}'));
  const search=index([doc],{pattern:'probe'});
  if(!check.orderedTextEqual || !['simple','codex','claude_code'].every(k=>
      check.roundtrip[k]?.orderedTextEqual && check.roundtrip[k]?.directTextEqual) ||
      hits.length!==1 || search.matches[0]?.hits!==1) throw Error('smoke');
  return {version:pkg.version,license:pkg.license,registry,search,...check};
 }
 if (operation==='txcript-search') {
  const hits=JSON.parse(tx.searchTranscript(docs[0].raw,docs[0].format,JSON.stringify(query)));
  if (!Array.isArray(hits)) throw Error('search result');
  return {hits:hits.length};
 }
 const report=corpus(docs[0],targets || registry);
 if (docs[0].calls!==undefined) {
  if (!report.orderedTextEqual) throw Error('chat projection');
  report.chat=verifyChat(docs[0]);
 }
 return report;
}
console.log(JSON.stringify(run()));
"""


def query(cfg):
    text = cfg["pattern"]
    require(type(text) is str and 0 < len(text) <= 96 and text.strip() and
            all(c in "_ -" or unicodedata.category(c)[0] in "LMN" for c in text), "query")
    opts = cfg.get("filters", {})
    require(type(opts) is dict and set(opts) <= {"mode", "case", "origins", "limit"}
            and opts.get("case", "smart") in ("smart", "sensitive", "insensitive")
            and opts.get("mode", "fuzzy") in ("fuzzy", "substring")
            and type(opts.get("limit", 1)) is int and 1 <= opts.get("limit", 1) <= 4096,
            "invalid search options")
    if "origins" in opts:
        scope = opts["origins"]
        require(type(scope) is list and 0 < len(scope) <= 6 and
                set(scope) <= {"user", "assistant", "thinking", "tool_use", "tool_result", "meta"},
                "invalid search scope")
    return dict(opts, pattern=text)


def simple(raw, unique):
    """The documented plain dialogue subset lets a new producer test its own export."""
    record = json.loads(raw.decode("utf8"), object_pairs_hook=unique)
    require(type(record) is dict and set(record) <= {"id", "timestamp", "messages"}
            and type(record.get("id")) is str and 0 < len(record["id"]) <= 256
            and type(record.get("timestamp", "")) is str, "simple metadata")
    messages = record["messages"]
    require(type(messages) is list and 1 <= len(messages) <= 4096, "simple dialogue")
    for msg in messages:
        require(type(msg) is dict and set(msg) <= {"role", "content", "timestamp"}
                and msg["role"] in ("user", "assistant") and type(msg["content"]) is str
                and msg["content"].strip() and type(msg.get("timestamp", "")) is str, "simple message")
    return [[m["role"], m["content"]] for m in messages]


def invoke(worker, node, root, cfg, docs):
    op = cfg["operation"]
    payload = dict(operation=op, docs=docs)
    if op in ("txcript-search", "txcript-index"):
        payload["query"] = query(cfg)
    if "targets" in cfg:
        targets = cfg["targets"]
        require(type(targets) is list and 1 <= len(targets) <= 32 and
                all(type(t) is str and re.fullmatch("[a-z][a-z0-9_]{0,40}", t) for t in targets)
                and len(set(targets)) == len(targets), "targets")
        payload["targets"] = targets
    elif op == "txcript-corpus":
        payload["targets"] = ["codex", "claude_code"]
    return worker([node, "--permission", "--allow-fs-read=" + str(root), "-e", txcript_chat.CHECK + WORKER,
                   root / "pkg/txcript.js", root / "package.json"], json.dumps(payload).encode(), root)
