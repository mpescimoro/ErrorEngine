"""
How a database reads the text of a query, as far as the check of writes needs it: where its strings, names and
comments begin and end, and which statements read. Each driver declares the reading of its database; the check
is one for all, and refuses what it cannot read.
"""
import re
import string
from dataclasses import dataclass

# Wherever they are: a CTE with DELETE, SELECT ... INTO, a procedure that can write
WRITE_WORDS = re.compile(r'\b(INSERT|UPDATE|DELETE|MERGE|UPSERT|DROP|ALTER|TRUNCATE|CREATE|GRANT|REVOKE|'
                         r'RENAME|EXEC|EXECUTE|CALL|INTO)\b')
# The closing of an Oracle q'[...]', after the delimiter that opens it
Q_CLOSING = {'[': ']', '{': '}', '(': ')', '<': '>'}
# The tag of PostgreSQL's $tag$: letters, digits but first, and _, where any character past ASCII is a letter
DOLLAR_TAG = re.compile(r'\$((?:[A-Za-z_\x80-\U0010ffff][A-Za-z_0-9\x80-\U0010ffff]*)?)\$')
# The keywords are ASCII: str.upper() would also make S of ſ and I of ı, letters of a name for the database
ASCII_UPPER = str.maketrans(string.ascii_lowercase, string.ascii_uppercase)


def starts_word(text: str, i: int) -> bool:
    """
    Whether text[i] is not the continuation of a name: q'...' and $$...$$ open only there. PostgreSQL reads any
    character past ASCII as a letter of a name: x€$$ is a name.
    """
    return i == 0 or not (text[i - 1].isalnum() or text[i - 1] in '_$' or not text[i - 1].isascii())


@dataclass(frozen=True)
class Reading:
    """The reading of one database. The defaults are standard SQL: '...' with '', "..." a name, -- and /* */."""
    # \ escapes the next character in '...' (MySQL)
    backslash: bool = False
    # Outside a string the database still reads \ with the next character (MySQL's \N is NULL): a value of its
    # own, so a word glued after it (\NINTO) does not hide behind it
    backslash_outside: bool = False
    # "...": a 'name', or a 'string' with the escapes of '...' (MySQL without ANSI_QUOTES)
    double_quotes: str = 'name'
    # `name` (MySQL, SQLite)
    backticks: bool = False
    # [name]: 'doubled' where ]] is a ] in the name (SQL Server), 'plain' where the first ] closes it (SQLite)
    brackets: str = ''
    # $tag$...$tag$ and E'...' with the escapes of \ (PostgreSQL)
    dollar_quotes: bool = False
    # q'[...]', q'!...!' (Oracle)
    q_quotes: bool = False
    # /* /* */ */ is one comment (PostgreSQL, SQL Server, Db2)
    nested_comments: bool = False
    # # opens a comment to the end of the line (MySQL)
    hash_comments: bool = False
    # -- opens a comment only before an ASCII space or control character (MySQL): 1--1 is code, as is --
    # before a space past ASCII
    dash_needs_space: bool = False
    # /*! */ and /*M! */ hold code that the server runs (MySQL, MariaDB)
    code_in_comments: bool = False
    # The words a statement that reads starts with
    reads: tuple = ('SELECT', 'WITH')
    # Settings of the session a statement may start with, that change no data (SQL Server)
    settings: re.Pattern = None
    # Words of statements that do not read, refused wherever they are: where the ; between statements is optional
    refused_anywhere: tuple = ()

    def write_keyword(self, sql: str):
        """
        The word that lets the query change data (e.g. 'DELETE'); None for a read query. Every statement must
        start with a word of reads and contain no word that writes. A statement that starts with a name gives the
        name: SQL Server runs [dbo].[CleanUp] as it runs dbo.CleanUp. A string, name or comment left open gives
        what is open, as a line comment broken by a line end other than \\n does, or a NUL character, which some
        databases read as the end of the text: in doubt, the check refuses. It reads the text: a function with
        effects called from a SELECT still gets through, a database user that can only read does not.
        """
        if '\0' in (sql or ''):
            return 'a NUL character'
        code = self._code(sql or '')
        if isinstance(code, str):
            return code
        text, names = code
        text = text.translate(ASCII_UPPER)
        # A word glued to a number is a word of its own, as the server reads SELECT .1INTO OUTFILE as .1 and
        # INTO: a digit before a letter bounds the word (an unquoted name like col1into is refused too; quote it)
        text = re.sub(r'(?<=[0-9])(?=[A-Z])', ' ', text)
        for word in self.refused_anywhere:
            if re.search(rf'\b{word}\b', text):
                return word
        for statement in text.split(';'):
            while self.settings and (skip := self.settings.match(statement)):
                statement = statement[skip.end():]
            # The first word also after signs: {CALL ...} runs, as what /*!!! leaves in front of a DROP
            first = re.search(r'[A-Z]+|\0(\d+)\0', statement)
            if not first:
                continue
            if first.group(1) is not None:
                return names[int(first.group(1))]
            if first.group() not in self.reads:
                return first.group()
            found = WRITE_WORDS.search(statement)
            if found:
                return found.group(1)
        return None

    def _code(self, text: str, versioned: bool = False):
        """
        (code, names): the text with strings and comments as spaces and each name as \0 its number \0, and the
        names in quotes in order; or what is left open, as 'an unclosed string'. versioned: the content of a /*! */,
        where a comment is refused.
        """
        code, names, i, size = [], [], 0, len(text)
        while i < size:
            char, pair = text[i], text[i:i + 2]
            after_word = not starts_word(text, i)
            if pair == '--' and (not self.dash_needs_space or i + 2 == size or ord(text[i + 2]) <= 32
                                 or text[i + 2] == '\x7f') or char == '#' and self.hash_comments:
                if versioned:
                    return 'a comment inside /*! */'
                end = text.find('\n', i)
                end = size if end < 0 else end
                # SQL Server and PostgreSQL also end the line at a carriage return, MySQL and SQLite do not:
                # where a line ends in another way than \n (or \r\n), what follows could be code or comment
                if len(text[i:end].splitlines()) > 1:
                    return 'a comment with a line break other than a newline'
                i = end
                code.append(' ')
            elif pair == '/*' and self.code_in_comments and re.match(r'/\*M?!', text[i:i + 4]):
                # /*! */ and /*M! */ hold code the server runs only if its version fits, and we cannot know the
                # version. Where it does not fit, the server skips to the */, past a /* */ inside too; where it
                # fits, it reads the content as code, where a string, a name or a comment, # and -- to the end of
                # the line, can reach past that */. So a comment inside is refused, and the content is read on its
                # own and checked (what is left open in it is refused); then the rest after the */.
                start = re.match(r'/\*M?!\d*', text[i:]).end() + i
                end = text.find('*/', start)
                if end < 0:
                    return 'an unclosed comment'
                if '/*' in text[start:end + 1]:
                    return 'a comment inside /*! */'
                inner = self._code(text[start:end], versioned=True)
                if isinstance(inner, str):
                    return inner
                inner_code, inner_names = inner
                base = len(names)
                names.extend(inner_names)
                code.append(' ' + re.sub(r'\x00(\d+)\x00',
                                         lambda m: f'\x00{int(m.group(1)) + base}\x00', inner_code) + ' ')
                i = end + 2
            elif pair == '/*':
                depth, i = 1, i + 2
                while i < size and depth:
                    if self.nested_comments and text.startswith('/*', i):
                        depth, i = depth + 1, i + 2
                    elif text.startswith('*/', i):
                        depth, i = depth - 1, i + 2
                    else:
                        i += 1
                if depth:
                    return 'an unclosed comment'
                code.append(' ')
            elif self.dollar_quotes and char == '$' and not after_word and (tag := DOLLAR_TAG.match(text, i)):
                end = text.find(tag.group(), tag.end())
                if end < 0:
                    return 'an unclosed string'
                i = end + len(tag.group())
                code.append(' ')
            elif self.dollar_quotes and char in 'eE' and text[i + 1:i + 2] == "'" and not after_word:
                i = self._closed(text, i + 1, "'", backslash=True)
                if i < 0:
                    return 'an unclosed string'
                code.append(' ')
            elif (self.q_quotes and char in 'qQ' and text[i + 1:i + 2] == "'"
                  and (not after_word or text[i - 1] in 'nN' and starts_word(text, i - 1))):
                if i + 2 == size:
                    return 'an unclosed string'
                closing = Q_CLOSING.get(text[i + 2], text[i + 2]) + "'"
                end = text.find(closing, i + 3)
                if end < 0:
                    return 'an unclosed string'
                i = end + 2
                code.append(' ')
            elif char == "'" or char == '"' and self.double_quotes == 'string':
                i = self._closed(text, i, char, backslash=self.backslash)
                if i < 0:
                    return 'an unclosed string'
                code.append(' ')
            elif char == '"' or char == '`' and self.backticks or char == '[' and self.brackets:
                start = i
                if char == '[' and self.brackets == 'plain':
                    end = text.find(']', i + 1)
                    i = end + 1 if end >= 0 else -1
                else:
                    i = self._closed(text, i, ']' if char == '[' else char, backslash=False)
                if i < 0:
                    return 'an unclosed name'
                names.append(text[start:i].upper())
                code.append(f' \0{len(names) - 1}\0 ')
            elif self.backslash_outside and char == '\\':
                # \ with the next character is a value (MySQL's \N is NULL): a boundary for a word glued after it
                code.append(' ')
                i += 2
            else:
                code.append(char)
                i += 1
        return ''.join(code), names

    @staticmethod
    def _closed(text: str, start: int, closing: str, backslash: bool) -> int:
        """Where the quoted text opened at start ends, past its closing; a doubled closing is part of it. -1: open."""
        i = start + 1
        while i < len(text):
            if backslash and text[i] == '\\':
                i += 2
            elif text[i] == closing and text[i + 1:i + 2] == closing:
                i += 2
            elif text[i] == closing:
                return i + 1
            else:
                i += 1
        return -1


# Db2: AS/400 and IBM i read the same way
DB2 = Reading(nested_comments=True, reads=('SELECT', 'WITH', 'VALUES'))
