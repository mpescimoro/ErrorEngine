"""The fonts and icons are served by ErrorEngine: the pages also work on a server without Internet access."""
import re

from errorengine import STATIC, TEMPLATES


def test_the_pages_load_their_own_files():
    for path in (*TEMPLATES.rglob('*.html'), *STATIC.rglob('*.css')):
        text = path.read_text(encoding='utf-8')
        assert not re.search(r'googleapis|gstatic|jsdelivr|cdnjs|unpkg', text, re.I), path
        if path.suffix == '.css':
            for url in re.findall(r'url\(["\']?([^"\')?#]+)', text):
                assert (path.parent / url).is_file(), f'{path.name}: {url}'
