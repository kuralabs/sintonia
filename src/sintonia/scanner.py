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
Scan for channels with the tuners directly (``sintonia scan``).

The standard plans what to probe; each multiplex is tuned on one of the
free tuners, several in parallel. On a lock, the standard collects its
tables from the stream while the core measures the reception. The
standard then lists the services and numbers them.
"""

import logging
import queue
import select
import threading
import time

from . import frontend as dvb
from .scan import format_channels
from .standards.base import Reception
from .streams import SETTLE_CLEAN, SETTLE_MAX, corrupt_packets

log = logging.getLogger(__name__)

LOCK_TIMEOUT = 5.0
# The NIT may repeat only every 10 s (ARIB TR-B14).
TABLES_TIMEOUT = 12.0
# Seconds to measure the error rate for, once the demodulator settled.
MEASURE = 2.0
# Above this share of corrupt packets, a multiplex is marked weak.
WEAK_ERRORS = 0.01


class ScanError(Exception):
    """
    The scan cannot run, for example because no tuner is free.
    """


def probe(adapter, standard, multiplex, lock_timeout=LOCK_TIMEOUT,
          tables_timeout=TABLES_TIMEOUT):
    """
    Tune one multiplex and read its service information.

    :param int adapter: Adapter number; its frontend must be free.
    :param standard: The standard of the multiplex.
    :type standard: sintonia.standards.base.Standard
    :param multiplex: What to tune to.
    :type multiplex: sintonia.standards.base.Multiplex
    :param float lock_timeout: Seconds to wait for a lock.
    :param float tables_timeout: Seconds to wait for the tables.

    :return: What was received.
    :rtype: sintonia.standards.base.Reception

    :raises OSError: If the tuner cannot be opened or tuned.
    """
    reception = Reception(multiplex)
    frontend = dvb.Frontend(adapter)
    frontend.open()
    try:
        standard.tune(frontend, multiplex)
        deadline = time.monotonic() + lock_timeout
        while not frontend.status() & dvb.FE_HAS_LOCK:
            if time.monotonic() > deadline:
                return reception
            time.sleep(0.1)
        reception.locked = True

        tables = standard.tables()
        packets = errors = 0
        stream = dvb.TransportStream(adapter)
        stream.open()
        try:
            # The demodulator delivers corrupt packets for a few seconds
            # after locking. Tables are read meanwhile (their sections are
            # CRC checked), but the error rate is only measured once the
            # stream is clean, or after SETTLE_MAX on a weak signal.
            locked = time.monotonic()
            deadline = locked + tables_timeout
            clean_since = locked
            settled = None
            while time.monotonic() < deadline:
                select.select([stream.fileno()], [], [], 0.2)
                data = stream.read()
                complete = tables.feed(data)
                corrupt = corrupt_packets(data)
                now = time.monotonic()
                if settled is None:
                    if corrupt:
                        clean_since = now
                    if (now - clean_since >= SETTLE_CLEAN
                            or now - locked >= SETTLE_MAX):
                        settled = now
                else:
                    packets += len(data) // dvb.TS_PACKET
                    errors += corrupt
                    if complete and now - settled >= MEASURE:
                        break
        finally:
            stream.close()
        stats = frontend.stats()
        reception.signal_dbm = stats['signal_dbm']
        reception.cnr_db = stats['cnr_db']
        if packets:
            reception.errors = errors / packets
        reception.tables = tables
        return reception
    finally:
        frontend.close()


def scan(adapters, standard, multiplexes, lock_timeout=LOCK_TIMEOUT,
         tables_timeout=TABLES_TIMEOUT, progress=None):
    """
    Probe multiplexes, spread over the tuners.

    :param list adapters: Adapter numbers to use.
    :param standard: The standard of the multiplexes.
    :type standard: sintonia.standards.base.Standard
    :param list multiplexes: What to probe, from ``standard.plan()``.
    :param float lock_timeout: Seconds to wait for a lock.
    :param float tables_timeout: Seconds to wait for the tables.
    :param progress: Called with each ``Reception`` as it completes (from
     the tuner threads, one at a time).
    :type progress: callable or None

    :return: ``Reception`` objects, in the order of ``multiplexes``.
    :rtype: list

    :raises ScanError: If none of the tuners can be used.
    """
    pending = queue.Queue()
    for index, multiplex in enumerate(multiplexes):
        pending.put((index, multiplex))
    results = []
    failed = {}
    lock = threading.Lock()

    def work(adapter):
        while True:
            try:
                index, multiplex = pending.get_nowait()
            except queue.Empty:
                return
            try:
                reception = probe(adapter, standard, multiplex,
                                  lock_timeout, tables_timeout)
            except OSError as e:
                # This tuner is unusable (busy, removed): leave its
                # multiplex to the others.
                pending.put((index, multiplex))
                with lock:
                    failed[adapter] = e
                return
            with lock:
                results.append((index, reception))
                if progress is not None:
                    progress(reception)

    threads = [
        threading.Thread(target=work, args=(adapter,), daemon=True)
        for adapter in adapters
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    for adapter, error in sorted(failed.items()):
        log.warning('tuner %d not used: %s', adapter, error)
    if not pending.empty():
        raise ScanError(
            'no usable tuner (is "sintonia serve" or another program '
            'using them?): ' + '; '.join(
                f'tuner {a}: {e}' for a, e in sorted(failed.items()))
        )
    return [reception for _, reception in sorted(results,
                                                 key=lambda r: r[0])]


def describe(reception):
    """
    One line about a probed multiplex, for progress and the output.

    :param reception: A ``probe()`` result.
    :type reception: sintonia.standards.base.Reception

    :return: For example ``'UHF 18, 497.143 MHz, -75.4 dBm, C/N 16.6 dB'``.
    :rtype: str
    """
    parts = [str(reception.multiplex)]
    if reception.signal_dbm is not None:
        parts.append(f'{reception.signal_dbm} dBm')
    if reception.cnr_db is not None:
        parts.append(f'C/N {reception.cnr_db} dB')
    if reception.errors is not None and reception.errors > WEAK_ERRORS:
        parts.append(f'weak: {reception.errors:.0%} corrupt packets')
    return ', '.join(parts)


def to_channels(standard, receptions):
    """
    Turn scan results into channel configurations, numbered by the
    standard.

    :param standard: The standard scanned.
    :type standard: sintonia.standards.base.Standard
    :param list receptions: Output of ``scan()``.

    :return: Channel dicts in ``[[channels]]`` format with a ``comment``
     describing the multiplex, sorted by number.
    :rtype: list
    """
    by_multiplex = {r.multiplex: r for r in receptions}
    services = standard.services(receptions)
    for service in services:
        reception = by_multiplex.get(service.multiplex)
        if reception is not None:
            service.quality = -(reception.errors or 0)
    comments = {m: describe(r) for m, r in by_multiplex.items()}
    return format_channels(standard, services, comments)
