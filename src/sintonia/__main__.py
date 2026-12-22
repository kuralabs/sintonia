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
Command line: ``sintonia serve``, ``check``, ``health``, ``scan``,
``import`` and ``standards``.
"""

import argparse
import logging
import os
import shlex
import sys
import time
import tomllib
from pathlib import Path

from objns import Namespace

from . import __version__, standards
from .checks import CheckError, nvenc_sessions, preflight, summary
from .config import ConfigError, load, options
from .scan import import_channels, parse, to_toml

DEFAULT_CONFIG = os.environ.get('SINTONIA_CONFIG', '/config/config.toml')

log = logging.getLogger('sintonia')


def _setup_logging(verbose):
    """
    :param bool verbose: Log debug messages.
    """
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format='%(asctime)s %(levelname)s %(name)s: %(message)s',
    )
    # One line per MediaMTX API poll is noise.
    logging.getLogger('httpx2').setLevel(logging.WARNING)


def _load_checked(path):
    """
    Load the configuration and run the start-up checks.

    :param str path: Configuration file.

    :return: The configuration and the adapters to use.
    :rtype: tuple

    :raises SystemExit: With a message if anything is wrong.
    """
    try:
        config = load(path)
        adapters = preflight(config)
    except (ConfigError, CheckError) as e:
        log.error('%s', e)
        raise SystemExit(1) from e
    return config, adapters


def serve(args):
    import uvicorn

    from .app import create_app

    config, adapters = _load_checked(args.config)
    log.info(
        'sintonia %s: %d channels, tuners %s, %s',
        __version__, len(config.channels),
        ', '.join(map(str, adapters)), summary(config.transcode),
    )
    uvicorn.run(
        create_app(config, adapters),
        host=config.server.host,
        port=config.server.port,
        log_config=None,
        access_log=args.verbose,
    )


def check(args):
    config, adapters = _load_checked(args.config)
    print(
        f'ok: {len(config.channels)} channels, tuners '
        f'{", ".join(map(str, adapters))}, '
        f'{summary(config.transcode)}'
    )
    if config.transcode.hwaccel == 'nvidia':
        sessions = nvenc_sessions()
        if sessions is not None:
            # Other programs' sessions count toward the driver's limit.
            print('NVENC sessions open now: ' + ', '.join(
                f'GPU {gpu}: {count}' for gpu, count in sessions.items()
            ))


def health(args):
    import urllib.request

    try:
        port = load(args.config).server.port
        url = f'http://127.0.0.1:{port}/healthz'
        with urllib.request.urlopen(url, timeout=5) as response:
            ok = response.status == 200
    except (ConfigError, OSError):
        ok = False
    raise SystemExit(0 if ok else 1)


def _value(text):
    """
    :param str text: A ``--set`` value: TOML (``true``, ``8``,
     ``'text'``), or else a bare string.

    :return: The value.
    """
    try:
        return tomllib.loads(f'value = {text}')['value']
    except tomllib.TOMLDecodeError:
        return text


def _standard(args):
    """
    The standard to scan or import with, from ``--standard``, ``--set``
    and ``--oneseg``.

    :return: The standard, with its options.
    :rtype: sintonia.standards.base.Standard

    :raises SystemExit: With a message if the standard or an option is
     unknown or invalid.
    """
    try:
        cls = standards.get(args.standard)
    except KeyError as e:
        log.error('%s', e.args[0])
        raise SystemExit(2) from e
    document = {}
    for setting in args.set:
        key, sep, value = setting.partition('=')
        if not sep or not key.strip():
            log.error('--set wants KEY=VALUE, not %r', setting)
            raise SystemExit(2)
        document[key.strip()] = _value(value.strip())
    if args.oneseg:
        document['oneseg'] = True
    try:
        return cls(Namespace(options(cls, document, '--set')))
    except ConfigError as e:
        log.error('%s', e)
        raise SystemExit(2) from e


def _option(value):
    """
    :return: A ``--set`` value for ``value``.
    :rtype: str
    """
    if isinstance(value, bool):
        return 'true' if value else 'false'
    return str(value)


def _command(name, standard, *arguments):
    """
    The command that reproduces a channel list, for its header: the
    standard and its options that are not at their defaults.

    :param str name: ``'scan'`` or ``'import'``.
    :param standard: The standard used.
    :type standard: sintonia.standards.base.Standard
    :param arguments: More arguments, such as ``--channels``.

    :return: A shell command line.
    :rtype: str
    """
    argv = ['sintonia', name, '--standard', standard.name]
    defaults = options(type(standard), {})
    for key, default in defaults.items():
        value = standard.options[key]
        if value != default:
            argv += ['--set', f'{key}={_option(value)}']
    return shlex.join([*argv, *arguments])


def scan(args):
    from . import scanner
    from .frontend import find_adapters

    standard = _standard(args)
    spec = args.channels or standard.default_plan
    try:
        multiplexes = standard.plan(spec)
    except ValueError as e:
        log.error('%s', e)
        raise SystemExit(2) from e
    if args.adapters:
        adapters = [int(a) for a in args.adapters.split(',')]
    else:
        adapters = find_adapters()
    if not adapters:
        log.error('no DVB adapters found in /dev/dvb')
        raise SystemExit(1)

    def progress(reception):
        names = reception.tables.names() if reception.tables else []
        if not reception.locked:
            log.debug('%s: no signal', reception.multiplex)
        elif not names:
            log.info('%s: locked, but no service list (signal too weak)',
                     scanner.describe(reception))
        else:
            log.info('%s: %s', scanner.describe(reception), ', '.join(names))

    log.info('scanning %d %s multiplexes on tuners %s', len(multiplexes),
             standard.title, ', '.join(map(str, adapters)))
    started = time.monotonic()
    try:
        receptions = scanner.scan(
            adapters, standard, multiplexes,
            lock_timeout=args.lock_timeout,
            tables_timeout=args.tables_timeout, progress=progress,
        )
    except scanner.ScanError as e:
        log.error('%s', e)
        raise SystemExit(1) from e
    found = scanner.to_channels(standard, receptions)
    log.info('found %d channels in %.0f s', len(found),
             time.monotonic() - started)
    if not found:
        raise SystemExit(1)
    header = (
        f'Generated on {time.strftime("%Y-%m-%d")} with:',
        f'  {_command("scan", standard, "--channels", spec)}',
        '',
        'Numbers follow the TV convention: the major number is announced',
        'by the broadcaster. The list order is the Up/Down order. Channels',
        'marked weak may stutter or fail to start.',
    )
    sys.stdout.write(to_toml(found, header=header, standard=standard))


def import_(args):
    standard = _standard(args)
    text = Path(args.file).read_text()
    try:
        channels = import_channels(standard, parse(text))
    except NotImplementedError as e:
        log.error('%s files cannot be imported yet', standard.title)
        raise SystemExit(1) from e
    if not channels:
        log.error('no %s services found in %s', standard.title, args.file)
        raise SystemExit(1)
    header = (
        'Generated with:',
        f'  {_command("import", standard, args.file)}',
        '',
        'Review the channel numbers: they are guessed from the service',
        'names.',
    )
    sys.stdout.write(to_toml(channels, header=header, standard=standard))


def list_standards(args):
    for name, cls in standards.available().items():
        default = ' (default)' if name == standards.DEFAULT else ''
        print(f'{name}: {cls.title}{default}')
        for option, rule in cls.schema.items():
            print(f'    {option} = {rule.get("default")!r}')


def _standard_arguments(parser):
    """
    Add ``--standard``, ``--set`` and ``--oneseg``.

    :param argparse.ArgumentParser parser: A command's parser.
    """
    parser.add_argument(
        '--standard', default=standards.DEFAULT, metavar='NAME',
        help='broadcast standard (default: %(default)s; see "sintonia '
        'standards")',
    )
    parser.add_argument(
        '--set', action='append', default=[], metavar='KEY=VALUE',
        help='an option of the standard, as in [standards.NAME]; '
        'repeatable',
    )
    parser.add_argument(
        '--oneseg', action='store_true',
        help='ISDB-T: include one-seg (mobile, low resolution) services; '
        'the same as --set oneseg=true',
    )


def main(argv=None):
    """
    Entry point.

    :param list argv: Arguments, without the program name.
    """
    parser = argparse.ArgumentParser(
        prog='sintonia',
        description='Simple web app for live over-the-air TV.',
    )
    parser.add_argument(
        '--version', action='version', version=f'%(prog)s {__version__}',
    )
    parser.add_argument('-v', '--verbose', action='store_true')
    commands = parser.add_subparsers(dest='command', required=True)

    for name, function, text in (
        ('serve', serve, 'run the server'),
        ('check', check, 'validate the configuration and the hardware'),
        ('health', health, 'exit 0 if the local server is healthy'),
    ):
        sub = commands.add_parser(name, help=text)
        sub.add_argument(
            '-c', '--config', default=DEFAULT_CONFIG,
            help=f'configuration file (default: {DEFAULT_CONFIG})',
        )
        sub.set_defaults(function=function)

    sub = commands.add_parser(
        'scan', help='scan for channels with the tuners, print [[channels]]',
        description='Scan for channels and print [[channels]] tables. '
        'Progress is logged to stderr; redirect stdout to a file. The '
        'tuners must be free: stop the server first.',
    )
    _standard_arguments(sub)
    sub.add_argument(
        '--channels',
        help='what to scan, in the standard\'s terms; for ISDB-T, RF '
        'channels such as 14-51 or 18,22,38 (default: all)',
    )
    sub.add_argument(
        '--adapters',
        help='comma separated adapter numbers (default: all)',
    )
    sub.add_argument(
        '--lock-timeout', type=float, default=5.0, metavar='SECONDS',
        help='time to wait for a signal lock (default: %(default)s)',
    )
    sub.add_argument(
        '--tables-timeout', type=float, default=12.0, metavar='SECONDS',
        help='time to wait for the service tables (default: %(default)s)',
    )
    sub.set_defaults(function=scan)

    sub = commands.add_parser(
        'import', help='convert a dvbv5-scan channel file to [[channels]]',
    )
    sub.add_argument('file', help='dvbv5-scan output file')
    _standard_arguments(sub)
    sub.set_defaults(function=import_)

    sub = commands.add_parser(
        'standards', help='list the installed broadcast standards',
    )
    sub.set_defaults(function=list_standards)

    args = parser.parse_args(argv)
    _setup_logging(args.verbose)
    args.function(args)


if __name__ == '__main__':
    main()
