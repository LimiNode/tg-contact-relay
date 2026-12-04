"""Reject state, secret files and unsafe paths in distribution artifacts."""
from pathlib import Path, PurePosixPath
import tarfile
import zipfile

root=Path('dist')
artifacts=list(root.glob('*.whl'))+list(root.glob('*.tar.gz'))
assert len(artifacts)==2, 'Expected one wheel and one sdist'
for path in artifacts:
    if path.suffix=='.whl':
        with zipfile.ZipFile(path) as archive:
            names=archive.namelist()
    else:
        with tarfile.open(path) as archive:
            members=archive.getmembers()
            assert all(member.isfile() or member.isdir() for member in members), 'Unexpected archive link/special file'
            names=[member.name for member in members]
    for name in names:
        parts=PurePosixPath(name)
        assert not parts.is_absolute() and '..' not in parts.parts
        assert '.git' not in parts.parts and '.venv' not in parts.parts
        assert parts.name!='.env' and not parts.name.endswith(('.sqlite','.sqlite3','.db','.pyc'))
        assert '__pycache__' not in parts.parts and 'backups' not in parts.parts
        assert not any(part.startswith('liminode-instance') for part in parts.parts)
    print(path.name+': distribution file inventory PASS')
