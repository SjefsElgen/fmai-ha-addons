"""Supervisor data volume. Never persist photographs, visits, or transfer fragments."""
import hashlib
import json
import os
from pathlib import Path
import shutil

NAMES=('model','species','profile')


def sync_directory(folder):
    fd=os.open(folder,os.O_DIRECTORY | os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def commit(folder,name,source,digest):
    if name not in NAMES:
        raise ValueError('asset')
    pending=folder/(name+'.pending')
    with source.open('rb') as src, pending.open('wb') as dst:
        dst.write(bytes.fromhex(digest))
        shutil.copyfileobj(src,dst)
        dst.flush()
        os.fsync(dst.fileno())
    pending.replace(folder/name)
    sync_directory(folder)


def restore(folder,runtime,pins,limits,validate):
    errors=[]
    for name in NAMES:
        (folder/(name+'.pending')).unlink(missing_ok=True)
        path=folder/name
        if not path.exists():
            continue
        target=runtime/(name+'.part')
        try:
            if not 32<path.stat().st_size<=limits[name]+32:
                raise ValueError('length')
            with path.open('rb') as src,target.open('wb') as dst:
                expected=src.read(32).hex()
                shutil.copyfileobj(src,dst)
            with target.open('rb') as stream:
                actual=hashlib.file_digest(stream,'sha256').hexdigest()
            if actual!=expected or actual!=pins.get(name,expected):
                raise ValueError('digest')
            if name=='profile':
                validate(json.loads(target.read_bytes()))
            target.replace(runtime/name)
        except (OSError,ValueError,TypeError,KeyError,IndexError):
            errors.append(name)
        finally:
            target.unlink(missing_ok=True)
    return errors
