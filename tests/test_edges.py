"""Only tests/edges.py names the modules of ErrorEngine in a patch: when a module moves, only that file changes."""
import ast
import re

from errorengine import ROOT


def targets_written_as_text(path):
    """(line, target) of each patch, monkeypatch.setattr or delattr in a test file that names its target as text."""
    for node in ast.walk(ast.parse(path.read_text(encoding='utf-8'))):
        if isinstance(node, ast.Call) and re.search(r'\b(patch|setattr|delattr|partial)$', ast.unparse(node.func)):
            texts = (argument.value for argument in node.args[:2] if isinstance(argument, ast.Constant))
            yield from ((node.lineno, text) for text in texts if isinstance(text, str) and '.' in text)


def test_modules_are_named_only_in_edges():
    edges = ROOT / 'tests' / 'edges.py'
    found = [f'{path.name}:{line} {target}' for path in sorted((ROOT / 'tests').glob('*.py')) if path != edges
             for line, target in targets_written_as_text(path) if target.split('.')[0] in ('errorengine', 'serve')]
    assert found == []
    assert len(list(targets_written_as_text(edges))) > 15   # this test can see them
