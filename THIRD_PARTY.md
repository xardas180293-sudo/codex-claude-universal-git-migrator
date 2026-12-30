# Third-party notices

Thomas Duringer licenses the original MegaHub software and its accompanying documentation under the [MIT License](LICENSE). Keep both the product license and the separate [xlogix notice](LICENSE-xlogix) with the complete distribution, including installed copies.

The product license covers no external program, service, account, model, input archive or user data. You need permission to access, copy and transfer each project or conversation you process. Optional tools keep their own terms.

## Artwork and names

Thomas Duringer of Draconis Labs supplied the MegaHub RC6 architecture diagram. The repository includes the editable SVG and the release includes the PNG rendered from it. The logos are trademarks of their respective owners. The MegaHub MIT license does not grant rights to those marks.

The Linux penguin comes from [Inkscape’s Tux artwork](https://gitlab.com/inkscape/inkscape/-/blob/master/share/branding/tux.svg). Larry Ewing created Tux with GIMP. The [vector artwork and copyright notice](https://www.home.unix-ag.org/simon/penguin/) credit Larry Ewing and Simon Budig, with Anja Gerwinski credited for the alternate version. Tux is freely redistributable with attribution and retention of the copyright notice. Keep this notice with the diagram.

The diagram incorporates [LobeHub brand icons](https://github.com/lobehub/lobe-icons/tree/c71762f85b4eb965f369de91a1063cd5cebbd623/packages/static-svg/icons). The following terms apply to the icon artwork.

~~~text
MIT License
Copyright (c) 2023 LobeHub
Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:
The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.
THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
~~~

Thomas Duringer of Draconis Labs supplied the V2 gold dragon banners in English and German and the linked architecture diagram. The mobile banners and social preview use the same artwork. The repository retains the original SVGs and the public credits embedded in the SVG and PNG files. The GitHub mark belongs to GitHub.

Claude generated the process diagrams for this project with a Python drawing script. Codex adapted those diagrams for smaller screens and rendered the PNGs. The original lettering uses outlines from Grenze and Hanken Grotesk (SIL Open Font License 1.1). The Windows demonstration renders selected command output from a synthetic project in Ubuntu Mono (Ubuntu Font Licence 1.0). Earlier recordings used DejaVu Sans Mono. No font files are distributed.

Universal Migration MegaHub is an independent Draconis Labs project. Names including Anthropic, OpenAI, Google, Cursor, GitHub, Docker and PostgreSQL identify tools or platforms. Their owners have no implied affiliation with or endorsement of this project.

## Included third-party source

The identity reader in `scripts/thread_identity.py` adapts lines 12–40 of [xlogix/thread-project-linker-skill, revision 3d8c8ef](https://github.com/xlogix/thread-project-linker-skill/blob/3d8c8ef7714068cca3d5d7cb4cb8fd837d769ca0/scripts/reassign_thread.py#L12-L40). Copyright © 2026 xlogix. Its [MIT license](LICENSE-xlogix) is included verbatim. Retain the attribution in the reader and the full notice with copies or substantial portions of the adaptation. The original profile writer is excluded.

## Runtime dependencies

The archive includes project source, tests, documentation, release metadata and the attributed adaptation above. Catalogue references and program fingerprints identify external projects. They grant no redistribution rights. It contains no interpreter, wheels, native libraries, external repositories, model data or downloaded binaries. Python 3.12 or 3.13 and its SQLite module are host dependencies. Git is required for worktree and skill operations. Packaging uses the Python standard library. Use the same Python and zlib builds for byte-identical ZIP comparisons. Verify the archive digest against an independently retained value. The included manifest checks consistency and provides no publisher signature.

Encrypted session transfers use the separately installed [cryptography](https://github.com/pyca/cryptography) package. The optional JavaScript adapter requires a separately installed compatible Node.js runtime. No npm dependency tree is bundled. The optional still-image import uses [Pillow](https://github.com/python-pillow/Pillow). Python wheels, native dependencies, codecs, OpenSSL and other transitive runtime components are outside this archive. Review the precise builds and applicable notices before supplying any runtime separately.

## Optional integrations

Some diagnostic or recovery paths can use a compatible Codex application server, Git LFS, WinGet, PostgreSQL utilities, Restic, Kopia, chezmoi, AgentSync or skillshare. Each must be obtained under its own terms. Install external programs separately. Check their provenance, versions and applicable terms before enabling an integration. Discovery alone does not authorize execution. Pinned tools require the matching release and, where checked, its license file. The reference environment uses `MEGAHUB_BACKUP` for the separate backup-tool directory, `MEGAHUB_POSTGRES` for the utilities directory and `MEGAHUB_RUNTIME` and `MEGAHUB_DEPENDENCIES` for optional local program roots. Use direct absolute directories. No download or global installer runs automatically. The basic installation works without these optional programs.

## Optional source-bound features

The catalogue files contain repository identifiers, revision and file pins, integration metadata and scope descriptions. The optional JavaScript adapter loads an independently installed txcript package and pass-the-thread files. Source audits can also read the separately installed claude-sesh-mover, bohdanpodvirnyi/agent-session-bridge, unabridged and agentcarry modules. These dependencies are external to this archive. Session readers, project scanners and repair helpers likewise require separate matching installations or checkouts.

The optional reader recipe references [transession](https://github.com/inmzhang/transession) and [agentswap](https://github.com/nimishgj/agentswap) at the revisions in `scripts/build_reader.py`. The recipe and dependency lock data ship without those repositories, their compiled code, the Cargo registry or build tools. Keep their license notices and review the exact dependency tree before distributing a separately built reader.

## User-supplied agent-migrator and generated files

The standalone archive omits [builderpepc/agent-migrator at b7ff78e](https://github.com/builderpepc/agent-migrator/tree/b7ff78e607fcc66a4c4da2c404c1f617f673e649). Its [upstream license](https://github.com/builderpepc/agent-migrator/blob/b7ff78e607fcc66a4c4da2c404c1f617f673e649/LICENSE) is Creative Commons Attribution-ShareAlike 4.0 International. Ordinary project copies and basic installation do not require this checkout.

Some optional operations **execute selected upstream Python code**. Supply a trusted local checkout only if you intend to use these operations. MegaHub verifies the revision and source digests, extracts selected definitions and compiles them in memory. A digest check does not sandbox the code.

| Selected operation | External code used |
| --- | --- |
| [Codex patch extraction and Gemini rewinds](scripts/transcript_archive.py) | Patch parsing and rewind helpers from the Codex and Gemini adapters |
| [Cursor transcript reading](scripts/transcript_cursor.py) | Reader functions and associated constants from the Cursor adapter |
| [Cursor restore verification](scripts/cursor_restore.py) | Listing and registry helpers from that same adapter |

Keep the following rights separate when sharing a result.

- **Your material.** Archives, attachments, database rows, transcripts and extracted patches can contain third-party code or private information. Check the original permissions and redact sensitive data before sharing. Running an adapter alone does not determine the license of every output.
- **Covered material.** If you share upstream material, including excerpts in a generated file, follow the [CC BY-SA 4.0 conditions](https://creativecommons.org/licenses/by-sa/4.0/legalcode.en#s3). Retain supplied credits, copyright and license notices, disclaimer and source links where practicable. Identify modifications and keep earlier modification notices. Include the license text or link.
- **Adaptations.** When sharing adapted material, use CC BY-SA 4.0 or another license permitted by its ShareAlike clause for your contributions. Avoid terms or technical restrictions that prevent recipients from exercising the licensed rights. MegaHub's MIT license cannot replace those obligations.

Whether a particular combined distribution or generated file contains protected upstream expression or constitutes an adaptation depends on its contents and applicable law. If this is unclear, keep the affected code or artifact out of distribution until its status is resolved.

## Reading the external source pins

Use [ORIGINALS.json](ORIGINALS.json) for the full source revisions. Match the exact repository name under `sources` to its `revision` and `integration22.license`, or use the named record in `additional22`. A source revision identifies the reviewed source. Check the actual executable, package version, dependency lock and license files separately. A `nativeConsumer` flag records integration history only. Reference-only entries such as `tomimor/skills` supply no code to this package. Entries marked unresolved, NOASSERTION, metadata-only or requiring license review stay outside distribution pending direct evidence.

| Separate component and reviewed baseline | Boundary and applicable notices |
| --- | --- |
| CPython 3.12 and SQLite 3.55.0 | Host runtime. Check [Python's license and incorporated third-party notices](https://docs.python.org/3/license.html) for the exact build. [SQLite core](https://sqlite.org/copyright.html) is public domain. Extensions and wrappers have independent terms. |
| Git 2.56.0.windows.4 and Git LFS 3.8.1 | Local executables. Git is GPL-2.0-only. Any future binary distribution must address corresponding source and license obligations, including the particular Windows build. Preserve the MIT notice for LFS if copied. |
| PostgreSQL utilities 17.12 | Separately installed. Retain the [PostgreSQL notices](https://www.postgresql.org/about/licence/) with redistributed copies. |
| Restic eba42dac70, Kopia 37f2f39f64 | Separate recovery tools. Restic uses BSD-2-Clause, requiring copyright, conditions and disclaimer in source or accompanying binary materials. Kopia uses Apache-2.0. |
| txcript 0.14.4, pass-the-thread d690ef466c, agentcarry c8eec1a8cf and Kopia | Apache-2.0 source records. If separately distributed, include license, preserve relevant notices and attributions, identify changes and carry applicable NOTICE material. Match txcript's WASM and npm artifacts to their own pins. |
| skillshare dd154dd93f, chezmoi 8ad55ac0c9, AgentSync variants, WinGet 3cd30920bb, transession 45ae235313, nimishgj/agentswap 9ab2650bd6 | MIT source records. Retain each upstream copyright and permission notice if copied. The reader recipe and its dependency locks do not license a compiled reader or its cargo dependencies. |
| agent-migrator b7ff78e607 | [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/). Keep external. If sharing covered material, credit its author, identify the license and changes, and apply share-alike terms to shared adaptations. |
| [cryptography](https://github.com/pyca/cryptography/blob/main/LICENSE) and [Pillow](https://github.com/python-pillow/Pillow/blob/main/LICENSE) | External Python packages. Verify installed metadata before use. For redistribution check cryptography's Apache or BSD terms and the included native dependencies. Pillow uses MIT-CMU, including notices in supporting documentation and restrictions on promotional use of names. |

No license is inferred for an installed application, an account or a hosted service. For a proposed runtime delivery, inventory each exact host build, executable, wheel, archive and transitive dependency, with source, version, digest, applicable license, notices and corresponding source where required. Include Node.js and its bundled components, npm and Cargo dependency trees, Git helpers, OpenSSL, image codecs, SQLite extensions and platform libraries where present. Keep unverified or restricted components out. This package supplies no runtime delivery.

## Comparing an independent bundle drill

[KanadeK/bundle-drill at c86dbde](https://github.com/KanadeK/bundle-drill/tree/c86dbdeabe8e902ca90e62741a6cde7eb4d39c6a) has a [custom license](https://github.com/KanadeK/bundle-drill/blob/c86dbdeabe8e902ca90e62741a6cde7eb4d39c6a/LICENSE) recorded as `LicenseRef-MITNC-1.0`. The reviewed license SHA-256 is `0a6a7026475e3440ac88e67eb423ec826795ee20523ee12ee6800a588bff78e0`. MegaHub neither bundles nor runs this tool. Check its own license and obtain any additional permissions needed for your intended use.

For a comparison, use independently approved Git bundles and reference observations only. An authorized operator can transcribe the selected public-format Git facts from a separate check. No original runner, private report, command line or executable path belongs in the plan. The same check works with observations from ordinary Git alone.

Add an optional `expectedRefs` list under `bundleCheck`. Each item has a one-based bundle `level`, an exact `ref` such as `refs/heads/release` or `refs/tags/checkpoint`, and the full lowercase `oid` advertised for it. For annotated tags use the tag object ID. The selection supports up to 4,096 entries with ASCII letters, digits, dot, underscore, slash and hyphen in valid names. Keep the separately approved bundle digests and final commit binding.

Run `bundle-check-review` on the closed set. Check `refsPlanned` and the plan digest before confirming `bundle-check`. The receiver compares the selected headers with Git's own listing and checks the advertised objects in a temporary bare repository. Only the successful import reports `refsVerified`. Missing or ambiguous selected names and mismatched objects fail the check. Counts describe selected references only. This does not certify the external program, the completeness of an export or a working checkout.
