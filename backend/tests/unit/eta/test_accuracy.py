"""``app.eta.accuracy``: percentile range of actual / predicted chapter times."""

import pytest

from app.dispatch import dispatcher
from app.eta import inputs
from app.eta.accuracy import MIN_SAMPLES, ROUGH_RANGE, percentile, range_from_samples


def test_percentile_interpolates() -> None:
    assert percentile([1.0], 0.9) == 1.0
    assert percentile([1.0, 2.0, 3.0, 4.0, 5.0], 0.5) == 3.0
    assert percentile([0.0, 10.0], 0.1) == pytest.approx(1.0)


def test_rough_below_three_samples() -> None:
    rng = range_from_samples([(100.0, 120.0)] * (MIN_SAMPLES - 1))
    assert rng.rough and (rng.p10, rng.p90) == ROUGH_RANGE
    assert range_from_samples([]).samples == 0


def test_p10_p90_of_ratios() -> None:
    # actual / predicted = 0.5, 1.0, ..., 1.5 (11 samples)
    samples = [(100.0, 50.0 + 10.0 * i) for i in range(11)]
    rng = range_from_samples(samples)
    assert not rng.rough and rng.samples == 11
    assert rng.p10 == pytest.approx(0.6)
    assert rng.p90 == pytest.approx(1.4)


def test_zero_predictions_are_ignored() -> None:
    rng = range_from_samples([(0.0, 10.0)] * 5)
    assert rng.rough and rng.samples == 0


def test_dispatcher_setting_keys_match() -> None:
    assert inputs.DISPATCHER_STATUS_KEY == dispatcher.STATUS_KEY
    assert inputs.DISPATCHER_OVERHEAD_KEY == dispatcher.OVERHEAD_KEY
