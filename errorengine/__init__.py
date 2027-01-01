"""
The code of ErrorEngine, grouped by role: sources/ (where the rows of a query come from), notifications/ (where
the errors go) and pages/ (the web pages and the API). The folders it uses are named here, once.
"""
from pathlib import Path

PACKAGE = Path(__file__).resolve().parent
# The installation: serve.py, .env, lib/, logs/ and instance/
ROOT = PACKAGE.parent
# The internal database, instance/errorengine.db. Flask is told where it is: by itself it would look under sys.prefix
# when ErrorEngine is in the same folder as its Python
INSTANCE = ROOT / 'instance'
DEFAULT_DATABASE = 'sqlite:///errorengine.db'
TEMPLATES = PACKAGE / 'pages' / 'templates'
STATIC = PACKAGE / 'pages' / 'static'
EMAIL_TEMPLATES = TEMPLATES / 'email'
JT400_JAR = ROOT / 'lib' / 'jt400.jar'
