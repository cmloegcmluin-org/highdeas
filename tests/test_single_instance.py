"""One Highdeas per checkout.

Two copies started a couple of seconds apart (a second click on the taskbar
while the first was still starting up) both ran: two windows, two scans of
the same inbox, two listeners fighting for the phone's port."""
from highdeas.single_instance import InstanceLock


def test_the_first_launch_holds_the_lock(tmp_path):
    lock = InstanceLock(tmp_path / "running.lock")

    assert lock.acquire()


def test_a_second_launch_is_refused_while_the_first_runs(tmp_path):
    first = InstanceLock(tmp_path / "running.lock")
    second = InstanceLock(tmp_path / "running.lock")
    first.acquire()

    assert not second.acquire()


def test_a_refused_launch_can_tell_which_process_is_running(tmp_path):
    import os

    InstanceLock(tmp_path / "running.lock").acquire()

    assert InstanceLock(tmp_path / "running.lock").holder() == os.getpid()


def test_a_relaunch_waits_for_the_copy_it_replaces_to_let_go(tmp_path):
    # The update relaunch starts the new code a moment before the old process
    # exits, so the new copy waits for the lock instead of giving up at once.
    old = InstanceLock(tmp_path / "running.lock")
    old.acquire()
    now = [0.0]

    def sleep(seconds):
        now[0] += seconds
        if now[0] >= 1.0:
            old.release()

    new = InstanceLock(tmp_path / "running.lock", clock=lambda: now[0], sleep=sleep)

    assert new.acquire(wait=30.0)


def test_a_lock_given_up_can_be_taken_by_the_next_launch(tmp_path):
    first = InstanceLock(tmp_path / "running.lock")
    first.acquire()
    first.release()

    assert InstanceLock(tmp_path / "running.lock").acquire()
