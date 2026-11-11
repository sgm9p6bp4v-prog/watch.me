import json
import os
from pathlib import Path
import select
import shutil
import signal
import subprocess
import time

import pytest


RUNNER = Path(__file__).resolve().parents[1] / "watch_me/remote/qlab_iperf_runner.pl"
VALID = "watch-me-iperf-v1 TCP send 1 1"
FAKE = r'''#!/usr/bin/perl
use strict;
use warnings;
use JSON::PP qw(encode_json);

my $mode = $ENV{FAKE_IPERF_MODE};
if ($mode eq 'wait' || $mode eq 'ignore-term') {
    $SIG{TERM} = sub {
        print STDERR "fake received TERM\n";
        exit 0 if $mode eq 'wait';
    };
}
my $n = sysread(STDIN, my $byte, 1);
die 'child stdin is not isolated' unless defined $n && $n == 0;
$| = 1;
print encode_json({argv => \@ARGV, pid => $$}), "\n";
if ($mode eq 'signal') {
    kill 'TERM', $$;
} elsif ($mode eq 'error') {
    print STDERR "fake error\n";
    exit 23;
} elsif ($mode ne 'success') {
    sleep 1 while 1;
}
'''


@pytest.fixture
def runner(tmp_path):
    script = tmp_path / RUNNER.name
    shutil.copyfile(RUNNER, script)
    binary = tmp_path / "fake iperf3; no shell"
    binary.write_text(FAKE, encoding="ascii")
    binary.chmod(0o700)
    pending = set()

    def start(command=VALID, *, mode="success", args=None, stdin=subprocess.PIPE):
        env = {"FAKE_IPERF_MODE": mode}
        if command is not None:
            env["SSH_ORIGINAL_COMMAND"] = command
        proc = subprocess.Popen(
            ["/usr/bin/perl", str(script), *(args if args is not None else [str(binary)])],
            env=env,
            cwd=tmp_path,
            stdin=stdin,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=True,
        )
        pending.add(proc)
        return proc

    def finish(proc, timeout=4):
        # communicate() closes stdin, so wait before collecting output.
        proc.wait(timeout=timeout)
        if proc.stdin is not None and proc.stdin.closed:
            proc.stdin = None
        stdout, stderr = proc.communicate(timeout=2)
        pending.remove(proc)
        return proc.returncode, stdout, stderr

    yield start, finish, binary
    for proc in pending:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        proc.wait(timeout=2)
        for stream in (proc.stdin, proc.stdout, proc.stderr):
            if stream is not None:
                stream.close()


@pytest.mark.parametrize("command", [
    None, "", "watch-me-iperf-v2 TCP send 1 1", "watch-me-iperf-v1 tcp send 1 1",
    "watch-me-iperf-v1 TCP SEND 1 1", "watch-me-iperf-v1 TCP send 0 1",
    "watch-me-iperf-v1 TCP send 31 1", "watch-me-iperf-v1 TCP send 01 1",
    "watch-me-iperf-v1 TCP send 1 0", "watch-me-iperf-v1 TCP send 1 201",
    "watch-me-iperf-v1 UDP both 1 101", "watch-me-iperf-v1 TCP send 1 001",
    "watch-me-iperf-v1 TCP send +1 1", "watch-me-iperf-v1 TCP send 1 -1",
    "watch-me-iperf-v1 TCP send \u0661 1", "watch-me-iperf-v1 TCP send 1 1.0",
    "watch-me-iperf-v1 TCP\u00a0send 1 1", "watch-me-iperf-v1 TCP\tsend 1 1",
    VALID.replace(" send ", "  send "), " " + VALID, VALID + " ", VALID + "\n",
    VALID + "\r\n", VALID + " --client 127.0.0.1", VALID + "; exit 0",
])
def test_rejects_invalid_commands(runner, command):
    start, finish, _ = runner
    code, out, err = finish(start(command))
    assert (code, out) == (64, b"")
    assert b"invalid command" in err


@pytest.mark.parametrize("protocol,direction,duration,rate,extra", [
    ("TCP", "send", 1, 1, []),
    ("TCP", "receive", 30, 200, ["--reverse", "--rcv-timeout", "5000"]),
    ("TCP", "both", 5, 100, ["--bidir", "--rcv-timeout", "5000"]),
    ("UDP", "send", 30, 200, ["--udp"]),
    ("UDP", "receive", 1, 1, ["--udp", "--reverse", "--rcv-timeout", "5000"]),
    ("UDP", "both", 30, 100, ["--udp", "--bidir", "--rcv-timeout", "5000"]),
])
def test_exact_argv(runner, protocol, direction, duration, rate, extra):
    start, finish, _ = runner
    code, out, err = finish(start(f"watch-me-iperf-v1 {protocol} {direction} {duration} {rate}"))
    assert (code, err) == (0, b"")
    assert json.loads(out)["argv"] == [
        "--client", "192.168.0.241", "--port", "5201", "--bind", "192.168.0.8",
        "--version4", "--time", str(duration), "--bitrate", f"{rate}M", "--interval", "1",
        "--connect-timeout", "3000", "--json-stream", "--json-stream-full-output",
        "--forceflush", *extra,
    ]


def test_requires_one_absolute_executable(runner, tmp_path):
    start, finish, binary = runner
    non_executable = tmp_path / "not-executable"
    non_executable.touch()
    for args in ([], [binary.name], [str(tmp_path)], [str(non_executable)],
                 [str(tmp_path / "missing")], [str(binary), "--help"]):
        code, out, err = finish(start(args=args))
        assert (code, out) == (69, b"")
        assert b"absolute path" in err


def test_exec_failure_is_not_success(runner, tmp_path):
    start, finish, _ = runner
    bad = tmp_path / "bad-interpreter"
    bad.write_text(f"#!{tmp_path / 'missing'}\n", encoding="ascii")
    bad.chmod(0o700)
    code, out, err = finish(start(args=[str(bad)]))
    assert (code, out) == (126, b"")
    assert b"cannot execute iperf3" in err


@pytest.mark.parametrize("mode,expected", [("error", 23), ("signal", 128 + signal.SIGTERM)])
def test_propagates_iperf_status(runner, mode, expected):
    start, finish, _ = runner
    code, out, err = finish(start(mode=mode))
    assert code == expected
    assert json.loads(out)["pid"] > 0
    assert err == (b"fake error\n" if mode == "error" else b"")


def child_pid(proc):
    readable, _, _ = select.select([proc.stdout], [], [], 3)
    assert readable, "fake iperf3 did not start"
    return json.loads(proc.stdout.readline())["pid"]


def assert_reaped(pid):
    with pytest.raises(ProcessLookupError):
        os.kill(pid, 0)


def test_closed_stdin_prevents_launch(runner):
    start, finish, _ = runner
    code, out, err = finish(start(stdin=subprocess.DEVNULL))
    assert (code, out) == (125, b"")
    assert b"SSH stdin closed" in err


def test_unexpected_stdin_prevents_launch(runner, tmp_path):
    start, finish, _ = runner
    data = tmp_path / "unexpected-input"
    data.write_bytes(b"x")
    with data.open("rb") as stream:
        code, out, err = finish(start(stdin=stream))
    assert (code, out) == (64, b"")
    assert b"unexpected SSH stdin data" in err


def test_ssh_disconnect_terminates_child(runner):
    start, finish, _ = runner
    proc = start(mode="wait")
    pid = child_pid(proc)
    proc.stdin.close()
    code, _, err = finish(proc)
    assert code == 125
    assert b"fake received TERM" in err and b"SSH stdin closed" in err
    assert_reaped(pid)


def test_unexpected_bytes_kill_unresponsive_child(runner):
    start, finish, _ = runner
    proc = start(mode="ignore-term")
    pid = child_pid(proc)
    proc.stdin.write(b"x")
    proc.stdin.flush()
    code, _, err = finish(proc)
    assert code == 64
    assert b"fake received TERM" in err and b"unexpected SSH stdin data" in err
    assert_reaped(pid)


def test_signal_cancels_and_releases_lock(runner):
    start, finish, _ = runner
    proc = start(mode="wait")
    pid = child_pid(proc)
    busy, out, err = finish(start())
    assert (busy, out) == (75, b"")
    assert b"another test is running" in err
    proc.terminate()
    code, _, err = finish(proc)
    assert code == 128 + signal.SIGTERM
    assert b"fake received TERM" in err and b"interrupted" in err
    assert_reaped(pid)
    assert finish(start())[0] == 0


def test_lock_does_not_follow_symlinks(runner, tmp_path):
    start, finish, binary = runner
    lock = tmp_path / ".qlab-iperf.lock"
    lock.symlink_to(binary)
    code, out, err = finish(start())
    assert (code, out) == (73, b"")
    assert b"cannot open test lock" in err
    assert binary.read_text(encoding="ascii") == FAKE


def test_timeout_terminates_and_kills_unresponsive_child(runner):
    start, finish, _ = runner
    started = time.monotonic()
    proc = start(mode="ignore-term")
    pid = child_pid(proc)
    code, _, err = finish(proc, timeout=12)
    assert 8.9 <= time.monotonic() - started < 13
    assert code == 124
    assert b"fake received TERM" in err and b"test timed out" in err
    assert_reaped(pid)
