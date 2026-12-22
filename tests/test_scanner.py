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

import tomllib
from pathlib import Path

import pytest
from objns import Namespace

from sintonia import scanner
from sintonia.config import options, validate
from sintonia.scan import to_toml
from sintonia.standards.base import Reception
from sintonia.standards.isdbt import Isdbt

DATA = Path(__file__).parent / 'data' / 'si'


def isdbt(**settings):
    return Isdbt(Namespace(options(Isdbt, settings)))


STANDARD = isdbt()


def result(channel, errors=0.0):
    """
    A probe() result built from a capture of the given UHF channel.
    """
    tables = STANDARD.tables()
    tables.feed((DATA / f'uhf{channel}.ts').read_bytes())
    (multiplex,) = STANDARD.plan(str(channel))
    return Reception(multiplex, True, -70.0, 20.0, errors, tables)


def to_channels(receptions, oneseg=False):
    return scanner.to_channels(isdbt(oneseg=oneseg), receptions)


def numbers(channels):
    return {c['number']: c['name'] for c in channels}


def test_numbers_like_a_tv():
    channels = to_channels([result(15), result(22)])
    assert numbers(channels) == {
        '6.1': 'CANAL 6 HD', '6.2': 'Ch 4 HD',
        '15.1': '15-UCR HD', '15.2': '15-UCR SD',
    }
    assert [c['number'] for c in channels] == ['6.1', '6.2', '15.1', '15.2']


def test_oneseg_included_on_request():
    channels = to_channels([result(22)], oneseg=True)
    assert numbers(channels) == {
        '6.1': 'CANAL 6 HD', '6.2': 'Ch 4 HD', '6.3': 'One Seg CH 6',
    }


def test_without_nit_falls_back_to_names_then_rf_channel():
    channels = to_channels([result(40)])
    assert numbers(channels) == {'40.1': 'Telefides', '40.2': 'Teleuno'}


def test_collision_moves_service_to_number_in_its_name():
    channels = to_channels([result(50)])
    assert numbers(channels) == {
        '50.1': 'BETHEL CR', '50.2': 'BETHEL CR', '50.31': 'BETHEL 50.31',
    }


def test_repeater_keeps_cleaner_reception():
    weak = result(22, errors=0.4)
    clean = result(22, errors=0.0)
    clean.multiplex = STANDARD.plan('23')[0]
    channels = to_channels([weak, clean])
    assert len(channels) == 2
    assert {c['frequency'] for c in channels} == {
        STANDARD.frequency(23)
    }
    assert to_channels([clean, weak]) == channels


def test_unlocked_and_unreadable_results_are_skipped():
    empty = result(15)
    empty.tables = STANDARD.tables()
    unlocked = Reception(STANDARD.plan('22')[0])
    assert to_channels([empty, unlocked]) == []


def test_describe():
    assert scanner.describe(result(22)) == (
        'UHF 22, 521.143 MHz, -70.0 dBm, C/N 20.0 dB'
    )
    assert scanner.describe(result(22, errors=0.25)).endswith(
        'weak: 25% corrupt packets'
    )


def test_output_is_a_valid_configuration():
    channels = to_channels([result(n) for n in (15, 22, 29, 40, 50)])
    text = to_toml(channels, header=('Test.',))
    assert text.startswith('# Test.\n')
    assert '# UHF 22, 521.143 MHz' in text
    parsed = tomllib.loads(text)
    assert 'comment' not in parsed['channels'][0]
    assert numbers(parsed['channels'])['2.2'] == 'Monumental'
    validate(parsed)


def test_scan_spreads_channels_and_survives_a_busy_tuner(monkeypatch):
    def probe(adapter, standard, multiplex, *args):
        if adapter == 1:
            raise OSError(16, 'Device or resource busy')
        return (multiplex.channel, adapter)

    monkeypatch.setattr(scanner, 'probe', probe)
    seen = []
    results = scanner.scan([0, 1], STANDARD, STANDARD.plan('14-16'),
                           progress=seen.append)
    assert results == [(14, 0), (15, 0), (16, 0)]
    assert len(seen) == 3


def test_scan_without_usable_tuners(monkeypatch):
    def probe(adapter, standard, multiplex, *args):
        raise OSError(16, 'Device or resource busy')

    monkeypatch.setattr(scanner, 'probe', probe)
    with pytest.raises(scanner.ScanError, match='no usable tuner'):
        scanner.scan([0], STANDARD, STANDARD.plan('14'))
