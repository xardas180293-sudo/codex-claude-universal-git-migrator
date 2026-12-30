"""txcript ranked search for the existing offline MCP transport.

Only already-authorized visible dialogue enters the worker. We do not pass it
full exports, paths, session IDs, metadata, hidden thinking or tool payloads.
"""
import json
import subprocess

from native import require
import codec_family
import original_read

RANK = r"""
const tx = require(process.argv[1]);
const {documents, pattern} = JSON.parse(require("node:fs").readFileSync(0,"utf8"));
const index = new tx.Searcher();
try {
 for (const [i,messages] of documents.entries()) {
  const id = String(i);
  const raw = JSON.stringify({id, messages});
  const common = JSON.parse(tx.toCommon(raw,"simple")).messages;
  if (common.length !== messages.length || common.some((m,j) =>
       m.role !== messages[j].role || m.content.length !== 1 ||
       m.content[0].type !== "text" || m.content[0].text !== messages[j].content))
    throw Error("projection drift");
  index.insert("simple", id, raw);
 }
 if (index.len() !== documents.length) throw Error("missing document");
 const query={pattern, mode:"substring", case:"insensitive", origins:["user","assistant"],
              limit:null, hits_per_doc:null};
 const groups = JSON.parse(index.query(JSON.stringify(query))).map(({key,score,hits})=>{
  const doc = Number(key.id);
  if (key.harness !== "simple" || !Number.isInteger(doc) || !documents[doc] ||
      !Number.isInteger(score) || !hits.length) throw Error("invalid document");
  const positions = new Set();
  for (const {span,origin} of hits) {
   if (!Number.isInteger(span.start) || span.end !== span.start + 1 ||
       documents[doc][span.start]?.role !== origin) throw Error("invalid message");
   positions.add(span.start);
  }
  return {doc,score,positions:[...positions]};
 });
 process.stdout.write(JSON.stringify(groups));
} finally {index.free()}
"""


class RankedSearch:
    def __init__(self):
        self.items = []
        self.bytes = self.lines = 0

    def add(self, row, messages):
        row["hits"] = 0
        visible = []
        for ordinal, msg in enumerate(messages, 1):
            if msg["role"] not in ("user", "assistant") or not msg["text"].strip():
                continue
            self.bytes += len(msg["text"].encode("utf8"))
            self.lines += 1 + msg["text"].count("\n")
            require(self.bytes <= 4 * 1024**2 and self.lines <= 16384, "txcript dialogue limit")
            visible.append((ordinal, msg))
        if visible:
            require(len(self.items) < 128, "txcript session limit")
            self.items.append((row, visible))

    def search(self, pattern, offset, limit, excerpt):
        require(not any(c in pattern for c in "\r\n\x00"), "single line pattern required")
        name = codec_family.PACKAGE
        catalogue = original_read.original_matrix
        spec = catalogue._catalogue()["sources"][name]
        runtime = catalogue._installed(original_read.ROOT, {name: spec})[name]
        node = original_read.repair._launcher("node", {})
        require(node, "pinned Node required")
        root = original_read.ROOT / "node_modules/txcript"
        # Do not let a path add a second permission or a wildcard. The pinned
        # glue reads only its neighbouring WASM; no package discovery or fetch.
        require(not any(c in str(root) for c in ",?*[]"), "ambiguous txcript permissions")
        docs = [[dict(role=m["role"], content=m["text"]) for _, m in visible]
                for _, visible in self.items]
        payload = json.dumps(dict(documents=docs, pattern=pattern), ensure_ascii=False).encode("utf8")
        try:
            groups = original_read._worker([node, "--permission", "--allow-fs-read=" + str(root),
                                            "-e", RANK, root / "pkg/txcript.js"], payload, root)
        except subprocess.SubprocessError:
            raise ValueError("txcript search unavailable") from None
        require(catalogue._installed(original_read.ROOT, {name: spec})[name] == runtime
                and original_read.repair._launcher("node", {}) == node, "ranked search binding changed")
        page, total = [], 0
        for group in groups:
            row, visible = self.items[group["doc"]]
            row["hits"] = len(group["positions"])
            for index in group["positions"]:
                if offset <= total < offset + limit:
                    ordinal, msg = visible[index]
                    page.append(dict(source=row["source"], sessionId=row["sessionId"],
                                     messageNumber=ordinal, score=group["score"], **excerpt(msg)))
                total += 1
        return page, total, dict(engine="txcript", runtimeSha256=runtime)
