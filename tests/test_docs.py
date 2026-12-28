"""
README and docs aligned with the code: settings, links, API endpoints,
routing operators, email template variables, Python versions, the changelog.
"""
import ast
import re
from pathlib import Path

from errorengine import PACKAGE, STATIC, TEMPLATES
from errorengine.version import __version__

ROOT = Path(__file__).resolve().parent.parent
DOCS = sorted((ROOT / 'docs').glob('*.md'))
CONFIGURATION = (ROOT / 'docs' / 'configuration.md').read_text(encoding='utf-8')


def variables_read_by_the_code():
    found = set()
    for path in ROOT.rglob('*.py'):
        if any(part in ('tests', 'venv', '.venv') for part in path.relative_to(ROOT).parts):
            continue
        source = path.read_text(encoding='utf-8')
        found |= set(re.findall(r"(?:environ\.get|getenv|environ\[|whole_number|flag)\(?\s*['\"]([A-Z_]{3,})['\"]",
                                source))
    return found


def test_every_setting_is_documented():
    documented = set(re.findall(r'^\| `([A-Z_]+)`(?:, `([A-Z_]+)`)?', CONFIGURATION, re.M))
    documented = {name for pair in documented for name in pair if name}
    example_text = (ROOT / '.env.example').read_text(encoding='utf-8')
    example = set(re.findall(r'^#? ?([A-Z_]{3,})=', example_text, re.M))
    # Written, not read: the DLLs of ibm_db on Windows, and the Java chosen for JPype
    code = variables_read_by_the_code() - {'PATH', 'JAVA_HOME'}

    assert code - documented == set(), 'read by the code, missing from docs/configuration.md'
    assert documented - code == set(), 'in docs/configuration.md, never read by the code'
    # .env.example keeps only what most installations need, and points to the full list
    assert example - code == set(), 'in .env.example, never read by the code'
    assert {'ERRORENGINE_PASSWORD_HASH', 'ERRORENGINE_ENCRYPTION_KEY', 'TIMEZONE', 'MAIL_SERVER'} <= example
    assert 'docs/configuration.md' in example_text


def test_the_guides_download_the_driver_the_messages_name():
    from errorengine.sources.db_drivers.jvm import JT400_URL
    for guide, times in (('docs/ibmi-driver.md', 2), ('lib/README.txt', 2)):
        text = (ROOT / guide).read_text(encoding='utf-8')
        assert re.findall(r'https://repo1\S+', text) == [JT400_URL] * times, guide


def test_the_driver_table_matches_what_the_drivers_declare():
    """
    Name, what pip installs (as requirements-drivers.txt), port, and the ; refused where the driver joins the fields;
    and a point for each driver on what stands below the check.
    """
    from errorengine.sources.db_drivers import ALL_DRIVERS
    requirements = (ROOT / 'requirements-drivers.txt').read_text(encoding='utf-8')
    table = CONFIGURATION.split('| Database | Library | Port | Notes |\n', 1)[1].split('\n\n', 1)[0]
    rows = {cells[0]: cells[1:] for cells in
            ([cell.strip() for cell in line.strip('|').split('|')] for line in table.splitlines()[1:])}
    assert set(rows) == {driver.label for driver in ALL_DRIVERS.values()}
    for driver in ALL_DRIVERS.values():
        library, port, notes = rows[driver.label]
        assert library.startswith(f'`{driver.package}`' if driver.package else 'built in'), driver.label
        if driver.package:
            line = re.search(rf'^(# )?{re.escape(driver.package)}==', requirements, re.M)
            assert line and ('Not installed by default' in notes) == bool(line[1]), driver.label
        assert port == (str(driver.default_port) if driver.network and driver.port_field else ''), driver.label
        assert ('`;`' in notes) == bool(driver.semicolon_free), driver.label
    # And what stands below the check of writes on its database, read-only mode or rollback
    below = CONFIGURATION.split('Below the check, each database adds what it can:\n\n', 1)[1].split('\n\n', 1)[0]
    assert [driver.label for driver in ALL_DRIVERS.values() if f'**{driver.label}**' not in below] == []


def test_links_point_to_existing_files_and_headings():
    from errorengine.sources.db_drivers import ALL_DRIVERS
    github = [ROOT / '.github' / name for name in ('CONTRIBUTING.md', 'SECURITY.md')]
    links = [(page, target) for page in [ROOT / 'README.md', *github, *DOCS]
             for target in re.findall(r'\]\(([^)\s]+)\)', page.read_text(encoding='utf-8'))]
    # The pages link the one that says how to get what a driver needs
    links += [(ROOT / 'docs' / 'pages', driver.guide) for driver in ALL_DRIVERS.values()]
    for page, target in links:
        if target.startswith(('http://', 'https://', 'mailto:')):
            continue
        path, _, anchor = target.partition('#')
        file = (page.parent / path).resolve() if path else page
        assert file.exists(), f'{page.name}: {target}'
        if anchor and file.suffix == '.md':
            headings = re.findall(r'^#+ (.+)$', file.read_text(encoding='utf-8'), re.M)
            slugs = {re.sub(r'[^a-z0-9 -]', '', h.lower()).strip().replace(' ', '-') for h in headings}
            assert anchor in slugs, f'{page.name}: {target}'


def test_api_reference_lists_existing_endpoints(app):
    rules = {}
    for rule in app.url_map.iter_rules():
        path = re.sub(r'<(?:\w+:)?\w+>', '{id}', rule.rule)
        rules.setdefault(path, set()).update(rule.methods)
    reference = (ROOT / 'docs' / 'api-reference.md').read_text(encoding='utf-8')
    rows = re.findall(r'^\| (GET|POST|PUT|DELETE) \| `([^`?]+)', reference, re.M)
    assert len(rows) >= 10
    for method, path in rows:
        assert method in rules.get(path, set()), f'{method} {path}'


def test_the_api_reference_lists_what_the_token_can_change(app):
    from errorengine.auth import TOKEN_ACTIONS
    reference = (ROOT / 'docs' / 'api-reference.md').read_text(encoding='utf-8')
    documented = set(re.findall(r'^\| (POST|PUT|DELETE) \| `([^`?]+)', reference, re.M))
    actions = {(method, re.sub(r'<(?:\w+:)?\w+>', '{id}', rule.rule)) for rule in app.url_map.iter_rules()
               if rule.endpoint in TOKEN_ACTIONS for method in rule.methods - {'HEAD', 'OPTIONS'}}
    assert len(documented) == len(TOKEN_ACTIONS) and documented == actions


def test_routing_operators_match_the_code():
    from errorengine.notifications.routing_service import OPERATORS
    doc = (ROOT / 'docs' / 'routing-rules.md').read_text(encoding='utf-8')
    documented = re.findall(r'^\| `(\w+)` \|', doc, re.M)
    assert sorted(documented) == sorted(OPERATORS)
    readme = (ROOT / 'README.md').read_text(encoding='utf-8')
    assert f'{len(OPERATORS)} operators' in readme


def test_email_template_variables_match_the_code():
    tree = ast.parse((PACKAGE / 'notifications' / 'email_service.py').read_text(encoding='utf-8'))
    context = next(node.value for node in ast.walk(tree) if isinstance(node, ast.Assign)
                   and any(isinstance(t, ast.Name) and t.id == 'context' for t in node.targets)
                   and isinstance(node.value, ast.Call) and getattr(node.value.func, 'id', '') == 'dict')
    in_code = {kw.arg for kw in context.keywords}
    doc = (ROOT / 'docs' / 'templates.md').read_text(encoding='utf-8')
    table = doc[doc.index('## Variables'):doc.index('## Subject')]
    assert set(re.findall(r'^\| `(\w+)` \|', table, re.M)) == in_code


def test_python_versions_match_the_ci():
    ci = (ROOT / '.github' / 'workflows' / 'ci.yml').read_text(encoding='utf-8')
    versions = re.findall(r'"(3\.\d+)"', ci[ci.index('matrix'):ci.index('steps')])
    readme = (ROOT / 'README.md').read_text(encoding='utf-8')
    assert f'Python {versions[0]} to {versions[-1]}' in readme
    for script in ('start.bat', 'start.sh'):
        assert f'Python {versions[0]}+' in (ROOT / script).read_text(encoding='utf-8')


def test_docs_use_the_interface_labels():
    """Buttons and menus named in the docs exist in the templates."""
    templates = ' '.join(p.read_text(encoding='utf-8') for p in TEMPLATES.glob('*.html'))
    templates += (STATIC / 'js' / 'app.js').read_text(encoding='utf-8')
    # The types of database, as the connection form shows them, and the fields and guides of the types of channel
    from errorengine.sources.db_drivers import ALL_DRIVERS
    templates += ' '.join(driver.label for driver in ALL_DRIVERS.values())
    channels = (PACKAGE / 'notifications' / 'channels').glob('*.py')
    templates += ' '.join(path.read_text(encoding='utf-8') for path in channels)
    # The ROADMAP names what is not there yet
    for page in [ROOT / 'README.md'] + [doc for doc in DOCS if doc.name != 'ROADMAP.md']:
        for label in re.findall(r'\*\*([A-Z][A-Za-z ]+?)\*\*', page.read_text(encoding='utf-8')):
            if label in ('Databases and APIs', 'Triage', 'Scheduling', 'Reliable delivery',   # features, in the README
                         'Windows', 'Linux', 'Linux and macOS', 'Docker', 'IIS'):
                continue
            assert label in templates, f'{page.name}: **{label}**'


def test_changelog_has_the_current_version():
    # The newest entry: a version that stayed behind its CHANGELOG would be shown in Settings and by the health check
    assert re.search(r'^## (\S+)', (ROOT / 'CHANGELOG.md').read_text(encoding='utf-8'), re.M).group(1) == __version__
