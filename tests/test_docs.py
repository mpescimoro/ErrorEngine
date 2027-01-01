"""
The README and the guides say what the code does: settings, drivers, links, addresses of the API, operators, variables
of the templates, versions, labels of the pages, and the changelog.
"""
import ast
import re

from errorengine import PACKAGE, ROOT, STATIC, TEMPLATES
from errorengine.auth import TOKEN_ACTIONS
from errorengine.notifications.routing_service import OPERATORS
from errorengine.sources.db_drivers import ALL_DRIVERS
from errorengine.sources.db_drivers.jvm import JT400_URL
from errorengine.version import __version__


def read(path) -> str:
    return (ROOT / path).read_text(encoding='utf-8')


GUIDES = ['README.md', '.github/CONTRIBUTING.md', '.github/SECURITY.md',
          *(path.relative_to(ROOT).as_posix() for path in sorted((ROOT / 'docs').glob('*.md')))]
CONFIGURATION = read('docs/configuration.md')


def test_every_setting_is_documented_with_its_default():
    sources = ''.join(path.read_text(encoding='utf-8') for path in [*PACKAGE.rglob('*.py'), ROOT / 'serve.py'])
    # The code writes these two and does not read them: the DLLs of ibm_db on Windows, and the Java chosen for JPype
    code = {*re.findall(r"(?:environ\.get|environ\[|whole_number|flag|_setting)\(?\s*['\"]([A-Z_\d]{3,})['\"]", sources)
            } - {'PATH', 'JAVA_HOME', 'ProgramFiles'}
    rows = re.findall(r'^\| `([A-Z_\d]+)`(?:, `([A-Z_\d]+)`)?(?:, `([A-Z_\d]+)`)? \| (?:`(\d+)` \|)?', CONFIGURATION,
                      re.M)
    documented = {name for *names, _ in rows for name in names if name}
    assert code - documented == set(), 'read by the code, missing from docs/configuration.md'
    assert documented - code == set(), 'in docs/configuration.md, never read by the code'
    numbers = dict(re.findall(r"whole_number\('([A-Z_]+)', (\d+)", sources), MAIL_PORT='587')
    assert {name: number for name, *_, number in rows if number} == numbers
    # .env.example keeps only what most installations need, and points to the full list
    example = {*re.findall(r'^#? ?([A-Z_]{3,})=', read('.env.example'), re.M)}
    assert {'ERRORENGINE_PASSWORD_HASH', 'ERRORENGINE_ENCRYPTION_KEY', 'TIMEZONE', 'MAIL_SERVER'} <= example <= code
    assert 'docs/configuration.md' in read('.env.example')


def test_the_table_of_the_drivers_is_what_they_declare():
    table = CONFIGURATION.split('| Database | Library | Port | Notes |\n', 1)[1].split('\n\n', 1)[0]
    rows = {cells[0]: cells[1:] for cells in ([cell.strip() for cell in line.strip('|').split('|')]
                                              for line in table.splitlines()[1:])}
    below = CONFIGURATION.split('Below the check, each database adds what it can:\n\n', 1)[1].split('\n\n', 1)[0]
    assert set(rows) == {driver.label for driver in ALL_DRIVERS.values()}
    for driver in ALL_DRIVERS.values():
        library, port, notes = rows[driver.label]
        assert library.startswith(f'`{driver.package}`' if driver.package else 'built in'), driver.label
        if driver.package:
            line = re.search(rf'^(# )?{re.escape(driver.package)}==', read('requirements-drivers.txt'), re.M)
            assert ('Not installed by default' in notes) == bool(line[1]), driver.label
        assert port == (str(driver.default_port) if driver.network and driver.port_field else ''), driver.label
        assert ('`;`' in notes) == bool(driver.semicolon_free) and f'**{driver.label}**' in below, driver.label
    for guide in ('docs/ibmi-driver.md', 'lib/README.txt'):
        assert re.findall(r'https://repo1\S+', read(guide)) == [JT400_URL] * 2, guide


def test_links_point_to_existing_files_and_headings():
    links = [(ROOT / page, target) for page in GUIDES for target in re.findall(r'\]\(([^)\s]+)\)', read(page))]
    # The pages link the guide that says how to get what a driver needs
    links += [(ROOT / 'docs' / 'pages', driver.guide) for driver in ALL_DRIVERS.values()]
    for page, target in links:
        if target.startswith(('http://', 'https://', 'mailto:')):
            continue
        path, _, anchor = target.partition('#')
        file = (page.parent / path).resolve() if path else page
        assert file.exists(), f'{page.name}: {target}'
        if anchor and file.suffix == '.md':
            headings = re.findall(r'^#+ (.+)$', file.read_text(encoding='utf-8'), re.M)
            slugs = {re.sub(r'[^a-z0-9 -]', '', heading.lower()).strip().replace(' ', '-') for heading in headings}
            assert anchor in slugs, f'{page.name}: {target}'


def test_the_api_reference_has_the_endpoints_and_what_the_token_can_change(app):
    routes = {(method, re.sub(r'<(?:\w+:)?\w+>', '{id}', rule.rule)): rule.endpoint
              for rule in app.url_map.iter_rules() for method in rule.methods - {'HEAD', 'OPTIONS'}}
    documented = re.findall(r'^\| (GET|POST|PUT|DELETE) \| `([^`?]+)', read('docs/api-reference.md'), re.M)
    assert len(documented) > 10 and set(documented) <= set(routes)
    assert {routes[row] for row in documented if row[0] != 'GET'} == TOKEN_ACTIONS


def test_operators_and_template_variables():
    assert sorted(re.findall(r'^\| `(\w+)` \|', read('docs/routing-rules.md'), re.M)) == sorted(OPERATORS)
    assert f'{len(OPERATORS)} operators' in read('README.md')
    service = ast.parse((PACKAGE / 'notifications' / 'email_service.py').read_text(encoding='utf-8'))
    context = next(node.value for node in ast.walk(service) if isinstance(node, ast.Assign)
                   and ast.unparse(node).startswith('context = dict('))
    table = read('docs/templates.md').split('## Variables')[1].split('## Subject')[0]
    assert {*re.findall(r'^\| `(\w+)` \|', table, re.M)} == {keyword.arg for keyword in context.keywords}


def test_versions():
    versions = re.findall(r'"(3\.\d+)"', read('.github/workflows/ci.yml').split('matrix')[1].split('steps')[0])
    assert f'Python {versions[0]} to {versions[-1]}' in read('README.md')
    assert all(f'Python {versions[0]}+' in read(script) for script in ('start.bat', 'start.sh'))
    # Settings and the health check show the version, which must be the first one in the CHANGELOG
    assert re.search(r'^## (\S+)', read('CHANGELOG.md'), re.M)[1] == __version__


def test_the_buttons_and_the_menus_that_the_guides_name_are_in_the_pages():
    pages = ' '.join(path.read_text(encoding='utf-8') for path in (
        *TEMPLATES.glob('*.html'), STATIC / 'js' / 'app.js', *(PACKAGE / 'notifications' / 'channels').glob('*.py')))
    pages += ' '.join(driver.label for driver in ALL_DRIVERS.values())
    not_labels = {'Databases and APIs', 'Triage', 'Scheduling', 'Reliable delivery',   # features, in the README
                  'Windows', 'Linux', 'Linux and macOS', 'Docker', 'IIS'}
    # What's next names what is not there yet
    for page in (page for page in GUIDES if not page.startswith(('.github/', 'docs/whats-next'))):
        for label in set(re.findall(r'\*\*([A-Z][A-Za-z ]+?)\*\*', read(page))) - not_labels:
            assert label in pages, f'{page}: **{label}**'
