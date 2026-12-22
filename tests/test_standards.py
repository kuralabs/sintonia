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
The plugin API, exercised with a standard that is not DVB: its own
multiplex type, single channel numbers, options and channel fields.
"""

import logging
import tomllib
from dataclasses import dataclass

import pytest
from objns import Namespace

from sintonia import __main__, checks, scanner, standards
from sintonia.config import ConfigError, validate
from sintonia.scan import to_toml
from sintonia.standards.base import (
    API,
    Multiplex,
    Reception,
    Service,
    Standard,
    Tables,
    format_number,
    parse_number,
    suggested_number,
)
from sintonia.standards.isdbt import Isdbt
from sintonia.streams import Manager, choose_tuner

SYS_FAKE = 99


@dataclass(frozen=True)
class FakeMultiplex(Multiplex):
    polarization: str = 'H'


class FakeTables(Tables):
    """
    "Tables" are lines of ``number name`` text.
    """

    def __init__(self):
        self.lines = []

    def feed(self, data):
        self.lines += data.decode().splitlines()
        return True

    complete = True

    def names(self):
        return [line.split(' ', 1)[1] for line in self.lines]


class Fake(Standard):
    name = 'fake'
    title = 'Fake'
    delivery_systems = frozenset({SYS_FAKE})
    schema = {
        'step': {'type': 'integer', 'default': 10, 'min': 1},
    }
    channel_schema = {
        'polarization': {
            'type': 'string', 'default': 'H', 'allowed': ['H', 'V'],
        },
    }
    default_plan = '1-3'

    def multiplex(self, channel):
        return FakeMultiplex(channel.frequency, f'F{channel.frequency}',
                             channel.polarization)

    def channel_fields(self, multiplex):
        fields = {'frequency': multiplex.frequency}
        if multiplex.polarization != 'H':
            fields['polarization'] = multiplex.polarization
        return fields

    def properties(self, multiplex):
        return [(1000, multiplex.frequency)]

    def plan(self, spec):
        first, last = (int(n) for n in spec.split('-'))
        return [FakeMultiplex(n * self.options.step, f'F{n}')
                for n in range(first, last + 1)]

    def tables(self):
        return FakeTables()

    def services(self, receptions):
        found = []
        for reception in receptions:
            if reception.tables is None:
                continue
            for line in reception.tables.lines:
                number, name = line.split(' ', 1)
                found.append(Service(
                    reception.multiplex, int(number), name,
                    number=(int(number),) if int(number) else None,
                    identity=name,
                ))
        return found


def fake(**settings):
    return Fake(Namespace({'step': 10, **settings}))


@pytest.fixture
def installed(monkeypatch):
    monkeypatch.setattr(standards, 'available',
                        lambda: {'fake': Fake, 'isdbt': Isdbt})


CHANNEL = {'number': '1', 'name': 'One', 'frequency': 10, 'service_id': 1}


# Registry


class Entry:
    def __init__(self, name, target):
        self.name = name
        self.value = f'tests:{name}'
        self.target = target

    def load(self):
        if isinstance(self.target, Exception):
            raise self.target
        return self.target


@pytest.fixture
def entry_points(monkeypatch):
    found = []
    monkeypatch.setattr(standards, 'entry_points',
                        lambda group: found if group == standards.GROUP
                        else [])
    standards.available.cache_clear()
    yield found
    standards.available.cache_clear()


def test_isdbt_is_installed():
    assert standards.available()['isdbt'] is Isdbt
    assert standards.get('isdbt') is Isdbt


def test_registry_skips_broken_plugins(entry_points, caplog):
    class OldApi(Fake):
        name = 'old'
        api = API + 1

    class Bad(Fake):
        name = 'Bad'

    entry_points += [
        Entry('fake', Fake),
        Entry('old', OldApi),
        Entry('other', Fake),               # name mismatch
        Entry('Bad', Bad),                  # not lowercase
        Entry('object', object),            # not a Standard
        Entry('crash', ImportError('no module named x')),
    ]
    with caplog.at_level(logging.WARNING):
        assert standards.available() == {'fake': Fake}
    messages = caplog.text
    assert 'old (tests:old) ignored: it implements plugin API 2' in messages
    assert "its name is 'fake', not 'other'" in messages
    assert 'lowercase letters and digits' in messages
    assert 'not a sintonia.standards.base.Standard subclass' in messages
    assert 'crash (tests:crash) cannot be loaded' in messages


def test_get_unknown_standard(installed):
    with pytest.raises(KeyError, match=r'installed: fake, isdbt'):
        standards.get('atsc')


# Numbering


def service(number, name='S', identity=None, quality=0.0, sid=1):
    return Service(Multiplex(1), sid, name, number, identity, quality)


def numbers(pairs):
    return [(s.name, format_number(n)) for s, n in pairs]


def test_number_keeps_the_better_repeater():
    weak = service((5, 1), 'A', identity='a', quality=-0.4)
    clean = service((5, 1), 'A', identity='a', quality=0.0)
    for order in ([weak, clean], [clean, weak]):
        (kept, number), = Standard(None).number(order)
        assert kept is clean and number == (5, 1)


def test_number_resolves_collisions():
    pairs = Standard(None).number([
        service((50, 1), 'BETHEL CR', sid=1),
        service((50, 1), 'BETHEL 50.31', sid=2),
        service((50, 1), 'Third', sid=3, quality=-0.1),
        service((50, 1), 'Second', sid=4),
        service((101,), 'Single'),
        service((101,), 'Single too'),
        service(None, 'Unknown'),
        service(None, 'Unknown too'),
    ])
    assert numbers(pairs) == [
        ('Unknown', '1'), ('Unknown too', '2'),
        ('BETHEL CR', '50.1'), ('Second', '50.2'), ('Third', '50.3'),
        ('BETHEL 50.31', '50.31'),
        ('Single', '101'), ('Single too', '102'),
    ]


def test_number_helpers():
    assert format_number((6, 1)) == '6.1'
    assert format_number((101,)) == '101'
    assert parse_number('38.02') == (38, 2)
    assert suggested_number('BETHEL 50.31') == (50, 31)
    assert suggested_number('15-UCR HD') == (15, None)
    assert suggested_number('Teleuno Canal 9') == (9, None)
    assert suggested_number('Teleuno') is None


def test_multiplex_text():
    assert str(Multiplex(521142857, 'UHF 22')) == 'UHF 22, 521.143 MHz'
    assert str(Multiplex(521142857)) == '521.143 MHz'


# Configuration


def test_config_defaults_to_isdbt():
    config = validate({'channels': [CHANNEL]})
    assert config.standard == 'isdbt'
    assert config.standards.isdbt.oneseg is False
    assert config.channels[0].bandwidth == 6000000
    assert isinstance(standards.load(config), Isdbt)


def test_config_of_another_standard(installed):
    config = validate({
        'standard': 'fake',
        'standards': {'fake': {'step': 5}, 'isdbt': {'oneseg': True}},
        'channels': [CHANNEL, {**CHANNEL, 'number': '2',
                               'polarization': 'V'}],
    })
    assert config.standards.fake.step == 5
    # Unselected standards are validated too.
    assert config.standards.isdbt.region == 'americas'
    assert config.channels[0].polarization == 'H'
    assert 'bandwidth' not in config.channels[0]
    standard = standards.load(config)
    assert standard.options.step == 5
    assert standard.multiplex(config.channels[1]) == FakeMultiplex(10, '',
                                                                   'V')


@pytest.mark.parametrize('document, message', [
    ({'standard': 'atsc'},
     r"standard: unknown standard 'atsc' \(installed: fake, isdbt\)"),
    ({'standards': {'atsc': {}}}, "standards.atsc: unknown standard"),
    ({'standards': {'fake': {'step': 0}}},
     'standards.fake.step: min value is 1'),
    ({'standards': {'isdbt': {'oneseg': 'yes'}}},
     'standards.isdbt.oneseg: must be of boolean type'),
    ({'standards': {'fake': {'bogus': 1}}},
     'standards.fake.bogus: unknown field'),
    ({'standards': {'fake': 1}}, 'standards.fake: must be of dict type'),
    # A field of another standard.
    ({'standard': 'fake', 'channels': [{**CHANNEL, 'bandwidth': 1}]},
     'channels.0.bandwidth: unknown field'),
    ({'standard': 'fake', 'channels': [{**CHANNEL, 'polarization': 'X'}]},
     'channels.0.polarization: unallowed value X'),
])
def test_config_errors(installed, document, message):
    with pytest.raises(ConfigError, match=message):
        validate({'channels': [CHANNEL], **document})


# Scanning and tuning with the fake standard


def test_scan_output(monkeypatch):
    standard = fake()
    plan = standard.plan('1-3')
    texts = {10: b'1 One\n0 Unnumbered\n', 20: b'1 One\n', 30: b''}
    errors = {10: 0.3, 20: 0.0, 30: None}

    def probe(adapter, standard, multiplex, *args):
        tables = standard.tables()
        tables.feed(texts[multiplex.frequency])
        return Reception(multiplex, True, None, None,
                         errors[multiplex.frequency], tables)

    monkeypatch.setattr(scanner, 'probe', probe)
    receptions = scanner.scan([0], standard, plan)
    channels = scanner.to_channels(standard, receptions)
    # 'One' is kept where it is received better.
    assert channels == [
        {'number': '1', 'name': 'One', 'frequency': 20, 'service_id': 1,
         'comment': 'F2, 0.000 MHz'},
        {'number': '2', 'name': 'Unnumbered', 'frequency': 10,
         'service_id': 0, 'comment': 'F1, 0.000 MHz, weak: 30% corrupt '
         'packets'},
    ]
    text = to_toml(channels, header=('Test.',), standard=standard)
    document = tomllib.loads(text)
    assert document['standard'] == 'fake'
    with pytest.raises(ConfigError, match='service_id: min value is 1'):
        validate(document)


def test_tuners_share_multiplexes_of_any_kind():
    class Tuner:
        def __init__(self, adapter, multiplex):
            self.adapter = adapter
            self.multiplex = multiplex
            self.state = 'locked'
            self.streams = {object()}

    horizontal = Tuner(0, FakeMultiplex(10, polarization='H'))
    vertical = Tuner(1, FakeMultiplex(10, polarization='V'))
    tuners = [horizontal, vertical]
    assert choose_tuner(tuners, FakeMultiplex(10, 'label', 'V')) == (
        vertical, False,
    )


def test_manager_uses_the_configured_standard(installed):
    config = validate({
        'standard': 'fake',
        'channels': [CHANNEL, {**CHANNEL, 'number': '2',
                               'polarization': 'V'}],
    })
    manager = Manager(config, None, [0, 1])
    assert isinstance(manager.standard, Fake)
    assert manager.multiplexes == {
        '1': FakeMultiplex(10, polarization='H'),
        '2': FakeMultiplex(10, polarization='V'),
    }
    assert {t.standard for t in manager.tuners} == {manager.standard}


# Checks


class FakeFrontend:
    supported = frozenset({SYS_FAKE})

    def __init__(self, adapter):
        self.adapter = adapter

    def open(self, readonly=False):
        assert readonly
        if self.supported is None:
            raise PermissionError(13, 'Permission denied')

    def delivery_systems(self):
        return self.supported

    def close(self):
        pass


def test_delivery_systems_check(monkeypatch):
    monkeypatch.setattr(checks.dvb, 'Frontend', FakeFrontend)
    checks.check_delivery_systems(0, fake())
    with pytest.raises(checks.CheckError,
                       match='tuner 0 cannot receive ISDB-T: it supports 99'):
        checks.check_delivery_systems(0, Isdbt(None))
    # Unknown capabilities: tuning will tell.
    monkeypatch.setattr(FakeFrontend, 'supported', None)
    checks.check_delivery_systems(0, Isdbt(None))
    monkeypatch.setattr(FakeFrontend, 'supported', frozenset())
    checks.check_delivery_systems(0, Isdbt(None))


@pytest.mark.parametrize('version, standard, message', [
    ('7.1', Fake, r'8\.0 or newer is needed\.'),
    ('8.0', Isdbt, r'8\.1 or newer is needed to decode ISDB-Tb audio\.'),
])
def test_ffmpeg_minimum_depends_on_the_standard(monkeypatch, version,
                                                standard, message):
    monkeypatch.setattr(checks.shutil, 'which', lambda binary: binary)
    monkeypatch.setattr(checks, '_run', lambda argv, timeout=30: (
        0, f'ffmpeg version {version}-Jellyfin',
    ))
    transcode = Namespace(ffmpeg='ffmpeg', hwaccel='none')
    with pytest.raises(checks.CheckError, match=message):
        checks.check_ffmpeg(transcode, standard(None))


def test_ffmpeg_new_enough(monkeypatch):
    monkeypatch.setattr(checks.shutil, 'which', lambda binary: binary)
    monkeypatch.setattr(checks, '_run', lambda argv, timeout=30: (
        0, 'ffmpeg version 8.0-Jellyfin',
    ))
    checks.check_ffmpeg(Namespace(ffmpeg='ffmpeg', hwaccel='none'), fake())


# Command line


def test_cli_lists_standards(installed, capsys):
    __main__.main(['standards'])
    assert capsys.readouterr().out == (
        'fake: Fake\n'
        '    step = 10\n'
        'isdbt: ISDB-T (default)\n'
        "    region = 'americas'\n"
        '    oneseg = False\n'
    )


def test_cli_options(installed):
    parser_args = Namespace(standard='fake', set=['step = 3'], oneseg=False)
    assert __main__._standard(parser_args).options.step == 3
    parser_args = Namespace(standard='isdbt', set=["region='americas'"],
                            oneseg=True)
    options = __main__._standard(parser_args).options
    assert (options.region, options.oneseg) == ('americas', True)
    # Bare strings need no quotes.
    assert __main__._value('americas') == 'americas'
    assert __main__._value('true') is True


@pytest.mark.parametrize('settings, oneseg', [
    (['step=0'], False),
    (['bogus=1'], False),
    (['step'], False),
    ([], True),             # --oneseg is ISDB-T's
])
def test_cli_invalid_options(installed, settings, oneseg):
    args = Namespace(standard='fake', set=settings, oneseg=oneseg)
    with pytest.raises(SystemExit) as info:
        __main__._standard(args)
    assert info.value.code == 2


def test_cli_unknown_standard(installed, tmp_path):
    with pytest.raises(SystemExit) as info:
        __main__.main(['import', '--standard', 'atsc', str(tmp_path)])
    assert info.value.code == 2


def test_cli_import_unsupported(installed, tmp_path, caplog):
    path = tmp_path / 'channels.conf'
    path.write_text('[One]\n\tSERVICE_ID = 1\n\tFREQUENCY = 10\n')
    with pytest.raises(SystemExit) as info:
        __main__.main(['import', '--standard', 'fake', str(path)])
    assert info.value.code == 1
    assert 'Fake files cannot be imported yet' in caplog.text


@pytest.mark.parametrize('text, table', [
    ("[server]\nport = 1\nstandard = 'isdbt'\n", 'server'),
    ("[standards.isdbt]\noneseg = true\nstandard = 'isdbt'\n",
     'standards.isdbt'),
])
def test_config_explains_a_misplaced_standard(text, table):
    document = tomllib.loads(text)
    with pytest.raises(ConfigError, match=rf'move `standard = \.\.\.` '
                       rf'above \[{table}\]'):
        validate({**document, 'channels': [CHANNEL]})


def test_cli_import_records_the_command(tmp_path, capsys):
    path = tmp_path / 'channels.conf'
    path.write_text('[One Seg]\n\tSERVICE_ID = 24\n'
                    '\tFREQUENCY = 521142857\n')
    __main__.main(['import', '--oneseg', str(path)])
    text = capsys.readouterr().out
    assert text.startswith(
        '# Generated with:\n'
        f'#   sintonia import --standard isdbt --set oneseg=true {path}\n'
    )
    document = tomllib.loads(text)
    assert document['standard'] == 'isdbt'
    assert document['channels'][0]['name'] == 'One Seg'
    validate(document)


def test_command_quotes_and_leaves_out_defaults():
    standard = Fake(Namespace({'step': 3}))
    assert __main__._command('scan', standard, '--channels', '1 - 3') == (
        "sintonia scan --standard fake --set step=3 --channels '1 - 3'"
    )
    assert __main__._command('scan', fake(), '--channels', '1-3') == (
        'sintonia scan --standard fake --channels 1-3'
    )
