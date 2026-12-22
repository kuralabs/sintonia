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
Start-up checks. Each failure says what is wrong and how to fix it, rather
than letting the first viewer find out.
"""

import logging
import re
import shutil
import subprocess

from . import frontend as dvb
from . import standards
from .transcode import (
    CODECS,
    FALLBACK,
    HARDWARE_ENCODERS,
    SOFTWARE_ENCODERS,
    offered,
)

log = logging.getLogger(__name__)

# The oldest ffmpeg Sintonía is tested with; standards may need newer.
MIN_FFMPEG = (8, 0)

NVIDIA_HINT = (
    'Run the container with --gpus all and '
    '-e NVIDIA_DRIVER_CAPABILITIES=video,compute,utility, and choose the '
    'GPU with transcode.gpu. Passing a single GPU other than GPU 0 '
    '(--gpus device=1) breaks NVENC.'
)


class CheckError(Exception):
    """
    A start-up check failed.
    """


def _run(argv, timeout=30):
    """
    Run a short command.

    :param list argv: Command and arguments.
    :param float timeout: Seconds before giving up.

    :return: Exit status and combined output.
    :rtype: tuple
    """
    try:
        result = subprocess.run(
            argv, capture_output=True, text=True, timeout=timeout,
        )
    except FileNotFoundError:
        return 127, f'{argv[0]}: not found'
    except subprocess.TimeoutExpired:
        return 124, f'{argv[0]}: timed out'
    return result.returncode, (result.stdout + result.stderr).strip()


def ffmpeg_version(output):
    """
    Parse the version out of ``ffmpeg -version``.

    :param str output: The command output.

    :return: ``(major, minor)``, or ``None`` if it cannot be parsed (for
     example a git build).
    :rtype: tuple or None
    """
    match = re.search(r'ffmpeg version n?(\d+)\.(\d+)', output)
    return (int(match[1]), int(match[2])) if match else None


def check_adapters(config, standard):
    """
    :param config: The whole configuration.
    :type config: objns.Namespace
    :param standard: The configured standard.
    :type standard: sintonia.standards.base.Standard

    :return: The adapters to use.
    :rtype: list

    :raises CheckError: If there are none, configured ones are missing, or
     one cannot receive the standard.
    """
    found = dvb.find_adapters()
    wanted = list(config.tuners.adapters) or found
    if not wanted:
        raise CheckError(
            'no DVB adapters found under /dev/dvb. Is the driver loaded? '
            'In Docker, pass --device /dev/dvb.'
        )
    missing = sorted(set(wanted) - set(found))
    if missing:
        raise CheckError(
            'configured adapters not found: '
            + ', '.join(f'/dev/dvb/adapter{n}' for n in missing)
        )
    for adapter in wanted:
        check_delivery_systems(adapter, standard)
    return wanted


def check_delivery_systems(adapter, standard):
    """
    :param int adapter: Adapter number.
    :param standard: The configured standard.
    :type standard: sintonia.standards.base.Standard

    :raises CheckError: If the adapter cannot receive the standard. An
     adapter whose capabilities cannot be read passes: tuning will tell.
    """
    frontend = dvb.Frontend(adapter)
    try:
        # Read-only works while the server is tuning it.
        frontend.open(readonly=True)
        supported = frontend.delivery_systems()
    except OSError:
        return
    finally:
        frontend.close()
    if supported and not supported & standard.delivery_systems:
        names = {v: k for k, v in dvb.SYSTEM_NAMES.items()}
        raise CheckError(
            f'tuner {adapter} cannot receive {standard.title}: it supports '
            + ', '.join(sorted(names.get(s, str(s)) for s in supported))
            + '. Leave it out with tuners.adapters.'
        )


def check_ffmpeg(transcode, standard):
    """
    :param transcode: The ``transcode`` configuration section.
    :type transcode: objns.Namespace
    :param standard: The configured standard.
    :type standard: sintonia.standards.base.Standard

    :raises CheckError: If ffmpeg is missing or too old.
    """
    binary = transcode.ffmpeg
    if shutil.which(binary) is None:
        raise CheckError(
            f'ffmpeg not found at {binary}. Install jellyfin-ffmpeg8 or set '
            'transcode.ffmpeg.'
        )
    status, output = _run([binary, '-hide_banner', '-version'])
    version = ffmpeg_version(output)
    if status != 0:
        raise CheckError(f'{binary} -version failed: {output}')
    minimum, reason = MIN_FFMPEG, ''
    if standard.min_ffmpeg is not None and standard.min_ffmpeg > minimum:
        minimum = standard.min_ffmpeg
        reason = f' {standard.min_ffmpeg_reason}' \
            if standard.min_ffmpeg_reason else ''
    if version is not None and version < minimum:
        raise CheckError(
            f'{binary} is version {version[0]}.{version[1]}; '
            f'{minimum[0]}.{minimum[1]} or newer is needed{reason}.'
        )



# Encoding is the CPU's when no GPU works: GPU APIs tried by
# hwaccel = 'auto', in order.
HWACCEL_ORDER = ('nvidia', 'vaapi', 'qsv')

# Two frames of a 1080p test picture: enough to open a device or an
# encoder.
TEST_SOURCE = ['-f', 'lavfi', '-i', 'testsrc2=s=1920x1080:r=60',
               '-frames:v', '2']


def _device(transcode, hwaccel):
    """
    :return: Options that open the GPU of ``hwaccel``, and the filter that
     uploads frames to it.
    :rtype: tuple
    """
    if hwaccel == 'nvidia':
        return (['-init_hw_device', f'cuda=hw:{transcode.gpu}',
                 '-filter_hw_device', 'hw'], 'format=nv12,hwupload')
    if hwaccel == 'vaapi':
        return (['-init_hw_device', f'vaapi=hw:{transcode.vaapi_device}',
                 '-filter_hw_device', 'hw'], 'format=nv12,hwupload')
    return (['-init_hw_device', f'qsv=hw:{transcode.vaapi_device}',
             '-filter_hw_device', 'hw'],
            'format=nv12,hwupload=extra_hw_frames=16')


def _hint(transcode, hwaccel):
    if hwaccel == 'nvidia':
        return NVIDIA_HINT
    return f'Pass --device {transcode.vaapi_device} to the container.'


def _reason(output):
    """
    :return: The first line of ffmpeg's output, usually the cause (the
     lines after it report its consequences), without the
     ``[component @ 0x...]`` prefixes.
    :rtype: str
    """
    for line in output.strip().splitlines():
        line = re.sub(r'^(\[[^]]*\] *)+', '', line).strip()
        if line:
            return line
    return 'no output'


def _test(transcode, options):
    """
    Run ffmpeg on the test picture.

    :return: Exit status and output.
    :rtype: tuple
    """
    return _run([transcode.ffmpeg, '-hide_banner', '-v', 'error',
                 *options, '-f', 'null', '-'])


def test_device(transcode, hwaccel):
    """
    Open the GPU of ``hwaccel``, and move frames to it and back.

    :return: Exit status and output.
    :rtype: tuple
    """
    device, upload = _device(transcode, hwaccel)
    return _test(transcode, [*device, *TEST_SOURCE,
                             '-vf', f'{upload},hwdownload,format=nv12'])


def test_encoder(transcode, hwaccel, codec, encode):
    """
    Encode the test picture with a codec, on the GPU of ``hwaccel``
    (``encode = 'hardware'``) or on the CPU.

    :return: Exit status and output.
    :rtype: tuple
    """
    if encode == 'software':
        return _test(transcode, [*TEST_SOURCE,
                                 '-c:v', SOFTWARE_ENCODERS[codec]])
    device, upload = _device(transcode, hwaccel)
    gpu = ['-gpu', str(transcode.gpu)] if hwaccel == 'nvidia' else []
    return _test(transcode, [
        *device, *TEST_SOURCE, '-vf', upload,
        '-c:v', HARDWARE_ENCODERS[codec][hwaccel], *gpu,
    ])


def resolve(transcode):
    """
    Resolve ``hwaccel`` and the ``encode`` of every codec to what this
    machine can do, testing them with ffmpeg. Afterwards ``hwaccel`` is
    never ``'auto'``, and each ``encode`` is ``'hardware'``, ``'software'``
    or ``'off'``.

    :param transcode: The ``transcode`` configuration section; changed in
     place.
    :type transcode: objns.Namespace

    :raises CheckError: If a GPU or encoder that is asked for explicitly
     does not work, or no codec is left.
    """
    hwaccel = transcode.hwaccel
    if hwaccel == 'auto':
        failures = []
        for candidate in HWACCEL_ORDER:
            status, output = test_device(transcode, candidate)
            if status == 0:
                hwaccel = candidate
                break
            failures.append(f'{candidate}: {_reason(output)}')
        else:
            hwaccel = 'none'
            log.warning('no usable GPU (%s), transcoding on the CPU',
                        '; '.join(failures))
    elif hwaccel != 'none':
        status, output = test_device(transcode, hwaccel)
        if status != 0:
            raise CheckError(
                f'{hwaccel} is not usable: {_reason(output)}\n'
                f'{_hint(transcode, hwaccel)}'
            )
    transcode.hwaccel = hwaccel

    for codec in CODECS:
        settings = transcode.codecs[codec]
        encode = settings.encode
        if encode == 'off':
            continue
        name = f'transcode.codecs.{codec}.encode'
        if encode in ('auto', 'hardware'):
            if hwaccel == 'none':
                if encode == 'hardware':
                    raise CheckError(
                        f"{name} is 'hardware', but no GPU is usable"
                    )
                reason = 'no GPU'
            else:
                status, output = test_encoder(
                    transcode, hwaccel, codec, 'hardware',
                )
                if status == 0:
                    settings.encode = 'hardware'
                    continue
                reason = f'{hwaccel}: {_reason(output)}'
                if encode == 'hardware':
                    raise CheckError(
                        f'{hwaccel} cannot encode {codec}: {_reason(output)}'
                        f'\n{_hint(transcode, hwaccel)}'
                    )
            if codec != FALLBACK:
                # Only the fallback runs on the CPU on its own.
                settings.encode = 'off'
                log.info('%s is not offered: the GPU cannot encode it (%s)',
                         codec, reason)
                continue
            if hwaccel != 'none':
                log.warning('%s is encoded on the CPU: the GPU cannot (%s)',
                            codec, reason)

        status, output = test_encoder(transcode, hwaccel, codec, 'software')
        if status != 0:
            raise CheckError(
                f'{codec} encoding on the CPU does not work: '
                f'{_reason(output)}\nThis ffmpeg build may lack '
                f'{SOFTWARE_ENCODERS[codec]}.'
            )
        settings.encode = 'software'

    if not offered(transcode):
        raise CheckError(
            'no codec is offered: every one is off, or cannot be encoded '
            'here. Enable transcode.codecs.h264, the fallback.'
        )
    fallback = transcode.codecs[FALLBACK]
    if fallback.encode == 'off':
        log.warning('%s, the fallback, is off: browsers that decode no '
                    'other codec cannot play', FALLBACK)
    elif fallback.decode == 'hardware':
        log.warning("%s, the fallback, has decode = 'hardware': browsers "
                    'that decode no codec in hardware cannot play', FALLBACK)


def summary(transcode):
    """
    :param transcode: The ``transcode`` configuration section, resolved.
    :type transcode: objns.Namespace

    :return: How each offered codec is encoded, such as
     ``'av1 on the CPU, h264 on nvidia'``.
    :rtype: str
    """
    where = {'hardware': transcode.hwaccel, 'software': 'the CPU'}
    return ', '.join(
        f'{codec} on {where[transcode.codecs[codec].encode]}'
        for codec in offered(transcode)
    )


def nvenc_sessions():
    """
    :return: The NVENC sessions open now on each NVIDIA GPU, by index, or
     ``None`` when ``nvidia-smi`` is not available. Other programs on the
     host count toward the driver's limit too.
    :rtype: dict
    """
    status, output = _run([
        'nvidia-smi', '--query-gpu=index,encoder.stats.sessionCount',
        '--format=csv,noheader,nounits',
    ], timeout=10)
    if status != 0:
        return None
    sessions = {}
    for line in output.splitlines():
        index, _, count = line.partition(',')
        if index.strip().isdigit() and count.strip().isdigit():
            sessions[int(index)] = int(count)
    return sessions


def check_mediamtx(mediamtx):
    """
    :param mediamtx: The ``mediamtx`` configuration section.
    :type mediamtx: objns.Namespace

    :raises CheckError: If the binary is missing.
    """
    if shutil.which(mediamtx.binary) is None:
        raise CheckError(
            f'mediamtx not found ({mediamtx.binary}). Set mediamtx.binary.'
        )


def preflight(config):
    """
    Run every start-up check.

    :param config: The whole configuration.
    :type config: objns.Namespace

    :return: The adapters to use.
    :rtype: list

    :raises CheckError: On the first failing check.
    """
    standard = standards.load(config)
    adapters = check_adapters(config, standard)
    check_ffmpeg(config.transcode, standard)
    resolve(config.transcode)
    check_mediamtx(config.mediamtx)
    standard.check(config)
    return adapters
