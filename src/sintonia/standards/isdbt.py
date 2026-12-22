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
ISDB-T, as broadcast in the Americas (ISDB-Tb, SBTVD): 6 MHz channels,
numbered as TVs do (ABNT NBR 15603). The remote control key of the
multiplex, announced in its NIT, is the major number; the service number,
the lowest three bits of the service ID, plus one is the minor number.
"""

import re
from dataclasses import dataclass, field

from ..frontend import (
    DTV_BANDWIDTH_HZ,
    DTV_DELIVERY_SYSTEM,
    DTV_FREQUENCY,
    SYS_ISDBT,
)
from .base import Multiplex, suggested_number
from .dvb import TV_SERVICE_TYPES, DvbFamily

BANDWIDTH = 6000000

#: Channel plans: name, first RF channel, its centre frequency, last RF
#: channel. The 1/7 MHz offset is the ISDB-T 6 MHz convention.
BAND_PLANS = {
    'americas': (
        ('VHF', 7, 177142857, 13),
        ('UHF', 14, 473142857, 69),
    ),
}

# ARIB STD-B10 TS information descriptor: the remote control key.
DESCRIPTOR_TS_INFORMATION = 0xCD

# One-seg (partial reception) services: their SDT service type, and bits
# 4-3 of the service ID (0b11).
ONESEG_SERVICE_TYPE = 0xC0
ONESEG_MASK = 0x18
ONESEG_NAME = re.compile(r'one[ -]?seg|1[ -]?seg', re.IGNORECASE)

_RANGE = re.compile(r'^\s*(\d+)\s*(?:-\s*(\d+))?\s*$')


@dataclass(frozen=True)
class IsdbtMultiplex(Multiplex):
    """
    :param int bandwidth: Channel bandwidth in Hz.
    :param int channel: RF channel, ``None`` off the channel plan. Not
     compared.
    """

    bandwidth: int = BANDWIDTH
    channel: int | None = field(default=None, compare=False)


def remote_key(tables):
    """
    :param tables: The tables of a multiplex.
    :type tables: sintonia.standards.dvb.DvbTables

    :return: The remote control key (major channel number) the NIT
     announces for it, or ``None``.
    :rtype: int or None
    """
    if tables.streams is None or tables.tsid is None:
        return None
    keys = {}
    for tsid, descriptors in tables.streams.items():
        for tag, body in descriptors:
            if tag == DESCRIPTOR_TS_INFORMATION and body:
                keys[tsid] = body[0]
    if tables.tsid in keys:
        return keys[tables.tsid]
    # A NIT describing only this multiplex, under another ID.
    if len(keys) == 1:
        return next(iter(keys.values()))
    return None


def is_oneseg(service_id, service):
    """
    :param int service_id: Service ID.
    :param dict service: ``type`` (``None`` when unknown) and ``name``.

    :return: Whether it is a one-seg (low resolution, mobile) service.
    :rtype: bool
    """
    return (service['type'] == ONESEG_SERVICE_TYPE
            or service_id & ONESEG_MASK == ONESEG_MASK
            or bool(ONESEG_NAME.search(service['name'])))


class Isdbt(DvbFamily):
    """
    ISDB-T (ISDB-Tb).
    """

    name = 'isdbt'
    title = 'ISDB-T'
    delivery_systems = frozenset({SYS_ISDBT})
    schema = {
        # The channel plan to scan.
        'region': {
            'type': 'string', 'default': 'americas',
            'allowed': list(BAND_PLANS),
        },
        # Offer one-seg (mobile, low resolution) services.
        'oneseg': {'type': 'boolean', 'default': False},
    }
    channel_schema = {
        'bandwidth': {'type': 'integer', 'default': BANDWIDTH, 'min': 1},
    }
    default_plan = '7-69'
    # ABNT NBR 15603.
    charset = 'iso8859-15'
    # ffmpeg 8.0 does not recognise the AAC-LATM audio of some ISDB-Tb
    # services; 8.1 does (see docs/spike.md).
    min_ffmpeg = (8, 1)
    min_ffmpeg_reason = 'to decode ISDB-Tb audio'

    @property
    def bands(self):
        return BAND_PLANS[self.options.region]

    def frequency(self, channel):
        """
        :param int channel: An RF channel.

        :return: Its centre frequency in Hz.
        :rtype: int

        :raises ValueError: For channels off the plan.
        """
        for _, first, base, last in self.bands:
            if first <= channel <= last:
                return base + (channel - first) * BANDWIDTH
        valid = ', '.join(f'{first}-{last}'
                          for _, first, _, last in self.bands)
        raise ValueError(f'no ISDB-T channel {channel} (valid: {valid})')

    def rf_channel(self, frequency):
        """
        :param int frequency: Centre frequency in Hz.

        :return: The band name and RF channel of a frequency, or
         ``(None, None)`` off the plan.
        :rtype: tuple
        """
        for band, first, base, last in self.bands:
            channel = first + round((frequency - base) / BANDWIDTH)
            centre = base + (channel - first) * BANDWIDTH
            if first <= channel <= last and abs(frequency - centre) < 1e6:
                return band, channel
        return None, None

    def _multiplex(self, frequency, bandwidth=BANDWIDTH):
        band, channel = self.rf_channel(frequency)
        return IsdbtMultiplex(
            frequency, f'{band} {channel}' if band else '', bandwidth,
            channel,
        )

    # Tuning

    def multiplex(self, channel):
        return self._multiplex(channel.frequency, channel.bandwidth)

    def channel_fields(self, multiplex):
        fields = {'frequency': multiplex.frequency}
        if multiplex.bandwidth != BANDWIDTH:
            fields['bandwidth'] = multiplex.bandwidth
        return fields

    def properties(self, multiplex):
        return [
            (DTV_DELIVERY_SYSTEM, SYS_ISDBT),
            (DTV_FREQUENCY, multiplex.frequency),
            (DTV_BANDWIDTH_HZ, multiplex.bandwidth),
        ]

    # Scanning

    def plan(self, spec):
        """
        :param str spec: Comma separated RF channels and ranges, such as
         ``'7-13,14-51'`` or ``'18,22,38'``.
        """
        channels = set()
        for part in spec.split(','):
            match = _RANGE.match(part)
            if not match:
                raise ValueError(f'invalid channel or range: {part!r}')
            first = int(match[1])
            last = int(match[2] or first)
            if last < first:
                raise ValueError(f'invalid range: {part!r}')
            for channel in range(first, last + 1):
                self.frequency(channel)
                channels.add(channel)
        return [self._multiplex(self.frequency(channel))
                for channel in sorted(channels)]

    def service_number(self, tables, service_id):
        key = remote_key(tables)
        if key is None:
            return None
        return (key, (service_id & 0x7) + 1)

    def is_tv(self, service_id, service):
        kind = service['type']
        if kind is not None and kind not in TV_SERVICE_TYPES | {
                ONESEG_SERVICE_TYPE}:
            return False
        return self.options.oneseg or not is_oneseg(service_id, service)

    def services(self, receptions):
        """
        When a multiplex did not announce its remote control key (its NIT
        was not received), every service of it takes the number its first
        service's name suggests, or else the RF channel.
        """
        found = super().services(receptions)
        majors = {}
        for service in sorted(found, key=lambda s: s.service_id):
            if service.number is not None or service.multiplex in majors:
                continue
            suggestion = suggested_number(service.name)
            if suggestion is not None:
                majors[service.multiplex] = suggestion[0]
        for service in found:
            if service.number is None:
                major = majors.get(service.multiplex,
                                   service.multiplex.channel)
                if major is not None:
                    service.number = (major, (service.service_id & 0x7) + 1)
        return found

    def fallback_major(self, multiplex):
        return multiplex.channel

    def dvbv5_multiplex(self, entry):
        return self._multiplex(
            int(entry['FREQUENCY']),
            int(entry.get('BANDWIDTH_HZ', BANDWIDTH)),
        )
