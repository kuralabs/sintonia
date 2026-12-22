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

import asyncio

import pytest
from objns import Namespace

from sintonia.standards.base import Multiplex
from sintonia.streams import (
    SETTLE_CLEAN,
    SETTLE_MAX,
    StreamError,
    Tuner,
    choose_tuner,
    corrupt_packets,
    neighbours,
    path_name,
)


class FakeStream:
    def __init__(self, prewarm=False, last_viewed=0.0):
        self.prewarm = prewarm
        self.last_viewed = last_viewed


class FakeTuner:
    def __init__(self, adapter, multiplex=None, state='idle', streams=()):
        self.adapter = adapter
        self.multiplex = multiplex
        self.state = state
        self.streams = set(streams)

    def last_viewed(self):
        return max((s.last_viewed for s in self.streams), default=0.0)


MUX_A = Multiplex(479142857, 'UHF 15')
MUX_B = Multiplex(521142857, 'UHF 22')
MUX_C = Multiplex(629142857, 'UHF 40')


def test_path_name():
    assert path_name('6.1', '1080p60', 'av1') == 'ch-6-1-1080p60-av1'
    assert path_name('Canal 7', '480p30', 'h264') == 'ch-canal-7-480p30-h264'
    assert path_name('  15.1  ', '720p30', 'h264') == 'ch-15-1-720p30-h264'


def test_reuses_tuner_on_same_multiplex():
    busy = FakeTuner(0, MUX_A, 'locked', [FakeStream()])
    tuners = [busy, FakeTuner(1)]
    assert choose_tuner(tuners, MUX_A) == (busy, False)


def test_ignores_failed_tuner_on_same_multiplex():
    failed = FakeTuner(0, MUX_A, 'nolock', [FakeStream()])
    idle = FakeTuner(1)
    assert choose_tuner([failed, idle], MUX_A) == (idle, True)


def test_prefers_idle_tuner():
    busy = FakeTuner(0, MUX_A, 'locked', [FakeStream()])
    idle = FakeTuner(1)
    assert choose_tuner([busy, idle], MUX_B) == (idle, True)


def test_prefers_really_idle_tuner():
    # No streams yet, but already tuning (reserved by pre-warming).
    reserved = FakeTuner(0, MUX_A, 'tuning')
    idle = FakeTuner(1)
    assert choose_tuner([reserved, idle], MUX_B) == (idle, True)


def test_evicts_prewarm_before_viewers():
    watched = FakeTuner(0, MUX_A, 'locked', [FakeStream()])
    warm = FakeTuner(1, MUX_B, 'locked', [FakeStream(prewarm=True)])
    assert choose_tuner([watched, warm], MUX_C) == (warm, True)


def test_takes_least_recently_viewed_when_full():
    old = FakeTuner(0, MUX_A, 'locked', [FakeStream(last_viewed=10.0)])
    new = FakeTuner(1, MUX_B, 'locked', [FakeStream(last_viewed=20.0)])
    assert choose_tuner([new, old], MUX_C) == (old, True)


def test_multiplexes_compare_by_value_not_label():
    busy = FakeTuner(0, MUX_A, 'locked', [FakeStream()])
    same = Multiplex(MUX_A.frequency, 'another label')
    assert choose_tuner([busy, FakeTuner(1)], same) == (busy, False)


def test_requested_tuner():
    on_a = FakeTuner(0, MUX_A, 'locked', [FakeStream()])
    other = FakeTuner(1, MUX_B, 'locked', [FakeStream()])
    assert choose_tuner([on_a, other], MUX_A, 1) == (other, True)
    assert choose_tuner([on_a, other], MUX_A, 0) == (on_a, False)


def test_requested_tuner_must_exist():
    with pytest.raises(StreamError) as info:
        choose_tuner([FakeTuner(0)], MUX_A, 7)
    assert info.value.status == 404


CHANNELS = [Namespace(number=n) for n in ('4.1', '6.1', '7.1', '13.1')]


@pytest.mark.parametrize('number, expected', [
    ('6.1', ['4.1', '7.1']),
    ('4.1', ['6.1', '13.1']),
    ('13.1', ['4.1', '7.1']),
    ('9.9', []),
])
def test_neighbours(number, expected):
    assert neighbours(CHANNELS, number) == expected


def test_neighbours_small_lists():
    assert neighbours(CHANNELS[:1], '4.1') == []
    assert neighbours(CHANNELS[:2], '4.1') == ['6.1']


def packets(count, tei=False):
    packet = bytes([0x47, 0x80 if tei else 0x00, 0x11, 0x10]) + bytes(184)
    return packet * count


async def test_tuner_settles_on_clean_data():
    tuner = Tuner(9, None)
    now = asyncio.get_running_loop().time()
    tuner._locked_at = now

    assert not tuner._settle(packets(10, tei=True))
    assert not tuner._settle(packets(10))  # clean, but only just
    tuner._clean_since -= SETTLE_CLEAN  # ...and stays clean long enough
    assert tuner._settle(packets(10))
    assert tuner.settled


async def test_tuner_corruption_resets_clean_time():
    tuner = Tuner(9, None)
    tuner._locked_at = asyncio.get_running_loop().time()
    tuner._settle(packets(10))
    tuner._clean_since -= SETTLE_CLEAN
    # One corrupt packet among clean ones starts the wait again.
    assert not tuner._settle(packets(5) + packets(1, tei=True) + packets(5))
    assert tuner._clean_since is None


def test_corrupt_packets():
    assert corrupt_packets(packets(3) + packets(2, tei=True)) == 2
    assert corrupt_packets(b'') == 0


async def test_tuner_error_share():
    tuner = Tuner(9, None)
    assert tuner.take_errors() is None  # not settled yet
    tuner.settled = True
    tuner._packets, tuner._errors = 200, 5
    assert tuner.take_errors() == 0.025
    # Nothing delivered since: the stream stalled.
    assert tuner.take_errors() == 1.0


async def test_tuner_counts_errors_once_settled():
    class Source:
        def __init__(self, data):
            self.data = data

        def read(self):
            return self.data

    tuner = Tuner(9, None)
    tuner.settled = True
    tuner._ts = Source(packets(7) + packets(1, tei=True))
    tuner._fan_out()
    tuner._fan_out()
    assert (tuner._packets, tuner._errors) == (16, 2)
    assert tuner.snapshot()['errors'] is None  # until the next refresh


async def test_tuner_settles_after_timeout_anyway():
    tuner = Tuner(9, None)
    tuner._locked_at = asyncio.get_running_loop().time() - SETTLE_MAX
    assert tuner._settle(packets(10, tei=True))


def test_tuner_snapshot_reports_the_multiplex():
    tuner = Tuner(9, None)
    assert tuner.snapshot()['frequency'] is None
    tuner.reserve(MUX_B)
    snapshot = tuner.snapshot()
    assert (snapshot['frequency'], snapshot['multiplex']) == (
        521142857, 'UHF 22',
    )
    assert snapshot['state'] == 'tuning'


# Quality profiles


def manager(av1='software', **transcode):
    from sintonia.config import validate
    from sintonia.streams import Manager

    channels = [
        {'number': n, 'name': n, 'frequency': f, 'service_id': 1}
        for n, f in (('4.1', 545142857), ('6.1', 521142857),
                     ('7.1', 521142857), ('15.1', 479142857))
    ]
    config = validate({'transcode': transcode, 'channels': channels})
    # As startup resolves it.
    config.transcode.hwaccel = 'nvidia'
    config.transcode.codecs.av1.encode = av1
    config.transcode.codecs.h264.encode = 'hardware'
    return Manager(config, None, [0, 1, 2, 3])


class Watched:
    def __init__(self, manager, number, profile, codec, tuner, viewers=1,
                 prewarm=False, started=0.0):
        self.channel = manager.channels[number]
        self.profile = profile
        self.codec = codec
        self.key = (number, profile, codec)
        self.tuner = tuner
        self.viewers = viewers
        self.prewarm = prewarm
        self.pending = False
        self.started = started
        self.last_viewed = 0.0
        self.stopped = False

    def __str__(self):
        return str(self.key)

    async def stop(self):
        self.stopped = True


def add(streams, *watched):
    for stream in watched:
        streams.streams[stream.key] = stream


async def test_watch_refuses_profiles_not_offered():
    streams = manager(profiles=['480p30', '720p30'],
                      defaults={'desktop': '720p30', 'phone': '480p30'})
    with pytest.raises(StreamError) as info:
        await streams.watch('6.1', profile='1080p60')
    assert info.value.status == 400


async def test_watch_refuses_codecs_not_offered():
    streams = manager(av1='off')
    with pytest.raises(StreamError) as info:
        await streams.watch('6.1', codec='av1')
    assert info.value.status == 400
    assert 'codec av1 is not offered' in str(info.value)


async def test_watch_defaults_to_the_fallback_codec(monkeypatch):
    streams = manager()
    asked = []

    async def ensure(key, requested, prewarm, thorough=None):
        asked.append(key)
        raise StreamError('stop here', 500)

    monkeypatch.setattr(streams, '_ensure', ensure)
    with pytest.raises(StreamError):
        await streams.watch('6.1')
    with pytest.raises(StreamError):
        await streams.watch('6.1', profile='480p30', codec='av1')
    assert asked == [('6.1', '1080p60', 'h264'), ('6.1', '480p30', 'av1')]


async def test_neighbours_are_warmed_at_the_viewers_profile_and_codec():
    streams = manager()
    first, second = streams.tuners[:2]
    first.reserve(streams.multiplexes['6.1'])
    second.reserve(streams.multiplexes['15.1'])
    add(streams, Watched(streams, '6.1', '1080p60', 'h264', first),
        Watched(streams, '15.1', '480p30', 'av1', second))
    plan, to_tune = await streams._plan_prewarm()
    # 6.1 and 15.1 are watched; 4.1 and 7.1 are next to both (the list
    # wraps around), and are warmed as both viewers watch.
    assert sorted(key for key, _ in plan) == [
        ('4.1', '1080p60', 'h264'), ('4.1', '480p30', 'av1'),
        ('7.1', '1080p60', 'h264'), ('7.1', '480p30', 'av1'),
    ]
    # Both streams of a multiplex share one tuner, and 7.1, on the
    # multiplex of 6.1, uses the tuner already on it.
    tuners = {key: tuner for key, tuner in plan}
    assert tuners[('4.1', '1080p60', 'h264')] \
        is tuners[('4.1', '480p30', 'av1')]
    assert tuners[('7.1', '480p30', 'av1')] is first
    assert tuners[('7.1', '1080p60', 'h264')] is first
    assert list(to_tune.values()) == [('4.1', '1080p60', 'h264')]


async def test_prewarming_stays_within_max_streams():
    streams = manager(max_streams=3)
    first, second = streams.tuners[:2]
    first.reserve(streams.multiplexes['6.1'])
    second.reserve(streams.multiplexes['15.1'])
    add(streams, Watched(streams, '6.1', '1080p60', 'h264', first),
        Watched(streams, '15.1', '480p30', 'av1', second))
    plan, _ = await streams._plan_prewarm()
    assert len(plan) == 1


async def test_a_viewer_stops_a_prewarmed_stream_at_the_limit():
    streams = manager(max_streams=3)
    tuner = streams.tuners[0]
    tuner.reserve(streams.multiplexes['6.1'])
    watched = Watched(streams, '6.1', '1080p60', 'h264', tuner)
    newer = Watched(streams, '7.1', '1080p60', 'h264', tuner, viewers=0,
                    prewarm=True, started=20.0)
    older = Watched(streams, '4.1', '1080p60', 'h264', tuner, viewers=0,
                    prewarm=True, started=10.0)
    add(streams, watched, newer, older)

    await streams._make_room(prewarm=False)
    assert older.stopped and not newer.stopped and not watched.stopped
    assert older.key not in streams.streams

    # Below the limit now: nothing else stops.
    await streams._make_room(prewarm=False)
    assert not newer.stopped


async def test_no_room_past_the_limit():
    streams = manager(max_streams=2)
    tuner = streams.tuners[0]
    tuner.reserve(streams.multiplexes['6.1'])
    add(streams,
        Watched(streams, '6.1', '1080p60', 'h264', tuner),
        Watched(streams, '7.1', '1080p60', 'h264', tuner, viewers=0,
                prewarm=True))
    # A pre-warm never stops another.
    with pytest.raises(StreamError) as info:
        await streams._make_room(prewarm=True)
    assert info.value.status == 503

    # Only viewers left: a new viewer is refused, clearly.
    streams.streams[('7.1', '1080p60', 'h264')].viewers = 1
    with pytest.raises(StreamError, match='max_streams') as info:
        await streams._make_room(prewarm=False)
    assert info.value.status == 503
