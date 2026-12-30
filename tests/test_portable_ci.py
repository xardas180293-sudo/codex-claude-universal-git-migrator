"""Use --release-ci in a verified standalone checkout. No credentials or live clients."""
import hashlib
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile

ROOT = Path(__file__).resolve().parents[1]
PYTHON = (sys.executable, "-I", "-S", "-B")


def extract(archive, target, files):
    """Only materialize the packager's allowlisted, byte-verified inventory."""
    with zipfile.ZipFile(archive) as bundle:
        if bundle.namelist() != sorted(files):
            raise ValueError("archive inventory mismatch")
        for item in bundle.infolist():
            path = Path(item.filename)
            if (not path.parts or path.anchor or ".." in path.parts or path.as_posix() != item.filename
                    or item.compress_type != zipfile.ZIP_STORED or "\\" in item.filename or ":" in item.filename
                    or item.external_attr >> 16 != 0o100644 or item.file_size != len(files[item.filename])
                    or bundle.read(item) != files[item.filename]):
                raise ValueError("archive member mismatch")
        target.mkdir(mode=0o700)
        bundle.extractall(target)
    if any((target / name).read_bytes() != body for name, body in files.items()):
        raise ValueError("extraction mismatch")


def check_checkout(git, revision, files, root=ROOT):
    """Match the actual commit, tracked inventory and unfiltered bytes."""
    def read(*args, **kwargs):
        return subprocess.check_output([git, "--no-replace-objects", *args], cwd=root,
                                       timeout=60, **kwargs)

    if read("rev-parse", "HEAD").decode("ascii").strip() != revision:
        raise ValueError("Checkout does not match the requested revision")
    if read("status", "--porcelain", "--untracked-files=all", "--ignored"):
        raise ValueError("Checkout is not clean")
    expected = set(files) | {".github/workflows/ci.yml", ".gitattributes"}
    objects = {}
    for entry in read("ls-tree", "-r", "-z", "HEAD").split(b"\0"):
        if not entry:
            continue
        attributes, path = entry.split(b"\t", 1)
        mode, kind, oid = attributes.split()
        if mode != b"100644" or kind != b"blob":
            raise ValueError("Unexpected file mode in release checkout")
        objects[path.decode("utf-8")] = oid
    # Repository-only presentation sources and GitHub metadata are still
    # read back against their exact commit blobs below.
    expected.update({
        ".github/ISSUE_TEMPLATE/bug_report.yml",
        "assets/SHA256SUMS.txt",
        "assets/architecture.svg",
        "assets/hero-mobile.de.png",
        "assets/hero-mobile.de.svg",
        "assets/hero-mobile.png",
        "assets/hero-mobile.svg",
        "assets/hero.de.svg",
        "assets/hero.svg",
        "assets/social-preview.png",
        "assets/social-preview.svg",
        "assets/steps-mobile.de.png",
        "assets/steps-mobile.de.svg",
        "assets/steps-mobile.png",
        "assets/steps-mobile.svg",
        "assets/steps.de.svg",
        "assets/steps.svg",
    })
    if objects.keys() != expected:
        raise ValueError("Checkout inventory differs from the release")
    # A clean status alone does not detect checkout filters or CRLF conversion.
    data = read("cat-file", "--batch", input=b"".join(oid + b"\n" for oid in objects.values()))
    offset = 0
    for name, oid in objects.items():
        path = root / name
        body = path.read_bytes()
        header = oid + b" blob " + str(len(body)).encode("ascii") + b"\n"
        if (path.is_symlink() or path.resolve() != path or
                not data.startswith(header + body + b"\n", offset) or
                (name in files and files[name] != body)):
            raise ValueError("Checkout bytes differ from Git objects")
        offset += len(header) + len(body) + 1
    if offset != len(data):
        raise ValueError("Unexpected checkout data")


def check_manifest(files):
    manifest = json.loads(files["RELEASE.json"])
    actual = {name: hashlib.sha256(body).hexdigest() for name, body in files.items()
              if name != "RELEASE.json"}
    if (manifest.get("license") != "MIT" or manifest["files"] != actual
            or actual.get("LICENSE") != "8ee2537ed693208ecc30b841bfc49525e370954dbf0deb9bc16d9b5710dc3692"
            or actual.get("LICENSE-xlogix") != "ef438113f9dc5649ce259e4907f5b29d59877c898dcabd251c00d8c0789a438d"):
        raise ValueError("Release files or licenses differ from the approved inventory")


REQUIRED_EXERCISES = {"test_portable_consumer.Consumer.test_exchange"} | {
    "test_lfs_transfer.LocalLFS.test_" + name for name in (
        "eight_clean_checkouts", "pointer_checkout_and_local_rehydration",
        "stage_and_same_length_dirty_content", "branch_index_and_older_stash",
        "missing_truncated_and_corrupt_object")}


class AcceptanceResult(unittest.TextTestResult):
    """Missing, skipped and expected-failure tests cannot satisfy the release gate."""
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.pending = REQUIRED_EXERCISES.copy()

    def addSuccess(self, test):
        super().addSuccess(test)
        self.pending.discard(test.id())


def extracted_tests():
    suite = unittest.defaultTestLoader.discover(str(ROOT / "tests"))
    result = unittest.TextTestRunner(verbosity=2, resultclass=AcceptanceResult).run(suite)
    skipped = [test.id() for test, reason in result.skipped]
    optional = {"test_portable_cursor.CursorHandoff.test_native_archives",
                "test_portable_cursor.CursorHandoff.test_selected_restore",
                "test_cursor_branch.Branch.test_original_closed_selection_and_receiver",
                "test_session_index.TestSessionIndex.test_optional_ranked_search"}
    # Do not let general skips mask a missing native platform exercise.
    links = "test_transfer_links.TransferLinks."
    other_platform = ({links + name for name in (
        "test_internal_links_remain_relative_and_rollback_protects_edits",
        "test_unsafe_targets_are_rejected_before_destination_creation",
        "test_directory_cycle_and_escape_after_intermediate_expansion")}
        if os.name == "nt" else {links + "test_windows_junction"})
    other_platform.add("test_transfer.Migration." + (
        "test_group_shared_transfer" if os.name == "nt" else "test_project_inherited_modify"))
    if os.name != "nt":
        other_platform.update({"test_project_cli.ProjectCLI.test_windows_quick_start",
                               "test_rc6_security.Security.test_bundle_project_acl"})
    print(json.dumps(dict(tests=result.testsRun, skipped=skipped,
                          optionalSkipped=sorted(optional.intersection(skipped)),
                          platformSkipped=sorted(other_platform.intersection(skipped)))), flush=True)
    if result.pending:
        raise SystemExit("Required exercises did not pass: " + ", ".join(sorted(result.pending)))
    if (not result.wasSuccessful() or result.testsRun < 117
            or not set(skipped) <= optional | other_platform):
        raise SystemExit("Required standalone checks failed or skipped")


def profile_checks():
    """Run the shipped CLI like a user. All Git writes stay in a private test home."""
    git = shutil.which("git")
    if not git or not shutil.which("git-lfs"):
        raise SystemExit("Install Git and Git LFS for release acceptance")
    with tempfile.TemporaryDirectory(prefix="profile-") as directory:
        lab = Path(directory).resolve()
        home, upstream, src, dst, journal = (lab / part for part in
                                            ("profile", "origin", "clean clone", "copy", "journal"))
        for path in (home, upstream, journal):
            path.mkdir(mode=0o700)
        env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")}
        env.update(HOME=str(home), USERPROFILE=str(home), XDG_CONFIG_HOME=str(home / ".config"),
                   GIT_CONFIG_GLOBAL=str(home / ".gitconfig"), GIT_CONFIG_NOSYSTEM="1",
                   GIT_ALLOW_PROTOCOL="file", GIT_NO_LAZY_FETCH="1", GIT_TERMINAL_PROMPT="0")

        def command(*args, cwd=lab):
            return subprocess.check_output(args, cwd=cwd, env=env, timeout=120)

        def project(action):
            args = [*PYTHON, ROOT / "scripts/migrate.py", "project", action, src, dst, "--journal", journal]
            review = json.loads(command(*args))
            command(*args, "--confirm", review["confirm"])

        command(git, "lfs", "install", "--skip-repo")
        for key, value in [("user.name", "Example"), ("user.email", "example@example.invalid"),
                           ("core.autocrlf", "true")]:
            command(git, "config", "--global", key, value)
        command(git, "init", "-q", "-b", "main", upstream)
        (upstream / "notes.txt").write_bytes(b"one\ntwo\n")
        command(git, "add", ".", cwd=upstream)
        command(git, "commit", "-qm", "base", cwd=upstream)
        # Avoid local clone hardlinks. Author a new LFS asset in the checkout
        # so the offline fixture owns its own copy of the object.
        command(git, "clone", "-q", "--no-local", upstream, src)
        command(git, "lfs", "track", "*.bin", cwd=src)
        original = b"\x00\xff\r\n" + bytes(range(256)) * 25
        (src / "asset.bin").write_bytes(original)
        command(git, "add", ".", cwd=src)
        command(git, "commit", "-qm", "local LFS asset", cwd=src)
        data = hashlib.sha256(original).hexdigest()
        pointer = command(git, "show", "HEAD:asset.bin", cwd=src)
        if (b"oid sha256:" + data.encode() not in pointer or (src / "asset.bin").read_bytes() != original
                or (src / "notes.txt").read_bytes() != b"one\r\ntwo\r\n"):
            raise ValueError("Expected real LFS checkout and CRLF conversion")

        for dirty in (False, True):
            if dirty:
                (src / "notes.txt").write_bytes(b"staged\r\n")
                command(git, "add", "notes.txt", cwd=src)
                (src / "notes.txt").write_bytes(b"modified again\n")
                (src / "new.txt").write_bytes(b"not staged\n")
                (src / "asset.bin").write_bytes(original + b"edited")
            status = command(git, "status", "--porcelain", cwd=src)
            if bool(status) != dirty:
                raise ValueError("Unexpected fixture status")
            files = {f.name: f.read_bytes() for f in src.iterdir() if f.is_file()}
            project("copy")
            if command(git, "status", "--porcelain", cwd=dst) != status:
                raise ValueError("Ordinary git status changed in the copy")
            for root in (src, dst):
                if {f.name: f.read_bytes() for f in root.iterdir() if f.is_file()} != files:
                    raise ValueError("Actual project bytes changed")
            project("verify")
            project("rollback")
            if dst.exists() or command(git, "status", "--porcelain", cwd=src) != status:
                raise ValueError("Rollback failed to preserve original")
            print(json.dumps(dict(profile="autocrlf=true, git-lfs", modified=dirty,
                                  system=platform.system(), rollback=True)), flush=True)


def release_ci():
    if (sys.version_info[:2] < (3, 12) or sys.maxsize < 2**32
            or platform.machine().lower() not in ("amd64", "x86_64")):
        raise SystemExit("Expected Python 3.12 or newer on x64")
    sys.path.insert(0, str(ROOT / "scripts"))
    import package_release
    if not package_release.portable_layout.STANDALONE:
        raise SystemExit("Run from the standalone source release")
    git = shutil.which("git")
    if not git or not shutil.which("git-lfs"):
        raise SystemExit("Git and Git LFS are required for release acceptance")
    probe = subprocess.run([sys.executable, "-I", "-B", "-c",
                            "from cryptography.hazmat.primitives.ciphers.aead import AESGCM"],
                           capture_output=True, timeout=30)
    if probe.returncode:
        raise SystemExit("Release acceptance requires cryptography with AESGCM")
    revision = os.environ.get("GITHUB_SHA")
    files = package_release._sources()
    if revision:
        check_checkout(git, revision, files)
    check_manifest(files)
    mask = None
    if os.name == "posix":
        previous = os.umask(0o077)
        os.umask(previous)
        mask = format(previous, "04o")
    required = {"tests/" + name + ".py" for name in (
        "test_portable_ci", "test_portable_consumer", "test_client_install",
        "test_stream_codec", "test_transcript_stream", "move_skill",
        "test_hub_install_cli", "test_project_cli", "test_git_recovery",
        "test_git_policy", "test_lfs_transfer", "test_transfer_links", "test_recovery_rc4", "test_catalog_rc4", "test_plans_rc5", "test_config_rc5", "test_config_safety_rc5")}
    if not required <= files.keys():
        raise SystemExit("Missing standalone acceptance tests")
    with tempfile.TemporaryDirectory(prefix="hub-") as directory:
        lab = Path(directory).resolve()
        # Keep the original short path or symlink spelling in the child environment.
        home, temp = lab / "home", Path(directory) / "tmp"
        home.mkdir(mode=0o700)
        temp.mkdir(mode=0o700)
        env = {k: v for k, v in os.environ.items()
               if k.upper() in {"SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT", "LANG", "PATH", "PROGRAMFILES"}}
        env.update(HOME=str(home), USERPROFILE=str(home), TEMP=str(temp), TMP=str(temp),
                   TMPDIR=str(temp), GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1",
                   GIT_TERMINAL_PROMPT="0")

        def run(root, *args, **options):
            subprocess.run([*PYTHON, *args], cwd=root, env=env, check=True, timeout=900, **options)

        first, second = lab / "release.zip", lab / "rebuild.zip"
        clean = lab / "Hub Übung + 1"
        run(ROOT, "scripts/package_release.py", first)
        extract(first, clean, files)
        run(clean, "scripts/package_release.py", second)
        if first.read_bytes() != second.read_bytes():
            raise SystemExit("Archive rebuilt from extracted files differs")
        archive_sha = hashlib.sha256(first.read_bytes()).hexdigest()
        expected = os.environ.get("EXPECTED_ARCHIVE_SHA256")
        if expected and expected.lower() != archive_sha:
            raise SystemExit("Archive differs from the supplied release SHA-256")
        manifest = files["RELEASE.json"]
        print(json.dumps(dict(revision=revision, version=json.loads(manifest)["version"],
                              manifest=hashlib.sha256(manifest).hexdigest(),
                              archive=archive_sha, files=len(files), license="MIT", umask=mask,
                              system=platform.system(), python=platform.python_version())), flush=True)
        # A core readback must work even without optional tools or site packages.
        tools = env["PATH"]
        env["PATH"] = ""
        run(clean, "scripts/migrate.py", "portable", stdout=subprocess.DEVNULL)
        env["PATH"] = tools
        run(clean, "tests/test_portable_ci.py", "--profiles")
        run(clean, "tests/move_skill.py", ".")
        run(clean, "tests/test_portable_ci.py", "--extracted")
        if any((clean / name).read_bytes() != body for name, body in files.items()):
            raise ValueError("Tests changed extracted distribution files")
        if revision:
            check_checkout(git, revision, files)


class ArchiveBoundary(unittest.TestCase):
    def test_invalid_archive_never_creates_target(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            target = root / "new"
            for name, body in (("../outside", b"ok"), ("dir//entry", b"ok"), ("entry", b"no")):
                with self.subTest(name=name):
                    with zipfile.ZipFile(root / "test.zip", "w") as archive:
                        info = zipfile.ZipInfo(name)
                        info.external_attr = 0o100644 << 16
                        archive.writestr(info, body)
                    with self.assertRaises(ValueError):
                        extract(root / "test.zip", target, {name: b"ok"})
                    self.assertFalse(target.exists())
                    self.assertFalse((root / "outside").exists())


if __name__ == "__main__":
    if sys.argv[1:] == ["--release-ci"]:
        release_ci()
    elif sys.argv[1:] == ["--profiles"]:
        profile_checks()
    elif sys.argv[1:] == ["--extracted"]:
        extracted_tests()
    else:
        unittest.main()
