"""Export an immutable DB snapshot. Temporary customer data is removed on success and failure."""
import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def export_xlsx(snapshot, previews=None):
    node = os.environ.get('LEDGER_NODE') or shutil.which('node')
    if not node:
        raise RuntimeError('Не найден Node.js. Запустите через start.ps1.')
    with tempfile.TemporaryDirectory(prefix='potok-export-') as folder:
        source, output = Path(folder) / 'snapshot.json', Path(folder) / 'history.xlsx'
        source.write_text(json.dumps(snapshot, ensure_ascii=False), encoding='utf-8')
        command = [node, str(ROOT / 'scripts' / 'export.mjs'), str(source), str(output)]
        if previews:
            command.append(str(previews))
        try:
            process = subprocess.run(command, cwd=ROOT, capture_output=True, timeout=180)
        except (subprocess.TimeoutExpired,OSError):
            raise RuntimeError('Excel не создан за отведённое время или недоступен Node.js.') from None
        if process.returncode:
            # Do not disclose customer content or secrets from renderer diagnostics to the client.
            raise RuntimeError('Не удалось создать Excel. Проверьте установку @oai/artifact-tool и Node.js.')
        return output.read_bytes()
