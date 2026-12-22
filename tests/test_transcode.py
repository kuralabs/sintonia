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

from sintonia.config import validate
from sintonia.transcode import _maxrate, command

CHANNEL = {
    'number': '6.1',
    'name': 'Canal 6 HD',
    'frequency': 521142857,
    'service_id': 19232,
}
URL = 'rtsp://127.0.0.1:8554/ch-6-1'


def build(profile='1080p60', **transcode):
    config = validate({'transcode': transcode, 'channels': [CHANNEL]})
    return command(config.transcode, profile, 19232, 0, URL)


def option(argv, name):
    return argv[argv.index(name) + 1]


def test_nvidia_default():
    argv = build(gpu=1)

    assert argv[0] == '/usr/lib/jellyfin-ffmpeg/ffmpeg'
    assert option(argv, '-hwaccel') == 'cuda'
    assert option(argv, '-init_hw_device') == 'cuda=cu:1'
    assert option(argv, '-filter_hw_device') == 'cu'
    assert option(argv, '-hwaccel_device') == 'cu'
    assert option(argv, '-gpu') == '1'
    assert option(argv, '-c:v') == 'h264_nvenc'
    assert option(argv, '-vf') == (
        'hwupload,yadif_cuda=mode=send_field:parity=auto:deint=interlaced'
    )
    assert option(argv, '-g') == '30'
    assert option(argv, '-bf') == '0'
    assert option(argv, '-fpsmax') == '60000/1001'
    assert option(argv, '-b:v') == '8M'
    assert option(argv, '-maxrate') == '10000k'
    assert option(argv, '-i') == 'pipe:0'
    assert argv[argv.index('-map') + 1] == '0:p:19232:v:0'
    assert '0:p:19232:a:0' in argv
    assert option(argv, '-af') == 'aresample=async=1,dynaudnorm=f=100:g=5'
    assert option(argv, '-c:a') == 'libopus'
    assert argv[-1] == URL


def test_hwaccel_flags_come_before_input():
    argv = build()
    assert argv.index('-init_hw_device') < argv.index('-hwaccel')
    assert argv.index('-hwaccel') < argv.index('-i')


def test_without_normalize():
    assert option(build(audio_normalize=False), '-af') == 'aresample=async=1'


FIT = ':force_original_aspect_ratio=decrease:force_divisible_by=2'
DEINTERLACE = 'hwupload,yadif_cuda=mode={}:parity=auto:deint=interlaced'


@pytest.mark.parametrize('profile, vf, gop, fps, bitrate', [
    ('480p30', DEINTERLACE.format('send_frame')
     + ',scale_cuda=w=min(iw\\,854):h=min(ih\\,480)' + FIT,
     '15', '30000/1001', '1.5M'),
    ('720p30', DEINTERLACE.format('send_frame')
     + ',scale_cuda=w=min(iw\\,1280):h=min(ih\\,720)' + FIT,
     '15', '30000/1001', '3M'),
    ('1080p30', DEINTERLACE.format('send_frame'), '15', '30000/1001', '5M'),
    ('1080p60', DEINTERLACE.format('send_field'), '30', '60000/1001', '8M'),
])
def test_profiles(profile, vf, gop, fps, bitrate):
    argv = build(profile)
    assert option(argv, '-vf') == vf
    assert option(argv, '-g') == gop
    assert option(argv, '-fpsmax') == fps
    assert option(argv, '-b:v') == bitrate


def test_profile_bitrate_from_config():
    argv = build('720p30', bitrates={'720p30': '2.5M'})
    assert option(argv, '-b:v') == '2.5M'
    assert option(argv, '-maxrate') == '3125k'


@pytest.mark.parametrize('hwaccel, scale', [
    ('vaapi', ',scale_vaapi=w=min(iw\\,1280):h=min(ih\\,720)' + FIT),
    ('qsv', ':w=min(cw\\,1280\\,720*cw/ch):h=-1'),
    ('none', ',scale=w=min(iw\\,1280):h=min(ih\\,720)' + FIT),
])
def test_scaling_on_other_hwaccels(hwaccel, scale):
    assert option(build('720p30', hwaccel=hwaccel), '-vf').endswith(scale)
    assert 'scale' not in option(build('1080p30', hwaccel=hwaccel), '-vf')


@pytest.mark.parametrize('hwaccel, encoder, vf_start', [
    ('vaapi', 'h264_vaapi', 'deinterlace_vaapi='),
    ('qsv', 'h264_qsv', 'vpp_qsv='),
    ('none', 'libx264', 'bwdif='),
])
def test_other_hwaccels(hwaccel, encoder, vf_start):
    argv = build(hwaccel=hwaccel)
    assert option(argv, '-c:v') == encoder
    assert option(argv, '-vf').startswith(vf_start)
    assert '-gpu' not in argv


def test_cpu_has_no_hwaccel():
    assert '-hwaccel' not in build(hwaccel='none')


def test_probe():
    argv = build()
    assert option(argv, '-analyzeduration') == '500K'
    config = validate({'channels': [CHANNEL]})
    thorough = command(config.transcode, '1080p60', 19232, 0, URL,
                       thorough=True)
    assert option(thorough, '-analyzeduration') == '3M'
    assert option(thorough, '-probesize') == '8M'


def test_audio_track_index():
    config = validate({'channels': [CHANNEL]})
    argv = command(config.transcode, '1080p60', 53921, 2, URL)
    assert '0:p:53921:a:2' in argv


@pytest.mark.parametrize('bitrate, expected', [
    ('8M', '10000k'),
    ('800k', '1000k'),
    ('2.5M', '3125k'),
    ('4000000', '5000k'),
])
def test_maxrate(bitrate, expected):
    assert _maxrate(bitrate) == expected
