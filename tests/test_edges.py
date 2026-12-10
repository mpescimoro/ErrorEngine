"""The tests name ErrorEngine's modules in a patch only in tests/edges.py: moving a module changes that file alone."""
import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MODULES = {path.stem for path in ROOT.glob('*.py')} | {path.parent.name for path in ROOT.glob('*/__init__.py')}


def targets_written_as_text(path):
    """(line, target) of each patch, monkeypatch.setattr or delattr of a test file that names its target as text."""
    for node in ast.walk(ast.parse(path.read_text(encoding='utf-8'))):
        if (isinstance(node, ast.Call) and node.args and isinstance(node.args[0], ast.Constant)
                and isinstance(node.args[0].value, str)):
            name = node.func.attr if isinstance(node.func, ast.Attribute) else getattr(node.func, 'id', '')
            if name in ('patch', 'setattr', 'delattr'):
                yield node.lineno, node.args[0].value


def test_modules_are_named_only_in_edges():
    found = [f'{path.name}:{line} {target}' for path in sorted((ROOT / 'tests').glob('*.py'))
             if path.name != 'edges.py' for line, target in targets_written_as_text(path)
             if target.split('.')[0] in MODULES]
    assert not found, found
    # The check sees what it looks for: edges.py names them
    assert {target.split('.')[0] for _, target in targets_written_as_text(ROOT / 'tests' / 'edges.py')} >= {
        'monitor_service', 'email_service', 'notification_service', 'routes', 'utils', 'smtplib', 'requests'}
