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
Tuners, streams and the policy that ties them together.

A tuner carries one multiplex at a time and fans its transport stream out
to one ffmpeg per watched channel of that multiplex. A stream is one
channel being transcoded and published to MediaMTX. Streams nobody watches
are stopped after a while; the channels next to a watched one are kept live
("pre-warmed") on spare tuners so that Up/Down is quick.
"""

import asyncio
import json
import logging
import re
import time

from . import frontend as dvb
from . import standards
from .transcode import command, offered

log = logging.getLogger(__name__)

# Drop data for an ffmpeg that is this far behind instead of buffering
# without limit (about 6 s of a 14 Mbit/s multiplex).
FEED_LIMIT = 10 * 1024 * 1024
# How long to wait for a new stream to reach MediaMTX.
READY_TIMEOUT = 15
STATUS_INTERVAL = 1.0
# A stream whose ffmpeg dies this soon after starting is not restarted.
CRASH_WINDOW = 5.0
# Seconds before a channel that failed to start is pre-warmed again.
PREWARM_BACKOFF = 60.0
# A just-requested channel anchors pre-warming before its viewer connects.
ANCHOR_GRACE = 10.0
# After a lock the demodulator delivers corrupt (TEI-flagged) packets for
# 1-4 s depending on the signal. ffmpeg only gets the stream once it has
# been clean this long, or this long after the lock at most.
SETTLE_CLEAN = 0.3
SETTLE_MAX = 6.0
# Consecutive status reads without lock before a tuner reports 'nolock'.
NOLOCK_READS = 3


class StreamError(Exception):
    """
    A channel could not be started.

    :param str message: Human-readable reason, shown in the UI.
    :param int status: HTTP status code for the API.
    """

    def __init__(self, message, status=503):
        super().__init__(message)
        self.status = status


def path_name(number, profile, codec):
    """
    MediaMTX path for a channel at a quality profile and codec.

    :param str number: Channel number, such as ``'6.1'``.
    :param str profile: Quality profile, such as ``'1080p60'``.
    :param str codec: Video codec, such as ``'av1'``.

    :return: A URL-safe path name, such as ``'ch-6-1-1080p60-av1'``.
    :rtype: str
    """
    slug = re.sub(r'[^a-z0-9]+', '-', number.lower()).strip('-')
    return f'ch-{slug}-{profile}-{codec}'


def choose_tuner(tuners, multiplex, requested='auto'):
    """
    Pick the tuner for a channel.

    In order of preference: the requested tuner; a tuner already on the
    multiplex; an idle tuner; a tuner only carrying pre-warmed streams; the
    tuner whose streams were viewed least recently.

    :param list tuners: ``Tuner`` objects.
    :param multiplex: Multiplex of the channel.
    :type multiplex: sintonia.standards.base.Multiplex
    :param requested: ``'auto'`` or an adapter number.

    :return: The tuner and whether it has to be retuned.
    :rtype: tuple

    :raises StreamError: If the requested tuner does not exist.
    """
    if requested != 'auto':
        for tuner in tuners:
            if tuner.adapter == requested:
                return tuner, tuner.multiplex != multiplex
        raise StreamError(f'there is no tuner {requested}', 404)

    for tuner in tuners:
        if tuner.multiplex == multiplex and tuner.state in (
            'tuning', 'locked',
        ):
            return tuner, False
    for tuner in tuners:
        if not tuner.streams and tuner.state == 'idle':
            return tuner, True
    for tuner in tuners:
        if not tuner.streams:
            return tuner, True
    for tuner in tuners:
        if all(stream.prewarm for stream in tuner.streams):
            return tuner, True
    return min(tuners, key=lambda t: t.last_viewed()), True


def neighbours(channels, number):
    """
    The channels before and after a channel, wrapping around.

    :param list channels: Channels in list order.
    :param str number: Channel number.

    :return: Channel numbers (empty for a single channel).
    :rtype: list
    """
    numbers = [channel.number for channel in channels]
    if len(numbers) < 2 or number not in numbers:
        return []
    index = numbers.index(number)
    around = {
        numbers[(index - 1) % len(numbers)],
        numbers[(index + 1) % len(numbers)],
    }
    around.discard(number)
    return sorted(around, key=numbers.index)


# Packet flag bytes without the transport error indicator, deleted by
# bytes.translate() to count the corrupt packets that remain.
_NO_TEI = bytes(range(0x80))
NO_STATS = {'signal_dbm': None, 'cnr_db': None, 'errors': None}


def corrupt_packets(data):
    """
    :param bytes data: Packet-aligned transport stream data.

    :return: How many packets carry the transport error indicator.
    :rtype: int
    """
    # Byte 1 of each packet carries the transport error indicator.
    return len(data[1::dvb.TS_PACKET].translate(None, _NO_TEI))


class Tuner:
    """
    One DVB adapter: a frontend and the transport stream it delivers.

    :param int adapter: Adapter number.
    :param standard: The standard to tune with.
    :type standard: sintonia.standards.base.Standard
    """

    def __init__(self, adapter, standard):
        self.adapter = adapter
        self.standard = standard
        self.multiplex = None
        self.state = 'idle'
        self.stats = dict(NO_STATS)
        self.streams = set()
        self.settled = False
        self._locked_at = 0.0
        self._clean_since = None
        self._nolock_reads = 0
        self._packets = 0
        self._errors = 0
        self._generation = 0
        self._frontend = dvb.Frontend(adapter)
        self._ts = None

    def last_viewed(self):
        """
        :return: Most recent time any of its streams had a viewer.
        :rtype: float
        """
        return max((s.last_viewed for s in self.streams), default=0.0)

    async def tune(self, multiplex, timeout):
        """
        Tune to a multiplex and start reading its transport stream.

        :param multiplex: What to tune to.
        :type multiplex: sintonia.standards.base.Multiplex
        :param float timeout: Seconds to wait for the lock.

        :raises StreamError: If the frontend does not lock in time.
        """
        self._generation += 1
        generation = self._generation
        self._stop_reading()
        self.reserve(multiplex)
        try:
            self._frontend.open()
            self.standard.tune(self._frontend, multiplex)
        except OSError as e:
            self.state = 'error'
            raise StreamError(f'tuner {self.adapter}: {e.strerror}') from e

        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while True:
            status = await asyncio.to_thread(self._frontend.status)
            if generation != self._generation:
                raise StreamError(
                    f'tuner {self.adapter} was retuned meanwhile', 409,
                )
            if status & dvb.FE_HAS_LOCK:
                break
            if loop.time() > deadline:
                self.state = 'nolock'
                raise StreamError(
                    f'no signal on {multiplex} (tuner {self.adapter})'
                )
            await asyncio.sleep(0.02)

        self.state = 'locked'
        self.settled = False
        self._locked_at = loop.time()
        self._clean_since = None
        self._nolock_reads = 0
        self._packets = 0
        self._errors = 0
        self._ts = dvb.TransportStream(self.adapter)
        self._ts.open()
        loop.add_reader(self._ts.fileno(), self._fan_out)
        log.info('tuner %d locked on %s', self.adapter, multiplex)

    def reserve(self, multiplex):
        """
        Mark the tuner as being tuned to a multiplex, before the tuning
        starts, so that concurrent decisions see it as taken.

        :param multiplex: What it will be tuned to.
        :type multiplex: sintonia.standards.base.Multiplex
        """
        self.multiplex = multiplex
        self.state = 'tuning'
        self.stats = dict(NO_STATS)

    def _fan_out(self):
        """
        Read what the DVR device has and feed it to every stream.
        """
        try:
            data = self._ts.read()
        except OSError as e:
            log.warning('tuner %d read error: %s', self.adapter, e)
            return
        if not data:
            return
        if not self.settled and not self._settle(data):
            return
        self._packets += len(data) // dvb.TS_PACKET
        self._errors += corrupt_packets(data)
        for stream in self.streams:
            stream.feed(data)

    def _settle(self, data):
        """
        Track whether the demodulator has settled after a lock.

        :param bytes data: Packet-aligned transport stream data.

        :return: Whether data may now be passed on.
        :rtype: bool
        """
        now = asyncio.get_running_loop().time()
        if corrupt_packets(data):
            self._clean_since = None
        elif self._clean_since is None:
            self._clean_since = now
        clean = (self._clean_since is not None
                 and now - self._clean_since >= SETTLE_CLEAN)
        if clean or now - self._locked_at >= SETTLE_MAX:
            self.settled = True
            log.info('tuner %d settled %.1fs after lock%s', self.adapter,
                     now - self._locked_at, '' if clean else ' (timeout)')
        return self.settled

    def take_errors(self):
        """
        The share of corrupt packets since the previous call, once the
        demodulator has settled. A tuner that delivered nothing at all
        meanwhile counts as fully corrupt: the stream stalled.

        :return: 0 to 1, or ``None`` before the tuner settled.
        :rtype: float or None
        """
        if not self.settled:
            return None
        packets, errors = self._packets, self._errors
        self._packets = self._errors = 0
        return round(errors / packets, 4) if packets else 1.0

    async def refresh(self):
        """
        Update lock state and signal statistics.
        """
        if self.state not in ('locked', 'nolock'):
            return
        try:
            status = await asyncio.to_thread(self._frontend.status)
            stats = await asyncio.to_thread(self._frontend.stats)
        except OSError as e:
            log.warning('tuner %d status: %s', self.adapter, e)
            return
        self.stats = {**stats, 'errors': self.take_errors()}
        if status & dvb.FE_HAS_LOCK:
            self._nolock_reads = 0
            self.state = 'locked'
        else:
            # Ignore momentary losses, e.g. while the demodulator settles.
            self._nolock_reads += 1
            if self._nolock_reads >= NOLOCK_READS:
                self.state = 'nolock'

    def _stop_reading(self):
        if self._ts is not None:
            asyncio.get_running_loop().remove_reader(self._ts.fileno())
            self._ts.close()
            self._ts = None

    def release(self):
        """
        Stop reading and close the frontend.
        """
        self._stop_reading()
        self._frontend.close()
        self.multiplex = None
        self.state = 'idle'
        self.stats = dict(NO_STATS)

    def snapshot(self):
        """
        :return: JSON-serialisable state for the UI.
        :rtype: dict
        """
        mux = self.multiplex
        return {
            'adapter': self.adapter,
            'state': self.state,
            'frequency': mux.frequency if mux else None,
            'multiplex': mux.label if mux else None,
            'signal_dbm': self.stats['signal_dbm'],
            'cnr_db': self.stats['cnr_db'],
            'errors': self.stats['errors'],
            'channels': sorted({s.channel.number for s in self.streams}),
        }


class Stream:
    """
    One channel transcoded by ffmpeg at one quality profile and codec, and
    published to MediaMTX.

    :param channel: The channel configuration.
    :type channel: objns.Namespace
    :param str profile: Quality profile.
    :param str codec: Video codec.
    :param Tuner tuner: The tuner carrying its multiplex.
    :param bool prewarm: Started ahead of a viewer.
    :param bool thorough: Probe the input longer before starting.
    """

    def __init__(self, channel, profile, codec, tuner, prewarm=False,
                 thorough=False):
        self.channel = channel
        self.profile = profile
        self.codec = codec
        #: Encoded on the CPU (known once started).
        self.cpu = False
        #: Key of the stream in ``Manager.streams``.
        self.key = (channel.number, profile, codec)
        self.tuner = tuner
        self.prewarm = prewarm
        self.thorough = thorough
        # A viewer's request is waiting on this stream; the monitor leaves
        # its failures to that request.
        self.pending = False
        self.path = path_name(channel.number, profile, codec)
        self.state = 'starting'
        self.viewers = 0
        now = time.monotonic()
        self.started = now
        self.last_viewed = now
        self.dropped = 0
        self.last_error = None
        self._process = None
        self._stderr = None

    async def start(self, transcode, url):
        """
        Start ffmpeg and attach to the tuner.

        :param transcode: The ``transcode`` configuration section.
        :type transcode: objns.Namespace
        :param str url: RTSP URL to publish to.

        :raises StreamError: If ffmpeg cannot be started.
        """
        argv = command(
            transcode, self.profile, self.codec, self.channel.service_id,
            self.channel.audio, url, thorough=self.thorough,
        )
        self.cpu = transcode.codecs[self.codec].encode == 'software'
        try:
            self._process = await asyncio.create_subprocess_exec(
                *argv,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.PIPE,
            )
        except OSError as e:
            raise StreamError(f'cannot run {argv[0]}: {e.strerror}') from e
        self._stderr = asyncio.create_task(self._log_stderr())
        self.started = time.monotonic()
        self.tuner.streams.add(self)

    async def _log_stderr(self):
        while line := await self._process.stderr.readline():
            self.last_error = line.decode(errors='replace').rstrip()
            log.warning('ffmpeg %s: %s', self, self.last_error)

    def __str__(self):
        return f'{self.channel.number} ({self.profile} {self.codec})'

    @property
    def alive(self):
        """
        :return: Whether ffmpeg is running.
        :rtype: bool
        """
        return self._process is not None and self._process.returncode is None

    def feed(self, data):
        """
        Pass transport stream data to ffmpeg, dropping it if ffmpeg is too
        far behind.

        :param bytes data: Transport stream bytes.
        """
        if not self.alive:
            return
        transport = self._process.stdin.transport
        if transport.is_closing():
            return
        if transport.get_write_buffer_size() > FEED_LIMIT:
            self.dropped += len(data)
            return
        self._process.stdin.write(data)

    async def stop(self):
        """
        Detach from the tuner and stop ffmpeg.
        """
        self.tuner.streams.discard(self)
        self.state = 'stopped'
        if self._process is None:
            return
        if self.alive:
            self._process.stdin.close()
            self._process.terminate()
            try:
                await asyncio.wait_for(self._process.wait(), 3)
            except TimeoutError:
                self._process.kill()
                await self._process.wait()
        if self._stderr is not None:
            await self._stderr

    def snapshot(self):
        """
        :return: JSON-serialisable state for the UI.
        :rtype: dict
        """
        return {
            'number': self.channel.number,
            'profile': self.profile,
            'codec': self.codec,
            'cpu': self.cpu,
            'path': self.path,
            'tuner': self.tuner.adapter,
            'state': self.state,
            'prewarm': self.prewarm,
            'viewers': self.viewers,
        }


class Manager:
    """
    Owns the tuners and streams, and keeps them matched to what viewers
    are watching.

    :param config: The whole configuration.
    :type config: objns.Namespace
    :param mediamtx: The running MediaMTX.
    :type mediamtx: sintonia.mediamtx.MediaMTX
    :param list adapters: Adapter numbers to use.
    """

    def __init__(self, config, mediamtx, adapters):
        self.config = config
        self.mediamtx = mediamtx
        self.standard = standards.load(config)
        self.channels = {c.number: c for c in config.channels}
        self.multiplexes = {
            c.number: self.standard.multiplex(c) for c in config.channels
        }
        self.tuners = [Tuner(adapter, self.standard) for adapter in adapters]
        self.streams = {}
        self._lock = asyncio.Lock()
        self._backoff = {}
        self._listeners = set()
        self._last_state = None
        self._monitor = None

    # Events ---------------------------------------------------------------

    def subscribe(self):
        """
        :return: A queue that receives ``(event, data)`` tuples.
        :rtype: asyncio.Queue
        """
        queue = asyncio.Queue(maxsize=100)
        self._listeners.add(queue)
        return queue

    def unsubscribe(self, queue):
        """
        :param asyncio.Queue queue: A queue from ``subscribe()``.
        """
        self._listeners.discard(queue)

    def _emit(self, event, data):
        for queue in list(self._listeners):
            try:
                queue.put_nowait((event, data))
            except asyncio.QueueFull:
                # A stuck client: drop it rather than block everyone.
                self._listeners.discard(queue)

    def snapshot(self):
        """
        :return: JSON-serialisable state of tuners and streams.
        :rtype: dict
        """
        return {
            'tuners': [tuner.snapshot() for tuner in self.tuners],
            'streams': [
                stream.snapshot() for stream in self.streams.values()
            ],
        }

    def _publish_state(self, force=False):
        state = self.snapshot()
        encoded = json.dumps(state, sort_keys=True)
        if force or encoded != self._last_state:
            self._last_state = encoded
            self._emit('state', state)

    # Lifecycle ------------------------------------------------------------

    async def start(self):
        """
        Start the background monitor.
        """
        self._monitor = asyncio.create_task(self._run_monitor())

    async def stop(self):
        """
        Stop every stream and release every tuner.
        """
        if self._monitor is not None:
            self._monitor.cancel()
            try:
                await self._monitor
            except asyncio.CancelledError:
                pass
        async with self._lock:
            for stream in list(self.streams.values()):
                await stream.stop()
            self.streams.clear()
            for tuner in self.tuners:
                tuner.release()

    # Watching -------------------------------------------------------------

    async def watch(self, number, tuner='auto', profile=None, codec=None):
        """
        Make a channel available to a viewer.

        :param str number: Channel number.
        :param tuner: ``'auto'`` or an adapter number.
        :param str profile: Quality profile; ``None`` for the desktop
         default.
        :param str codec: Video codec; ``None`` for the fallback codec, or
         the last one offered.

        :return: The MediaMTX path of the channel.
        :rtype: str

        :raises StreamError: If the channel cannot be started.
        """
        if number not in self.channels:
            raise StreamError(f'unknown channel {number}', 404)
        transcode = self.config.transcode
        profile = profile or transcode.defaults.desktop
        if profile not in transcode.profiles:
            raise StreamError(f'profile {profile} is not offered', 400)
        codecs = offered(transcode)
        codec = codec or codecs[-1]
        if codec not in codecs:
            raise StreamError(f'codec {codec} is not offered', 400)
        key = (number, profile, codec)
        # A fast probe first; if ffmpeg gives up (weak signal, corrupt
        # packets right after tuning), once more with a longer probe.
        for thorough in (False, True):
            async with self._lock:
                stream = await self._ensure(
                    key, tuner, prewarm=False, thorough=thorough,
                )
                stream.pending = True
            self._publish_state()
            try:
                await self._wait_live(stream)
                return stream.path
            except StreamError as e:
                log.warning('%s', e)
                async with self._lock:
                    if self.streams.get(key) is stream:
                        # Keep the tuner: the retry uses the same multiplex.
                        await self._stop_stream(stream, release=False)
                if stream.thorough or stream.alive:
                    break
                log.info('retrying %s with a longer probe', stream)
            finally:
                stream.pending = False
        async with self._lock:
            if not stream.tuner.streams:
                stream.tuner.release()
        self._publish_state()
        raise StreamError(
            f'Channel {number} could not be started. '
            'The signal may be too weak.'
        )

    async def _wait_live(self, stream):
        """
        Wait until MediaMTX has the stream, failing early if ffmpeg dies.

        :param Stream stream: A started stream.

        :raises StreamError: If ffmpeg exits or the stream is not ready in
         time.
        """
        deadline = asyncio.get_running_loop().time() + READY_TIMEOUT
        while asyncio.get_running_loop().time() < deadline:
            if await self.mediamtx.wait_ready(stream.path, 0.25):
                if stream.state == 'starting':
                    stream.state = 'live'
                    self._publish_state()
                return
            if not stream.alive:
                reason = stream.last_error or 'ffmpeg exited'
                raise StreamError(f'channel {stream} failed: {reason}')
        raise StreamError(f'channel {stream} did not start in time')

    async def _ensure(self, key, requested, prewarm, thorough=None):
        """
        Get a stream for a channel running, retuning a tuner if needed.
        Must be called with the lock held. Pre-warmed streams probe
        thoroughly unless told otherwise: nobody is waiting for them.
        """
        if thorough is None:
            thorough = prewarm
        number, profile, codec = key
        channel = self.channels[number]
        stream = self.streams.get(key)
        if stream is not None:
            wrong_tuner = (
                requested != 'auto' and stream.tuner.adapter != requested
            )
            if stream.alive and not wrong_tuner:
                if not prewarm:
                    stream.prewarm = False
                    stream.last_viewed = time.monotonic()
                return stream
            await self._stop_stream(stream)

        await self._make_room(prewarm)
        multiplex = self.multiplexes[number]
        tuner, retune = choose_tuner(self.tuners, multiplex, requested)
        if retune:
            for other in list(tuner.streams):
                if not other.prewarm:
                    self._emit('notice', {
                        'channel': other.channel.number,
                        'profile': other.profile,
                        'codec': other.codec,
                        'message': (
                            f'Tuner {tuner.adapter} was taken for channel '
                            f'{number}'
                        ),
                    })
                await self._stop_stream(other)
            try:
                await tuner.tune(multiplex, self.config.tuners.lock_timeout)
            except StreamError:
                if not tuner.streams:
                    tuner.release()
                raise

        stream = Stream(channel, profile, codec, tuner, prewarm=prewarm,
                        thorough=thorough)
        await stream.start(
            self.config.transcode, self.mediamtx.rtsp_url(stream.path),
        )
        self.streams[key] = stream
        log.info(
            'started %s%s on tuner %d', stream,
            ' (pre-warm)' if prewarm else '', tuner.adapter,
        )
        return stream

    async def _make_room(self, prewarm):
        """
        Keep the streams within ``transcode.max_streams`` before starting
        one: a viewer's stream stops a pre-warmed one if needed. Must be
        called with the lock held.

        :param bool prewarm: The stream to start is a pre-warm.

        :raises StreamError: If there is no room.
        """
        limit = self.config.transcode.max_streams
        if len(self.streams) < limit:
            return
        if not prewarm:
            # The pre-warmed stream started longest ago, and still unwatched.
            spare = sorted(
                (s for s in self.streams.values()
                 if s.prewarm and not s.viewers and not s.pending),
                key=lambda s: s.started,
            )
            if spare:
                log.info('stopping %s to make room (%d streams at most)',
                         spare[0], limit)
                await self._stop_stream(spare[0])
                return
        raise StreamError(
            f'Too many streams: {limit} are running, the most allowed '
            '(transcode.max_streams).', 503,
        )

    async def _stop_stream(self, stream, release=True):
        """
        Stop a stream, and release its tuner if nothing else uses it.
        Must be called with the lock held.

        :param Stream stream: The stream.
        :param bool release: Release the tuner when it becomes unused.
        """
        await stream.stop()
        if self.streams.get(stream.key) is stream:
            del self.streams[stream.key]
        if release and not stream.tuner.streams:
            stream.tuner.release()
        log.info('stopped %s', stream)

    # Monitor --------------------------------------------------------------

    async def _run_monitor(self):
        while True:
            try:
                await self._tick()
            except Exception:
                log.exception('monitor tick failed')
            await asyncio.sleep(STATUS_INTERVAL)

    async def _tick(self):
        """
        Update viewers and tuner stats, stop idle or dead streams, and keep
        the neighbours of watched channels pre-warmed.
        """
        paths = await self.mediamtx.paths()
        now = time.monotonic()
        idle_timeout = self.config.streams.idle_timeout

        async with self._lock:
            for tuner in self.tuners:
                await tuner.refresh()

            for stream in list(self.streams.values()):
                info = paths.get(stream.path, {})
                stream.viewers = info.get('readers', 0)
                if stream.viewers:
                    stream.last_viewed = now
                    stream.prewarm = False
                if info.get('ready') and stream.state == 'starting':
                    stream.state = 'live'

                if not stream.alive:
                    if stream.pending:
                        continue
                    log.warning('ffmpeg for %s exited', stream)
                    quick = now - stream.started < CRASH_WINDOW
                    if quick:
                        self._backoff[stream.key] = now + PREWARM_BACKOFF
                    await self._stop_stream(stream)
                    if not quick and not stream.prewarm:
                        await self._restart(stream)
                    continue
                if (not stream.prewarm
                        and now - stream.last_viewed > idle_timeout):
                    await self._stop_stream(stream)

        if self.config.tuners.prewarm:
            await self._prewarm()
        self._publish_state()

    async def _restart(self, stream):
        try:
            await self._ensure(stream.key, 'auto', prewarm=False)
        except StreamError as e:
            log.warning('restart of %s failed: %s', stream, e)

    async def _prewarm(self):
        """
        Keep the neighbours of watched channels live, using only spare
        capacity: a tuner already on the right multiplex, or an idle one.

        Tuning takes seconds, so it happens without the lock: a viewer
        changing channel meanwhile is not kept waiting. The tuners are
        reserved first so that such a viewer does not pick them.
        """
        async with self._lock:
            plan, to_tune = await self._plan_prewarm()
        if not plan:
            return

        now = time.monotonic()
        timeout = self.config.tuners.lock_timeout
        results = await asyncio.gather(*(
            tuner.tune(self.multiplexes[key[0]], timeout)
            for tuner, key in to_tune.items()
        ), return_exceptions=True)

        async with self._lock:
            outcomes = zip(to_tune.items(), results, strict=True)
            for (tuner, key), result in outcomes:
                if getattr(result, 'status', None) == 409:
                    # A viewer took and retuned this tuner meanwhile: it is
                    # theirs now, leave it alone.
                    continue
                if isinstance(result, Exception):
                    log.info('pre-warm of %s (%s) skipped: %s', *key,
                             result)
                    self._backoff[key] = now + PREWARM_BACKOFF
                    if not tuner.streams:
                        tuner.release()

            for key, tuner in plan:
                number, profile, codec = key
                if (key in self.streams
                        or len(self.streams)
                        >= self.config.transcode.max_streams
                        or tuner.state != 'locked'
                        or tuner.multiplex != self.multiplexes[number]):
                    continue
                stream = Stream(self.channels[number], profile, codec, tuner,
                                prewarm=True, thorough=True)
                try:
                    await stream.start(
                        self.config.transcode,
                        self.mediamtx.rtsp_url(stream.path),
                    )
                except StreamError as e:
                    log.warning('pre-warm of %s failed: %s', stream, e)
                    continue
                self.streams[key] = stream
                log.info('started %s (pre-warm) on tuner %d', stream,
                         tuner.adapter)

    async def _plan_prewarm(self):
        """
        Decide which neighbours to pre-warm and on which tuners, stop the
        pre-warmed streams no longer wanted, and reserve the tuners to tune.
        Must be called with the lock held.

        :return: ``((channel number, profile, codec), tuner)`` pairs, and the
         tuners to tune mapped to the stream that needs them.
        :rtype: tuple
        """
        now = time.monotonic()
        # Anchors: channels being watched, or just asked for. Neighbours
        # are warmed at the anchor's profile and codec.
        watched = [
            s.key for s in self.streams.values()
            if s.viewers
            or (not s.prewarm and now - s.last_viewed < ANCHOR_GRACE)
        ]
        wanted = []
        for number, profile, codec in watched:
            for neighbour in neighbours(self.config.channels, number):
                key = (neighbour, profile, codec)
                if key not in watched and key not in wanted:
                    wanted.append(key)

        for stream in list(self.streams.values()):
            if stream.key in wanted and not stream.viewers:
                # A channel just left, next to the current one: keep it
                # warm instead of letting it idle out.
                stream.prewarm = True
            elif stream.prewarm and stream.key not in wanted:
                await self._stop_stream(stream)

        # Plan with spare capacity only: a tuner already on the multiplex,
        # or an idle one. Then tune the idle ones in parallel; tuning one
        # after another made neighbours lag seconds behind.
        plan = []
        on_mux = {
            t.multiplex: t for t in self.tuners
            if t.state in ('tuning', 'locked')
        }
        idle = [t for t in self.tuners if not t.streams and t.state == 'idle']
        to_tune = {}
        if self._backoff:
            self._backoff = {
                n: until for n, until in self._backoff.items() if until > now
            }
        # Pre-warm only within transcode.max_streams.
        room = self.config.transcode.max_streams - len(self.streams)
        for key in wanted:
            if len(plan) >= room:
                break
            if key in self.streams:
                continue
            if self._backoff.get(key, 0) > now:
                continue
            multiplex = self.multiplexes[key[0]]
            tuner = on_mux.get(multiplex)
            if tuner is None:
                if not idle:
                    continue
                tuner = idle.pop(0)
                tuner.reserve(multiplex)
                on_mux[multiplex] = tuner
                to_tune[tuner] = key
            plan.append((key, tuner))
        return plan, to_tune
