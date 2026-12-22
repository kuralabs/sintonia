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
The DVB family of standards: DVB-T/T2 and ISDB-T, whose service
information is DVB's (ETSI EN 300 468, and ARIB STD-B10 for ISDB).

- PAT (ISO/IEC 13818-1): the programs in the multiplex.
- SDT: service names, providers and types.
- NIT: the network, and per transport stream the descriptors standards
  number channels with (ISDB-T's remote control key, DVB's logical
  channel number).
"""

from ..psi import (
    PID_PAT,
    TABLE_PAT,
    SectionReader,
    descriptors,
    parse_pat,
)
from ..psi import Tables as Gatherer
from .base import Service, Standard, Tables, suggested_number

PID_NIT = 0x0010
PID_SDT = 0x0011

TABLE_NIT_ACTUAL = 0x40
TABLE_SDT_ACTUAL = 0x42

DESCRIPTOR_NETWORK_NAME = 0x40
DESCRIPTOR_SERVICE = 0x48

# SDT service types that carry television (EN 300 468 table 87).
TV_SERVICE_TYPES = frozenset({0x01, 0x11, 0x16, 0x19, 0x1F})

# DVB text: a first byte below 0x20 selects the character table.
_CHARSETS = {
    0x01: 'iso8859-5', 0x02: 'iso8859-6', 0x03: 'iso8859-7',
    0x04: 'iso8859-8', 0x05: 'iso8859-9', 0x06: 'iso8859-10',
    0x07: 'iso8859-11', 0x09: 'iso8859-13', 0x0A: 'iso8859-14',
    0x0B: 'iso8859-15', 0x11: 'utf-16-be', 0x15: 'utf-8',
}
_ISO8859_PARTS = {
    1: 'iso8859-1', 2: 'iso8859-2', 3: 'iso8859-3', 4: 'iso8859-4',
    5: 'iso8859-5', 6: 'iso8859-6', 7: 'iso8859-7', 8: 'iso8859-8',
    9: 'iso8859-9', 10: 'iso8859-10', 11: 'iso8859-11', 13: 'iso8859-13',
    14: 'iso8859-14', 15: 'iso8859-15', 16: 'iso8859-16',
}


def decode_text(data, default='iso8859-1'):
    """
    Decode a DVB or ISDB text field (service, provider or network name).

    :param bytes data: The raw field.
    :param str default: Character set of text without a selector byte.
     EN 300 468 says ISO 6937, close to ISO 8859-1 for Latin text;
     standards and regions override it.

    :return: The text, stripped, without emphasis control codes.
    :rtype: str
    """
    if not data:
        return ''
    charset = default
    first = data[0]
    if first == 0x10 and len(data) >= 3:
        charset = _ISO8859_PARTS.get(data[2], charset)
        data = data[3:]
    elif first < 0x20:
        charset = _CHARSETS.get(first, charset)
        data = data[1:]
    if charset.startswith('iso8859'):
        # 0x80-0x9F are control codes (emphasis on/off, line breaks).
        data = bytes(b for b in data if not 0x80 <= b <= 0x9F)
    return data.decode(charset, errors='replace').strip()


def parse_sdt(section, charset):
    """
    :param bytes section: An SDT (actual transport stream) section.
    :param str charset: Default character set of names.

    :return: ``transport_stream_id``, ``original_network_id`` and
     ``{service_id: {'type', 'provider', 'name'}}``.
    :rtype: tuple
    """
    tsid = (section[3] << 8) | section[4]
    onid = (section[8] << 8) | section[9]
    services = {}
    offset = 11
    end = len(section) - 4
    while offset + 5 <= end:
        sid = (section[offset] << 8) | section[offset + 1]
        loop = ((section[offset + 3] & 0x0F) << 8) | section[offset + 4]
        info = {'type': None, 'provider': '', 'name': ''}
        for tag, body in descriptors(
                section[offset + 5:offset + 5 + loop]):
            if tag == DESCRIPTOR_SERVICE and len(body) >= 2:
                info['type'] = body[0]
                provider_end = 2 + body[1]
                info['provider'] = decode_text(
                    body[2:provider_end], charset)
                name_length = body[provider_end]
                info['name'] = decode_text(
                    body[provider_end + 1:provider_end + 1 + name_length],
                    charset)
        services[sid] = info
        offset += 5 + loop
    return tsid, onid, services


def parse_nit(section, charset):
    """
    :param bytes section: An NIT (actual network) section.
    :param str charset: Default character set of the network name.

    :return: ``network_id``, the network name, and
     ``{transport_stream_id: [(tag, body), ...]}``: the descriptors of
     each transport stream.
    :rtype: tuple
    """
    network_id = (section[3] << 8) | section[4]
    name = ''
    loop = ((section[8] & 0x0F) << 8) | section[9]
    for tag, body in descriptors(section[10:10 + loop]):
        if tag == DESCRIPTOR_NETWORK_NAME:
            name = decode_text(body, charset)
    offset = 10 + loop
    ts_loop_end = offset + 2 + (
        ((section[offset] & 0x0F) << 8) | section[offset + 1])
    offset += 2
    streams = {}
    while offset + 6 <= min(ts_loop_end, len(section) - 4):
        tsid = (section[offset] << 8) | section[offset + 1]
        length = ((section[offset + 4] & 0x0F) << 8) | section[offset + 5]
        streams.setdefault(tsid, []).extend(
            descriptors(section[offset + 6:offset + 6 + length]))
        offset += 6 + length
    return network_id, name, streams


class DvbTables(Tables):
    """
    Collects the PAT, SDT and NIT of one multiplex.

    :param str charset: Default character set of names.
    """

    def __init__(self, charset='iso8859-1'):
        self.charset = charset
        self.reader = SectionReader((PID_PAT, PID_NIT, PID_SDT))
        self._gatherer = Gatherer({
            (PID_PAT, TABLE_PAT),
            (PID_SDT, TABLE_SDT_ACTUAL),
            (PID_NIT, TABLE_NIT_ACTUAL),
        })
        self.tsid = None
        self.programs = None
        self.onid = None
        self.services = None
        self.network_id = None
        self.network_name = ''
        #: ``{transport_stream_id: [(tag, body), ...]}`` from the NIT.
        self.streams = None

    def feed(self, data):
        for pid, section in self.reader.feed(data):
            table = self._gatherer.add(pid, section)
            if table is not None:
                self._complete(*table)
        return self.complete

    @property
    def complete(self):
        return None not in (self.programs, self.services, self.streams)

    @property
    def has_services(self):
        """
        Whether the PAT and SDT were seen.
        """
        return self.programs is not None and self.services is not None

    def names(self):
        return [s['name'] for s in (self.services or {}).values()]

    def _complete(self, table, sections):
        if table == TABLE_PAT and self.programs is None:
            programs = []
            for section in sections:
                self.tsid, numbers = parse_pat(section)
                programs.extend(numbers)
            self.programs = programs
        elif table == TABLE_SDT_ACTUAL and self.services is None:
            services = {}
            for section in sections:
                tsid, self.onid, found = parse_sdt(section, self.charset)
                services.update(found)
            self.services = services
            # The SDT names the transport stream too, for when the PAT is
            # lost on a weak signal.
            if self.tsid is None:
                self.tsid = tsid
        elif table == TABLE_NIT_ACTUAL and self.streams is None:
            streams = {}
            for section in sections:
                self.network_id, self.network_name, found = \
                    parse_nit(section, self.charset)
                for tsid, loop in found.items():
                    streams.setdefault(tsid, []).extend(loop)
            self.streams = streams


class DvbFamily(Standard):
    """
    What the standards with DVB service information share: collecting the
    PAT, SDT and NIT, listing the TV services, and importing dvbv5 files.

    Subclasses implement ``multiplex()``, ``properties()`` and ``plan()``
    of ``Standard``, and ``service_number()`` and ``dvbv5_multiplex()``;
    they may change ``is_tv()``, ``fallback_major()`` and ``charset``.
    """

    #: Character set of text without a selector byte.
    charset = 'iso8859-1'

    def tables(self):
        return DvbTables(self.charset)

    def service_number(self, tables, service_id):
        """
        :param DvbTables tables: The tables of the service's multiplex.
        :param int service_id: The service.

        :return: The number the broadcaster gives the service, or
         ``None``.
        :rtype: tuple or None
        """
        raise NotImplementedError

    def is_tv(self, service_id, service):
        """
        :param int service_id: Service ID.
        :param dict service: ``type`` (``None`` when unknown) and ``name``.

        :return: Whether to offer the service: radio and data services
         have no video to transcode.
        :rtype: bool
        """
        return service['type'] is None or service['type'] in TV_SERVICE_TYPES

    def services(self, receptions):
        found = []
        for reception in receptions:
            tables = reception.tables
            if tables is None or tables.services is None:
                continue
            for service_id, service in tables.services.items():
                if (tables.programs is not None
                        and service_id not in tables.programs):
                    continue
                if not self.is_tv(service_id, service):
                    continue
                found.append(Service(
                    reception.multiplex, service_id,
                    service['name'] or f'Service {service_id}',
                    number=self.service_number(tables, service_id),
                    identity=(tables.onid, service_id),
                ))
        return found

    def dvbv5_multiplex(self, entry):
        """
        :param dict entry: A dvbv5 entry with a ``FREQUENCY``.

        :return: Its multiplex.
        :rtype: Multiplex
        """
        raise NotImplementedError

    def fallback_major(self, multiplex):
        """
        The major number of services whose number is unknown and whose
        names suggest none.

        :param Multiplex multiplex: Their multiplex.

        :return: A major number, or ``None`` to number them after the
         others.
        :rtype: int or None
        """
        return None

    def from_dvbv5(self, entries):
        """
        Numbers come from the service names (``'15-UCR HD'`` becomes
        ``15.1``); otherwise from ``fallback_major()``; otherwise the next
        free whole number.
        """
        services = []
        seen = set()
        for entry in entries:
            if 'SERVICE_ID' not in entry or 'FREQUENCY' not in entry:
                continue
            service_id = int(entry['SERVICE_ID'])
            if not self.is_tv(service_id,
                              {'type': None, 'name': entry['name']}):
                continue
            # The same service twice, e.g. when scan files are
            # concatenated.
            key = (int(entry['FREQUENCY']), service_id)
            if key in seen:
                continue
            seen.add(key)
            services.append(Service(
                self.dvbv5_multiplex(entry), service_id, entry['name'],
            ))

        used = set()
        for service in services:
            suggestion = suggested_number(service.name)
            if suggestion is None:
                major = self.fallback_major(service.multiplex)
                suggestion = (major, None) if major else None
            if suggestion is None:
                continue
            major, minor = suggestion
            if minor is None or (major, minor) in used:
                minor = 1
                while (major, minor) in used:
                    minor += 1
            service.number = (major, minor)
            used.add(service.number)
        return services
