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

from pathlib import Path

import pytest
from objns import Namespace

from sintonia.config import options
from sintonia.frontend import (
    DTV_BANDWIDTH_HZ,
    DTV_DELIVERY_SYSTEM,
    DTV_FREQUENCY,
    SYS_ISDBT,
)
from sintonia.standards.dvb import decode_text
from sintonia.standards.isdbt import (
    Isdbt,
    IsdbtMultiplex,
    is_oneseg,
    remote_key,
)

DATA = Path(__file__).parent / 'data' / 'si'


def isdbt(**settings):
    return Isdbt(Namespace(options(Isdbt, settings)))


def load(name):
    """
    Feed a capture (PAT, NIT and SDT packets of one multiplex, recorded
    in Costa Rica) to the ISDB-T tables.
    """
    tables = isdbt().tables()
    tables.feed((DATA / name).read_bytes())
    return tables


@pytest.mark.parametrize('raw, text', [
    (b'CANAL 6 HD', 'CANAL 6 HD'),
    (b'Telef\xedsica', 'Telefísica'),
    (b'\x15Teletica \xc3\xb1', 'Teletica ñ'),
    (b'\x10\x00\x01Ca\xf1a', 'Caña'),
    (b'\x86OPA\x87 ', 'OPA'),
    (b'', ''),
])
def test_decode_text(raw, text):
    assert decode_text(raw, 'iso8859-15') == text


def test_decode_text_default_charset():
    assert decode_text(b'\xa4') == '\xa4'
    assert decode_text(b'\xa4', 'iso8859-15') == '\u20ac'


def test_tables_with_nit():
    multiplex = load('uhf22.ts')
    assert multiplex.complete
    assert multiplex.tsid == 601
    assert multiplex.network_name == 'REPRETEL'
    assert remote_key(multiplex) == 6
    assert multiplex.programs == [19256, 19232, 19233]
    assert multiplex.services[19232] == {
        'type': 0x01, 'provider': 'REPRETEL', 'name': 'CANAL 6 HD',
    }
    assert multiplex.services[19256]['type'] == 0xC0  # one-seg


def test_tables_without_nit():
    multiplex = load('uhf40.ts')
    assert not multiplex.complete
    assert multiplex.has_services
    assert remote_key(multiplex) is None
    assert multiplex.services[53921]['name'] == 'Teleuno'


def test_tables_without_pat_uses_sdt_transport_stream():
    multiplex = load('uhf29.ts')
    assert multiplex.programs is None
    assert multiplex.tsid == 2902
    assert remote_key(multiplex) == 2
    assert len(multiplex.services) == 8


def test_tables_names():
    assert load('uhf22.ts').names() == [
        'One Seg CH 6', 'CANAL 6 HD', 'Ch 4 HD',
    ]


@pytest.mark.parametrize('channel, frequency', [
    (7, 177142857), (13, 213142857), (14, 473142857), (18, 497142857),
    (69, 803142857),
])
def test_frequency(channel, frequency):
    assert isdbt().frequency(channel) == frequency


def test_frequency_off_the_plan():
    with pytest.raises(ValueError, match='valid: 7-13, 14-69'):
        isdbt().frequency(6)


def test_plan():
    plan = isdbt().plan('18, 14-16,15')
    assert [m.channel for m in plan] == [14, 15, 16, 18]
    assert str(plan[-1]) == 'UHF 18, 497.143 MHz'
    assert len(isdbt().plan(Isdbt.default_plan)) == 63
    assert str(isdbt().plan('7')[0]) == 'VHF 7, 177.143 MHz'


@pytest.mark.parametrize('spec', ['', 'x', '20-14', '14-70', '5'])
def test_plan_invalid(spec):
    with pytest.raises(ValueError):
        isdbt().plan(spec)


@pytest.mark.parametrize('frequency, channel', [
    (177142857, ('VHF', 7)),
    (213142857, ('VHF', 13)),
    (473142857, ('UHF', 14)),
    (629142857, ('UHF', 40)),
    (689142857, ('UHF', 50)),
    (100000000, (None, None)),
    (476000000, (None, None)),
])
def test_rf_channel(frequency, channel):
    assert isdbt().rf_channel(frequency) == channel


def test_multiplex_of_a_channel():
    standard = isdbt()
    channel = Namespace(frequency=521142857, bandwidth=6000000)
    multiplex = standard.multiplex(channel)
    assert multiplex == IsdbtMultiplex(521142857)
    assert multiplex.label == 'UHF 22'
    # The label is not compared; the bandwidth is.
    assert multiplex == IsdbtMultiplex(521142857, 'other')
    assert multiplex != IsdbtMultiplex(521142857, bandwidth=8000000)
    assert len({multiplex, standard.plan('22')[0]}) == 1


def test_channel_fields():
    standard = isdbt()
    assert standard.channel_fields(IsdbtMultiplex(1)) == {'frequency': 1}
    assert standard.channel_fields(
        IsdbtMultiplex(1, bandwidth=8000000)
    ) == {'frequency': 1, 'bandwidth': 8000000}


def test_properties():
    assert isdbt().properties(IsdbtMultiplex(521142857)) == [
        (DTV_DELIVERY_SYSTEM, SYS_ISDBT),
        (DTV_FREQUENCY, 521142857),
        (DTV_BANDWIDTH_HZ, 6000000),
    ]


def test_tune_sets_the_properties():
    class Frontend:
        def set_properties(self, properties):
            self.properties = properties

    frontend = Frontend()
    standard = isdbt()
    standard.tune(frontend, IsdbtMultiplex(521142857))
    assert frontend.properties == standard.properties(
        IsdbtMultiplex(521142857)
    )


def test_oneseg_detection():
    assert is_oneseg(1, {'type': 0xC0, 'name': 'Canal'})
    assert is_oneseg(0x18, {'type': None, 'name': 'Canal'})
    assert is_oneseg(1, {'type': None, 'name': '15-UCR One-Seg'})
    assert is_oneseg(1, {'type': None, 'name': '1seg'})
    assert not is_oneseg(32, {'type': 0x01, 'name': '15-UCR HD'})


def test_is_tv():
    tv = {'type': 0x01, 'name': 'TV'}
    radio = {'type': 0x02, 'name': 'Radio'}
    oneseg = {'type': 0xC0, 'name': 'Mobile'}
    assert isdbt().is_tv(1, tv)
    assert not isdbt().is_tv(1, radio)
    assert not isdbt().is_tv(1, oneseg)
    assert isdbt(oneseg=True).is_tv(1, oneseg)
