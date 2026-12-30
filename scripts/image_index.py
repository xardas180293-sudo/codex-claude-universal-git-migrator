"""Bounded read-only inspection of plain Docker save and OCI image-layout TARs.

Default: hash referenced content as stored. Optional filesystem check also validates
ordered diff IDs of constrained regular layers. No extraction, image signatures,
daemon acceptance or claim of runnability.
"""
import hashlib
import json
import os
from pathlib import Path
import re
import tarfile

from native import require
from transfer import _directory, _ordinary, _path

_MAX_MEMBERS = 32768
_MAX_REFS = 65536
_MAX_JSON = 2 * 1024 * 1024
_MAX_TOTAL_JSON = 16 * 1024 * 1024
_MAX_TAR = 128 * 1024**3
_SHA = re.compile(r"[0-9a-f]{64}")
_INDEX = {"application/vnd.oci.image.index.v1+json",
          "application/vnd.docker.distribution.manifest.list.v2+json"}
_MANIFEST = {"application/vnd.oci.image.manifest.v1+json",
             "application/vnd.docker.distribution.manifest.v2+json"}
_CONFIG = {"application/vnd.oci.image.config.v1+json",
           "application/vnd.docker.container.image.v1+json"}
_LAYER = {"application/vnd.oci.image.layer.v1.tar" + suffix for suffix in ("", "+gzip", "+zstd")}
_LAYER.update({"application/vnd.docker.image.rootfs.diff.tar",
               "application/vnd.docker.image.rootfs.diff.tar.gzip"})


_OCI_MANIFEST = "application/vnd.oci.image.manifest.v1+json"
_OCI_CONFIG = "application/vnd.oci.image.config.v1+json"
_IN_TOTO = "application/vnd.in-toto+json"
_SUBJECT = "io.containerd.manifest.subject"


def _name(value):
    require(isinstance(value, str) and 0 < len(value) <= 512, "invalid member name")
    name = value.removeprefix("./")
    parts = name.split("/")
    require(len(parts) <= 32 and all(
        re.fullmatch(r"[a-zA-Z0-9_.-]{1,255}", p) and not p.endswith(".")
        and not re.fullmatch(r"(?i)(?:con|nul|prn|aux|com[0-9]|lpt[0-9])(?:\..*)?", p)
        for p in parts), "unsafe member or reference")
    return name


def _members(stream, size):
    """Read fixed-size headers directly. Never let a PAX/long-name extension allocate its declared size."""
    require(1024 <= size <= _MAX_TAR and size % 512 == 0, "invalid plain TAR size")
    files, seen, tree = {}, set(), {}
    for number in range(_MAX_MEMBERS + 1):
        block = stream.read(512)
        require(len(block) == 512, "missing TAR terminator")
        if not any(block):
            require(stream.tell() + 512 <= size, "short TAR terminator")
            while chunk := stream.read(1024 * 1024):
                require(not any(chunk), "unexpected trailing archive data")
            return files
        require(number < _MAX_MEMBERS, "too many archive members")
        # Reject hidden suffixes split by NUL, which readers could interpret differently.
        for field in (block[:100], block[157:257], block[345:500]):
            require(not any(field.partition(b"\0")[2]), "ambiguous TAR name field")
        member = tarfile.TarInfo.frombuf(block, "utf-8", "strict")
        require(member.type in (tarfile.REGTYPE, tarfile.AREGTYPE, tarfile.DIRTYPE)
                and not member.linkname and member.size >= 0 and not (member.isdir() and member.size),
                "unsupported archive member")
        if member.isdir() and member.name in ("", "."):
            require(block[:100].split(b"\0", 1)[0] in (b".", b"./"), "invalid root directory")
            name = "."
        else:
            name = _name(member.name)
        require(name not in seen, "duplicate member")
        seen.add(name)
        parts = name.split("/")
        for i in range(1, len(parts)+1):
            prefix = "/".join(parts[:i])
            item = (prefix, i != len(parts) or member.isdir())
            require(tree.setdefault(prefix.casefold(), item) == item, "ambiguous archive tree")
        offset = stream.tell()
        padded = ((member.size + 511) // 512) * 512
        require(offset + padded <= size - 1024, "truncated archive member")
        if not member.isdir():
            files[name] = (offset, member.size)
        stream.seek(offset + member.size)
        require(not any(stream.read(padded - member.size)), "invalid member padding")
    raise ValueError("archive limit")


def _unique(items):
    result = dict(items)
    require(len(result) == len(items), "duplicate manifest key")
    return result


class _Review:
    def __init__(self, stream, files):
        self.stream, self.files = stream, files
        self.refs = self.json_bytes = self.verified_bytes = self.docker = 0
        self.verified, self.active = set(), set()
        self.indexes, self.manifests, self.configs, self.layers = set(), set(), set(), set()
        self.roles, self.media = {}, {}
        self.sequences = []
        self.attestations = set()

    def read(self, name):
        offset, size = self.files[name]
        self.json_bytes += size
        require(0 < size <= _MAX_JSON and self.json_bytes <= _MAX_TOTAL_JSON, "index size limit")
        self.stream.seek(offset)
        data = self.stream.read(size)
        require(len(data) == size, "short index")
        return json.loads(data.decode("utf8"), object_pairs_hook=_unique,
                          parse_constant=lambda _: require(False, "invalid number"))

    def bind(self, name, role, digest=None, declared=None):
        self.refs += 1
        require(self.refs <= _MAX_REFS and name in self.files, "missing or excessive image references")
        require(self.roles.setdefault(name, role) == role, "conflicting image references")
        offset, size = self.files[name]
        require(size > 0 and (declared is None or size == declared), "invalid image reference size")
        if digest is not None and name not in self.verified:
            self.stream.seek(offset)
            remaining, h = size, hashlib.sha256()
            while remaining:
                chunk = self.stream.read(min(remaining, 1024 * 1024))
                require(chunk, "short image blob")
                h.update(chunk)
                remaining -= len(chunk)
            require(h.hexdigest() == digest, "image digest mismatch")
            self.verified.add(name)
            self.verified_bytes += size

    def docker_file(self, value, role):
        name = _name(value)
        require(name not in {"manifest.json", "index.json", "oci-layout", "repositories"},
                "index referenced as content")
        digest = None
        if name.startswith("blobs/"):
            require(re.fullmatch(r"blobs/sha256/[0-9a-f]{64}", name), "unsupported blob name")
            digest = name.rsplit("/", 1)[1]
        elif role == "config" and _SHA.fullmatch(name.removesuffix(".json")):
            digest = name.removesuffix(".json")
        self.bind(name, role, digest)
        (self.configs if role == "config" else self.layers).add(name)

    def docker_manifest(self):
        items = self.read("manifest.json")
        require(isinstance(items, list) and 0 < len(items) <= 4096, "invalid Docker manifest")
        for item in items:
            require(isinstance(item, dict) and isinstance(item.get("Layers"), list), "invalid Docker image")
            tags = item.get("RepoTags")
            require(tags is None or isinstance(tags, list) and all(
                isinstance(t, str) and t.strip() for t in tags), "invalid Docker tags")
            self.docker_file(item.get("Config"), "config")
            for layer in item["Layers"]:
                self.docker_file(layer, "layer")
            self.sequences.append((_name(item["Config"]),[_name(x) for x in item["Layers"]]))
            self.docker += 1

    def bind_descriptor(self, desc, allowed, role):
        require(isinstance(desc, dict) and not {"urls", "data", "artifactType"} & desc.keys()
                and isinstance(desc.get("mediaType"), str) and desc["mediaType"] in allowed
                and type(desc.get("size")) is int and desc["size"] > 0
                and isinstance(desc.get("digest"), str)
                and re.fullmatch(r"sha256:[0-9a-f]{64}", desc["digest"]), "invalid local OCI descriptor")
        digest = desc["digest"][7:]
        name, media = "blobs/sha256/" + digest, desc["mediaType"]
        require(self.media.setdefault(name, media) == media, "conflicting OCI media types")
        self.bind(name, role, digest, desc["size"])
        return name

    def descriptor(self, desc, allowed, depth):
        media = desc.get("mediaType") if isinstance(desc, dict) else None
        role = ("index" if media in _INDEX else "manifest" if media in _MANIFEST else
                "config" if media in _CONFIG else "layer")
        name = self.bind_descriptor(desc, allowed, role)
        if role == "config":
            self.configs.add(name)
        elif role == "layer":
            self.layers.add(name)
        else:
            self.document(name, media, depth)

    def attestation(self, desc, siblings, depth):
        """Check BuildKit's in-toto subjects, without trusting predicates or adding rootfs layers."""
        target = desc["annotations"].get(_SUBJECT)
        require(depth <= 8 and isinstance(target, str) and target in siblings
                and set(desc["annotations"]) == {_SUBJECT}
                and ("platform" not in desc or desc["platform"] == {"os": "unknown", "architecture": "unknown"}),
                "unbound attestation")
        name = self.bind_descriptor(desc, {_OCI_MANIFEST}, "attestation")
        document = self.read(name)
        require(isinstance(document, dict) and type(document.get("schemaVersion")) is int
                and document["schemaVersion"] == 2 and document.get("mediaType") == _OCI_MANIFEST
                and not {"manifests", "artifactType", "subject"} & document.keys()
                and isinstance(document.get("layers"), list) and document["layers"],
                "invalid attestation manifest")
        config = self.bind_descriptor(document.get("config"), {_OCI_CONFIG}, "attestation-config")
        settings = self.read(config)
        ids = []
        for layer in document["layers"]:
            path = self.bind_descriptor(layer, {_IN_TOTO}, "statement")
            statement = self.read(path)
            require(isinstance(statement, dict) and statement.get("_type") in (
                    "https://in-toto.io/Statement/v0.1", "https://in-toto.io/Statement/v1")
                    and statement.get("predicateType") == "https://slsa.dev/provenance/v0.2"
                    and isinstance(statement.get("predicate"), dict)
                    and isinstance(layer.get("annotations"), dict)
                    and layer["annotations"].get("in-toto.io/predicate-type") == statement["predicateType"]
                    and isinstance(statement.get("subject"), list) and statement["subject"]
                    and all(isinstance(subject, dict) and isinstance(subject.get("name"), str)
                            and subject["name"].strip() and subject.get("digest") == {"sha256": target[7:]}
                            for subject in statement["subject"]), "unbound in-toto statement")
            ids.append(layer["digest"])
        require(isinstance(settings, dict) and settings.get("os") == settings.get("architecture") == "unknown"
                and settings.get("rootfs") == {"type": "layers", "diff_ids": ids},
                "invalid attestation configuration")
        self.attestations.add(name)

    def document(self, name, media, depth):
        require(depth <= 8 and name not in self.active, "cyclic or deep OCI hierarchy")
        group = self.indexes if media in _INDEX else self.manifests
        if name in group:
            return
        self.active.add(name)
        obj = self.read(name)
        require(isinstance(obj, dict) and type(obj.get("schemaVersion")) is int
                and obj["schemaVersion"] == 2 and obj.get("mediaType", media) == media
                and not {"subject", "artifactType"} & obj.keys(), "invalid OCI image document")
        if media in _INDEX:
            items = obj.get("manifests")
            require(isinstance(items, list) and items and not {"config", "layers"} & obj.keys(),
                    "invalid OCI index")
            siblings, evidence = set(), []
            for desc in items:
                require(isinstance(desc, dict) and isinstance(desc.get("annotations", {}), dict),
                        "invalid OCI index entry")
                if _SUBJECT in desc.get("annotations", {}):
                    evidence.append(desc)
                else:
                    self.descriptor(desc, _INDEX | _MANIFEST, depth + 1)
                    if desc["mediaType"] == _OCI_MANIFEST:
                        siblings.add(desc["digest"])
            for desc in evidence:
                self.attestation(desc, siblings, depth + 1)
        else:
            require(isinstance(obj.get("layers"), list) and "manifests" not in obj, "invalid image layers")
            self.descriptor(obj.get("config"), _CONFIG, depth + 1)
            for desc in obj["layers"]:
                self.descriptor(desc, _LAYER, depth + 1)
            self.sequences.append(("blobs/sha256/"+obj["config"]["digest"][7:],
                                   ["blobs/sha256/"+d["digest"][7:] for d in obj["layers"]]))
        self.active.remove(name)
        group.add(name)

    def _filesystem(self):
        """Check the ordered uncompressed diff_ids, never unpack image members."""
        import gzip, io, zlib
        remaining = 128 << 20
        seen = {}
        for config, layers in self.sequences:
            obj = self.read(config)
            fs = obj.get("rootfs") if isinstance(obj, dict) else None
            require(isinstance(fs, dict) and fs.get("type") == "layers" and
                    type(fs.get("diff_ids")) is list and len(fs["diff_ids"])==len(layers),
                    "layer count differs")
            for name,expected in zip(layers,fs["diff_ids"]):
                if name not in seen:
                    offset,size = self.files[name]
                    require(size<=64<<20 and remaining>0, "layer size limit")
                    self.stream.seek(offset)
                    data=self.stream.read(size)
                    require(len(data)==size, "changed layer")
                    media=self.media.get(name)
                    compressed=data.startswith(b"\x1f\x8b")
                    require(not media or (not media.endswith("+zstd") and
                            compressed==media.endswith(("gzip",".gzip"))), "unsupported compression")
                    if compressed:
                        try:
                            with gzip.GzipFile(fileobj=io.BytesIO(data)) as g:
                                data=g.read(min(remaining,64<<20)+1)
                        except (zlib.error,EOFError) as e:
                            raise ValueError("invalid compressed layer") from e
                    require(len(data)<=min(remaining,64<<20),"expanded layer limit")
                    remaining-=len(data)
                    parts=_members(io.BytesIO(data),len(data))
                    seen[name]=("sha256:"+hashlib.sha256(data).hexdigest(),len(parts),
                                sum(part.split("/")[-1].startswith(".wh.") for part in parts))
                require(expected==seen[name][0],"layer digest or order mismatch")
        return dict(images=len(self.sequences),verifiedLayers=len(seen),uncompressedBytes=(128<<20)-remaining,
                    regularMembers=sum(n for _,n,_ in seen.values()),whiteouts=sum(n for _,_,n in seen.values()),
                    materialized=False)

    def result(self):
        kinds = []
        if "manifest.json" in self.files:
            self.docker_manifest()
            kinds.append("docker-save")
        if "index.json" in self.files or "oci-layout" in self.files:
            require({"index.json", "oci-layout"} <= self.files.keys(), "incomplete OCI layout")
            layout = self.read("oci-layout")
            require(isinstance(layout, dict) and layout.get("imageLayoutVersion") == "1.0.0",
                    "unsupported OCI layout")
            self.document("index.json", "application/vnd.oci.image.index.v1+json", 0)
            kinds.append("oci")
        require(kinds, "missing image manifest")
        return dict(format="+".join(kinds), files=len(self.files), bytes=sum(n for _, n in self.files.values()),
                    dockerImages=self.docker, ociIndexes=len(self.indexes), ociManifests=len(self.manifests),
                    configs=len(self.configs), layers=len(self.layers), verifiedDigests=len(self.verified),
                    verifiedBytes=self.verified_bytes, ociAttestations=len(self.attestations))


def inspect(path, *, layers=False):
    """Read one ordinary local TAR. Outer plan owns closed-export approval and file pin."""
    try:
        path = _path(str(Path(path)))
        _directory(path.parent)
        before = _ordinary(path)
        with path.open("rb") as stream:
            require(os.path.samestat(before, os.fstat(stream.fileno())), "archive changed on open")
            files = _members(stream, before.st_size)
            current = _Review(stream, files)
            report = current.result()
            if layers:
                report["filesystem"]=current._filesystem()
            after = _ordinary(path)
            require(os.path.samestat(before, after) and before.st_size == after.st_size
                    and before.st_mtime_ns == after.st_mtime_ns, "archive changed")
            return report
    except (OSError, ValueError, TypeError, RecursionError, tarfile.TarError, OverflowError):
        raise ValueError("invalid or unsupported image archive") from None


def run(plan, action):
    import re
    from backup_inspect import _root
    from resources import _owned
    from native import sha
    from transfer import _owned as file_owned
    cfg = plan.get("imageReview")
    require(action == "image-review" and type(cfg) is dict and set(cfg)-{"layers"} == {"root","file","closed","sha256"}
            and type(cfg.get("layers",False)) is bool
            and cfg["closed"] is True and all(type(cfg[k]) is str for k in ("root","file","sha256"))
            and re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9._-]{0,112}\.tar",cfg["file"])
            and re.fullmatch(r"[a-f0-9]{64}",cfg["sha256"]), "closed image export required")
    root = _root(cfg["root"])
    _owned(root, plan["owner"])
    path = root/cfg["file"]
    require(_ordinary(path).st_size <= 64 << 30 and file_owned(path)
            and sha(path) == cfg["sha256"], "unbound image")
    report = inspect(path,layers=cfg.get("layers",False))
    require(sha(path) == cfg["sha256"], "image changed")
    return dict(report, sourceSha256=cfg["sha256"], hostImports=0, started=False)
