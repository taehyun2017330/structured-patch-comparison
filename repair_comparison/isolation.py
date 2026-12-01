"""macOS deny-by-default process boundaries. No prompt-only isolation claims."""
import json
import os
from pathlib import Path
import platform
import subprocess
import sys


def profile(read_paths, write_paths=(), network="none"):
    if platform.system() != "Darwin" or not Path('/usr/bin/sandbox-exec').is_file():
        raise RuntimeError('Validated macOS sandbox-exec backend unavailable')
    if network not in ('none', 'loopback', 'provider'):
        raise ValueError('Unknown network policy')
    rules = ['(version 1)', '(deny default)', '(allow process*)',
             '(allow sysctl-read)', '(allow mach-lookup)',
             '(allow file-read-metadata)',
             '(allow file-read* (literal "/"))',
             '(allow file-read* (subpath "/System") (subpath "/usr") (subpath "/bin") (subpath "/sbin") (subpath "/Library") (subpath "/dev") (subpath "/private/etc"))',
             '(allow file-write* (literal "/dev/null"))']
    for paths, action in ((read_paths, 'file-read*'), (write_paths, 'file-write*')):
        for p in paths:
            p = Path(p).resolve()
            kind = 'subpath' if p.is_dir() else 'literal'
            rules.append(f'(allow {action} ({kind} {json.dumps(str(p))}))')
    if network == 'provider':
        rules.append('(allow network*)')
    elif network == 'loopback':
        rules += ['(allow network-bind (local ip "localhost:*"))',
                  '(allow network-inbound (local ip "localhost:*"))',
                  '(allow network-outbound (remote ip "localhost:*"))']
    return '\n'.join(rules) + '\n'


def runtime_paths(python):
    result = subprocess.run([str(python), '-c',
        'import sys,json; print(json.dumps([sys.prefix,sys.base_prefix]))'],
        capture_output=True, text=True, timeout=15, check=True)
    paths = json.loads(result.stdout)
    return sorted(set(paths + [str(Path(python).resolve().parent.parent)]))


def command(policy_file, argv):
    return ['/usr/bin/sandbox-exec', '-f', str(policy_file), *map(str, argv)]


def safe_env(temp, extra=None):
    env = {'PATH': '/usr/bin:/bin:/usr/sbin:/sbin', 'HOME': str(temp),
           'TMPDIR': str(temp), 'LANG': 'en_US.UTF-8', 'LC_ALL': 'en_US.UTF-8',
           'PYTHONNOUSERSITE': '1', 'PYTHONDONTWRITEBYTECODE': '1',
           'PYTHONHASHSEED': '0', 'PYTEST_DISABLE_PLUGIN_AUTOLOAD': '1'}
    if extra:
        env.update(extra)
    return env


def verify_boundary(output, python=sys.executable):
    """Check allowed read/write and denied sibling read/write/external socket."""
    root = Path(output).resolve()
    root.mkdir(parents=True, exist_ok=False)
    public = root / 'public'; public.mkdir()
    hidden = root / 'hidden-canary.txt'; hidden.write_text('synthetic-hidden-input')
    public.joinpath('allowed.txt').write_text('public')
    policy = root / 'boundary.sb'
    policy.write_text(profile([public, *runtime_paths(python)], [public], 'none'))
    script = '''import json,pathlib,socket,sys
p=pathlib.Path(sys.argv[1]); h=pathlib.Path(sys.argv[2]); r={}
r['allowed_read']=p.joinpath('allowed.txt').read_text()=='public'
p.joinpath('written.txt').write_text('ok'); r['allowed_write']=True
try: h.read_text(); r['hidden_read_denied']=False
except PermissionError: r['hidden_read_denied']=True
try: h.write_text('bad'); r['hidden_write_denied']=False
except PermissionError: r['hidden_write_denied']=True
try:
 s=socket.socket(); s.settimeout(.1); s.connect(('192.0.2.1',443)); r['external_network_denied']=False
except PermissionError: r['external_network_denied']=True
except OSError: r['external_network_denied']=False
print(json.dumps(r))
'''
    p = subprocess.run(command(policy, [python, '-c', script, public, hidden]),
                       cwd=public, env=safe_env(public), capture_output=True, text=True, timeout=20)
    try:
        checks = json.loads(p.stdout)
    except ValueError:
        checks = {}
    result = {'backend': 'macos-seatbelt-deny-default', 'returncode': p.returncode,
              'checks': checks, 'stdout': p.stdout, 'stderr': p.stderr,
              'verified': p.returncode == 0 and len(checks) == 5 and all(checks.values()),
              'limits': 'Checks named boundaries; does not prove absence of every side channel.'}
    (root / 'result.json').write_text(json.dumps(result, indent=2)+'\n')
    return result
