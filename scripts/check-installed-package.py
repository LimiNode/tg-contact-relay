"""Run with a clean runtime-only venv's Python; never starts workers or contacts providers."""
from pathlib import Path
from importlib import metadata, resources, util
import os
import subprocess
import sys
import tempfile
import tomllib

import tg_contact_relay
from tg_contact_relay.config import ENV_KEYS, Settings
from tg_contact_relay.health import RuntimeHealth
from tg_contact_relay.locales import Locales
from tg_contact_relay.main import create_app
from fastapi.testclient import TestClient

source=Path(__file__).resolve().parents[1]
expected=tomllib.loads((source/'pyproject.toml').read_text(encoding='utf-8-sig'))['project']['version']
assert metadata.version('tg-contact-relay')==tg_contact_relay.__version__==expected
assert Path(tg_contact_relay.__file__).resolve().is_relative_to(Path(sys.prefix).resolve()), 'Imported source tree instead of installed package'
assert util.find_spec('pytest') is None, 'Runtime qualification must not install test extras'
locale_dir=resources.files('tg_contact_relay')/'default_locales'
languages=('en','ru','uk','be','zh','de','es','pt','ja','fr')
assert {path.name for path in locale_dir.iterdir() if path.name.endswith('.yaml')}=={code+'.yaml' for code in languages}
locales=Locales(str(locale_dir),languages,'en')
for language in languages:
    assert locales.get('delivered_countdown',language,seconds=3)
    assert locales.get('delivery_uncertain',language)
config=Settings()
assert create_app(config).version==RuntimeHealth(config).version==expected
# Exercise native FastAPI middleware too: construction alone missed the OTel 1.46 regression.
# No lifespan is entered, so this never starts polling or contacts a provider.
response=TestClient(create_app(config)).get('/openapi.json')
assert response.status_code==200
entries={entry.name for entry in metadata.distribution('tg-contact-relay').entry_points if entry.group=='console_scripts'}
assert {'tg-contact-relay','tg-contact-relay-recover'}<=entries
environment={key:value for key,value in os.environ.items() if key not in ENV_KEYS|{'PYTHONPATH','TG_CONTACT_RELAY_CONFIG','TG_CONTACT_RELAY_ENV'}}
with tempfile.TemporaryDirectory() as name:
    root=Path(name)
    path=root/'config.yaml'
    path.write_text('bot:\n  name: Package check\nfeatures:\n  web_contact_api: false\n  captcha: false\nlocalization:\n  directory: '+str(locale_dir).replace('\\','/')+'\nstorage:\n  database: data/check.sqlite3\n',encoding='utf-8')
    for command in ('tg-contact-relay','tg-contact-relay-recover'):
        executable=Path(sys.executable).parent/(command+('.exe' if os.name=='nt' else ''))
        result=subprocess.run([str(executable),'--help'],cwd=root,env=environment,capture_output=True,text=True,check=True)
        assert 'usage:' in result.stdout.lower()
    executable=Path(sys.executable).parent/('tg-contact-relay.exe' if os.name=='nt' else 'tg-contact-relay')
    result=subprocess.run([str(executable),'--version'],cwd=root,env=environment,capture_output=True,text=True,check=True)
    assert result.stdout.strip().endswith(' '+expected)
    subprocess.run([str(executable),'--config',str(path),'--check-config','--allow-missing-secrets'],cwd=root,env=environment,check=True)
print('Installed wheel/sdist runtime: version, HTTP/health, 10 locales, both CLI entry points and config validation PASS; no test extras.')
