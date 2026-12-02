"""The updater: notice when main has moved past the running app, and swap it in.

Both desks run from git checkouts of a fast-moving main; a stale app reads as
sync bugs (a store full of changes its pages don't know how to show). The
checker fetches sparingly, reports how far behind the checkout is, and — on
request — fast-forwards and relaunches the process."""
from types import SimpleNamespace

import pytest

from highdeas.update import UpdateChecker, close_inherited_descriptors


class FakeGit:
    """Records the commands the updater runs and scripts their outcomes."""

    def __init__(self, behind="0", fetch_fails=False, pull_fails=False,
                 install_fails=False):
        self.calls = []
        self._behind = behind
        self._fetch_fails = fetch_fails
        self._pull_fails = pull_fails
        self._install_fails = install_fails

    def __call__(self, cmd, **kwargs):
        self.calls.append(cmd)
        self.kwargs = kwargs
        if cmd[0] != "git":  # the dependency install
            return SimpleNamespace(returncode=1 if self._install_fails else 0,
                                   stdout="", stderr="no network" if self._install_fails else "")
        sub = cmd[3]  # ["git", "-C", <repo>, <subcommand>, ...]
        if sub == "fetch":
            return SimpleNamespace(returncode=1 if self._fetch_fails else 0, stdout="", stderr="")
        if sub == "rev-list":
            return SimpleNamespace(returncode=0, stdout=self._behind + "\n", stderr="")
        if sub == "pull":
            return SimpleNamespace(returncode=1 if self._pull_fails else 0,
                                   stdout="", stderr="cannot fast-forward" if self._pull_fails else "")
        raise AssertionError(f"unexpected git call: {cmd}")

    def of(self, sub):
        return [c for c in self.calls if c[0] == "git" and c[3] == sub]

    def installs(self):
        return [c for c in self.calls if c[0] != "git"]


def _checker(git, *, gap=600, now=None):
    clock = now or (lambda: 1000.0)
    return UpdateChecker("/repo", runner=git, min_fetch_gap=gap, clock=clock)


def test_status_reports_how_far_behind_origin_main_the_checkout_is(tmp_path):
    git = FakeGit(behind="3")

    checker = _checker(git)

    assert checker.status() == {"behind": 3}
    assert git.of("fetch") and git.of("rev-list")


def test_git_runs_without_flashing_a_console_window(tmp_path):
    # On Windows a console child of a windowless (pythonw) app pops a console
    # window for every call — the updater checks every few minutes.
    import subprocess
    git = FakeGit()

    _checker(git).status()

    assert git.kwargs.get("creationflags") == getattr(subprocess, "CREATE_NO_WINDOW", 0)


def test_fetches_are_throttled_but_the_count_stays_fresh(tmp_path):
    # The page asks often; origin should not be hammered. Between fetches the
    # local rev-list still answers (a pull done by hand shows up immediately).
    ticks = iter([1000.0, 1001.0, 1002.0])
    git = FakeGit(behind="1")
    checker = _checker(git, gap=600, now=lambda: next(ticks))

    checker.status()
    checker.status()
    checker.status()

    assert len(git.of("fetch")) == 1
    assert len(git.of("rev-list")) == 3


def test_an_unreachable_origin_reads_as_up_to_date(tmp_path):
    # Offline must never nag: no network, no popup.
    git = FakeGit(behind="9", fetch_fails=True)

    assert _checker(git).status() == {"behind": 0}


def test_update_pulls_fast_forward_only_and_relaunches(tmp_path):
    git = FakeGit(behind="2")
    spawned = []

    checker = UpdateChecker("/repo", runner=git, respawn=lambda: spawned.append(True))
    checker.update()

    (pull,) = git.of("pull")
    assert "--ff-only" in pull
    assert spawned == [True]


def test_a_diverged_checkout_refuses_to_update_and_does_not_relaunch(tmp_path):
    git = FakeGit(pull_fails=True)
    spawned = []
    checker = UpdateChecker("/repo", runner=git, respawn=lambda: spawned.append(True))

    with pytest.raises(RuntimeError):
        checker.update()

    assert spawned == []


def _checkout_with_venv(tmp_path, manifest="dependencies = ['flask']"):
    """A checkout whose virtualenv is somewhere the marker can be written."""
    (tmp_path / "pyproject.toml").write_text(manifest)
    executable = tmp_path / ".venv" / "bin" / "python"
    executable.parent.mkdir(parents=True)
    return executable


def test_an_install_that_failed_is_tried_again_next_launch(tmp_path):
    # "Did this pull move pyproject.toml" is a question about one pull, so an
    # install that failed -- offline at the wrong moment -- was never retried, and
    # the app went on running against a virtualenv missing what its code imports.
    # That is how this Mac lost Highdeas for days: a pull introduced google-auth,
    # its install didn't take, and every launch after that died on the import
    # while the checkout sat perfectly up to date.
    executable = _checkout_with_venv(tmp_path)
    git = FakeGit(install_fails=True)
    checker = UpdateChecker(str(tmp_path), runner=git, executable=str(executable))

    checker.ensure_dependencies()
    checker.ensure_dependencies()

    assert len(git.installs()) == 2


def test_a_virtualenv_that_matches_the_manifest_is_left_alone(tmp_path):
    # pip costs seconds that the launch holds a splash screen through, and nearly
    # every launch has nothing to do.
    executable = _checkout_with_venv(tmp_path)
    git = FakeGit()
    checker = UpdateChecker(str(tmp_path), runner=git, executable=str(executable))

    checker.ensure_dependencies()
    checker.ensure_dependencies()
    checker.ensure_dependencies()

    assert len(git.installs()) == 1


def test_a_manifest_that_changes_installs_again(tmp_path):
    # Including when it changed by a pull done by hand, which the old rule --
    # comparing the two ends of an update the app performed -- could never see.
    executable = _checkout_with_venv(tmp_path)
    git = FakeGit()
    checker = UpdateChecker(str(tmp_path), runner=git, executable=str(executable))
    checker.ensure_dependencies()

    (tmp_path / "pyproject.toml").write_text("dependencies = ['flask', 'google-auth']")
    checker.ensure_dependencies()

    assert len(git.installs()) == 2


def test_a_checkout_without_a_manifest_installs_nothing(tmp_path):
    git = FakeGit()
    executable = tmp_path / ".venv" / "bin" / "python"
    executable.parent.mkdir(parents=True)

    UpdateChecker(str(tmp_path), runner=git, executable=str(executable)).ensure_dependencies()

    assert git.installs() == []


def test_a_pull_installs_what_the_new_code_needs(tmp_path):
    # Both desks pull new code on their own, and neither runs pip afterwards. A
    # release that adds a package would otherwise land as an app quietly missing
    # it -- on the machine nobody is sitting at, for as long as it takes to notice.
    executable = _checkout_with_venv(tmp_path)
    git = FakeGit(behind="2")
    checker = UpdateChecker(str(tmp_path), runner=git, executable=str(executable),
                            respawn=lambda: None)

    checker.update()

    assert git.installs() == [
        [str(executable), "-m", "pip", "install", "-e", str(tmp_path), "--quiet"]]


def test_a_pull_that_leaves_the_virtualenv_current_installs_nothing(tmp_path):
    # Which is nearly every pull, and pip costs seconds the launch is holding a
    # splash screen through.
    executable = _checkout_with_venv(tmp_path)
    git = FakeGit()
    checker = UpdateChecker(str(tmp_path), runner=git, executable=str(executable),
                            respawn=lambda: None)
    checker.ensure_dependencies()
    git.calls.clear()

    checker.update()

    assert git.installs() == []


def test_an_install_that_fails_still_launches_the_new_code(tmp_path):
    # Offline, or a package that won't build: better the app comes up on what it has
    # than not at all. Whatever needs the missing package fails where it's used.
    executable = _checkout_with_venv(tmp_path)
    git = FakeGit(install_fails=True)
    spawned = []

    UpdateChecker(str(tmp_path), runner=git, executable=str(executable),
                  respawn=lambda: spawned.append(True)).update()

    assert spawned == [True]


# --- becoming current at launch ----------------------------------------------


class FakeChecker:
    def __init__(self, behind=0, refuse=False):
        self._behind = behind
        self._refuse = refuse
        self.pulled = 0
        self.respawned = 0
        self.ensured = 0

    def ensure_dependencies(self):
        self.ensured += 1

    def status(self):
        return {"behind": self._behind}

    def pull(self):
        if self._refuse:
            raise RuntimeError("cannot fast-forward")
        self.pulled += 1

    def respawn(self):
        self.respawned += 1


def test_launch_becomes_current_when_behind():
    from highdeas.app import _become_current
    checker = FakeChecker(behind=3)

    _become_current(checker)

    assert checker.pulled == 1
    assert checker.respawned == 1


def test_launch_installs_what_is_missing_even_when_the_code_is_current():
    # The retry that matters. An install that failed leaves a checkout perfectly
    # up to date and a virtualenv that can't run it -- so nothing is ever behind
    # again, no pull ever happens, and the launch that would fix it never asks.
    from highdeas.app import _become_current
    checker = FakeChecker(behind=0)

    _become_current(checker)

    assert checker.ensured == 1


def test_launch_proceeds_untouched_when_current():
    from highdeas.app import _become_current
    checker = FakeChecker(behind=0)

    _become_current(checker)

    assert checker.pulled == 0
    assert checker.respawned == 0


def test_a_diverged_checkout_launches_what_it_has():
    from highdeas.app import _become_current
    checker = FakeChecker(behind=2, refuse=True)

    _become_current(checker)  # must not raise, must not respawn

    assert checker.respawned == 0


# --- the relaunch command mirrors how the app was actually started ------------


def test_a_module_run_relaunches_as_a_module_run():
    from highdeas.update import relaunch_command

    command = relaunch_command(executable="/venv/bin/python",
                               argv=["/repo/src/highdeas/app.py"])

    # python -m rewrites argv[0] to the module file; echoing that back would
    # run app.py as a loose script and lose the package context.
    assert command == ["/venv/bin/python", "-m", "highdeas.app"]


def test_a_launcher_script_run_relaunches_through_the_launcher():
    from highdeas.update import relaunch_command

    command = relaunch_command(executable=r"C:\repo\.venv\Scripts\pythonw.exe",
                               argv=[r"C:\repo\run_highdeas.py"])

    # The PC's taskbar shortcut runs pythonw run_highdeas.py, and that script
    # is what puts src on the path. A child spawned as `-m highdeas.app`
    # imports nothing and dies without a console to say so — the launch-update
    # that "opened then closed itself".
    assert command == [r"C:\repo\.venv\Scripts\pythonw.exe", r"C:\repo\run_highdeas.py"]


def test_the_listening_sockets_are_dropped_at_the_exec():
    # The exec keeps the process, so every descriptor left inheritable comes with
    # it -- and Werkzeug marks its listening socket that way, since its reloader
    # hands the bound socket to the child. The new image then can't bind the port
    # it exists to serve, dies at startup complaining the address is in use
    # (about itself), and the app is simply gone: on the Mac, a window on a
    # splash screen with no engine under it. Reproduced twice there.
    import socket
    import sys

    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)
    listener.set_inheritable(True)
    try:
        close_inherited_descriptors()

        # Windows never reaches this path -- it respawns through
        # Popen(close_fds=True), which already drops them -- so there the call is
        # a no-op and the socket is left as it was found.
        assert listener.get_inheritable() == (sys.platform == "win32")
    finally:
        listener.close()


def test_dropping_descriptors_leaves_the_standard_streams_alone():
    # stdout and stderr are how a failed relaunch says anything at all; closing
    # them over the exec would make the next failure silent.
    import os

    before = [os.get_inheritable(stream) for stream in (0, 1, 2)]

    close_inherited_descriptors()

    assert [os.get_inheritable(stream) for stream in (0, 1, 2)] == before


def test_a_respawn_sheds_dotenv_values_so_fresh_edits_take_effect():
    from highdeas.update import respawn_environment

    child = respawn_environment(
        {"PYTHONPATH": "src", "NOTESNOOK_INBOX_API_KEY": "stale-key", "PATH": "/bin"},
        dotenv_keys=["NOTESNOOK_INBOX_API_KEY", "HIGHDEAS_STATE_DIR"])

    # load_dotenv never overrides an existing variable, so a .env value that
    # rides the respawn shadows any fresh edit — an updated API key would
    # stay old until a cold start. Launcher-owned variables ride on.
    assert child == {"PYTHONPATH": "src", "PATH": "/bin"}


def test_a_relaunch_tells_the_new_copy_to_wait_for_this_one(monkeypatch):
    # The new copy starts a moment before this one exits and lets go of the
    # one-copy lock, so it has to know to wait rather than hand over and quit.
    import highdeas.update as update

    launched = []
    monkeypatch.setattr(update.sys, "platform", "win32")
    monkeypatch.setattr(update.subprocess, "Popen",
                        lambda command, **kwargs: launched.append(kwargs["env"]))

    def exit_now(code):
        raise SystemExit(code)

    monkeypatch.setattr(update.os, "_exit", exit_now)

    with pytest.raises(SystemExit):
        update._relaunch()

    assert launched[0][update.RELAUNCH_MARK] == "1"
