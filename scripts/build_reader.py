"""Build the optional Windows x64 offline reader with pinned Git blobs and local Cargo archives.

The embedded Cargo.lock is data generated from local compatible crates. The
upstream lockfiles include CLIs, SQLite writers and other excluded platforms.
Run with Python -I -B, originalRoot and a new absolute hub-transcript-320.exe
destination outside profiles and source trees. No installation. Set directories
MEGAHUB_RUST_BIN (Rust 1.98.1 x86_64-pc-windows-gnu), MEGAHUB_MINGW_BIN
(llvm-mingw-20261215-ucrt-x86_64) and MEGAHUB_CARGO_REGISTRY (index + cache)
to override the preinstalled user defaults. Use a trusted local toolchain only.
Build paths are remapped, but a different linker or toolchain layout can still
change the result. Unrecognized executable bytes are never exported.
"""
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import tomllib

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"scripts"))
import original_matrix
import portable_layout as layout
from native import windows_root, sha, require, clean
from transfer import _git, _directory, _path, _ordinary

PIN = "6818fe00bbdf949791ba723add45d19b8b1f04a3751e9d164573778e0d7313e5"
REV = {
    "inmzhang/transession": "45ae2353132a840286dc53a0f3320bb9aa21db04",
    "nimishgj/agentswap": "9ab2650bd62b85f5d5a64697409ec88eac36ef50"
}
MANIFEST = '''[package]
name="hub_transcript"
version="1.0.0"
edition="2024"
[dependencies]
serde_json="=1.0.149"
serde={version="=1.0.228",features=["derive"]}
chrono={version="=0.4.44",default-features=false,features=["now","serde"]}
uuid={version="=1.23.4",features=["v4","v7"]}
anyhow="=1.0.103"
[profile.dev]
incremental=false
debug=0
'''
MAIN = r"""
#![allow(dead_code,unused_imports,unused_variables)]
mod ir;
mod formats;
mod swap_codex;
mod swap_claude;
mod swap_gemini;
use anyhow::{Result,ensure,bail};
use std::io::{BufReader,BufRead};
use std::path::Path;
use std::fs::File;
use serde_json::json;

// agentswap does not model image blocks. A fallback is valid only when
// the same record would otherwise be representable and the second reader
// retained every image source, in order, for the matching message role.
fn image_row(line: &str, images: &mut Vec<(String, serde_json::Value)>) -> Result<()> {
    use serde_json::Value;
    let mut row: Value = serde_json::from_str(line)?;
    let role = row["type"].as_str().unwrap_or("").to_owned();
    ensure!(matches!(role.as_str(), "user"|"assistant")
        && row["message"]["role"] == role
        && row["sessionId"].as_str().is_some_and(|s| !s.trim().is_empty())
        && ["isMeta", "isSidechain"].iter().all(|&k|
            row.get(k).is_none_or(|v| v.as_bool()==Some(false))), "image message");
    let start = images.len();
    let blocks = row["message"]["content"].as_array_mut()
        .ok_or_else(||anyhow::anyhow!("image content"))?;
    for block in blocks.iter().filter(|v| v["type"]=="image") {
        let src=&block["source"];
        let valid=match src["type"].as_str() {
            Some("base64") => {
                let data=src["data"].as_str().unwrap_or("");
                let body=data.trim_end_matches('=');
                src["media_type"].as_str().is_some_and(|s|
                    matches!(s,"image/png"|"image/jpeg"|"image/gif"|"image/webp"))
                    && !body.is_empty() && data.len()%4==0 && data.len()-body.len()<=2
                    && body.bytes().all(|c| c.is_ascii_alphanumeric() || matches!(c,b'+'|b'/'))
            },
            // The upstream projection can temporarily mark local paths as
            // URLs. They are inert references, handled by the normalizer.
            Some("url") => src["url"].as_str().is_some_and(|s| !s.trim().is_empty()),
            _ => false,
        };
        ensure!(valid, "image source");
        let mut data=block.clone();
        data.as_object_mut().unwrap().remove("type");
        images.push((role.clone(),data));
    }
    ensure!(images.len()>start, "unknown Claude entry");
    // Validate the actual envelope and all remaining blocks against agentswap.
    // This copy never enters the transcript, the IR or the record counters.
    blocks.retain(|v| v["type"]!="image");
    serde_json::from_value::<swap_claude::ClaudeEvent>(row)?;
    Ok(())
}

fn check_images(session: &ir::UniversalSession,
                expected: &[(String, serde_json::Value)]) -> Result<()> {
    let mut pos=0;
    for event in &session.events {
        if let ir::SessionEvent::Message(msg)=event {
            for block in msg.blocks.iter().filter(|b| b.kind=="image") {
                let (role, data)=expected.get(pos)
                    .ok_or_else(||anyhow::anyhow!("unexpected image"))?;
                ensure!(role==&msg.role && block.data.as_ref()==Some(data), "image content drift");
                pos+=1;
            }
        }
    }
    ensure!(pos==expected.len(), "image loss");
    Ok(())
}

fn parse(path: &Path, kind: &str, session: Option<&ir::UniversalSession>) -> Result<(usize,usize)> {
    if kind=="gemini" {
        let session = swap_gemini::parse_session(&std::fs::read(path)?)?;
        let results = session.messages.iter().flat_map(|m| &m.tool_calls)
            .filter(|t| swap_gemini::extract_tool_output(t).is_some()).count();
        return Ok((session.messages.len(),results));
    }
    let mut count=0;
    let mut skipped=0;
    let mut images=Vec::new();
    let mut unknown=false;
    for line in BufReader::new(File::open(path)?).lines() {
        let line=line?;
        let valid=match kind {
            "codex" => swap_codex::parse_event(&line).is_some(),
            "claude" => match swap_claude::parse_event(&line) {
                Some(event) => {
                    unknown |= !matches!(event.event_type.as_str(),
                        "user"|"assistant"|"system"|"summary"|"attachment"|"mode"|"last-prompt"|
                        "file-history-snapshot"|"permission-mode"|"queue-operation"|"progress"|
                        "ai-title"|"custom-title"|"agent-name"|"agent-color"|"tag"|"pr-link"|
                        "compact-boundary"|"hook_progress"|"result"|"saved_hook_context");
                    true
                },
                None => {
                    if session.is_some() { image_row(&line, &mut images)?; }
                    false
                }
            },
            _ => false
        };
        if !valid { skipped+=1; }
        count+=1;
    }
    if !images.is_empty() {
        ensure!(!unknown, "unknown record next to image");
        check_images(session.unwrap(), &images)?;
    } else {
        ensure!(count>skipped,"no recognized record");
    }
    Ok((count,skipped))
}
fn main() -> Result<()> {
    let source=std::env::args().nth(1).unwrap();
    let target=std::env::args().nth(2).unwrap();
    let input=Path::new("work/input");
    let ir=Path::new("work/events.json");
    let output=Path::new("work/target.jsonl");
    let receipt=Path::new("work/readback.json");
    ensure!(!ir.exists() && !output.exists() && !receipt.exists(), "occupied");
    if target=="parse" {
        let (records,tools)=parse(input,&source,None)?;
        ensure!(records>0,"empty");
        println!("{}", json!({"records":records,"toolOutputs":tools}));
        return Ok(());
    }
    let session=match source.as_str() {
        "codex"=>formats::codex::load(input)?,
        "claude"=>formats::claude::load(input)?,
        "ir"=>formats::load_ir(input)?,
        _=>bail!("unsupported")
    };
    ensure!(session.ir_version=="transession/v1" && !session.events.is_empty(),"IR");
    let (records,tools)=if source=="ir" {(1,0)} else {parse(input,&source,Some(&session))?};
    ensure!(records>0,"empty");
    formats::write_ir(&session,ir)?;
    let rebound=formats::load_ir(ir)?;
    ensure!(serde_json::to_value(&session)?==serde_json::to_value(&rebound)?,"IR drift");
    let mut checked=0;
    let mut missed=0;
    if target!="ir" {
        let second=match target.as_str() {
            "codex"=>{formats::codex::write(&rebound,output)?;formats::codex::load(output)?},
            "claude"=>{formats::claude::write(&rebound,output)?;formats::claude::load(output)?},
            _=>bail!("unsupported")
        };
        (checked,missed)=parse(output,&target,Some(&second))?;
        formats::write_ir(&second,receipt)?;
    }
    println!("{}",json!({"records":records,"events":session.events.len(),"targetRecords":checked,"unsupported":tools,"targetUnsupported":missed}));
    Ok(())
}
"""


def sources(root, dst):
    for repo, rev in REV.items():
        row=original_matrix._catalogue()["sources"][repo]
        require(row["license"]=="MIT" and row["revision"]==rev, "unexpected Rust original")
        original_matrix._verify(root,repo,row,False)
        def read(name):
            return _git(root/repo.replace("/","--"),"cat-file","blob",rev+":"+name).decode()
        if repo.startswith("nimishgj/"):
            for agent in ("claude","codex","gemini"):
                value=read(f"crates/agentswap-{agent}/src/parser.rs")
                (dst/f"swap_{agent}.rs").write_bytes(value.encode())
            continue
        # Keep the actual reader, IR and serializers. Exclude command discovery,
        # launcher, profile search, native history, SQLite and CLI dependencies.
        ir=read("src/ir.rs").replace("use clap::ValueEnum;", "").replace(", ValueEnum)",")")
        (dst/"ir.rs").write_bytes(ir.encode())
        fmt=dst/"formats"
        fmt.mkdir()
        mod=read("src/formats/mod.rs")
        start=mod[:mod.index("#[derive(Debug)]")].replace("mod claude;", "pub mod claude;")
        start=start.replace("mod codex;", "pub mod codex;").replace("use std::process::Command;", "")
        api=mod[mod.index("pub fn write_ir("):mod.index("pub fn materialize(")]
        constants="\n".join(line for line in mod.splitlines() if line.startswith("const ") and "VERSION_FALLBACK" in line)
        fallback="""\nfn codex_cli_version()->&'static str {CODEX_CLI_VERSION_FALLBACK}
fn claude_cli_version()->&'static str {CLAUDE_CODE_VERSION_FALLBACK}\n"""
        utils=mod[mod.index("pub(crate) fn write_json_line("):].split("#[cfg(test)]")[0]
        (fmt/"mod.rs").write_bytes((start+api+constants+fallback+utils).encode())
        for agent in ("codex","claude"):
            text=read("src/formats/"+agent+".rs")
            text=text.split("/// Codex lists resumable threads")[0].split("#[cfg(test)]")[0]
            text=text.replace("use rusqlite::{Connection, params};","").replace("Datelike, Local, ","")
            text=(text[:text.index("    let native_store =")]+"    let session_file = output.to_path_buf();\n"+
                  text[text.index("    if let Some(parent) = session_file.parent()"):])
            text=text[:text.index("    if native_store {")]+text[text.index("    Ok(session_file)"):]
            require(not any(s in text for s in ("Connection::","Command::","native_store","std::env")), "host action")
            (fmt/(agent+".rs")).write_bytes(text.encode())
    (dst/"main.rs").write_bytes(MAIN.encode())


def image_check(reader, base):
    """Check only the pinned binary with a synthetic one-pixel PNG."""
    import json
    system_root = windows_root("Reader image check")
    require(sha(reader) == PIN, "binary drift")
    source = dict(type="base64", media_type="image/png",
                  data="iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGNwdHIGAAGOAMeiJ7W5AAAAAElFTkSuQmCC")
    image = dict(type="image", source=source)
    for i, blocks in enumerate(([image], [image, {"type": "unknown"}])):
        home = base/("test-image-" + str(i))
        work = home/"work"
        work.mkdir(parents=True)
        record = dict(type="user", sessionId="isolated", message=dict(role="user", content=blocks))
        (work/"input").write_bytes(json.dumps(record).encode() + b"\n")
        env = dict(SystemRoot=system_root, HOME=str(home), USERPROFILE=str(home),
                   TEMP=str(home), TMP=str(home))
        result = subprocess.run([reader, "claude", "codex"], cwd=home, env=env, timeout=15,
                                stdin=subprocess.DEVNULL, capture_output=True)
        if i:
            require(result.returncode != 0 and not (work/"events.json").exists(), "unexpected block")
            continue
        require(result.returncode == 0 and json.loads(result.stdout)["unsupported"] == 1,
                "image parser coverage")
        event, = json.loads((work/"events.json").read_bytes())["events"]
        block, = event["blocks"]
        require(block["kind"] == "image" and block["data"]["source"] == source,
                "image bytes changed")
        require(source["data"].encode() in (work/"readback.json").read_bytes(), "image loss")


def _local(value):
    # Reject UNC, device paths and mapped network shares before resolving.
    import ctypes
    path = Path(value)
    require(os.name == "nt" and path.is_absolute() and len(path.drive) == 2
            and path.drive[0].isalpha() and path.drive[1] == ":"
            and not any(ch in str(path) for ch in ";=")
            and ctypes.windll.kernel32.GetDriveTypeW(path.anchor) in (2, 3),
            "direct local Windows volume required")
    return _path(str(path))


def _settings(originals, dest):
    root, dest = _local(originals), _local(dest)
    require(dest.name == "hub-transcript-320.exe", "expected hub-transcript-320.exe")
    _directory(dest.parent)
    require(not os.path.lexists(dest), "a new executable is required")
    home = Path.home()
    def folder(key, default):
        path = clean(_local(os.environ.get("MEGAHUB_" + key, default)))
        require(path.is_dir(), "expected installed directory for " + key)
        return path
    tools = folder("RUST_BIN", home/".rustup/toolchains/1.98.1-x86_64-pc-windows-gnu/bin")
    mingw = folder("MINGW_BIN", home/".local/opt/llvm-mingw-20261215-ucrt-x86_64/bin")
    registry = folder("CARGO_REGISTRY", home/".cargo/registry")
    root = clean(root)
    require(root.is_dir() and not any(dest.is_relative_to(p)
            for p in (root, tools, mingw, registry, Path(__file__).resolve().parents[1])),
            "separate build output from inputs and installed code")
    return root, dest, tools, mingw/"gcc.exe", registry


def _export(reader, dest):
    _ordinary(reader)
    data = reader.read_bytes()
    require(hashlib.sha256(data).hexdigest() == PIN, "binary drift before export")
    _directory(dest.parent)
    with dest.open("xb") as f:
        f.write(data)
    require(sha(dest) == PIN, "binary readback drift")
    return PIN


def build(originals, dest):
    system_root = windows_root("Reader build")
    root, dest, tools, gcc, registry = _settings(originals, dest)
    cargo=tools/"cargo.exe"
    rustc=tools/"rustc.exe"
    require(sha(cargo)=="135cb112917fc079b0f286ddffcd1f45a3435a620fcf4331f952f137ff176945"
            and sha(rustc)=="7ad76e93c15b06e41b0a6ef538bf3c0467c0b497638c1d9c9de2566d299d876e"
            and sha(gcc)=="40c541726fcbe8ebb78f54f13c0a5303b82ce20d0b192ab18a6034444ef852ed", "tool drift")
    with tempfile.TemporaryDirectory(dir=dest.parent) as tmp:
        base=Path(tmp)
        local=base/"cargo"
        env={"SystemRoot": system_root, "WINDIR": system_root}
        for parent in base.parents:
            for name in ("config","config.toml"):
                require(not os.path.lexists(parent/".cargo"/name), "inherited Cargo config")
        env.update(PATH=os.pathsep.join(map(str,[tools,gcc.parent,Path(env["SystemRoot"])/"System32"])),
                   CARGO_HOME=str(local),CARGO_NET_OFFLINE="true",RUSTC=str(rustc),TEMP=tmp,TMP=tmp,
                   USERPROFILE=tmp,HOME=tmp,CARGO_TARGET_X86_64_PC_WINDOWS_GNU_LINKER=str(gcc),
                   CARGO_ENCODED_RUSTFLAGS="\x1f".join(["-Clink-self-contained=yes",
                   "-Clink-arg=-Wl,--no-insert-timestamp",f"--remap-path-prefix={base}=offline"]))
        prefix="index.crates.io-1949cf8c6b5b557f"
        index=Path("index")/prefix
        archives=Path("cache")/prefix
        (base/"Cargo.toml").write_bytes(MANIFEST.encode())
        (base/"Cargo.lock").write_bytes(LOCK.encode())
        require(sha(base/"Cargo.lock")=="2e561648f211c71157f50fd42399fdf6cabe18addbfc3923632583811df9f90b","Cargo lock drift")
        needed={index/"config.json"}
        checksums={}
        for pkg in tomllib.loads(LOCK)["package"]:
            if "checksum" not in pkg:
                continue
            name=pkg["name"]
            shard="3/"+name[0] if len(name)==3 else name[:2]+"/"+name[2:4]
            needed.add(index/".cache"/shard/name)
            if name in WINDOWS:
                rel=archives/(name+"-"+pkg["version"]+".crate")
                require(sha(registry/rel)==pkg["checksum"],"crate drift")
                needed.add(rel)
                checksums[rel]=pkg["checksum"]
        for rel in needed:
            target=local/"registry"/rel
            target.parent.mkdir(exist_ok=True,parents=True)
            shutil.copyfile(clean(registry/rel),target)
            if rel in checksums:
                require(sha(target)==checksums[rel], "copied crate drift")
        folder=base/"src"
        folder.mkdir()
        sources(root,folder)
        proc=subprocess.run([cargo,"build","--frozen","--quiet","-j","2"],cwd=base,env=env,
                            capture_output=True,timeout=240)
        if proc.returncode:
            raise RuntimeError("offline build failed: verify the pinned toolchain and local Cargo cache"
                               if layout.STANDALONE else proc.stderr.decode(errors="replace")[-1700:])
        image_check(base/"target/debug/hub_transcript.exe", base)
        return _export(base/"target/debug/hub_transcript.exe", dest)


WINDOWS=set("""anyhow chrono num-traits autocfg serde serde_core serde_derive proc-macro2 unicode-ident
quote syn serde_json itoa memchr zmij uuid getrandom cfg-if""".split())
LOCK = '''# This file is automatically @generated by Cargo.
# It is not intended for manual editing.
version = 4

[[package]]
name = "anyhow"
version = "1.0.103"
source = "registry+https://github.com/rust-lang/crates.io-index"
checksum = "2a4385e2e34eb35d6b3efe798b9eb88096925d87726c0798709bf56d9ed84af3"

[[package]]
name = "autocfg"
version = "1.5.1"
source = "registry+https://github.com/rust-lang/crates.io-index"
checksum = "f2032f911046de80f0a198e0901378627c33f59ea0ac00e363d481118bd70a53"

[[package]]
name = "bumpalo"
version = "3.20.3"
source = "registry+https://github.com/rust-lang/crates.io-index"
checksum = "72f5acc6cb2ba439de613abc23857ec3d78374d8ed5ac84e9d11336e87da8649"

[[package]]
name = "cfg-if"
version = "1.0.5"
source = "registry+https://github.com/rust-lang/crates.io-index"
checksum = "4e7648175b45a9a48536d676f68d918270699102aa8dab5496df06904c914600"

[[package]]
name = "chrono"
version = "0.4.44"
source = "registry+https://github.com/rust-lang/crates.io-index"
checksum = "c673075a2e0e5f4a1dde27ce9dee1ea4558c7ffe648f576438a20ca1d2acc4b0"
dependencies = [
 "num-traits",
 "serde",
]

[[package]]
name = "getrandom"
version = "0.4.3"
source = "registry+https://github.com/rust-lang/crates.io-index"
checksum = "300e883d756b2e4ec94e02791f39b04b522276138852cfc41d9fb7e904106099"
dependencies = [
 "cfg-if",
 "libc",
 "r-efi",
]

[[package]]
name = "hub_transcript"
version = "1.0.0"
dependencies = [
 "anyhow",
 "chrono",
 "serde",
 "serde_json",
 "uuid",
]

[[package]]
name = "itoa"
version = "1.0.19"
source = "registry+https://github.com/rust-lang/crates.io-index"
checksum = "3bd1574e617a9a6c1f8f8181bd7e841e1f20e4277607ef28945765188d6284d4"

[[package]]
name = "js-sys"
version = "0.3.95"
source = "registry+https://github.com/rust-lang/crates.io-index"
checksum = "2964e92d1d9dc3364cae4d718d93f227e3abb088e747d92e0395bfdedf1c12ca"
dependencies = [
 "once_cell",
 "wasm-bindgen",
]

[[package]]
name = "libc"
version = "0.2.191"
source = "registry+https://github.com/rust-lang/crates.io-index"
checksum = "65cd87c9a6d60536580b316ad985726104730a5151c99845f2490428ef91240a"

[[package]]
name = "memchr"
version = "2.8.3"
source = "registry+https://github.com/rust-lang/crates.io-index"
checksum = "cf8baf1c55e62ffcace7a9f06f4bd9cd3f0c4beb022d3b367256b91b87513d98"

[[package]]
name = "num-traits"
version = "0.2.19"
source = "registry+https://github.com/rust-lang/crates.io-index"
checksum = "071dfc062690e90b734c0b2273ce72ad0ffa95f0c74596bc250dcfd960262841"
dependencies = [
 "autocfg",
]

[[package]]
name = "once_cell"
version = "1.21.4"
source = "registry+https://github.com/rust-lang/crates.io-index"
checksum = "9f7c3e4beb33f85d45ae3e3a1792185706c8e16d043238c593331cc7cd313b50"

[[package]]
name = "proc-macro2"
version = "1.0.107"
source = "registry+https://github.com/rust-lang/crates.io-index"
checksum = "985e7ec9bb745e6ce6535b544d84d6cd6f7ad8bd711c398938ae983b91a766d9"
dependencies = [
 "unicode-ident",
]

[[package]]
name = "quote"
version = "1.0.47"
source = "registry+https://github.com/rust-lang/crates.io-index"
checksum = "1fbf4db142a473a8d80c26bbf18454ed458bf8d26c8219c331daecfdbd079001"
dependencies = [
 "proc-macro2",
]

[[package]]
name = "r-efi"
version = "6.0.0"
source = "registry+https://github.com/rust-lang/crates.io-index"
checksum = "f8dcc9c7d52a811697d2151c701e0d08956f92b0e24136cf4cf27b57a6a0d9bf"

[[package]]
name = "rustversion"
version = "1.0.23"
source = "registry+https://github.com/rust-lang/crates.io-index"
checksum = "cf54715a573b99ac80df0bc206da022bcd442c974952c7b9720069370852e21f"

[[package]]
name = "serde"
version = "1.0.228"
source = "registry+https://github.com/rust-lang/crates.io-index"
checksum = "9a8e94ea7f378bd32cbbd37198a4a91436180c5bb472411e48b5ec2e2124ae9e"
dependencies = [
 "serde_core",
 "serde_derive",
]

[[package]]
name = "serde_core"
version = "1.0.228"
source = "registry+https://github.com/rust-lang/crates.io-index"
checksum = "41d385c7d4ca58e59fc732af25c3983b67ac852c1a25000afe1175de458b67ad"
dependencies = [
 "serde_derive",
]

[[package]]
name = "serde_derive"
version = "1.0.228"
source = "registry+https://github.com/rust-lang/crates.io-index"
checksum = "d540f220d3187173da220f885ab66608367b6574e925011a9353e4badda91d79"
dependencies = [
 "proc-macro2",
 "quote",
 "syn",
]

[[package]]
name = "serde_json"
version = "1.0.149"
source = "registry+https://github.com/rust-lang/crates.io-index"
checksum = "83fc039473c5595ace860d8c4fafa220ff474b3fc6bfdb4293327f1a37e94d86"
dependencies = [
 "itoa",
 "memchr",
 "serde",
 "serde_core",
 "zmij",
]

[[package]]
name = "syn"
version = "2.0.119"
source = "registry+https://github.com/rust-lang/crates.io-index"
checksum = "872831b642d1a07999a962a351ed35b955ea2cfc8f3862091e2a240a84f17297"
dependencies = [
 "proc-macro2",
 "quote",
 "unicode-ident",
]

[[package]]
name = "unicode-ident"
version = "1.0.27"
source = "registry+https://github.com/rust-lang/crates.io-index"
checksum = "a2c754d6c33795a1c324727428e5a7dedb5b06195f9890bdbcba760d3e246563"

[[package]]
name = "uuid"
version = "1.23.4"
source = "registry+https://github.com/rust-lang/crates.io-index"
checksum = "bf80a72845275afea99e7f2b434723d3bc7e38470fcd1c7ed39a599c73319a53"
dependencies = [
 "getrandom",
 "js-sys",
 "wasm-bindgen",
]

[[package]]
name = "wasm-bindgen"
version = "0.2.118"
source = "registry+https://github.com/rust-lang/crates.io-index"
checksum = "0bf938a0bacb0469e83c1e148908bd7d5a6010354cf4fb73279b7447422e3a89"
dependencies = [
 "cfg-if",
 "once_cell",
 "rustversion",
 "wasm-bindgen-macro",
 "wasm-bindgen-shared",
]

[[package]]
name = "wasm-bindgen-macro"
version = "0.2.118"
source = "registry+https://github.com/rust-lang/crates.io-index"
checksum = "eeff24f84126c0ec2db7a449f0c2ec963c6a49efe0698c4242929da037ca28ed"
dependencies = [
 "quote",
 "wasm-bindgen-macro-support",
]

[[package]]
name = "wasm-bindgen-macro-support"
version = "0.2.118"
source = "registry+https://github.com/rust-lang/crates.io-index"
checksum = "9d08065faf983b2b80a79fd87d8254c409281cf7de75fc4b773019824196c904"
dependencies = [
 "bumpalo",
 "proc-macro2",
 "quote",
 "syn",
 "wasm-bindgen-shared",
]

[[package]]
name = "wasm-bindgen-shared"
version = "0.2.118"
source = "registry+https://github.com/rust-lang/crates.io-index"
checksum = "5fd04d9e306f1907bd13c6361b5c6bfc7b3b3c095ed3f8a9246390f8dbdee129"
dependencies = [
 "unicode-ident",
]

[[package]]
name = "zmij"
version = "1.0.23"
source = "registry+https://github.com/rust-lang/crates.io-index"
checksum = "29666d0abbfad1e3dc4dcf6144730dd3a3ab225bbbdac83319345b1b44ccfc1b"
'''

if __name__=="__main__":
    print(build(*sys.argv[1:]))
