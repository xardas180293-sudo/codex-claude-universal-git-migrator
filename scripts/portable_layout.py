"""Location policy shared by the installed hub and standalone distribution."""
import os
from pathlib import Path
import release_scope

STANDALONE = getattr(release_scope, "STANDALONE",False)

# Exact public root inventory. The internal SKILL source uses a .in suffix.
STANDALONE_DOCUMENTS = ('CHANGELOG.md', 'CLIENT_MATRIX.md', 'CONTRIBUTING.md', 'GUIDE.md', 'INSTALL.de.md', 'INSTALL.md', 'LICENSE', 'LICENSE-xlogix', 'OPTIONAL.md', 'README.de.md', 'README.md', 'RELEASE_NOTES.md', 'SECURITY.md', 'SKILL.md', 'THIRD_PARTY.md', 'assets/architecture.png', 'assets/demo.gif', 'assets/hero.de.png', 'assets/hero.png', 'assets/steps.de.png', 'assets/steps.png')

def location(key, default):
    raw=os.environ.get('MEGAHUB_'+key)
    if raw is None:
        return default
    path=Path(raw)
    if (not path.is_absolute() or path.parent==path or ".." in path.parts or
        path.drive.startswith("\\\\") or path.resolve()!=path or not path.is_dir()):
        raise ValueError("MEGAHUB_"+key+" must be an existing direct local directory")
    return path

LOCAL=Path.home()/'.local/opt'
RUNTIME=location('RUNTIME',LOCAL/release_scope.RUNTIME_NAME)
DEPENDENCIES=location('DEPENDENCIES',Path(__file__).resolve().parents[2]/'Runtime' if STANDALONE else release_scope.DEPENDENCIES)
BACKUP=location('BACKUP',RUNTIME/'recovery-tools28')
POSTGRES=location('POSTGRES',LOCAL/release_scope.POSTGRES_NAME/'postgresql-17.12/bin')
PROGRAMS=Path(os.environ.get('ProgramFiles',Path.home()/'.local/opt'))
# Only self-contained operations are advertised outside the signed host integration.
STANDALONE_MODULES=set("""
transcript_archive cursor_restore original_matrix original_read transcript_tools formats extra_readers
bridge_review converter_review normalize_review format_review loss_review porter_review patch_review
handoff delivery_review repair rewrite_review rulesync_preview cozempic_preview claude_reindex
mode_stage txcript_pack capsule_export runtime_backup
export_review workspace_probe image_index snapshot_review session_index backup_inspect
hub_install rebuild postgres_drill capsule skill_compare reindex continuity configuration drill doctor
resources desktop_scope skill_bundle vault bundle_check
""".split())
READ_CORE=['review','inspect','diagnose','diagnose-all']
WRITE_CORE=['files','check-files','rollback-files','resources','restore-resources','rollback-resources']
if not STANDALONE:
    WRITE_CORE+=['snapshot','rehearse','cutover','reopen','rollback']

def profiles():
    home=Path.home()
    roots={home/name for name in ('.codex','.claude','.cursor','Library/Application Support/Cursor','.agents','.ssh','.aws','.config',
           '.gnupg','.gemini','.antigravity','.local/share/opencode','.local/share/kilo',
           '.local/share/claude','.kube','.docker','.azure')}
    for k in ('CODEX_HOME','CLAUDE_CONFIG_DIR','GEMINI_CLI_HOME','AGY_DATA_DIR','XDG_CONFIG_HOME'):
        if os.environ.get(k):
            roots.add(Path(os.environ[k]))
    for k in ('APPDATA','LOCALAPPDATA'):
        if os.environ.get(k):
            roots.update(Path(os.environ[k])/n for n in ('Claude','Codex','Cursor','Antigravity','OpenAI','Anthropic','Google/Chrome/User Data'))
    return roots|{p.resolve() for p in roots}

def local_path(raw):
    """Expand Windows short names without turning a junction into an approved path."""
    path = Path(raw)
    if os.name == "nt" and "~" in str(path) and path.is_absolute():
        if path.drive.startswith("\\\\") or ".." in path.parts:
            raise ValueError("use a direct local path")
        for part in [*reversed(path.parents), path]:
            try:
                info = part.lstat()
            except FileNotFoundError:
                break
            if getattr(info, "st_file_attributes", 0) & 0x400:
                raise ValueError("use a direct path without junctions or symbolic links")
        path = path.resolve()
    return path


def _client_area(path, profile):
    """Only explicit Git inputs below known workspace containers may cross this profile."""
    home = Path.home()
    areas = [(home / ".codex", "worktrees"), (home / ".claude", "worktrees"),
             (home / ".gemini", "antigravity/scratch")]
    for key, suffix in (("CODEX_HOME", "worktrees"), ("CLAUDE_CONFIG_DIR", "worktrees"),
                        ("GEMINI_CLI_HOME", "antigravity/scratch"), ("AGY_DATA_DIR", "scratch")):
        if os.environ.get(key):
            areas.append((Path(os.environ[key]), suffix))
    for base, suffix in areas:
        if base != profile or base.resolve() != base:
            continue
        area = base / suffix
        if path != area and path.is_relative_to(area) and path.resolve() == path:
            return True
    return False


def separate(path, roots=None, *, git_source=False):
    if not STANDALONE:
        return
    p = local_path(path)
    if p.drive.startswith("\\\\") or str(p).startswith("//"):
        raise ValueError("use a direct local path")
    direct = p.resolve()
    for profile in profiles() if roots is None else roots:
        if any(v.is_relative_to(profile) or profile.is_relative_to(v) for v in (p, direct)):
            if not (git_source and _client_area(p, profile)):
                raise ValueError("separate exports and destinations from active profiles")


def check_plan(plan):
    """Never exempt another use of the same string, including a target or nested option."""
    if not STANDALONE:
        return
    roots = profiles()
    queue = []
    for key, value in plan.items():
        queue.append(key)
        if key == "repository" and isinstance(value, str):
            separate(value, roots, git_source=True)
        elif key == "worktrees" and isinstance(value, dict):
            for source, target in value.items():
                separate(source, roots, git_source=True)
                queue.append(target)
        else:
            queue.append(value)
    while queue:
        value = queue.pop()
        if isinstance(value, dict):
            queue.extend(value.values())
            queue.extend(value.keys())
        elif isinstance(value, list):
            queue.extend(value)
        elif isinstance(value, str) and Path(value).is_absolute():
            separate(value, roots)
