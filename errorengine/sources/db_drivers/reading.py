"""
Whether a query only reads or can change data, from its text. Each driver declares how its database writes strings,
names and comments, because what they hold is not code. This check stops mistakes, not someone who tries to get around
it (docs/configuration.md).
"""
import re
from dataclasses import dataclass

# Wherever they are: a CTE with DELETE, SELECT ... INTO, a procedure that can write
WRITE_WORDS = re.compile(r'\b(INSERT|UPDATE|DELETE|MERGE|UPSERT|DROP|ALTER|TRUNCATE|CREATE|GRANT|REVOKE|'
                         r'RENAME|EXEC|EXECUTE|CALL|INTO)\b')

# One that is not closed goes on to the end of the text (\Z)
LINE_COMMENT = r'--[^\n]*'
COMMENT = r'/\*.*?(?:\*/|\Z)'
NESTED_COMMENT = r'/\*(?>/\*.*?\*/|.)*?(?:\*/|\Z)'   # it can hold another comment
STRING = r"'(?:[^']++|'')*+(?:'|\Z)"
ESCAPED_STRING = r"'(?:[^'\\]++|''|\\.)*+(?:'|\Z)"   # with \ escapes
Q_STRING = r"\b[nN]?[qQ]'(?:\[.*?\]'|\{.*?\}'|\(.*?\)'|<.*?>'|(?P<q>[^\s\[{(<]).*?(?P=q)'|.*\Z)"   # Oracle's q'[...]'
DOLLAR_STRING = r'(?<![\w$])\$(?P<tag>\w*)\$.*?(?:\$(?P=tag)\$|\Z)'   # PostgreSQL's $tag$...$tag$
NAME = r'"(?:[^"]++|"")*+(?:"|\Z)'
BACKTICKS = r'`[^`]*+(?:`|\Z)'
BRACKETS = r'\[[^\]]*+(?:\]|\Z)'


@dataclass(frozen=True)
class Reading:
    """How one database reads the text of a query: standard SQL, unless told otherwise."""
    # The comments, the strings and the names in quotes
    quoted: tuple = (LINE_COMMENT, COMMENT, STRING, NAME)
    # The words that a statement can start with when it only reads
    reads: tuple = ('SELECT', 'WITH')
    # Settings of the session that a statement can start with: they change no data
    settings: re.Pattern = None
    # Words of statements that do more than read, refused wherever they are because the ; between statements is optional
    refused_anywhere: tuple = ()

    def write_keyword(self, sql: str):
        """
        The word that lets the query change data (e.g. 'DELETE'); None for a query that only reads. Every statement must
        start with one of the words in reads, and contain no word that writes.
        """
        text = (sql or '') + '\n'

        def blank(found):
            if found.end() == len(text):
                return "'"   # not closed: a closed one cannot reach the end of the line added above
            # A name leaves a mark: in SQL Server, a statement that starts with one, such as [dbo].[CleanUp], runs a
            # procedure
            return ' \0 ' if found.group()[0] in '"`[' else ' '
        code = re.sub('|'.join(self.quoted), blank, text, flags=re.DOTALL).upper()
        if "'" in code:
            return 'an unclosed string or comment'
        for word in self.refused_anywhere:
            if re.search(rf'\b{word}\b', code):
                return word
        for statement in code.split(';'):
            while self.settings and (skip := self.settings.match(statement)):
                statement = statement[skip.end():]
            first = re.search(r'[A-Z]+|\0', statement)
            if first and first.group() not in self.reads:
                return 'a statement that starts with a name' if first.group() == '\0' else first.group()
            found = WRITE_WORDS.search(statement)
            if found:
                return found.group()
        return None


# Db2: AS/400 and IBM i read SQL in the same way
DB2 = Reading(quoted=(LINE_COMMENT, NESTED_COMMENT, STRING, NAME), reads=('SELECT', 'WITH', 'VALUES'))
