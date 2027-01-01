"""
The colors of the pages and of the default email: a text is readable when its contrast with what is behind it is at
least 4.5 to 1, the AA level of the WCAG.
"""
import re

import pytest

from errorengine import EMAIL_TEMPLATES, STATIC
from errorengine.notifications.channels import CHANNEL_TYPES

CSS = re.sub(r'(?s)/\*.*?\*/', '', (STATIC / 'css' / 'app.css').read_text(encoding='utf-8'))
VARIABLES = dict(re.findall(r'(--color-[a-z-]+): (#[0-9a-f]{6});', CSS))
# The background of a card, of the page, and of a row under the pointer
PAGE = [VARIABLES[f'--color-{name}'] for name in ('bg-card', 'bg', 'border-light')]


def hexadecimal(color: str):
    """#rrggbb of a color in a sheet; None for one that depends on something else, such as transparent or inherit."""
    color = color.strip()
    if color.startswith('var('):
        return VARIABLES.get(color[4:-1])
    if color == 'white':
        return '#ffffff'
    if re.fullmatch('#[0-9a-f]{3}', color):
        return '#' + ''.join(digit * 2 for digit in color[1:])
    return color if re.fullmatch('#[0-9a-f]{6}', color) else None


def contrast(one: str, other: str) -> float:
    def luminance(color):
        parts = [int(color[i:i + 2], 16) / 255 for i in (1, 3, 5)]
        red, green, blue = (part / 12.92 if part <= 0.03928 else ((part + 0.055) / 1.055) ** 2.4 for part in parts)
        return 0.2126 * red + 0.7152 * green + 0.0722 * blue
    darker, lighter = sorted((luminance(one), luminance(other)))
    return (lighter + 0.05) / (darker + 0.05)


def unreadable(texts: dict) -> dict:
    """
    Of the pairs {where: (text, background)}, those with a contrast under 4.5: {where: (text, background, contrast)}.
    """
    return {where: (*pair, round(contrast(*pair), 2)) for where, pair in texts.items() if contrast(*pair) < 4.5}


def test_the_contrast_itself():
    assert contrast('#000000', '#ffffff') == 21 and contrast('#ffffff', '#ffffff') == 1
    assert round(contrast('#777777', '#ffffff'), 2) == 4.48


def test_the_texts_of_the_pages():
    pairs, alone = {}, set()
    for selector, rules in re.findall(r'([^{}]+)\{([^{}]*)\}', CSS):
        declared = dict(re.findall(r'(?:^|;)\s*(background|color):\s*([^;]+)', rules))
        text, background = (hexadecimal(declared.get(name, '')) for name in ('color', 'background'))
        selector = ' '.join(selector.split())
        if text and background:
            pairs[selector] = text, background
        elif text and text != '#ffffff':   # white is for elements whose background is set elsewhere
            alone.add((selector, text))
    assert len(pairs) > 15 and len(alone) > 25
    pairs.update({(selector, behind): (text, behind) for selector, text in alone for behind in PAGE
                  if not re.search(r'status-dot|empty-state-icon', selector)})   # not texts
    assert unreadable(pairs) == {}


@pytest.mark.parametrize('kind', CHANNEL_TYPES.values(), ids=CHANNEL_TYPES)
def test_the_color_of_a_type_of_channel(kind):
    """
    White on the color, in the badge, and the color on a card, in the links of the guide. For an icon on its tint, 3 is
    enough.
    """
    color, tint = hexadecimal(kind.color), hexadecimal(kind.tint)
    assert unreadable({'badge': ('#ffffff', color), 'guide': (color, PAGE[0])}) == {}
    assert contrast(color, tint) >= 3


def test_the_default_email():
    html = (EMAIL_TEMPLATES / 'default.html').read_text(encoding='utf-8')
    pairs = {}
    for style in re.findall(r'style="([^"]*)"', html):
        declared = dict(re.findall(r'(?:^|;)\s*(background|color):\s*([^;]+)', style))
        text = hexadecimal(declared.get('color', ''))
        if text:
            behind = [declared['background']] if 'background' in declared else ['#ffffff', '#f7f7f7']
            behind = ['#0f766e'] if text == '#e6f4f1' else behind   # the description, in the colored band
            pairs.update({(style, other): (text, hexadecimal(other)) for other in behind})
    assert len(pairs) > 8 and unreadable(pairs) == {}
