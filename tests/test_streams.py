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
    assert path_name('6.1', '1080p60') == 'ch-6-1-1080p60'
    assert path_name('Canal 7', '480p30') == 'ch-canal-7-480p30'
    assert path_name('  15.1  ', '720p30') == 'ch-15-1-720p30'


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


def manager(**transcode):
    from sintonia.config import validate
    from sintonia.streams import Manager

    channels = [
        {'number': n, 'name': n, 'frequency': f, 'service_id': 1}
        for n, f in (('4.1', 545142857), ('6.1', 521142857),
                     ('7.1', 521142857), ('15.1', 479142857))
    ]
    config = validate({'transcode': transcode, 'channels': channels})
    return Manager(config, None, [0, 1, 2, 3])


class Watched:
    def __init__(self, manager, number, profile, tuner):
        self.channel = manager.channels[number]
        self.profile = profile
        self.key = (number, profile)
        self.tuner = tuner
        self.viewers = 1
        self.prewarm = False
        self.last_viewed = 0.0


async def test_watch_refuses_profiles_not_offered():
    streams = manager(profiles=['480p30', '720p30'],
                      defaults={'desktop': '720p30', 'phone': '480p30'})
    with pytest.raises(StreamError) as info:
        await streams.watch('6.1', profile='1080p60')
    assert info.value.status == 400


async def test_neighbours_are_warmed_at_the_viewers_profile():
    streams = manager()
    first, second = streams.tuners[:2]
    first.reserve(streams.multiplexes['6.1'])
    second.reserve(streams.multiplexes['15.1'])
    for watched in (Watched(streams, '6.1', '1080p60', first),
                    Watched(streams, '15.1', '480p30', second)):
        streams.streams[watched.key] = watched
    plan, to_tune = await streams._plan_prewarm()
    # 6.1 and 15.1 are watched; 4.1 and 7.1 are next to both (the list
    # wraps around), and are warmed at both viewers' profiles.
    assert sorted(key for key, _ in plan) == [
        ('4.1', '1080p60'), ('4.1', '480p30'),
        ('7.1', '1080p60'), ('7.1', '480p30'),
    ]
    # Both profiles of a multiplex share one tuner, and 7.1, on the
    # multiplex of 6.1, uses the tuner already on it.
    tuners = {key: tuner for key, tuner in plan}
    assert tuners[('4.1', '1080p60')] is tuners[('4.1', '480p30')]
    assert tuners[('7.1', '480p30')] is first
    assert tuners[('7.1', '1080p60')] is first
    assert list(to_tune.values()) == [('4.1', '1080p60')]
