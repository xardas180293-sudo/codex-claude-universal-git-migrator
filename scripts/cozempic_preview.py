"""Pinned Cozempic reading functions only. No CLI initialization or apply path."""
import ast
from pathlib import Path
import tempfile

import continuity
import doctor
import repair
import sessions
from native import require, sha


ORIGINAL = 'Ruya-AI--cozempic'
READ = 'cozempic-review'
RUN = 'cozempic-preview'
_OPTIONS = {'digest': {'root','path','sha256','session','closed'}, 'nudge': {'root','path','sha256','session','closed'},
            'remind': {'rules','interval','previousCalls'}, 'formulary': {'tier'}, 'completions': {'shell'},
            'strategy': {'root', 'path', 'sha256', 'session', 'name', 'thinkingMode', 'closed'}}

# Executed by the isolated interpreter with a verified src directory. Unlike main(),
# these original functions do not discover sessions, initialize, install or save.
_WORKER = """
import json, sys
from pathlib import Path
root, operation, variant, mode = sys.argv[1:]
sys.path.insert(0, root)
import cozempic.strategies
from cozempic.registry import PRESCRIPTIONS, STRATEGIES
if operation == 'formulary':
    data = dict(strategies=[dict(name=k, tier=v.tier, description=v.description,
                                 advertisedSavings=v.expected_savings)
                            for k, v in STRATEGIES.items() if not variant or v.tier == variant],
                prescriptions=PRESCRIPTIONS)
elif operation == 'completions':
    from cozempic.completion import bash_completion, zsh_completion
    data = dict(shell=variant, text={'bash': bash_completion, 'zsh': zsh_completion}[variant]())
elif operation == 'remind':
    import contextlib, io
    from types import SimpleNamespace
    from cozempic.cli import cmd_remind
    params = json.loads(Path('options.json').read_bytes())
    counter = Path.home()/'.cozempic_remind_counter'
    counter.write_text(str(params['previousCalls']), encoding='ascii')
    Path('CLAUDE.md').write_text(params['rules'], encoding='utf8')
    output = io.StringIO()
    with contextlib.redirect_stderr(output):
        cmd_remind(SimpleNamespace(interval=params['interval']))
    data = dict(calls=int(counter.read_text()), emitted=bool(output.getvalue()),
                ruleLines=max(0,len(output.getvalue().splitlines())-1))
elif operation == 'nudge':
    import io, contextlib
    from cozempic.cli import cmd_nudge
    from cozempic.session import load_messages
    from cozempic.tokens import detect_context_window, extract_usage_tokens
    file = Path('selected.jsonl').resolve()
    messages = load_messages(file)
    usage = extract_usage_tokens(messages)
    window = detect_context_window(messages)
    if not usage or not window or not usage.get('total'):
        raise ValueError('missing context usage')
    emitted = []
    for _ in range(2):
        sys.stdin = io.StringIO(json.dumps(dict(transcript_path=str(file),session_id=variant)))
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            cmd_nudge(None)
        emitted.append(bool(output.getvalue() and json.loads(output.getvalue())['systemMessage']))
    data = dict(tokens=usage['total'], contextWindow=window, emitted=emitted[0], repeated=emitted[1])
elif operation == 'digest':
    from collections import Counter
    from cozempic.session import load_messages_and_snapshot
    from cozempic.digest import DigestStore, extract_corrections, admit_rule
    messages, _ = load_messages_and_snapshot(Path('selected.jsonl'))
    if not messages or any(record.get('_parse_error') for _, record, _ in messages):
        raise ValueError('incompatible recording')
    # Never load or update a user's stored rules. Keep quotations inside this worker.
    store = DigestStore()
    candidates = extract_corrections(messages)
    signals = Counter(rule.signal for rule in candidates)
    outcomes = Counter(admit_rule(rule, store) for rule in candidates)
    data = dict(messages=len(messages), candidates=len(candidates), signals=dict(signals),
                outcomes=dict(outcomes), activeInSimulation=len(store.active_rules()), persisted=False)
elif operation == 'strategy':
    from cozempic.session import load_messages_and_snapshot
    messages, _ = load_messages_and_snapshot(Path('selected.jsonl'))
    if not messages or any(record.get('_parse_error') for _, record, _ in messages):
        raise ValueError('incompatible recording')
    settings = {'thinking_mode':mode} if mode else {}
    sr = STRATEGIES[variant].func(messages, settings)
    data = dict(strategy=sr.strategy_name, messages=len(messages), actions=len(sr.actions),
                removed=sr.messages_removed, replaced=sr.messages_replaced,
                estimatedBytesSaved=sum(a.original_bytes-a.pruned_bytes for a in sr.actions),
                affected=[dict(line=a.line_index+1, action=a.action,
                               before=a.original_bytes, after=a.pruned_bytes) for a in sr.actions[:50]])
else:
    raise ValueError('unexpected operation')
print(json.dumps(data, allow_nan=False))
"""


def _registered(tree):
    """Read the actual decorators on review without importing the third-party code."""
    names = set()
    for file in (tree/'src/cozempic/strategies').glob('*.py'):
        for node in ast.parse(file.read_bytes()).body:
            if isinstance(node, ast.FunctionDef):
                for call in node.decorator_list:
                    if isinstance(call, ast.Call) and isinstance(call.func, ast.Name) and call.func.id == 'strategy':
                        names.add(ast.literal_eval(call.args[0]))
    return names


def _review(plan, cfg, tree):
    operation = cfg.get('operation')
    require(type(operation) is str and operation in _OPTIONS and cfg.get('offline') is True
            and not (set(cfg) - {'operation', 'offline'} - _OPTIONS[operation]), 'unknown or unsafe preview')
    review = dict(operation=operation, original=repair.TREES[ORIGINAL], dryRun=True, applied=False)
    if operation == 'completions':
        require(cfg.get('shell') in ('bash', 'zsh'), 'select bash or zsh')
        return dict(review, shell=cfg['shell'])
    if operation == 'formulary':
        require('tier' not in cfg or cfg['tier'] in ('gentle', 'standard', 'aggressive'), 'unknown tier')
        return review
    if operation == 'remind':
        require(type(cfg.get('previousCalls')) is int and 0 <= cfg['previousCalls'] < 10**9
                and type(cfg.get('interval')) is int and 1 <= cfg['interval'] <= 100000
                and type(cfg.get('rules')) is str and 0 < len(cfg['rules']) <= 65536
                and '\0' not in cfg['rules'], 'invalid reminder inputs')
        return review
    if operation == 'strategy':
        require(type(cfg.get('name')) is str and cfg['name'] in _registered(tree), 'unknown strategy')
    require('thinkingMode' not in cfg or (cfg['name'] == 'thinking-blocks' and
            cfg['thinkingMode'] in ('remove', 'truncate', 'signature-only')), 'invalid thinking option')
    require(cfg.get('closed') is True and isinstance(cfg.get('session'), str)
            and all(isinstance(cfg.get(k), str) for k in ('root', 'path', 'sha256')),
            'identify a closed Claude recording')
    continuity.safe_relative(cfg['path'])
    root = continuity._detached_folder(cfg['root'])
    require(root != tree and not root.is_relative_to(tree) and not tree.is_relative_to(root),
            'runtime and source overlap')
    source = dict(format='claude', root=str(root), session=cfg['session'], closed=True,
                  transcript=dict(path=cfg['path'], sha256=cfg['sha256']))
    report = doctor.run(dict(plan, doctor=source), 'doctor')
    require(report['eligibleForProjection'], 'resolve damaged, active or ambiguous recording first')
    return dict(review, sourceSha256=cfg['sha256'], **({'strategy':cfg['name']} if operation == 'strategy' else {}))


def run(plan, action):
    cfg = plan.get('cozempicPreview')
    require(action in (READ, RUN) and type(cfg) is dict and plan.get('schema') == 1
            and type(plan.get('owner')) is str and plan['owner'].strip(), 'preview plan required')
    journal = continuity._detached_folder(plan['journal'])
    tree = repair._tree(ORIGINAL)
    require(not journal.is_relative_to(tree) and not tree.is_relative_to(journal), 'runtime and journal overlap')
    result = _review(plan, cfg, tree)
    if action == READ:
        return result
    operation = cfg['operation']
    variant = cfg.get('shell', cfg.get('tier', cfg.get('name', '')))
    with tempfile.TemporaryDirectory(dir=journal, prefix='cozempic-') as tmp:
        base = Path(tmp)
        import handoff
        handoff._private(base, create=True, inherit=True)
        env = continuity.workspace_env(base)
        env.update(TMPDIR=env['TEMP'], COZEMPIC_NO_AUTO_INIT='1', COZEMPIC_NO_GLOBAL_INIT='1',
                   COZEMPIC_NO_TELEMETRY='1', COZEMPIC_NO_AUTO_UPDATE='1', COZEMPIC_NO_RECEIPTS='1')
        if operation == 'remind':
            sessions.create(base/'options.json', {key:cfg[key] for key in _OPTIONS[operation]})
        if operation == 'nudge':
            variant = cfg['session']
        if operation in ('strategy','nudge','digest'):
            root = continuity.own(cfg['root'], plan['owner'])
            file = continuity.selected(root, cfg)
            with doctor._hold(file):
                sessions.copy_verified(file, base/'selected.jsonl', cfg['sha256'])
        command = [*repair.PY, '-S', '-c', _WORKER, tree/'src', operation, variant, cfg.get('thinkingMode', '')]
        payload = continuity.unpack(repair._execute(command, base, env))
        if operation == 'remind':
            require(payload['calls'] == cfg['previousCalls'] + 1, 'counter mismatch')
        elif operation == 'digest':
            require(payload['persisted'] is False and sum(payload['signals'].values()) ==
                    payload['candidates'] == sum(payload['outcomes'].values()) and
                    sha(base/'selected.jsonl') == cfg['sha256'] and continuity.selected(root, cfg) == file,
                    'digest or recording changed')
        elif operation in ('strategy','nudge'):
            require((payload['strategy'] == variant if operation == 'strategy' else not payload['repeated']) and sha(base/'selected.jsonl') == cfg['sha256']
                    and continuity.selected(root, cfg) == file, 'recording or strategy changed')
        elif operation == 'formulary':
            require(payload['strategies'] and payload['prescriptions'], 'empty formulary')
        else:
            require(payload['shell'] == variant and payload['text'].strip(), 'empty completion')
        return dict(result, **payload, originalRead=True, hooksEnabled=False, sourceChanged=False)
