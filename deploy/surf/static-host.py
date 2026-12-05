#!/usr/bin/env python3
"""Install the Surf planner page and its scoped forecast route on RDAN Caddy."""
import argparse
import fcntl
import hashlib
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
from pathlib import Path
from uuid import uuid4

HOST = 'surf.rdan.cc'
ROOT = Path('/opt/caddy')
CONTAINER = 'caddy'
CONF = '/etc/caddy/Caddyfile'
SERVE = '/srv/surf/index.html'
BEGIN = '# BEGIN SURF PLANNER'
END = '# END SURF PLANNER'
FRAGMENT = Path(__file__).with_name('static.Caddyfile.fragment')
STATIC_FRAGMENT = ('surf.rdan.cc {\n    encode zstd gzip\n    root * /srv/surf\n'
                   '    header X-Content-Type-Options nosniff\n    file_server\n}\n')
EXPECTED_FRAGMENT = STATIC_FRAGMENT.replace(
    '    file_server\n', '    reverse_proxy /api/forecast 172.19.0.1:8793\n    file_server\n')


def require(condition, message):
    if not condition:
        raise ValueError(message)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def command(args, data=None):
    return subprocess.run(args, input=data, stdout=subprocess.PIPE, check=True).stdout


def docker_cmd(args, data=None):
    return command(['docker', 'exec', '-i', '-w', '/etc/caddy', CONTAINER, *args], data)


def safe_path(path):
    require(path.resolve() == path, f'Unexpected symlink in {path}')


def read_optional(path):
    safe_path(path)
    if not path.exists():
        return None
    require(path.is_file() and path.stat().st_nlink == 1, f'Unexpected file type or hard link: {path}')
    return path.read_bytes()


def sync_directory(path):
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def atomic_file(path, data, mode):
    fd, tmp = tempfile.mkstemp(prefix='.surf-tmp-', dir=path.parent)
    try:
        with os.fdopen(fd, 'wb') as stream:
            stream.write(data)
            stream.flush()
            os.fchmod(stream.fileno(), mode)
            os.fsync(stream.fileno())
        os.replace(tmp, path)
        sync_directory(path.parent)
    finally:
        Path(tmp).unlink(missing_ok=True)


def edit_bind_mount(path, expected, updated):
    # The container has a file bind mount. Replacing the host path would give it a stale inode.
    with path.open('r+b') as f:
        require(f.read() == expected and os.path.samestat(os.fstat(f.fileno()), path.stat()),
                'Caddyfile changed during deployment')
        f.seek(0)
        f.write(updated)
        f.truncate()
        f.flush()
        os.fsync(f.fileno())


def configuration(original, managed, static_only=False):
    fragment = FRAGMENT.read_text()
    require(fragment == EXPECTED_FRAGMENT, 'Unexpected Surf Caddy fragment')
    text = original.decode()
    prefix, suffix = BEGIN + '\n', END + '\n'
    block = prefix + (STATIC_FRAGMENT if static_only else fragment) + suffix
    if managed:
        supported = [prefix + variant + suffix for variant in (STATIC_FRAGMENT, fragment)]
        current = [variant for variant in supported if text.count(variant) == 1]
        require(text.count(BEGIN) == text.count(END) == len(current) == 1,
                'Managed Caddy block is absent or has local edits')
        outside = text.replace(current[0], '', 1)
    else:
        require(BEGIN not in text and END not in text, 'Found a Surf block without its state')
        outside = text
    active = '\n'.join(line.split('#', 1)[0] for line in outside.splitlines())
    require(not re.search(r'(?<![\w.-])surf\.rdan\.cc(?![\w.-])', active, re.I),
            'An unmanaged Surf host already exists')
    if managed:
        return text.replace(current[0], block, 1).encode()
    gap = b'\n' if original.endswith(b'\n') else b'\n\n'
    return original + gap + block.encode()


def check_mounts(root):
    mounts = json.loads(command(['docker', 'inspect', '--format', '{{json .Mounts}}', CONTAINER]))
    for host_file, container_file in [(root/'Caddyfile', Path(CONF)), (root/'public/surf/index.html', Path(SERVE))]:
        covering = [m for m in mounts if container_file.is_relative_to(Path(m['Destination']))]
        require(covering, f'No bind mount covering {container_file}')
        mount = max(covering, key=lambda m:len(Path(m['Destination']).parts))
        rest = container_file.relative_to(Path(mount['Destination']))
        require(mount['Type'] == 'bind' and Path(mount['Source'])/rest == host_file,
                f'Unexpected host path for {container_file}')
        if str(container_file) == SERVE:
            require(str(rest) != '.', 'index.html must inherit a directory mount for atomic updates')


def run_deploy(root, page, expected_hash, apply, static_only=False):
    require(len(expected_hash) == 64 and digest(page) == expected_hash,
            'Page SHA-256 differs from the expected release checksum')
    config, site_dir, private = root/'Caddyfile', root/'public/surf', root/'.surf-planner'
    dest, marker = site_dir/'index.html', private/'state.json'
    for path in (root, root/'public', site_dir, private):
        safe_path(path)
    check_mounts(root)
    original = read_optional(config)
    require(original is not None, 'Caddyfile missing')
    require(docker_cmd(['cat',CONF]) == original, 'Container and host Caddyfiles differ')
    old = read_optional(dest)
    state = read_optional(marker)
    if state is not None:
        require(old is not None and json.loads(state)=={'host':HOST,'page_sha256':digest(old)},
                'Existing page differs from the last managed release')
    else:
        require(old is None, 'Existing index.html has no ownership record')
    if site_dir.exists():
        require(site_dir.is_dir() and all(p.name=='index.html' for p in site_dir.iterdir()),
                'Surf public folder contains unmanaged entries')
    candidate = configuration(original, state is not None, static_only)
    if state is None:
        # Search adapted JSON as well, including hostnames introduced by Caddy imports.
        adapted = json.loads(docker_cmd(['caddy','adapt','--config','/dev/stdin','--adapter','caddyfile'],original))
        require('"'+HOST+'"' not in json.dumps(adapted).lower(), 'Surf host already appears in adapted configuration')
    # Stdin is read with /etc/caddy as cwd so relative Caddyfile imports keep their base.
    docker_cmd(['caddy','validate','--config','/dev/stdin','--adapter','caddyfile'],candidate)
    if old == page and candidate == original:
        require(docker_cmd(['cat',SERVE]) == page, 'Container page differs')
        return 'Already at the requested page SHA-256.'
    if not apply:
        return ('Dry run passed. Would update page' + (' and Surf routes.' if candidate != original else '.'))
    private.mkdir(mode=0o700,exist_ok=True)
    require(stat.S_IMODE(private.stat().st_mode) & 0o077 == 0, 'State directory must be private')
    backup = private / ('backup-'+uuid4().hex)
    backup.mkdir(mode=0o700)
    atomic_file(backup/'Caddyfile',original,0o600)
    if old is not None:
        atomic_file(backup/'index.html',old,0o600)
        atomic_file(backup/'state.json',state,0o600)
    safe_path(site_dir)
    if not site_dir.exists():
        site_dir.mkdir(mode=0o755)
        site_dir.chmod(0o755)
    require(read_optional(dest)==old and read_optional(marker)==state and config.read_bytes()==original,
            'Local files changed before activation')
    new_state = (json.dumps({'host':HOST,'page_sha256':expected_hash})+'\n').encode()
    config_attempted = False
    try:
        atomic_file(dest,page,0o644)
        require(docker_cmd(['cat',SERVE]) == page, 'Caddy cannot read the exact release bytes')
        if candidate != original:
            config_attempted = True
            edit_bind_mount(config,original,candidate)
            require(docker_cmd(['cat',CONF]) == candidate, 'Caddy cannot see the candidate Caddyfile')
            docker_cmd(['caddy','reload','--config',CONF,'--adapter','caddyfile'])
        atomic_file(marker,new_state,0o600)
    except BaseException as exc:
        # Revert only bytes still identifiable as this deployment. Never clobber new operator edits.
        try:
            current_state = read_optional(marker)
            if current_state != state:
                require(current_state == new_state, 'Ownership record changed externally')
                if state is None:
                    marker.unlink()
                    sync_directory(private)
                else:
                    atomic_file(marker,state,0o600)
            current_page = read_optional(dest)
            if current_page != old:
                require(current_page == page, 'Page changed externally; preserve it')
                if old is None:
                    dest.unlink()
                    sync_directory(site_dir)
                else:
                    atomic_file(dest,old,0o644)
            if config_attempted and config.read_bytes() != original:
                edit_bind_mount(config,candidate,original)
                docker_cmd(['caddy','reload','--config',CONF,'--adapter','caddyfile'])
        except Exception as rollback_error:
            raise RuntimeError(f'Rollback incomplete. Private backup: {backup}. {rollback_error}') from exc
        raise RuntimeError(f'Deployment failed; previous files restored. Private backup: {backup}') from exc
    return f'Installed {HOST} with SHA-256 {expected_hash}. Private backup: {backup}'


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode',choices=('dry-run','apply'))
    parser.add_argument('--page',type=Path,default=Path('web/planner/index.html'))
    parser.add_argument('--sha256',required=True,help='expected 64-character SHA-256 of the approved page')
    parser.add_argument('--static-only',action='store_true',help='install the previous static-only route')
    args=parser.parse_args()
    fd=os.open(ROOT,os.O_RDONLY)
    try:
        fcntl.flock(fd,fcntl.LOCK_EX)
        print(run_deploy(ROOT,args.page.read_bytes(),args.sha256.lower(),args.mode=='apply',args.static_only))
    finally:
        os.close(fd)


if __name__ == '__main__':
    try:
        main()
    except (OSError,ValueError,RuntimeError,subprocess.CalledProcessError) as e:
        sys.exit(str(e))
