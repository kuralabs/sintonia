# Copyright (C) 2026 KuraLabs S.R.L.
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""
Channel lists: ``[[channels]]`` entries from numbered services, as TOML,
and from ``dvbv5-scan`` channel files (``sintonia import``).
"""

from .frontend import SYSTEM_NAMES
from .standards.base import format_number


def parse(text):
    """
    Parse a dvbv5 channel file.

    :param str text: File contents.

    :return: One dict per entry, with ``name`` plus the file's keys.
    :rtype: list
    """
    entries = []
    current = None
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith('#'):
            continue
        if line.startswith('[') and line.endswith(']'):
            current = {'name': line[1:-1].strip()}
            entries.append(current)
        elif current is not None and '=' in line:
            key, value = (part.strip() for part in line.split('=', 1))
            current[key] = value
    return entries


def import_channels(standard, entries):
    """
    Convert parsed dvbv5 entries into channel configurations.

    :param standard: The standard of the channels.
    :type standard: sintonia.standards.base.Standard
    :param list entries: Output of ``parse()``. Entries of other delivery
     systems are left out.

    :return: Channel dicts in ``[[channels]]`` format, sorted by number
     (Up/Down follows this order).
    :rtype: list

    :raises NotImplementedError: If the standard cannot import.
    """
    entries = [
        entry for entry in entries
        if 'DELIVERY_SYSTEM' not in entry
        or SYSTEM_NAMES.get(entry['DELIVERY_SYSTEM'])
        in standard.delivery_systems
    ]
    return format_channels(standard, standard.from_dvbv5(entries))


def format_channels(standard, services, comments=None):
    """
    Number services and turn them into channel configurations.

    :param standard: The standard of the services.
    :type standard: sintonia.standards.base.Standard
    :param list services: ``Service`` objects.
    :param dict comments: A comment for the channels of each multiplex.

    :return: Channel dicts in ``[[channels]]`` format, sorted by number.
    :rtype: list
    """
    channels = []
    for service, number in standard.number(services):
        fields = standard.channel_fields(service.multiplex)
        channel = {
            'number': format_number(number),
            'name': service.name,
            'frequency': fields.pop('frequency'),
            'service_id': service.service_id,
            **fields,
        }
        if comments and service.multiplex in comments:
            channel['comment'] = comments[service.multiplex]
        channels.append(channel)
    return channels


def _toml_string(value):
    """
    :param str value: Any string.

    :return: A TOML string: literal (single quotes) when possible.
    :rtype: str
    """
    if "'" not in value and '\n' not in value:
        return f"'{value}'"
    escaped = value.replace('\\', '\\\\').replace('"', '\\"')
    return '"' + escaped.replace('\n', '\\n') + '"'


def to_toml(channels, header=(), standard=None):
    """
    Render channels as TOML ``[[channels]]`` tables.

    :param list channels: Output of ``format_channels()``. An optional
     ``comment`` key is written as a comment above its table.
    :param tuple header: Lines of the leading comment.
    :param standard: The standard of the channels, named in the output.
    :type standard: sintonia.standards.base.Standard

    :return: TOML text.
    :rtype: str
    """
    lines = [f'# {line}' if line else '#' for line in header]
    if standard is not None:
        lines += [
            '',
            f'standard = {_toml_string(standard.name)}',
            '# Add settings ([server], [transcode], ...) below this line,',
            '# not above: TOML would put `standard` in the table before it.',
        ]
    for channel in channels:
        lines.append('')
        if channel.get('comment'):
            lines.append(f'# {channel["comment"]}')
        lines.append('[[channels]]')
        for key, value in channel.items():
            if key == 'comment':
                continue
            if isinstance(value, str):
                value = _toml_string(value)
            lines.append(f'{key} = {value}')
    return '\n'.join(lines) + '\n'
