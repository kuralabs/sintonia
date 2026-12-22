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

import logging

import pytest

from sintonia import checks
from sintonia.config import validate

CHANNEL = {
    'number': '6.1',
    'name': 'Canal 6 HD',
    'frequency': 521142857,
    'service_id': 19232,
}

DEVICES = {'cuda': 'nvidia', 'vaapi': 'vaapi', 'qsv': 'qsv'}

# What each machine can do: GPU APIs, and encoders.
RTX_5050 = {'nvidia', 'av1_nvenc', 'h264_nvenc', 'libsvtav1', 'libx264'}
RTX_3060 = {'nvidia', 'h264_nvenc', 'libsvtav1', 'libx264'}
CPU_ONLY = {'libsvtav1', 'libx264'}


@pytest.fixture
def machine(monkeypatch):
    """
    A fake ffmpeg that works with what the machine has.
    """
    works = set()

    def run(argv, timeout=30):
        if '-init_hw_device' in argv:
            device = argv[argv.index('-init_hw_device') + 1]
            api = DEVICES[device.split('=')[0]]
            if api not in works:
                return 1, f'Device creation failed for {api}'
        if '-c:v' in argv:
            encoder = argv[argv.index('-c:v') + 1]
            if encoder not in works:
                return 1, f'Unknown encoder or no support for {encoder}'
        return 0, ''

    monkeypatch.setattr(checks, '_run', run)
    return works


def transcode(**settings):
    return validate({'transcode': settings, 'channels': [CHANNEL]}).transcode


def encodes(config):
    return (config.hwaccel, config.codecs.av1.encode,
            config.codecs.h264.encode)


@pytest.mark.parametrize('has, expected', [
    (RTX_5050, ('nvidia', 'hardware', 'hardware')),
    (RTX_3060, ('nvidia', 'off', 'hardware')),
    (CPU_ONLY, ('none', 'off', 'software')),
    ({'vaapi', 'h264_vaapi', 'av1_vaapi', 'libx264'},
     ('vaapi', 'hardware', 'hardware')),
    # A GPU without an H.264 encoder: H.264, the fallback, on the CPU.
    ({'nvidia', 'libx264'}, ('nvidia', 'off', 'software')),
])
def test_auto(machine, has, expected):
    machine.update(has)
    config = transcode()
    checks.resolve(config)
    assert encodes(config) == expected


def test_no_gpu_warns(machine, caplog):
    machine.update(CPU_ONLY)
    with caplog.at_level(logging.WARNING):
        checks.resolve(transcode())
    assert 'no usable GPU (nvidia: Device creation failed' in caplog.text
    assert 'transcoding on the CPU' in caplog.text


def test_fallback_on_the_cpu_warns(machine, caplog):
    machine.update({'nvidia', 'libx264'})
    with caplog.at_level(logging.WARNING):
        checks.resolve(transcode())
    assert 'h264 is encoded on the CPU: the GPU cannot' in caplog.text


def test_av1_on_the_cpu_when_asked(machine):
    machine.update(RTX_3060)
    config = transcode(codecs={'av1': {'encode': 'software'}})
    checks.resolve(config)
    assert encodes(config) == ('nvidia', 'software', 'hardware')
    assert checks.summary(config) == 'av1 on the CPU, h264 on nvidia'


def test_explicit_gpu_must_work(machine):
    machine.update(CPU_ONLY)
    with pytest.raises(checks.CheckError, match='nvidia is not usable') as e:
        checks.resolve(transcode(hwaccel='nvidia'))
    assert '--gpus all' in str(e.value)


def test_explicit_hardware_must_work(machine):
    machine.update(RTX_3060)
    with pytest.raises(checks.CheckError, match='nvidia cannot encode av1'):
        checks.resolve(transcode(codecs={'av1': {'encode': 'hardware'}}))


def test_hardware_without_a_gpu(machine):
    machine.update(CPU_ONLY)
    with pytest.raises(checks.CheckError, match="'hardware', but no GPU"):
        checks.resolve(transcode(codecs={'h264': {'encode': 'hardware'}}))


def test_software_encoder_must_exist(machine):
    machine.update({'nvidia', 'h264_nvenc'})
    with pytest.raises(checks.CheckError, match='may lack libsvtav1'):
        checks.resolve(transcode(codecs={'av1': {'encode': 'software'}}))


def test_no_codec_left(machine):
    machine.update(RTX_3060)
    with pytest.raises(checks.CheckError, match='no codec is offered'):
        checks.resolve(transcode(codecs={'h264': {'encode': 'off'}}))


def test_av1_alone_warns(machine, caplog):
    machine.update(RTX_5050)
    config = transcode(codecs={'h264': {'encode': 'off'}})
    with caplog.at_level(logging.WARNING):
        checks.resolve(config)
    assert encodes(config) == ('nvidia', 'hardware', 'off')
    assert 'h264, the fallback, is off' in caplog.text


def test_fallback_for_hardware_decoders_only_warns(machine, caplog):
    machine.update(RTX_3060)
    with caplog.at_level(logging.WARNING):
        checks.resolve(transcode(codecs={'h264': {'decode': 'hardware'}}))
    assert "the fallback, has decode = 'hardware'" in caplog.text


def test_nvenc_sessions(monkeypatch):
    monkeypatch.setattr(checks, '_run', lambda argv, timeout=30: (
        0, '0, 0\n1, 3\n',
    ))
    assert checks.nvenc_sessions() == {0: 0, 1: 3}
    monkeypatch.setattr(checks, '_run', lambda argv, timeout=30: (
        127, 'nvidia-smi: not found',
    ))
    assert checks.nvenc_sessions() is None


def test_reason_is_the_first_line():
    output = (
        '[hwdownload @ 0x7b16] Invalid output format nv12 for download.\n'
        '[vf#0:0 @ 0x63f0] Error reinitializing filters!\n'
        '[out#0/null @ 0x63f0] Nothing was written into output file.\n'
    )
    assert checks._reason(output) == 'Invalid output format nv12 for download.'
    assert checks._reason('') == 'no output'
