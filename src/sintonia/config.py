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
Configuration loading and validation.

The configuration is a TOML file. It is validated and normalised (defaults
filled in) with ferberus schemas, then exposed as an objns ``Namespace``.

Validation has two passes. The first validates the core's sections, lets
``[standards.<name>]`` and the channels' extra fields through, and checks
that the standards named are installed. The second validates those with
the schemas of the standards: ``[standards.<name>]`` with the standard's
``schema``, and the channels' extra fields with the selected standard's
``channel_schema``.
"""

import tomllib
from copy import deepcopy
from pathlib import Path

from ferberus import Validator
from objns import Namespace

from . import standards
from .transcode import BITRATES, CODECS, FALLBACK, PROFILES

HWACCELS = ['auto', 'nvidia', 'vaapi', 'qsv', 'none']
ENCODES = ['auto', 'hardware', 'software', 'off']
DECODES = ['hardware', 'any']
H264_PROFILES = ['high', 'main', 'baseline']

BITRATE = r'^[0-9]+(\.[0-9]+)?[kKmM]?$'



def _codec_schema(codec):
    """
    Settings of one codec. Every codec has the same; the defaults differ
    only for the fallback codec, which every browser decodes: it may run on
    the CPU when no GPU can encode it, and goes to every browser.

    :param str codec: A codec of ``CODECS``.

    :return: A ferberus schema.
    :rtype: dict
    """
    schema = {
        # 'auto': on the GPU when it can, else on the CPU for the fallback
        # codec and off for the others.
        'encode': {'type': 'string', 'default': 'auto', 'allowed': ENCODES},
        # Which browsers get the codec: those decoding it in hardware, or
        # any that can decode it.
        'decode': {
            'type': 'string',
            'default': 'any' if codec == FALLBACK else 'hardware',
            'allowed': DECODES,
        },
        'bitrates': {
            'type': 'dict',
            'default': {},
            'schema': {
                profile: {
                    'type': 'string', 'default': bitrate, 'regex': BITRATE,
                }
                for profile, bitrate in BITRATES[codec].items()
            },
        },
    }
    if codec == 'h264':
        schema['profile'] = {
            'type': 'string', 'default': 'high', 'allowed': H264_PROFILES,
        }
    return schema


CHANNEL_SCHEMA = {
    'number': {'type': 'string', 'required': True, 'empty': False},
    'name': {'type': 'string', 'required': True, 'empty': False},
    'frequency': {'type': 'integer', 'required': True, 'min': 1},
    'service_id': {
        'type': 'integer', 'required': True, 'min': 1, 'max': 65535,
    },
    'audio': {'type': 'integer', 'default': 0, 'min': 0},
}

SCHEMA = {
    # The broadcast standard of the channels, and the standards' options.
    'standard': {'type': 'string', 'default': standards.DEFAULT},
    'standards': {
        'type': 'dict',
        'default': {},
        'valuesrules': {'type': 'dict'},
    },
    'server': {
        'type': 'dict',
        'default': {},
        'schema': {
            'host': {'type': 'string', 'default': '0.0.0.0'},
            'port': {
                'type': 'integer', 'default': 8080, 'min': 1, 'max': 65535,
            },
        },
    },
    'tuners': {
        'type': 'dict',
        'default': {},
        'schema': {
            # Empty means every /dev/dvb/adapterN found at startup.
            'adapters': {
                'type': 'list',
                'default': [],
                'schema': {'type': 'integer', 'min': 0},
            },
            'lock_timeout': {
                'type': 'number', 'default': 5.0, 'min': 0.5,
            },
            # Keep the channels next to the current one live on spare
            # tuners, so that Up/Down does not wait for a retune.
            'prewarm': {'type': 'boolean', 'default': True},
        },
    },
    'transcode': {
        'type': 'dict',
        'default': {},
        'schema': {
            'ffmpeg': {
                'type': 'string',
                'default': '/usr/lib/jellyfin-ffmpeg/ffmpeg',
            },
            'hwaccel': {
                'type': 'string', 'default': 'auto', 'allowed': HWACCELS,
            },
            'gpu': {'type': 'integer', 'default': 0, 'min': 0},
            'vaapi_device': {
                'type': 'string', 'default': '/dev/dri/renderD128',
            },
            # Quality profiles offered to viewers.
            'profiles': {
                'type': 'list',
                'default': list(PROFILES),
                'minlength': 1,
                'schema': {'type': 'string', 'allowed': list(PROFILES)},
            },
            # Profile of a viewer who has not chosen one, by platform.
            'defaults': {
                'type': 'dict',
                'default': {},
                'schema': {
                    'desktop': {
                        'type': 'string', 'default': '1080p60',
                        'allowed': list(PROFILES),
                    },
                    'phone': {
                        'type': 'string', 'default': '720p30',
                        'allowed': list(PROFILES),
                    },
                },
            },
            # Transcodes running at once, pre-warmed ones included: the
            # GeForce limit of NVENC sessions (12 since driver 591.44).
            'max_streams': {'type': 'integer', 'default': 12, 'min': 1},
            # One table per codec, all with the same settings.
            'codecs': {
                'type': 'dict',
                'default': {},
                'schema': {
                    codec: {
                        'type': 'dict',
                        'default': {},
                        'schema': _codec_schema(codec),
                    }
                    for codec in CODECS
                },
            },
            'audio_bitrate': {
                'type': 'string', 'default': '128k', 'regex': BITRATE,
            },
            'audio_normalize': {'type': 'boolean', 'default': True},
        },
    },
    'mediamtx': {
        'type': 'dict',
        'default': {},
        'schema': {
            'binary': {'type': 'string', 'default': 'mediamtx'},
            'rtsp_port': {'type': 'integer', 'default': 8554},
            'api_port': {'type': 'integer', 'default': 9997},
            'webrtc_port': {'type': 'integer', 'default': 8889},
            'webrtc_udp_port': {'type': 'integer', 'default': 8189},
            # Extra IPs or hostnames advertised as ICE candidates, for when
            # the container cannot see the address clients reach it at.
            'webrtc_hosts': {
                'type': 'list', 'default': [],
                'schema': {'type': 'string'},
            },
        },
    },
    'streams': {
        'type': 'dict',
        'default': {},
        'schema': {
            # Seconds without viewers before a stream is stopped.
            'idle_timeout': {'type': 'number', 'default': 30, 'min': 1},
        },
    },
    'channels': {
        'type': 'list',
        'required': True,
        'minlength': 1,
        # Fields of the standard are validated in the second pass.
        'schema': {
            'type': 'dict', 'schema': CHANNEL_SCHEMA, 'allow_unknown': True,
        },
    },
}


class ConfigError(Exception):
    """
    The configuration is missing, unreadable or invalid.
    """


def _format_errors(errors, prefix=''):
    """
    Flatten ferberus' nested error tree into readable lines.

    :param dict errors: ``Validator.errors``.
    :param str prefix: Dotted path of the parent field.

    :return: One ``path: message`` line per error.
    :rtype: list
    """
    lines = []
    for field, messages in errors.items():
        path = f'{prefix}.{field}' if prefix else str(field)
        for message in messages:
            if isinstance(message, dict):
                lines.extend(_format_errors(message, path))
            else:
                lines.append(f'{path}: {message}')
    return lines


def _check(schema, document, path):
    """
    Validate a document against a schema.

    :param dict schema: ferberus schema.
    :param dict document: What to validate.
    :param str path: Dotted path of the document, for the messages.

    :return: The normalised document.
    :rtype: dict

    :raises ConfigError: If the document does not match the schema.
    """
    validator = Validator(schema)
    if not validator.validate(deepcopy(document)):
        raise ConfigError(
            'invalid configuration:\n  '
            + '\n  '.join(_format_errors(validator.errors, path))
        )
    return validator.document


def options(standard, document, path=None):
    """
    Validate the options of a standard.

    :param type standard: A ``Standard`` subclass.
    :param dict document: Its options, such as ``[standards.isdbt]``.
    :param str path: Dotted path of the options, for the messages.

    :return: The options, with defaults filled in.
    :rtype: dict

    :raises ConfigError: If an option is unknown or invalid.
    """
    return _check(standard.schema, document,
                  path or f'standards.{standard.name}')


def _misplaced_standard(document):
    """
    :raises ConfigError: If ``standard = ...`` follows a ``[table]``,
     which TOML puts in that table, with a message saying so.
    """
    tables = [
        (name, value) for name, value in document.items()
        if name != 'standards' and isinstance(value, dict)
    ]
    sections = document.get('standards')
    if isinstance(sections, dict):
        tables += [
            (f'standards.{name}', value) for name, value in sections.items()
            if isinstance(value, dict)
        ]
    for name, table in tables:
        if 'standard' in table:
            raise ConfigError(
                f'{name}.standard: move `standard = ...` above [{name}]: '
                'TOML puts a key that follows a [table] in that table'
            )


def validate(document):
    """
    Validate and normalise a configuration document.

    :param dict document: Parsed TOML.

    :return: The configuration, with defaults filled in.
    :rtype: objns.Namespace

    :raises ConfigError: If the document does not match the schema.
    """
    _misplaced_standard(document)
    normalized = _check(SCHEMA, document, '')

    installed = standards.available()
    named = [('standard', normalized['standard'])] + [
        (f'standards.{name}', name) for name in normalized['standards']
    ]
    for path, name in named:
        if name not in installed:
            raise ConfigError(
                f'{path}: unknown standard {name!r} (installed: '
                f'{", ".join(installed) or "none"})'
            )
    selected = installed[normalized['standard']]
    sections = normalized['standards']
    sections.setdefault(selected.name, {})
    for name in sections:
        sections[name] = options(installed[name], sections[name])

    core = set(CHANNEL_SCHEMA)
    for index, channel in enumerate(normalized['channels']):
        extra = {k: v for k, v in channel.items() if k not in core}
        channel.update(_check(
            selected.channel_schema, extra, f'channels.{index}',
        ))

    numbers = [channel['number'] for channel in normalized['channels']]
    duplicated = sorted({n for n in numbers if numbers.count(n) > 1})
    if duplicated:
        raise ConfigError(
            f'duplicated channel numbers: {", ".join(duplicated)}'
        )

    adapters = normalized['tuners']['adapters']
    if len(set(adapters)) != len(adapters):
        raise ConfigError('tuners.adapters lists an adapter twice')

    transcode = normalized['transcode']
    profiles = transcode['profiles']
    if len(set(profiles)) != len(profiles):
        raise ConfigError('transcode.profiles lists a profile twice')
    for platform, profile in transcode['defaults'].items():
        if profile not in profiles:
            raise ConfigError(
                f'transcode.defaults.{platform}: {profile} is not in '
                f'transcode.profiles ({", ".join(profiles)})'
            )

    if transcode['hwaccel'] == 'none':
        for codec, settings in transcode['codecs'].items():
            if settings['encode'] == 'hardware':
                raise ConfigError(
                    f"transcode.codecs.{codec}.encode: 'hardware' needs a "
                    "GPU, but transcode.hwaccel is 'none'"
                )

    channels = normalized.pop('channels')
    config = Namespace(normalized)
    # objns converts mappings but not lists of mappings.
    config.channels = [Namespace(channel) for channel in channels]
    return config


def load(path):
    """
    Load, validate and normalise a configuration file.

    :param path: Path to the TOML file.
    :type path: str or pathlib.Path

    :return: The configuration, with defaults filled in.
    :rtype: objns.Namespace

    :raises ConfigError: If the file cannot be read or is invalid.
    """
    path = Path(path)
    try:
        with path.open('rb') as fd:
            document = tomllib.load(fd)
    except OSError as e:
        raise ConfigError(f'cannot read {path}: {e.strerror}') from e
    except tomllib.TOMLDecodeError as e:
        raise ConfigError(f'{path} is not valid TOML: {e}') from e
    return validate(document)
