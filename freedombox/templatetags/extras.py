# SPDX-License-Identifier: AGPL-3.0-or-later

import os
from urllib.parse import urlparse

from django import template
from django.utils.safestring import mark_safe

from freedombox import clients as clients_module
from freedombox import utils, web_server

register = template.Library()


def mark_active_menuitem(menu, path):
    """Mark the best-matching menu item with 'active'

    Input: a menu dict in the form of:
        [{'url': '/path/to/choice1/', 'text': 'choice 1'}, {'url': ...}]

    URL paths are expected to end with a slash for matches to work properly.

    Output: The same dictionary; the best-matching URL dict gets the value
    'active': True. All other URL dicts get the value 'active': False.

    Note: this sets the 'active' values on the menu itself, not on a copy.
    """
    best_match = ''
    best_match_item = None

    for urlitem in menu:
        urlitem['active'] = False
        if not path.startswith(str(urlitem['url'])):
            continue

        match = os.path.commonprefix([str(urlitem['url']), path])
        if len(match) > len(best_match):
            best_match = match
            best_match_item = urlitem

    if best_match_item:
        best_match_item['active'] = True

    return menu


@register.inclusion_tag('subsubmenu.html', takes_context=True)
def show_subsubmenu(context, menu):
    """Mark the active menu item and display the subsubmenu"""
    menu = mark_active_menuitem(menu, context['request'].path)
    return {'subsubmenu': menu}


@register.filter(name='clients_of_type')
def clients_of_type(clients, client_type):
    """Filter and get clients of a particular type"""
    return clients_module.of_type(clients, client_type)


@register.filter(name='lookup')
def lookup(dictionary, key):
    """Get the value in the dictionary at given key"""
    return dictionary[key]


def _is_internal_url(url):
    """Check if the given link is internal or not.

    A URL is internal if it is relative URL or points to one of the domains
    managed by FreedomBox.
    """
    parsed_url = urlparse(str(url))
    if not parsed_url.netloc:
        return True

    from freedombox.modules.names.components import DomainName
    return parsed_url.netloc in DomainName.list_names()


@register.filter(name='clients_get_platforms')
def clients_get_platforms(clients):
    """Return lists of self hosted platforms and all other platforms."""
    other = []
    web = []
    for client in clients:
        for platform in client['platforms']:
            if platform['type'] == 'web' and _is_internal_url(platform['url']):
                web.append(platform)
            else:
                other.append(platform)

    return {'web': web, 'other': other}


@register.simple_tag(name='icon')
def icon(url: str, *args, **kwargs):
    """Insert an SVG icon inline."""
    icon_name = url.rpartition('/')[2].partition('.')[0]

    def add_attributes(text: str) -> str:
        """Append attributes to the <svg> elment."""
        if 'class' not in kwargs:
            kwargs['class'] = 'svg-icon'

        kwargs['data-icon-name'] = icon_name
        attributes = ' '.join(
            (f'{key}="{value}"' for key, value in kwargs.items()))
        text = text.replace('<svg', f'<svg {attributes} ', count=1)
        text = text.replace('autoidmagic-', utils.random_string() + '-')
        return text

    if '/' not in url:
        # Only icon name specified
        url = f'theme/icons/{url}.svg'

    path = web_server.resolve_static_path(url)
    try:
        icon_text = path.read_text()
    except FileNotFoundError:
        raise ValueError(f'Icon {url} not found.')
    else:
        # Skip the line with <?xml> header.
        if icon_text and icon_text.startswith('<?xml'):
            icon_lines = icon_text.splitlines()
            icon_text = '\n'.join(icon_lines[1:])

        icon_text = add_attributes(icon_text)

    return mark_safe(icon_text)


@register.filter(name='format_bytes')
def format_bytes(size: int):
    """Return human readable disk size (in IEC units: KiB/MiB) from bytes."""
    return utils.format_bytes(size)


@register.filter(name='format_bytes_si')
def format_bytes_si(size: int):
    """Return human readable disk size (in SI units: KB/MB) from bytes."""
    return utils.format_bytes_si(size)


@register.filter(name='format_speed')
def format_speed(speed: int):
    """Return human readable disk op. speed (KiB/s) from bytes/s."""
    return utils.format_speed(speed)


@register.filter(name='format_duration')
def format_duration(seconds: int):
    """Return human readable duration (3 minutes) from seconds."""
    return utils.format_duration(seconds)
