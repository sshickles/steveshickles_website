"""Common checkout commands, with stack-specific implementations underneath."""
import argparse
import json
import os
import shutil
import subprocess
import sys

from development import ROOT, read_config, provision


def require_tool(name):
    if not shutil.which(name):
        raise ValueError(f'Install {name} on the host first; see docs/setup.md in sshickles/repo-standard')


def clean_git_environment(*, preserve_transport=False):
    require_tool('git')
    result = subprocess.run(['git', 'rev-parse', '--local-env-vars'], capture_output=True, text=True)
    if result.returncode:
        raise ValueError('Cannot identify inherited Git repository variables')
    local_names = result.stdout.splitlines()
    transport = []
    if preserve_transport:
        config_env = {key: value for key, value in os.environ.items()
                      if key not in local_names or key in ('GIT_CONFIG_COUNT', 'GIT_CONFIG_PARAMETERS')}
        # Let Git decode both config environment formats; never print values.
        result = subprocess.run(['git', 'config', '--null', '--list', '--show-scope'],
                                cwd=ROOT, env=config_env, capture_output=True, text=True)
        if result.returncode:
            raise ValueError('Cannot read Git transport configuration safely')
        fields = result.stdout.split('\0')
        for scope, entry in zip(fields[0::2], fields[1::2]):
            key, separator, value = entry.partition('\n')
            if not separator:
                value = 'true'
            lower = key.lower()
            if scope == 'command' and (
                lower.startswith(('http.', 'credential.', 'protocol.', 'ssh.'))
                or lower in ('core.sshcommand', 'core.gitproxy')
                or lower.startswith('url.') and lower.endswith(('.insteadof', '.pushinsteadof'))
            ):
                transport.append((key, value))
    for name in local_names:
        os.environ.pop(name, None)
    if transport:
        os.environ['GIT_CONFIG_COUNT'] = str(len(transport))
        for index, (key, value) in enumerate(transport):
            os.environ[f'GIT_CONFIG_KEY_{index}'] = key
            os.environ[f'GIT_CONFIG_VALUE_{index}'] = value


def check_step(only):
    """The full check as independent steps, so CI can run them as parallel jobs."""
    config = read_config(ROOT / '.repo-standard.json')
    steps = [{'id': 'integrity', 'name': 'instructions'}, {'id': 'test', 'name': 'tests'}]
    steps += [{'id': f'validation-{index}', 'name': ' '.join(command)}
              for index, command in enumerate(config['validation'])]
    if only is None:
        print(json.dumps(steps))
        return 0
    if only not in [step['id'] for step in steps]:
        raise ValueError('Unknown check step: ' + only)
    if only == 'integrity':
        from standard import validate
        validate(ROOT)
        return 0
    require_tool('mise')
    command = config['testCommand'] if only == 'test' else config['validation'][int(only.rsplit('-', 1)[1])]
    return subprocess.call(['mise', 'exec', '--', *command], env={**os.environ, 'MISE_AUTO_INSTALL': '0'})


def main(name):
    try:
        clean_git_environment()
        os.chdir(ROOT)
        if name == 'setup':
            parser = argparse.ArgumentParser()
            mode = parser.add_mutually_exclusive_group()
            mode.add_argument('--doctor', action='store_true')
            mode.add_argument('--ci', action='store_true', help='Install tools, locked dependencies and hooks without local service attachment')
            args = parser.parse_args()
            provision(ROOT, args.doctor, ci=args.ci)
            return 0
        parser = argparse.ArgumentParser()
        if name == 'check':
            mode = parser.add_mutually_exclusive_group()
            mode.add_argument('--all', action='store_true', dest='full',
                              help='The full suite: every test and every validation command, as CI runs it')
            mode.add_argument('--changed', action='store_true',
                              help='The default: integrity, per-file checks on changed files and the tests related to them')
            mode.add_argument('--list', action='store_true', help='Print the full check as JSON steps for parallel CI jobs')
            mode.add_argument('--only', metavar='STEP', help='Run one step of the full check')
        args = parser.parse_args()
        if name == 'check' and (args.list or args.only):
            return check_step(args.only)
        # The default is the working check. A workflow that calls this script without a mode is CI, and
        # CI is the safety net, so there the default is the full suite.
        changed = name == 'check' and not args.full and (
            args.changed or os.environ.get('GITHUB_ACTIONS') != 'true')
        require_tool('mise')
        if name == 'test':
            config = read_config(ROOT / '.repo-standard.json')
            return subprocess.call(['mise', 'exec', '--', *config['testCommand']],
                                   env={**os.environ, 'MISE_AUTO_INSTALL': '0'})
        from standard import validate
        validate(ROOT)
        config = read_config(ROOT / '.repo-standard.json')
        if changed:
            from changed_tests import run
            result = run(ROOT, config, [])
            if result:
                return result
            print('Changed files checked. CI runs the full suite.')
            return 0
        result = subprocess.run([str(ROOT / 'scripts/test')])
        if result.returncode:
            return result.returncode
        for command in config['validation']:
            result = subprocess.run(['mise', 'exec', '--', *command], env={**os.environ, 'MISE_AUTO_INSTALL': '0'})
            if result.returncode:
                return result.returncode
        print('Full suite passed.')
        return 0
    except (ValueError, OSError, RuntimeError, KeyError, TypeError) as error:
        print(f'{name}: {error}', file=sys.stderr)
        return 1
