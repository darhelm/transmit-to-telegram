from ttt.scheduling import Busy, Planned, Queued, estimate_start, pick_startable

HOUR = 3600.0


def test_first_fit_lets_small_jobs_through():
    queue = [Queued(1, 100, 10), Queued(2, 30, 5), Queued(3, 40, 1)]
    assert pick_startable(queue, available=80, free_slots=5, starvation_after=HOUR) == [2, 3]


def test_starved_head_blocks_others():
    queue = [Queued(1, 100, 2 * HOUR), Queued(2, 30, 5)]
    assert pick_startable(queue, available=80, free_slots=5, starvation_after=HOUR) == []
    assert pick_startable(queue, available=150, free_slots=5, starvation_after=HOUR) == [1, 2]


def test_slots_limit_parallel_jobs():
    queue = [Queued(i, 1, 0) for i in range(5)]
    assert pick_startable(queue, available=100, free_slots=2, starvation_after=HOUR) == [0, 1]


def test_estimate_waits_for_space():
    running = [Busy(slot_free_in=100, space_free_in=160, reserved=50)]
    me = Planned(need=60, active_time=10, hold_time=70)
    assert estimate_start(running, [], me, available=20, free_slots=3) == 160


def test_estimate_waits_for_slot():
    running = [Busy(slot_free_in=100, space_free_in=160, reserved=10)]
    me = Planned(need=10, active_time=10, hold_time=70)
    assert estimate_start(running, [], me, available=1000, free_slots=0) == 100


def test_estimate_accounts_for_jobs_ahead():
    running = [Busy(slot_free_in=10, space_free_in=20, reserved=100)]
    ahead = [Planned(need=100, active_time=50, hold_time=80)]
    me = Planned(need=100, active_time=5, hold_time=10)
    # the job ahead starts at 20 (space), finishes holding space at 100
    assert estimate_start(running, ahead, me, available=0, free_slots=5) == 100


def test_estimate_unknown_when_never_fits():
    assert estimate_start([], [], Planned(500, 1, 1), available=100, free_slots=1) is None
