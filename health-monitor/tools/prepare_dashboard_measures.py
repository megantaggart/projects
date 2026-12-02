"""Upload code, back up NAS data, and create the additive display registry.

Retains all raw observation/source/import/evidence rows byte-for-byte. Only the
new mapping, conversion and display-limit tables receive configuration.
"""

import json
from pathlib import Path
import shlex
import subprocess


REMOTE = r"""
import hashlib, json, pathlib, sys, types, uuid
from contextlib import closing
payload = json.load(sys.stdin)
bootstrap = {'__name__': 'storage_bootstrap'}
exec(payload['storage.py'], bootstrap)
root = bootstrap['data_root']()
guard = bootstrap['require_nas_path']
package = types.ModuleType('healthdb')
package.__path__ = []
exec(payload['__init__.py'], package.__dict__)
sys.modules['healthdb'] = package
for name in ('storage', 'measures', 'store'):
    module = types.ModuleType('healthdb.' + name)
    sys.modules[module.__name__] = module
    exec(payload[name + '.py'], module.__dict__)
from healthdb import store
from healthdb.measures import import_legacy_limits
database = guard(root / 'health.sqlite3')
identifier = uuid.uuid4().hex
store.backup(database, guard(root / 'backups' / ('dashboard-before-' + identifier + '.sqlite3')))
tables = ('observations', 'sources', 'source_names', 'imports', 'evidence', 'issues')
def content(connection, table):
    return {repr(tuple(row)) for row in connection.execute('SELECT * FROM ' + table)}
with closing(store.read_only(database)) as before:
    originals = {table: content(before, table) for table in tables}
with closing(store.connect(database)) as connection:
    reference = guard(root / 'review' / 'legacy-dashboard-base-measures.json')
    with connection:
        bounds = import_legacy_limits(connection, json.loads(reference.read_text())) if reference.exists() else {}
    assert all(originals[table] == content(connection, table) for table in tables), 'Original rows changed during display migration'
    result = {'original_rows_unchanged': True, 'mapping_integrity': connection.execute('PRAGMA foreign_key_check').fetchone() is None,
              'source_measure_types': connection.execute('SELECT count(*) FROM measurement_mappings').fetchone()[0],
              'combined_display_measures': connection.execute('SELECT count(*) FROM dashboard_measures').fetchone()[0],
              'conversion_rules': connection.execute('SELECT count(*) FROM unit_conversions').fetchone()[0], **bounds}
    assert connection.execute('SELECT count(*) FROM dashboard_observations WHERE dashboard_measure_id IS NULL').fetchone()[0] == 0
store.backup(database, guard(root / 'backups' / ('dashboard-after-' + identifier + '.sqlite3')))
guard(root / 'review' / 'dashboard-measure-migration.json').write_text(json.dumps(result, indent=2))
print(json.dumps(result))
"""


if __name__ == '__main__':
    project = Path(__file__).resolve().parents[1]
    payload = {name: (project / 'healthdb' / name).read_text(encoding='utf-8-sig')
               for name in ('__init__.py', 'storage.py', 'measures.py', 'store.py')}
    result = subprocess.run(
        ['wsl', '-d', 'Ubuntu-24.04', '--', 'ssh', '-T', '-o', 'BatchMode=yes',
         'megan@agent.home.arpa', 'python3 -c ' + shlex.quote(REMOTE)],
        input=json.dumps(payload).encode(), timeout=180,
    )
    raise SystemExit(result.returncode)
