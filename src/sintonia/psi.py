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
Program Specific Information (ISO/IEC 13818-1): reassembling sections from
transport stream packets, and the PAT, which every standard shares.

Standards build their own tables (SDT and NIT for DVB and ISDB, PSIP for
ATSC) on these.
"""

PACKET_SIZE = 188
SYNC_BYTE = 0x47

PID_PAT = 0x0000
TABLE_PAT = 0x00


def _crc_table():
    table = []
    for byte in range(256):
        crc = byte << 24
        for _ in range(8):
            crc = (crc << 1) ^ 0x04C11DB7 if crc & 0x80000000 else crc << 1
        table.append(crc & 0xFFFFFFFF)
    return table


_CRC_TABLE = _crc_table()


def crc32(data):
    """
    The MPEG-2 CRC-32 of PSI sections.

    :param bytes data: A whole section including its CRC.

    :return: 0 for an intact section.
    :rtype: int
    """
    crc = 0xFFFFFFFF
    for byte in data:
        crc = ((crc << 8) & 0xFFFFFFFF) ^ _CRC_TABLE[(crc >> 24) ^ byte]
    return crc


class SectionReader:
    """
    Reassemble PSI sections of selected PIDs from transport stream
    packets. Packets flagged with transport errors are skipped, and
    sections failing their CRC are dropped.

    :param pids: The PIDs to collect.
    :type pids: iterable
    """

    def __init__(self, pids):
        self._pending = {pid: None for pid in pids}
        self._continuity = {}
        self._remainder = b''
        self.packets = 0
        self.errors = 0

    def feed(self, data):
        """
        Consume transport stream bytes.

        :param bytes data: Any amount of stream; partial packets are kept
         for the next call.

        :return: ``(pid, section)`` for each complete, intact section.
        :rtype: list
        """
        data = self._remainder + data
        sections = []
        offset = 0
        end = len(data) - PACKET_SIZE
        while offset <= end:
            if data[offset] != SYNC_BYTE:
                # Lost packet alignment: find the next sync byte.
                offset += 1
                continue
            packet = data[offset:offset + PACKET_SIZE]
            offset += PACKET_SIZE
            self.packets += 1
            if packet[1] & 0x80:
                self.errors += 1
                continue
            sections.extend(self._packet(packet))
        self._remainder = data[offset:]
        return sections

    def _packet(self, packet):
        pid = ((packet[1] & 0x1F) << 8) | packet[2]
        if pid not in self._pending:
            return []
        start = bool(packet[1] & 0x40)
        adaptation = (packet[3] >> 4) & 0x3
        continuity = packet[3] & 0x0F
        if not adaptation & 0x1:
            return []

        previous = self._continuity.get(pid)
        self._continuity[pid] = continuity
        if previous is not None and continuity != (previous + 1) & 0x0F:
            # A packet was lost: the section in progress is incomplete.
            self._pending[pid] = None

        payload = packet[4:]
        if adaptation & 0x2:
            payload = payload[1 + payload[0]:]
        if not payload:
            return []

        found = []
        if start:
            pointer = payload[0]
            before, payload = payload[1:1 + pointer], payload[1 + pointer:]
            if self._pending[pid] is not None:
                found.extend(self._append(pid, before))
            self._pending[pid] = bytearray()
            found.extend(self._append(pid, payload))
        elif self._pending[pid] is not None:
            found.extend(self._append(pid, payload))
        return found

    def _append(self, pid, data):
        """
        Add payload to the section in progress, emitting the sections it
        completes. Several short sections can share one packet.
        """
        found = []
        buffer = self._pending[pid]
        if buffer is None:
            return found
        buffer += data
        while len(buffer) >= 3:
            if buffer[0] == 0xFF:
                # Stuffing: nothing more in this packet.
                self._pending[pid] = None
                return found
            length = 3 + (((buffer[1] & 0x0F) << 8) | buffer[2])
            if len(buffer) < length:
                return found
            section = bytes(buffer[:length])
            del buffer[:length]
            if crc32(section) == 0:
                found.append((pid, section))
        return found


def descriptors(data):
    """
    :param bytes data: A descriptor loop.

    :return: ``(tag, body)`` pairs.
    :rtype: list
    """
    found = []
    offset = 0
    while offset + 2 <= len(data):
        tag, length = data[offset], data[offset + 1]
        found.append((tag, data[offset + 2:offset + 2 + length]))
        offset += 2 + length
    return found


def header(section):
    """
    :param bytes section: A long-form section.

    :return: table_id, table_id_extension, version, section_number,
     last_section_number.
    :rtype: tuple
    """
    return (
        section[0],
        (section[3] << 8) | section[4],
        (section[5] >> 1) & 0x1F,
        section[6],
        section[7],
    )


def parse_pat(section):
    """
    :param bytes section: A PAT section.

    :return: ``transport_stream_id`` and the program numbers (service IDs),
     without the network PID entry.
    :rtype: tuple
    """
    tsid = (section[3] << 8) | section[4]
    programs = []
    body = section[8:-4]
    for offset in range(0, len(body) - 3, 4):
        number = (body[offset] << 8) | body[offset + 1]
        if number:
            programs.append(number)
    return tsid, programs


class Tables:
    """
    Gathers the sections of long-form tables until each is complete:
    tables may be split into several sections, and a new version restarts
    the gathering.

    :param wanted: ``(pid, table_id)`` pairs to gather.
    :type wanted: iterable
    """

    def __init__(self, wanted):
        self._wanted = frozenset(wanted)
        self._tables = {}

    def add(self, pid, section):
        """
        :param int pid: The PID the section came on.
        :param bytes section: An intact section.

        :return: ``(table_id, sections)`` when the section completes its
         table, sections in order; ``None`` otherwise.
        :rtype: tuple or None
        """
        if len(section) < 12 or not section[1] & 0x80:
            return None
        table, extension, version, number, last = header(section)
        if (pid, table) not in self._wanted:
            return None
        key = (table, extension)
        parts = self._tables.get(key)
        if parts is None or parts['version'] != version:
            parts = {'version': version, 'last': last, 'sections': {}}
            self._tables[key] = parts
        parts['sections'][number] = section
        if len(parts['sections']) != parts['last'] + 1:
            return None
        sections = parts['sections']
        return table, [sections[n] for n in sorted(sections)]
