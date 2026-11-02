"""Read-only source hygiene check; never prints a found secret value."""
import ast
import re
import subprocess
import argparse
import io
import zipfile
from pathlib import Path

root=Path(__file__).resolve().parent.parent
parser=argparse.ArgumentParser()
parser.add_argument('--staged',action='store_true',help='Scan exact index contents before commit')
args=parser.parse_args()
command=['git','ls-files','--cached','-z'] if args.staged else ['git','ls-files','--cached','--others','--exclude-standard','-z']
paths=subprocess.check_output(command,cwd=root).decode('utf-8').split('\0')
patterns=[
    rb'\b\d{6,12}:[A-Za-z0-9_-]{30,50}\b',
    rb'\bgh[pousr]_[A-Za-z0-9]{30,}\b',
    rb'\bgithub_pat_[A-Za-z0-9_]{30,}\b',
    rb'-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----',
    rb'\bAKIA[A-Z0-9]{16}\b',
]
# Compare local configured secrets in memory. Never print their values.
secrets=[]
env=root/'.env'
if env.exists():
    for line in env.read_text('utf-8-sig').splitlines():
        if '=' in line and not line.lstrip().startswith('#'):
            value=line.split('=',1)[1].strip().strip('\"\'')
            if len(value)>=16:secrets.append(value.encode())
findings=[]
for name in filter(None,paths):
    path=root/name
    parts=Path(name).parts
    if any(p in ('data','tmp','outputs','node_modules','backups','secrets','.aws','.codex','.agents') for p in parts) or (path.name.startswith('.env') and path.name!='.env.example') or path.suffix.lower() in ('.db','.sqlite','.sqlite3','.log','.pem','.key','.p12','.pfx'):
        findings.append(name+': forbidden publication path')
    content=subprocess.check_output(['git','show',':'+name],cwd=root) if args.staged else path.read_bytes()
    payloads=[content]
    if zipfile.is_zipfile(io.BytesIO(content)):
        with zipfile.ZipFile(io.BytesIO(content)) as archive:
            payloads.extend(archive.read(member) for member in archive.namelist())
    # JPEG coding tables contain digit/colon/ASCII sequences resembling tokens.
    # For raster bytes use exact known-secret checks; visual QA covers the sample image.
    raster=path.suffix.lower() in ('.png','.jpg','.jpeg')
    if any((not raster and any(re.search(pattern,payload) for pattern in patterns)) or any(secret in payload for secret in secrets) for payload in payloads):
        findings.append(name+': possible credential (value redacted)')
    if path.suffix.lower() not in ('.py','.js','.mjs','.json','.md','.txt','.ps1','.html','.css','.cmd') and path.name not in ('.gitignore','.env.example'):continue
    text=content.decode('utf-8-sig')
    if any(line.rstrip()!=line for line in text.splitlines()):findings.append(name+': trailing whitespace')
    if path.suffix=='.py':ast.parse(text,filename=name)
if findings:
    print('\n'.join(findings));raise SystemExit(1)
print('Source syntax, whitespace, publication paths and credential scan: OK ('+('index' if args.staged else 'working tree')+')')
