import pytest

from app.player.clock import PlaybackClock


def test_sample_interpolates_between_video_frames():
    clock = PlaybackClock()
    assert clock.sample(2, 100, 1, 24, True) == 2
    first = clock.sample(2, 100.016, 1, 24, True)
    second = clock.sample(2, 100.032, 1, 24, True)
    assert 2 < first < second < 2 + 1 / 24


def test_sample_stops_when_video_stalls():
    clock = PlaybackClock()
    clock.sample(2, 100, 1, 60, True)
    times = [clock.sample(2, 100 + step * .016, 1, 60, True) for step in range(1, 100)]
    assert max(times) == pytest.approx(2.025)
    assert times[-1] == times[-2]


def test_sample_resyncs_after_pause_and_seek():
    clock = PlaybackClock()
    clock.sample(3, 100, 1, 60, True)
    clock.sample(3, 100.016, 1, 60, True)
    assert clock.sample(3, 100.032, 1, 60, False) == 3
    assert clock.sample(3, 120, 1, 60, False) == 3
    assert clock.sample(1, 123, 1, 60, True) == 1
    assert clock.sample(7, 123.016, 1, 60, True) == 7


def test_sample_follows_playback_rate():
    clock = PlaybackClock()
    clock.sample(4, 100, 1, 60, True)
    assert clock.sample(4, 100.016, 2, 60, True) == 4
    time = clock.sample(4, 100.024, 2, 60, True)
    assert 4.014 < time < 4.018
