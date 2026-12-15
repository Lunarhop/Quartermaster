"""Yelp keeps its four up/down cycles on both speaker paths."""

import numpy as np
import pytest

from quartermaster.alerts import tones


@pytest.mark.parametrize("cardputer", [False, True], ids=["diy", "cardputer"])
@pytest.mark.parametrize("plain", [False, True], ids=["stream", "aplay"])
@pytest.mark.parametrize("volume", ["low", "medium", "kinda", "high"])
def test_yelp_sweeps_and_joins(cardputer, plain, volume):
    assert tones.RATE == 22050
    sweep = int(0.170 * tones.RATE)
    sound = tones.render("yelp", volume, cardputer=cardputer, plain=plain)
    assert len(sound) == 8 * sweep
    if cardputer:
        levels = tones.CARDPUTER_PLAIN_VOLUMES if plain else tones.CARDPUTER_VOLUMES
    else:
        levels = tones.PLAIN_VOLUMES if plain else tones.VOLUMES
    peak = 32767 * levels[volume]

    # Check the two milliseconds around all seven turns, including the low notes.
    for turn in range(sweep, len(sound), sweep):
        rms = np.sqrt(np.mean((sound[turn - 22:turn + 22] / peak) ** 2))
        if cardputer:
            assert rms > 0.5
        else:
            assert rms < 0.1 and sound[turn] == 0

    # Check pitch, phase and volume against a single triangle wave over the full duration.
    up = np.linspace(650, 1650, sweep, endpoint=False)
    down = np.linspace(1650, 650, sweep, endpoint=False)
    cycles = np.cumsum(np.tile(np.concatenate((up, down)), 4)) / tones.RATE
    triangle = 1 - 4 * np.abs((cycles + 0.25) % 1 - 0.5)
    # DIY keeps its four-millisecond fades at both ends of each sweep.
    interval = len(sound) if cardputer else sweep
    offset = np.arange(len(sound)) % interval
    fade = np.minimum(1, np.minimum(offset, interval - offset) / int(0.004 * tones.RATE))
    if cardputer:
        # The calibrated output is scaled from the signed 16-bit source samples.
        source = (32767 * tones.CARDPUTER_BASE[volume] * triangle * fade).astype("<i2")
        expected = (source * 1.16).astype("<i2")
        if plain:
            expected = (expected * 0.216).astype("<i2")
    else:
        expected = (peak * triangle * fade).astype("<i2")
    np.testing.assert_allclose(sound, expected, atol=1, rtol=0)
