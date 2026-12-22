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

import pytest

from sintonia.config import ConfigError, load, validate

CHANNEL = {
    'number': '6.1',
    'name': 'Canal 6 HD',
    'frequency': 521142857,
    'service_id': 19232,
}


def test_defaults():
    config = validate({'channels': [CHANNEL]})

    assert config.server.port == 8080
    assert config.tuners.adapters == []
    assert config.tuners.prewarm is True
    assert config.transcode.hwaccel == 'auto'
    assert config.transcode.max_streams == 12
    assert list(config.transcode.profiles) == [
        '480p30', '720p30', '1080p30', '1080p60',
    ]
    assert config.transcode.defaults.desktop == '1080p60'
    assert config.transcode.defaults.phone == '720p30'
    av1, h264 = config.transcode.codecs.av1, config.transcode.codecs.h264
    # The same settings for every codec; the fallback (H.264) goes to every
    # browser.
    assert (av1.encode, av1.decode) == ('auto', 'hardware')
    assert (h264.encode, h264.decode) == ('auto', 'any')
    assert av1.bitrates['1080p60'] == '5.5M'
    assert h264.bitrates['480p30'] == '1.5M'
    assert h264.profile == 'high'
    assert config.transcode.audio_normalize is True
    assert config.channels[0].name == 'Canal 6 HD'
    assert config.channels[0].bandwidth == 6000000
    assert config.channels[0].audio == 0


def test_does_not_modify_input():
    document = {'channels': [dict(CHANNEL)]}
    validate(document)
    assert document == {'channels': [CHANNEL]}


def test_requires_channels():
    with pytest.raises(ConfigError, match='channels: required field'):
        validate({})


def test_reports_nested_errors():
    bad = dict(CHANNEL, service_id='x')
    with pytest.raises(ConfigError) as info:
        validate({
            'transcode': {'hwaccel': 'cuda'},
            'channels': [bad],
        })
    message = str(info.value)
    assert 'transcode.hwaccel: unallowed value cuda' in message
    assert 'channels.0.service_id: must be of integer type' in message


def test_rejects_unknown_keys():
    with pytest.raises(ConfigError, match='server.colour: unknown field'):
        validate({'server': {'colour': 'red'}, 'channels': [CHANNEL]})


def test_rejects_duplicated_numbers():
    with pytest.raises(ConfigError, match='duplicated channel numbers: 6.1'):
        validate({'channels': [CHANNEL, dict(CHANNEL, name='Other')]})


def test_rejects_duplicated_adapters():
    with pytest.raises(ConfigError, match='adapter twice'):
        validate({'tuners': {'adapters': [0, 0]}, 'channels': [CHANNEL]})


def test_bitrate_format():
    with pytest.raises(ConfigError, match='av1.bitrates.480p30'):
        validate({
            'transcode': {'codecs': {'av1': {'bitrates': {'480p30': 'fast'}}}},
            'channels': [CHANNEL],
        })


@pytest.mark.parametrize('transcode, message', [
    ({'output': '1080p60'}, 'transcode.output: unknown field'),
    ({'video_bitrate': '8M'}, 'transcode.video_bitrate: unknown field'),
    ({'profiles': ['720p60']}, 'unallowed value 720p60'),
    ({'profiles': []}, 'min length is 1'),
    ({'codecs': {'h264': {'bitrates': {'720p60': '1M'}}}},
     'bitrates.720p60: unknown field'),
    ({'bitrates': {'480p30': '1M'}}, 'transcode.bitrates: unknown field'),
    ({'h264_profile': 'main'}, 'transcode.h264_profile: unknown field'),
    ({'codecs': {'hevc': {}}}, 'transcode.codecs.hevc: unknown field'),
    ({'codecs': {'av1': {'profile': 'main'}}},
     'transcode.codecs.av1.profile: unknown field'),
    ({'codecs': {'av1': {'encode': 'gpu'}}}, 'unallowed value gpu'),
    ({'codecs': {'h264': {'decode': 'software'}}},
     'unallowed value software'),
    ({'max_streams': 0}, 'min value is 1'),
    ({'hwaccel': 'none', 'codecs': {'av1': {'encode': 'hardware'}}},
     "av1.encode: 'hardware' needs a GPU"),
    ({'profiles': ['720p30', '720p30'],
      'defaults': {'desktop': '720p30', 'phone': '720p30'}},
     'lists a profile twice'),
    ({'profiles': ['480p30']},
     r'defaults.desktop: 1080p60 is not in transcode.profiles \(480p30\)'),
])
def test_profile_errors(transcode, message):
    with pytest.raises(ConfigError, match=message):
        validate({'transcode': transcode, 'channels': [CHANNEL]})


def test_fewer_profiles():
    config = validate({
        'transcode': {
            'profiles': ['480p30', '720p30'],
            'defaults': {'desktop': '720p30', 'phone': '480p30'},
        },
        'channels': [CHANNEL],
    })
    assert list(config.transcode.profiles) == ['480p30', '720p30']


def test_load(tmp_path):
    path = tmp_path / 'config.toml'
    path.write_text(
        '[transcode]\n'
        'gpu = 1\n'
        '\n'
        '[[channels]]\n'
        "number = '6.1'\n"
        "name = 'Canal 6 HD'\n"
        'frequency = 521142857\n'
        'service_id = 19232\n'
    )
    config = load(path)
    assert config.transcode.gpu == 1
    assert config.channels[0].service_id == 19232


def test_load_missing_file(tmp_path):
    with pytest.raises(ConfigError, match='cannot read'):
        load(tmp_path / 'nope.toml')


def test_load_bad_toml(tmp_path):
    path = tmp_path / 'config.toml'
    path.write_text('[server\n')
    with pytest.raises(ConfigError, match='not valid TOML'):
        load(path)


def test_h264_may_go_to_hardware_decoders_only():
    # Allowed, for deployments that want it; startup warns about it.
    config = validate({
        'transcode': {'codecs': {'h264': {'decode': 'hardware'}}},
        'channels': [CHANNEL],
    })
    assert config.transcode.codecs.h264.decode == 'hardware'
