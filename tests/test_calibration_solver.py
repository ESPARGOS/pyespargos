"""The solver that combines calibration groups and relations."""

import math
from dataclasses import replace

import numpy as np
import pytest

from espargos import Calibration, CalibrationError, CalibrationGroup, CalibrationState, Relation, Sensor, SensorCorrection
from espargos.calibration import CalibrationStore, parse_levels

F = 2.4e9


def rx(index, host="a", epoch=1):
    return CalibrationState(Sensor(host, index), "iq_rx", F, 80e6, 1, epoch, sample_origin_ns=0)


def tx(index, host="a", epoch=1):
    return CalibrationState(Sensor(host, index), "iq_tx", F, 80e6, 1, epoch, (("samples", 1024),))


def group(values, **fields):
    """``{state: (phase, delay_ns)}`` as one measured group."""
    return CalibrationGroup(tuple(SensorCorrection(state, phase, delay * 1e-9) for state, (phase, delay) in values.items()), **fields)


def test_one_group_resolves_to_itself():
    g = group({rx(0): (0.1, 1), rx(1): (0.2, 2), rx(2): (-0.3, 3)})
    calibration = Calibration((g,))
    assert calibration.resolve(g.states) is g
    subset = calibration.resolve([rx(2), rx(0)])
    assert [c.phase_rad for c in subset.corrections] == [-0.3, 0.1] and subset.reference_id == g.reference_id
    assert calibration.provides(g.states) == {"FR"}


def test_groups_join_through_a_chain_of_shared_sensors():
    # True corrections: phase 0.1*i, delay i ns. Each group is measured against its own reference.
    truth = {i: (0.1 * i, float(i)) for i in range(9)}

    def measured(indices, phase_offset, delay_offset):
        return group({rx(i): (truth[i][0] + phase_offset, truth[i][1] + delay_offset) for i in indices})

    a, b, bridge = measured([0, 1, 2], 0, 0), measured([3, 4, 5], 1.0, 7.0), measured([2, 3], -2.0, -4.0)
    calibration = Calibration((a, b))
    with pytest.raises(ValueError, match="independent calibration references"):
        calibration.resolve([rx(0), rx(4)])
    assert calibration.provides([rx(0), rx(4)]) == frozenset()
    with pytest.raises(CalibrationError, match="no common reference: a/0 \\| a/4"):
        calibration.require([rx(0), rx(4)], "FR")
    assert len(calibration.partition([rx(0), rx(4), rx(1)])) == 2
    joined = calibration.merge(Calibration((bridge,)))
    result = joined.resolve([rx(i) for i in range(6)])
    assert result.method == "joined" and result.reference_id == a.reference_id and len(result.sources) == 3
    np.testing.assert_allclose([c.delay_s * 1e9 for c in result.corrections], [truth[i][1] for i in range(6)], atol=1e-6)
    np.testing.assert_allclose([c.phase_rad for c in result.corrections], [truth[i][0] for i in range(6)], atol=1e-9)
    assert result.residual["delay_s"] < 1e-15 and result.residual["phase_rad"] < 1e-9
    assert joined.provides([rx(i) for i in range(6)]) == {"FR"}
    joined.require([rx(0), rx(5)], "FR")


def test_disagreeing_measurements_are_weighted_and_reported():
    precise = CalibrationGroup((SensorCorrection(rx(0), 0, 0, delay_std_s=1e-12, phase_std_rad=1e-3), SensorCorrection(rx(1), 0.5, 2e-9, delay_std_s=1e-12, phase_std_rad=1e-3)))
    other = CalibrationGroup((SensorCorrection(rx(1), 0, 0, delay_std_s=1e-12, phase_std_rad=1e-3), SensorCorrection(rx(2), 0.2, 1e-9, delay_std_s=1e-12, phase_std_rad=1e-3)))
    # A noisy third measurement closes the loop and disagrees by 0.3 ns.
    loop = CalibrationGroup((SensorCorrection(rx(0), 0, 0, delay_std_s=1e-10, phase_std_rad=0.1), SensorCorrection(rx(2), 0.7, 3.3e-9, delay_std_s=1e-10, phase_std_rad=0.1)))
    result = Calibration((precise, other, loop)).resolve([rx(0), rx(1), rx(2)])
    delays = [c.delay_s * 1e9 for c in result.corrections]
    assert abs(delays[2] - delays[0] - 3.0) < 0.01  # the precise chain wins
    assert 0.1e-9 < result.residual["delay_s"] < 0.35e-9
    assert result.corrections[2].delay_std_s < 5e-12


def test_phase_wraps_do_not_break_a_join():
    a = group({rx(0): (3.0, 0), rx(1): (-3.0, 0)})
    b = group({rx(1): (3.1, 0), rx(2): (-3.1, 0)})
    result = Calibration((a, b)).resolve([rx(0), rx(2)])
    difference = result.corrections[1].phase_rad - result.corrections[0].phase_rad
    assert abs((difference - (-6.0 - 6.2) + math.pi) % (2 * math.pi) - math.pi) < 1e-9


def chain_example(phase=None):
    """Receive groups a and b, a transmit group c, a bridge between a and b, and a link from one receiver of b to c."""
    a = group({rx(0): (0.1, 1), rx(1): (0.2, 2)})
    b = group({rx(2): (0.3, 3), rx(3): (0.4, 4)})
    c = group({tx(4): (0.5, 5), tx(5): (0.6, 6)})
    bridge = group({rx(1): (0, 0), rx(2): (0, 0)})
    link = Relation.tx_rx(tx(4), rx(3), 10e-9, phase)
    return Calibration((a, b, c, bridge), relations=(link,))


def test_a_chain_of_measurements_reaches_f_in_delay_and_full_f_with_a_known_phase():
    everyone = [rx(i) for i in range(4)] + [tx(4), tx(5)]
    calibration = chain_example()
    assert calibration.provides(everyone) == {"FR", "FT", "F-delay"}
    calibration.require(everyone, "FR+FT+F-delay")
    with pytest.raises(CalibrationError, match="delay only"):
        calibration.require(everyone, "F")
    # Without the bridge, group a is not related to the transmitters.
    without_bridge = Calibration(calibration.groups[:3], relations=calibration.relations)
    assert without_bridge.provides([rx(2), rx(3), tx(4), tx(5)]) == {"FR", "FT", "F-delay"}
    with pytest.raises(CalibrationError, match="F-delay: the transmit and receive side are not related"):
        without_bridge.require([rx(0), tx(4)], "F-delay")
    assert chain_example(phase=0.25).provides(everyone) == {"FR", "FT", "F-delay", "F"}


def test_tx_rx_offset_is_the_delay_left_after_the_corrections():
    calibration = chain_example(phase=0.25)
    # Measured: chain(tx4) + chain(rx3) = 10 ns. The bridge puts rx3 into the reference of group a, where its correction is 3 ns.
    # With the 5 ns correction of tx4 (applied on the sensor) the link keeps 18 ns.
    delay, phase = calibration.tx_rx_offset(tx(4), [rx(3)])
    assert delay == pytest.approx(18e-9) and phase == pytest.approx(0.25 + 0.5 + 0.3)
    # The other transmitter is aligned to the first by its own correction, so the same delay remains.
    assert calibration.tx_rx_offset(tx(5), [rx(2), rx(3)])[0] == pytest.approx(18e-9)
    # Receivers of group a are corrected in a's reference: the same delay in a common frame.
    assert calibration.tx_rx_offset(tx(4), [rx(0), rx(1), rx(2), rx(3)])[0] == pytest.approx(calibration.tx_rx_offset(tx(4), [rx(0)])[0])
    with pytest.raises(CalibrationError, match="No TX–RX measurement"):
        Calibration(calibration.groups).tx_rx_offset(tx(4), [rx(3)])


def test_levels_that_cannot_apply_raise_value_error():
    calibration = chain_example()
    with pytest.raises(ValueError, match="FT calibration applies to transmitting sensors"):
        calibration.require([rx(0), rx(1)], "FT")
    with pytest.raises(ValueError, match="FR calibration applies to receiving sensors"):
        calibration.require([tx(4)], "FR")
    with pytest.raises(ValueError, match="only one kind"):
        calibration.require([rx(0), rx(1)], "F-delay")
    with pytest.raises(ValueError, match="Calibration levels are"):
        parse_levels("FR+XX")
    assert parse_levels("FR+F-delay") == {"FR", "F-delay"} and parse_levels(["F"]) == {"F"}


def test_reciprocity_relations_give_r_and_with_fr_also_ft():
    # Sensors 0..2 each have a receive state and a transmit state. True tx-minus-rx: 1, 3, 6 ns and 0.1, 0.3, 0.6 rad.
    difference = {0: (0.1, 1.0), 1: (0.3, 3.0), 2: (0.6, 6.0)}
    relations = tuple(Relation.reciprocity((tx(i), rx(i)), (tx(0), rx(0)), (difference[i][1] - difference[0][1]) * 1e-9, difference[i][0] - difference[0][0]) for i in (1, 2))
    only_r = Calibration(relations=relations)
    states = [tx(0), tx(1), tx(2)]
    assert only_r.provides(states) == {"R"}
    with pytest.raises(CalibrationError, match="FT: the transmitting sensors have no common reference"):
        only_r.require(states, "FT")
    # Receive calibration of the same sensors: receive chain delays 0, 10, 20 ns, so corrections are their negatives.
    fr = group({rx(0): (0, 0), rx(1): (-1.0, -10), rx(2): (-2.0, -20)})
    both = Calibration((fr,), relations=relations)
    assert both.provides(states) == {"R", "FT"}
    system = both.system
    from espargos.calibration.solver import node

    delay, _ = system.delay_of([(node(tx(2)), 1), (node(tx(0)), -1)])
    assert delay == pytest.approx((20 + 6 - 1) * 1e-9)


def test_relations_follow_retiming_and_remeasurement():
    calibration = chain_example()
    before = calibration.tx_rx_offset(tx(4), [rx(3)])[0]
    # Receiver 3 restarts capture 25 ns later, transmitter 4 restarts replay three ticks later.
    moved_rx = replace(rx(3), epoch=2, sample_origin_ns=25)
    moved_tx = replace(tx(4), epoch=1 + 38)
    retimed = calibration.retime_to_sample_origins([moved_rx, moved_tx])
    assert retimed.relations[0].states == (moved_tx, moved_rx)
    assert retimed.tx_rx_offset(moved_tx, [moved_rx])[0] == pytest.approx(before)
    assert retimed.provides([moved_rx, rx(2), moved_tx, tx(5)]) == {"FR", "FT", "F-delay"}
    # A sensor that cannot be retimed (other boot) loses its relation.
    assert not calibration.retime_to_sample_origins([replace(rx(3), boot_id=2, epoch=2, sample_origin_ns=25)]).relations
    # Measuring receiver 3 again in a new state ends the relation, measuring it unchanged keeps it.
    again = group({replace(rx(3), epoch=9): (0, 0)})
    assert not calibration.merge(Calibration((again,))).relations
    assert calibration.merge(Calibration((group({rx(3): (0.4, 4)}),))).relations
    # A newer relation of the same sensors replaces the older one.
    newer = calibration.merge(Calibration(relations=(Relation.tx_rx(tx(4), rx(3), 11e-9),)))
    assert [r.delay_s for r in newer.relations] == [11e-9]
    assert not calibration.without([Sensor("a", 3)]).relations and calibration.without([Sensor("a", 0)]).relations
    assert not calibration.select(sensors=[Sensor("a", 4)]).relations and calibration.select(sensors=[Sensor("a", 3), Sensor("a", 4)]).relations


def test_a_delay_known_modulo_a_period_joins_the_nearest_branch():
    c = group({tx(4): (0, 5), tx(5): (0, 6)})
    fr = group({rx(0): (0, 0)})
    # Both transmitters are measured against the receiver modulo 12.8 ns. The second value wrapped.
    relations = (Relation.tx_rx(tx(4), rx(0), 3e-9, delay_period_s=12.8e-9), Relation.tx_rx(tx(5), rx(0), (3 - 1 + 12.8) * 1e-9, delay_period_s=12.8e-9))
    calibration = Calibration((c, fr), relations=relations)
    a, b = (calibration.tx_rx_offset(t, [rx(0)])[0] for t in (tx(4), tx(5)))
    assert a == pytest.approx(b, abs=1e-15)


def test_save_and_load_keep_relations_and_uncertainties(tmp_path):
    calibration = chain_example(phase=0.25)
    calibration = Calibration((*calibration.groups[:-1], CalibrationGroup((SensorCorrection(rx(1), 0, 0, 0.01, 2e-12), SensorCorrection(rx(2), 0, 0)))), relations=(replace(calibration.relations[0], delay_std_s=3e-11, delay_period_s=1e-6),))
    path = tmp_path / "calibration.json"
    calibration.save(path)
    loaded = Calibration.load(path)
    assert loaded.relations == calibration.relations and loaded.relations[0].delay_std_s == 3e-11
    assert loaded.groups[-1].corrections[0].delay_std_s == 2e-12
    assert loaded.provides([rx(0), rx(3), tx(4)]) == calibration.provides([rx(0), rx(3), tx(4)])


def test_store_answers_for_explicit_states_and_keeps_relations():
    store = CalibrationStore()
    example = chain_example()
    store.publish(Calibration(example.groups))
    store.add_relations(example.relations)
    assert store.provides([rx(3), tx(4)]) == {"FR", "FT", "F-delay"}
    store.require([rx(3), tx(4)], "F-delay")
    store.forget([Sensor("a", 3)])
    assert not store.relations
