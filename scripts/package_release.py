"""Reproduce the verified release as an offline ZIP. No installer is run."""
import hashlib
import io
import json
import re
from pathlib import Path
import sys
import zipfile
import xml.etree.ElementTree as ET

sys.path.insert(0,str(Path(__file__).resolve().parent))
import hub_install
import portable_layout
import transfer

def archive(files, *, compression=zipfile.ZIP_DEFLATED):
    stream=io.BytesIO()
    with zipfile.ZipFile(stream,"w",compression=compression) as z:
        for name,body in sorted(files.items()):
            info=zipfile.ZipInfo(name,date_time=(2000,1,1,0,0,0))
            info.create_system=3
            info.external_attr=0o100644<<16
            z.writestr(info,body,compress_type=compression,compresslevel=9 if compression==zipfile.ZIP_DEFLATED else None)
    data=stream.getvalue()
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        if z.namelist()!=sorted(files) or any(z.read(n)!=files[n] for n in files):
            raise ValueError("archive readback failed")
    return data

def _members(names):
    allowed=set(portable_layout.STANDALONE_DOCUMENTS)|{"LICENSE-xlogix","FUNCTIONS.json","ORIGINALS.json","scripts/adapter.mjs"}
    hub_install._names(dict.fromkeys(names,"0"*64))
    for name in names:
        if name in allowed:
            continue
        if not re.fullmatch(r"(?:scripts|tests)/[a-zA-Z_][a-zA-Z_0-9]*\.py",name):
            raise ValueError("unexpected distribution path")
        if re.fullmatch(r"(?i:con|prn|aux|nul|com[0-9]|lpt[0-9])",Path(name).stem):
            raise ValueError("reserved distribution path")


def _sources():
    root=hub_install.ROOT
    for folder in [*reversed(root.parents),root,root/"scripts",root/"tests"]:
        transfer._ordinary(folder,directory=True)
    # Read only the shipped inventory, never paths provided by an edited manifest.
    paths=portable_layout.release_scope.RELEASE_PATHS
    _members(paths)
    files={}
    for name in (*paths,"RELEASE.json"):
        path=root/name
        transfer._ordinary(path)
        files[name]=path.read_bytes()
    return files


_PRIVATE=re.compile(
    r"(?i)(?:[a-z]:[/\\]+(?:users|documents and settings)[/\\]+|/(?:home|Users)/[\w.-]+/|"
    r"[.]codex[/\\]+(?:worktrees|resources)[/\\]+|"
    r"\bgh[pours]_[A-Za-z0-9]{20,}|github_pat_\w{15,}|-----BEGIN [A-Z ]*PRIVATE KEY|"
    r"\b(?:sk|xox[baprs])-[A-Za-z0-9_-]{18,}|AKIA[A-Z0-9]{16}|https?://[^/\s]+:[^/\s]+@|"
    r"\bBearer\s+[A-Za-z0-9_.-]{20,})")


_SVG="{http://www.w3.org/2000/svg}"
_ELEMENTS=set("""svg g defs title desc path line rect circle ellipse polygon polyline text tspan
linearGradient radialGradient stop clipPath marker pattern mask""".split())
_ATTRIBUTES=set("""viewBox width height x y x1 y1 x2 y2 r rx ry cx cy fx fy fr dx dy points d id
opacity transform fill fill-opacity fill-rule stroke stroke-width stroke-linecap stroke-linejoin
stroke-miterlimit stroke-opacity stroke-dasharray stroke-dashoffset clip-path clip-rule clipPathUnits
markerWidth markerHeight markerUnits refX refY orient marker-start marker-mid marker-end
mask maskUnits maskContentUnits gradientUnits gradientTransform spreadMethod offset stop-color
stop-opacity patternUnits patternContentUnits patternTransform preserveAspectRatio
font-family font-size font-weight font-style font-variant text-anchor dominant-baseline
alignment-baseline baseline-shift textLength lengthAdjust letter-spacing word-spacing
paint-order vector-effect shape-rendering text-rendering color role aria-labelledby
aria-describedby aria-hidden aria-label focusable version""".split())
_PAINT={"fill","stroke","marker-start","marker-mid","marker-end","clip-path","mask"}


def _static_svg(body):
    if len(body)>2_000_000:
        raise ValueError("oversize SVG")
    text=body.decode("utf-8")
    if "<!" in text or "<?" in text or "\x00" in text:
        raise ValueError("unsafe SVG declaration")
    try:
        root=ET.fromstring(text)
    except ET.ParseError as exc:
        raise ValueError("invalid SVG") from exc
    if root.tag!=_SVG+"svg" or not root.get("viewBox"):
        raise ValueError("missing SVG viewport")
    ids=set()
    references=set()
    for element in root.iter():
        if not element.tag.startswith(_SVG) or element.tag[len(_SVG):] not in _ELEMENTS:
            raise ValueError("unsafe SVG element")
        for key,value in element.attrib.items():
            if key not in _ATTRIBUTES or "\\" in value or "/*" in value or re.search(r"(?i)(?:data|javascript|https?|file):|@",value):
                raise ValueError("unsafe SVG attribute")
            if key=="id":
                if not re.fullmatch(r"[a-zA-Z_][\w.-]*",value) or value in ids:
                    raise ValueError("invalid SVG identifier")
                ids.add(value)
            if re.search(r"(?i)url\s*\(",value):
                ref=re.fullmatch(r"url\(#([a-zA-Z_][\w.-]*)\)",value)
                if key not in _PAINT or ref is None:
                    raise ValueError("unsafe SVG reference")
                references.add(ref[1])
            if key in ("aria-labelledby","aria-describedby"):
                references.update(value.split())
    if not references<=ids:
        raise ValueError("missing SVG reference")


# Only these reviewed raster originals are part of the public distribution.
_MEDIA = {'assets/architecture.png': '7f67e4fe0932410e19a5826af945a7f70a49b72018e27f21123935e36b19a55f', 'assets/demo.gif': 'c8726fe23204a1bc31ac51e88f6a1fdfdb4291846f4f3bd640eae0ec6b592613', 'assets/hero.de.png': 'ca20073bc433f098468a327049d1006f54e60870255843df92142b29c9c30e22', 'assets/hero.png': '7b217759551b08ad14fa689ca3c3760c1c58679cc31793a32ab01e04b5c684d7', 'assets/steps.de.png': '7a8bfcc07d3d0ee9cc36bcf9a977e6e0b77f27914801b11877d8b81e184e35c1', 'assets/steps.png': '48beddc1f3f84d16cc038f43d420a3ed68c1d658ea8ac6a1156402de4b1e57a7'}

def validate_public_files(files):
    for name in portable_layout.STANDALONE_DOCUMENTS:
        if name in _MEDIA:
            if hashlib.sha256(files.get(name,b'')).hexdigest()!=_MEDIA[name]:
                raise ValueError("unapproved release artwork: "+name)
            continue
        if name not in files or not files[name].decode("utf-8").strip():
            raise ValueError("missing public document: "+name)
        if name.endswith(".svg"):
            _static_svg(files[name])
    if hashlib.sha256(files["LICENSE"]).hexdigest()!="8ee2537ed693208ecc30b841bfc49525e370954dbf0deb9bc16d9b5710dc3692":
        raise ValueError("changed product license")


def release_archive(files):
    """Check all bytes, including the index, before opening a destination."""
    import migrate
    pins={name:hashlib.sha256(body).hexdigest() for name,body in files.items() if name!="RELEASE.json"}
    _members(pins)
    if portable_layout.STANDALONE and set(pins)!=set(portable_layout.release_scope.RELEASE_PATHS):
        raise ValueError("release inventory changed")
    required={"LICENSE-xlogix","SKILL.md","README.md","THIRD_PARTY.md","scripts/thread_identity.py",
              "scripts/migrate.py","scripts/package_release.py","scripts/release_scope.py"}
    if not required<=pins.keys() or pins["LICENSE-xlogix"]!="ef438113f9dc5649ce259e4907f5b29d59877c898dcabd251c00d8c0789a438d":
        raise ValueError("incomplete distribution or changed license")
    expected=dict(schema=1,name=hub_install.NAME,version=migrate.VERSION,license='MIT',files=pins)
    if files.get("RELEASE.json")!=(json.dumps(expected,sort_keys=True,indent=2)+"\n").encode():
        raise ValueError("release inventory mismatch")
    validate_public_files(files)
    for name,body in files.items():
        if name in _MEDIA:
            continue
        text=body.decode("utf-8")
        if "\0" in text or _PRIVATE.search(text):
            raise ValueError("unexpected binary or sensitive content")
    # DEFLATE streams can differ across zlib versions. Preserve the compressed
    # archive() default for existing transcript packages and their prior digests.
    return archive(files,compression=zipfile.ZIP_STORED)


def _destination(raw):
    destination=portable_layout.local_path(str(Path(raw).absolute()))
    if (re.match(r"(?i)^(?:con|prn|aux|nul|com[0-9¹²³]|lpt[0-9¹²³]) *\.",destination.name)
        or destination.suffix.lower()!=".zip" or destination.drive.startswith("\\\\")
        or str(destination).startswith("//") or destination.is_relative_to(hub_install.ROOT)
        or any(p in (".","..") or p.endswith((" ",".")) or ":" in p or "\\" in p
               or re.search(r"[\x00-\x1f]",p) for p in destination.parts[1:])):
        raise ValueError("use a new local ZIP outside this release")
    for folder in reversed(destination.parents):
        transfer._ordinary(folder,directory=True)
    if destination.parent.resolve(strict=True)!=destination.parent:
        raise ValueError("use a direct destination")
    if any(destination.is_relative_to(p) for p in portable_layout.profiles()):
        raise ValueError("keep the archive outside client profiles")
    return destination


def main():
    if len(sys.argv)!=2:raise SystemExit("Pass a new .zip file outside the source tree.")
    destination=_destination(sys.argv[1])
    files=_sources()
    data=release_archive(files)
    with destination.open("xb") as f:f.write(data)
    transfer._ordinary(destination)
    if destination.read_bytes()!=data:raise ValueError("destination mismatch")
    print(hashlib.sha256(data).hexdigest(),len(files),"files")


if __name__=="__main__":main()
