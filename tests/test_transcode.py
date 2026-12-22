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
from sintonia.transcode import _maxrate, command, offered

CHANNEL = {
    'number': '6.1',
    'name': 'Canal 6 HD',
    'frequency': 521142857,
    'service_id': 19232,
}
URL = 'rtsp://127.0.0.1:8554/ch-6-1'


def resolved(hwaccel='nvidia', av1='off', h264='hardware', **transcode):
    """
    A ``transcode`` section as startup resolves it: no 'auto' left.
    """
    config = validate({'transcode': transcode, 'channels': [CHANNEL]})
    config.transcode.hwaccel = hwaccel
    config.transcode.codecs.av1.encode = av1
    config.transcode.codecs.h264.encode = h264
    return config.transcode


def build(profile='1080p60', codec='h264', **transcode):
    return command(resolved(**transcode), profile, codec, 19232, 0, URL)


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
    argv = build('720p30', codecs={'h264': {'bitrates': {'720p30': '2.5M'}}})
    assert option(argv, '-b:v') == '2.5M'
    assert option(argv, '-maxrate') == '3125k'


@pytest.mark.parametrize('hwaccel, scale', [
    ('vaapi', ',scale_vaapi=w=min(iw\\,1280):h=min(ih\\,720)' + FIT),
    ('qsv', ':w=min(cw\\,1280\\,720*cw/ch):h=-1'),
    ('none', ',scale=w=min(iw\\,1280):h=min(ih\\,720)' + FIT),
])
def test_scaling_on_other_hwaccels(hwaccel, scale):
    h264 = 'software' if hwaccel == 'none' else 'hardware'
    vf = option(build('720p30', hwaccel=hwaccel, h264=h264), '-vf')
    assert vf.endswith(scale)
    vf = option(build('1080p30', hwaccel=hwaccel, h264=h264), '-vf')
    assert 'scale' not in vf


@pytest.mark.parametrize('hwaccel, encoder, vf_start', [
    ('vaapi', 'h264_vaapi', 'deinterlace_vaapi='),
    ('qsv', 'h264_qsv', 'vpp_qsv='),
    ('none', 'libx264', 'bwdif='),
])
def test_other_hwaccels(hwaccel, encoder, vf_start):
    h264 = 'software' if hwaccel == 'none' else 'hardware'
    argv = build(hwaccel=hwaccel, h264=h264)
    assert option(argv, '-c:v') == encoder
    assert option(argv, '-vf').startswith(vf_start)
    assert '-gpu' not in argv


def test_cpu_has_no_hwaccel():
    assert '-hwaccel' not in build(hwaccel='none', h264='software')


def test_probe():
    argv = build()
    assert option(argv, '-analyzeduration') == '500K'
    thorough = command(resolved(), '1080p60', 'h264', 19232, 0, URL,
                       thorough=True)
    assert option(thorough, '-analyzeduration') == '3M'
    assert option(thorough, '-probesize') == '8M'


def test_audio_track_index():
    argv = command(resolved(), '1080p60', 'h264', 53921, 2, URL)
    assert '0:p:53921:a:2' in argv


@pytest.mark.parametrize('bitrate, expected', [
    ('8M', '10000k'),
    ('800k', '1000k'),
    ('2.5M', '3125k'),
    ('4000000', '5000k'),
])
def test_maxrate(bitrate, expected):
    assert _maxrate(bitrate) == expected


# Codecs


@pytest.mark.parametrize('hwaccel, encoder', [
    ('nvidia', 'av1_nvenc'),
    ('vaapi', 'av1_vaapi'),
    ('qsv', 'av1_qsv'),
])
def test_av1_on_the_gpu(hwaccel, encoder):
    argv = build('720p30', 'av1', hwaccel=hwaccel, av1='hardware')
    assert option(argv, '-c:v') == encoder
    assert option(argv, '-b:v') == '2M'
    assert option(argv, '-bf') == '0'
    assert '-profile:v' not in argv
    assert 'hwdownload' not in option(argv, '-vf')
    # ffmpeg's AV1 RTP packetizer is experimental.
    assert option(argv, '-strict') == 'experimental'
    assert argv.index('-strict') < argv.index('-f', argv.index('-c:a'))


def test_av1_on_the_cpu_after_the_gpu():
    argv = build('1080p60', 'av1', av1='software')
    # Decoded and deinterlaced on the GPU, then downloaded.
    assert option(argv, '-hwaccel') == 'cuda'
    assert option(argv, '-vf') == (
        'hwupload,yadif_cuda=mode=send_field:parity=auto:deint=interlaced'
        ',hwdownload,format=nv12'
    )
    assert option(argv, '-c:v') == 'libsvtav1'
    assert option(argv, '-svtav1-params') == 'pred-struct=1:rc=2'
    assert option(argv, '-b:v') == '5.5M'
    assert option(argv, '-g') == '30'
    assert option(argv, '-fpsmax') == '60000/1001'
    assert '-gpu' not in argv
    assert '-maxrate' not in argv


def test_av1_on_the_cpu_only():
    argv = build('480p30', 'av1', hwaccel='none', av1='software',
                 h264='software')
    assert '-hwaccel' not in argv
    assert 'hwdownload' not in option(argv, '-vf')
    assert option(argv, '-vf').startswith('bwdif=')
    assert option(argv, '-c:v') == 'libsvtav1'


def test_h264_on_the_cpu_after_the_gpu():
    argv = build(h264='software')
    assert option(argv, '-vf').endswith(',hwdownload,format=nv12')
    assert option(argv, '-c:v') == 'libx264'
    assert option(argv, '-profile:v') == 'high'
    assert '-strict' not in argv


def test_h264_profile():
    argv = build(codecs={'h264': {'profile': 'main'}})
    assert option(argv, '-profile:v') == 'main'


def test_offered_is_best_first():
    assert offered(resolved(av1='software')) == ['av1', 'h264']
    assert offered(resolved(av1='off')) == ['h264']
    assert offered(resolved(av1='hardware', h264='off')) == ['av1']
