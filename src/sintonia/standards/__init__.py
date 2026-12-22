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
Broadcast standards, as plugins.

Standards are ``Standard`` subclasses registered in the
``sintonia.standards`` entry point group under their name, built-in ones
included::

    [project.entry-points."sintonia.standards"]
    isdbt = "sintonia.standards.isdbt:Isdbt"
"""

import logging
import re
from functools import cache
from importlib.metadata import entry_points

from .base import API, Standard

log = logging.getLogger(__name__)

GROUP = 'sintonia.standards'

#: The standard of configurations that name none: Sintonía 1.0 supported
#: ISDB-T only.
DEFAULT = 'isdbt'

NAME = re.compile(r'^[a-z][a-z0-9]*$')


@cache
def available():
    """
    The installed standards. Broken plugins are left out, with a warning.

    :return: ``{name: Standard subclass}``, sorted by name.
    :rtype: dict
    """
    found = {}
    for entry in entry_points(group=GROUP):
        try:
            cls = entry.load()
        except Exception as e:  # any error of a broken plugin
            log.warning('standard %s (%s) cannot be loaded: %s',
                        entry.name, entry.value, e)
            continue
        problem = _problem(entry.name, cls)
        if problem:
            log.warning('standard %s (%s) ignored: %s',
                        entry.name, entry.value, problem)
            continue
        found[entry.name] = cls
    return dict(sorted(found.items()))


def _problem(name, cls):
    """
    :return: Why a plugin cannot be used, or ``None``.
    :rtype: str or None
    """
    if not (isinstance(cls, type) and issubclass(cls, Standard)):
        return 'not a sintonia.standards.base.Standard subclass'
    if not NAME.match(name):
        return 'names are lowercase letters and digits'
    if cls.name != name:
        return f'its name is {cls.name!r}, not {name!r}'
    if cls.api != API:
        return f'it implements plugin API {cls.api}, this is API {API}'
    return None


def get(name):
    """
    :param str name: A standard's name.

    :return: Its class.
    :rtype: type

    :raises KeyError: With a message naming the installed standards.
    """
    standards = available()
    if name not in standards:
        raise KeyError(
            f'unknown standard {name!r} (installed: '
            f'{", ".join(standards) or "none"})'
        )
    return standards[name]


def load(config):
    """
    :param config: A validated configuration.
    :type config: objns.Namespace

    :return: An instance of the configured standard, with its options.
    :rtype: Standard
    """
    return get(config.standard)(config.standards[config.standard])
