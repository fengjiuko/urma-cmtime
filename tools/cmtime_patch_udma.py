#!/usr/bin/env python3
"""Check/apply the token timing patch to a matching UMDK provider source tree."""
import argparse
from pathlib import Path
import shutil
import subprocess
import sys

REPO = Path(__file__).resolve().parents[1]
REL = Path('src/urma/hw/udma')
PATCHES = [REPO/'instrumentation'/name for name in ('udma_u_tid.patch', 'udma_u_tid_80a24a7d.patch')]


def check(sdk, patch, reverse=False):
    argv = ['git', '-C', str(sdk), 'apply', '--check', '--ignore-space-change']
    if reverse:
        argv.append('--reverse')
    return subprocess.run([*argv, str(patch)], capture_output=True, text=True)


def apply(sdk, dry_run):
    sdk = sdk.resolve()
    target = sdk/REL/'udma_u_tid.c'
    header = sdk/REL/'udma_token_timing.h'
    source_header = REPO/'instrumentation/udma_token_timing.h'
    if not target.is_file():
        raise ValueError(f'Provider source not found: {target}')
    if header.exists():
        if header.read_bytes() == source_header.read_bytes() and any(
                check(sdk, patch, reverse=True).returncode == 0 for patch in PATCHES):
            return 'already applied'
        raise ValueError('Existing timing header/source differs; review the SDK patch before updating')
    patch = next((p for p in PATCHES if check(sdk, p).returncode == 0), None)
    if patch is None:
        raise ValueError(f'Provider source does not match either supported patch: {target}')
    if dry_run:
        return 'patch applies cleanly'
    # Create only this patch-owned header; git apply checks all hunks before mutating source.
    shutil.copyfile(source_header, header)
    try:
        subprocess.run(['git','-C',str(sdk),'apply','--ignore-space-change',
                        str(patch)],check=True)
    except BaseException:
        header.unlink()
        raise
    return 'applied'


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--sdk',type=Path,required=True)
    mode=parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--check',action='store_true')
    mode.add_argument('--apply',action='store_true')
    args=parser.parse_args()
    try:
        print(apply(args.sdk,args.check))
        return 0
    except (OSError,ValueError,subprocess.CalledProcessError) as exc:
        print(exc,file=sys.stderr)
        return 1


if __name__=='__main__':
    sys.exit(main())
