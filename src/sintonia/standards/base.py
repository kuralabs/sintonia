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
The plugin API of broadcast standards.

A standard (ISDB-T, DVB-T, ATSC) tells Sintonía how to tune to its
multiplexes, how to scan for them, and how to number their channels. The
rest of Sintonía (tuners, streams, transcoding, the web page) does not
depend on the standard.

This API is provisional while ``API`` is 1: it may change in a minor
release until a second standard has been built on it.
"""

import re
from dataclasses import dataclass, field

#: Version of this plugin API. Standards declare the version they
#: implement in ``Standard.api``; the core refuses other versions.
API = 1

DOTTED_NUMBER = re.compile(r'\b(\d+)\.(\d+)\b')
LEADING_NUMBER = re.compile(r'^\s*(\d+)\b')
NAMED_NUMBER = re.compile(r'\b(?:canal|ch\.?|channel)\s*(\d+)\b',
                          re.IGNORECASE)


@dataclass(frozen=True)
class Multiplex:
    """
    What a tuner tunes to: an RF channel or transponder carrying several
    services. Viewers of equal multiplexes share a tuner, so a standard
    subclasses it with whatever tells two of its multiplexes apart
    (bandwidth, PLP, polarization).

    :param int frequency: Centre frequency in Hz.
    :param str label: How people name it, such as ``'UHF 22'``. Not
     compared.
    """

    frequency: int
    label: str = field(default='', compare=False)

    def __str__(self):
        mhz = f'{self.frequency / 1e6:.3f} MHz'
        return f'{self.label}, {mhz}' if self.label else mhz


@dataclass
class Service:
    """
    A service found by a scan or an import, before numbering.

    :param Multiplex multiplex: Where it is broadcast.
    :param int service_id: MPEG-TS program number.
    :param str name: Name as broadcast.
    :param tuple number: Suggested channel number, ``(6, 1)`` or
     ``(101,)``; ``None`` to number it after the others.
    :param identity: Equal for the same service received on two
     multiplexes (a repeater): only the cleaner reception is kept.
     ``None`` never matches.
    :param float quality: Higher is better. The core sets it to minus the
     share of corrupt packets of the reception.
    """

    multiplex: Multiplex
    service_id: int
    name: str
    number: tuple | None = None
    identity: object = None
    quality: float = 0.0


@dataclass
class Reception:
    """
    One probed multiplex: what the core measured, and the tables the
    standard collected.

    :param Multiplex multiplex: The multiplex probed.
    :param bool locked: Whether the frontend locked.
    :param float signal_dbm: Signal strength, when the driver reports it.
    :param float cnr_db: Carrier to noise ratio, likewise.
    :param float errors: Share of corrupt packets once the demodulator
     settled.
    :param Tables tables: What the standard collected, ``None`` without a
     lock.
    """

    multiplex: Multiplex
    locked: bool = False
    signal_dbm: float | None = None
    cnr_db: float | None = None
    errors: float | None = None
    tables: 'Tables | None' = None


class Tables:
    """
    Collects one multiplex's service information from its stream.
    """

    def feed(self, data):
        """
        :param bytes data: Transport stream bytes, whole packets or not.

        :return: Whether every table was seen (``complete``).
        :rtype: bool
        """
        raise NotImplementedError

    @property
    def complete(self):
        """
        Whether every table was seen, so the scan can stop early.
        """
        raise NotImplementedError

    def names(self):
        """
        :return: Names of every service seen, TV or not, for the scan
         progress; empty when none was.
        :rtype: list
        """
        raise NotImplementedError


def suggested_number(name):
    """
    The channel number a service name suggests: ``'15-UCR HD'`` suggests
    15, ``'BETHEL 50.31'`` 50.31, ``'Canal 9'`` 9.

    :param str name: Service name.

    :return: ``(major, minor)``, minor being ``None`` when only the major
     number appears, or ``None`` when the name has no number.
    :rtype: tuple or None
    """
    if match := DOTTED_NUMBER.search(name):
        return int(match[1]), int(match[2])
    for pattern in (LEADING_NUMBER, NAMED_NUMBER):
        if match := pattern.search(name):
            return int(match[1]), None
    return None


def format_number(number):
    """
    :param tuple number: ``(6, 1)``.

    :return: ``'6.1'``.
    :rtype: str
    """
    return '.'.join(str(part) for part in number)


def parse_number(text):
    """
    :param str text: ``'38.02'``.

    :return: ``(38, 2)``, which sorts numerically.
    :rtype: tuple
    """
    return tuple(int(part) for part in text.split('.'))


class Standard:
    """
    A family of digital TV broadcasting: what Sintonía needs to tune to
    it, scan it, and number its channels. Subclass it and register the
    subclass in the ``sintonia.standards`` entry point group, under its
    ``name``.

    One instance is created per configuration or scan.

    :param options: ``[standards.<name>]``, validated against ``schema``
     and with defaults filled.
    :type options: objns.Namespace
    """

    #: Name in the configuration and the entry point: lowercase letters
    #: and digits (``'isdbt'``, ``'dvbt2'``, ``'atsc'``).
    name = None

    #: Name for people: ``'ISDB-T'``.
    title = None

    #: Plugin API version implemented; the core refuses other versions.
    api = API

    #: ``SYS_*`` delivery systems (``sintonia.frontend``); a tuner
    #: supporting any can be used.
    delivery_systems = frozenset()

    #: ferberus schema of ``[standards.<name>]``. Every option needs a
    #: default: the section is optional.
    schema = {}

    #: ferberus schema of the fields this standard adds to
    #: ``[[channels]]``. Every field needs a default, so that a channel
    #: needs only the core fields.
    channel_schema = {}

    #: ``sintonia scan`` channels when ``--channels`` is not given.
    default_plan = None

    #: Oldest ffmpeg that decodes this standard's audio and video, as
    #: ``(major, minor)``, and why; ``None`` for the core's minimum.
    min_ffmpeg = None
    min_ffmpeg_reason = None

    def __init__(self, options):
        self.options = options

    # Tuning

    def multiplex(self, channel):
        """
        :param channel: A ``[[channels]]`` entry, validated.
        :type channel: objns.Namespace

        :return: The multiplex carrying it.
        :rtype: Multiplex
        """
        raise NotImplementedError

    def channel_fields(self, multiplex):
        """
        The reverse of ``multiplex()``, for writing scan results.

        :param Multiplex multiplex: A multiplex of this standard.

        :return: ``frequency`` and this standard's channel fields, leaving
         out the ones at their defaults.
        :rtype: dict
        """
        return {'frequency': multiplex.frequency}

    def properties(self, multiplex):
        """
        :param Multiplex multiplex: What to tune to.

        :return: ``(DTV_*, value)`` pairs for ``FE_SET_PROPERTY``, without
         ``DTV_CLEAR`` and ``DTV_TUNE``, which the core adds.
        :rtype: list
        """
        raise NotImplementedError

    def tune(self, frontend, multiplex):
        """
        Start tuning; return at once, the core waits for the lock.
        Override when tuning needs more than properties, such as DiSEqC
        commands for a satellite dish.

        :param frontend: An open frontend.
        :type frontend: sintonia.frontend.Frontend
        :param Multiplex multiplex: What to tune to.

        :raises OSError: If the driver rejects the parameters.
        """
        frontend.set_properties(self.properties(multiplex))

    # Scanning

    def plan(self, spec):
        """
        :param str spec: What to scan, in this standard's terms, such as
         RF channels ``'7-13,14-51'``.

        :return: The multiplexes to probe, in order.
        :rtype: list

        :raises ValueError: If ``spec`` is invalid.
        """
        raise NotImplementedError

    def tables(self):
        """
        :return: A new collector for one multiplex.
        :rtype: Tables
        """
        raise NotImplementedError

    def services(self, receptions):
        """
        The services worth watching. All receptions come at once, since a
        standard may number one multiplex from another's tables, as
        ISDB-T does when a NIT was lost.

        :param list receptions: Every ``Reception`` of the scan, locked or
         not.

        :return: The TV services, with suggested numbers.
        :rtype: list
        """
        raise NotImplementedError

    def number(self, services):
        """
        Give every service a unique number.

        Of services with equal ``identity`` (repeaters), the one with the
        best ``quality`` is kept. Then, when two services claim one
        number, a service whose name carries another number of the same
        major takes it (BETHEL 50.31); otherwise the better received
        service keeps the number and the other takes the next free one.
        Services without a number go last, numbered from 1.

        :param list services: ``Service`` objects.

        :return: ``(service, number)`` pairs in Up/Down order.
        :rtype: list
        """
        kept = {}
        for service in services:
            key = (('identity', service.identity)
                   if service.identity is not None
                   else ('service', id(service)))
            other = kept.get(key)
            if other is not None and other.quality >= service.quality:
                continue
            kept[key] = service

        def named(service):
            # A number in the name, under the same major.
            match = DOTTED_NUMBER.search(service.name)
            if (match is None or len(service.number) != 2
                    or int(match[1]) != service.number[0]):
                return None
            number = (int(match[1]), int(match[2]))
            return None if number == service.number else number

        numbered = [s for s in kept.values() if s.number is not None]
        unnumbered = [s for s in kept.values() if s.number is None]

        # Each number goes to one service first, so that a displaced
        # service cannot take the number of another still to be placed.
        numbered.sort(key=lambda s: (s.number, named(s) is not None,
                                     -s.quality, s.service_id))
        used = set()
        placed = []
        displaced = []
        for service in numbered:
            if service.number in used:
                displaced.append(service)
            else:
                used.add(service.number)
                placed.append((service, service.number))
        for service in displaced:
            *head, last = named(service) or service.number
            while (*head, last) in used:
                last += 1
            used.add((*head, last))
            placed.append((service, (*head, last)))
        free = 1
        for service in unnumbered:
            while (free,) in used:
                free += 1
            used.add((free,))
            placed.append((service, (free,)))
        return sorted(placed, key=lambda pair: pair[1])

    # Import

    def from_dvbv5(self, entries):
        """
        Services from a ``dvbv5-scan`` channel file.

        :param list entries: Parsed entries (``name`` and the file's keys)
         of this standard's delivery systems.

        :return: ``Service`` objects.
        :rtype: list

        :raises NotImplementedError: If this standard cannot import; the
         core says so.
        """
        raise NotImplementedError

    # Checks

    def check(self, config):
        """
        Extra start-up checks.

        :param config: The whole configuration.
        :type config: objns.Namespace

        :raises sintonia.checks.CheckError: Saying what is wrong and how
         to fix it.
        """
