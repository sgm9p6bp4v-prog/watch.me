#!/usr/bin/perl
use strict;
use warnings;
use Cwd qw(abs_path);
use Errno qw(EAGAIN EINTR EWOULDBLOCK);
use Fcntl qw(O_CREAT O_NOFOLLOW O_NONBLOCK O_WRONLY LOCK_EX LOCK_NB F_SETFD);
use File::Basename qw(dirname);
use POSIX qw(_exit WNOHANG WIFEXITED WEXITSTATUS WIFSIGNALED WTERMSIG
    SIGHUP SIGINT SIGQUIT SIGTERM SIGPIPE);
use Time::HiRes qw(clock_gettime CLOCK_MONOTONIC sleep);

sub fail {
    my ($code, $message) = @_;
    print STDERR "watch-me-iperf: $message\n";
    exit $code;
}

sub monotonic { return clock_gettime(CLOCK_MONOTONIC); }

sub channel_failure {
    my ($timeout) = @_;
    my $readable = '';
    vec($readable, 0, 1) = 1;
    my $ready = select($readable, undef, undef, $timeout);
    return () if $ready == 0 || ($ready < 0 && $! == EINTR);
    return (74, 'cannot monitor SSH stdin') if $ready < 0;
    my $n = sysread(STDIN, my $byte, 1);
    if (!defined $n) {
        return () if $! == EINTR || $! == EAGAIN || $! == EWOULDBLOCK;
        return (74, 'cannot read SSH stdin');
    }
    return $n ? (64, 'unexpected SSH stdin data') : (125, 'SSH stdin closed');
}

sub reap_child {
    my ($pid, $flags) = @_;
    while (1) {
        my $result = waitpid($pid, $flags);
        return $? if $result == $pid;
        return undef if $result == 0;
        next if $! == EINTR;
        fail(71, 'cannot wait for iperf3');
    }
}

sub stop_child {
    my ($pid) = @_;
    kill 'TERM', $pid;
    my $deadline = monotonic() + 0.5;
    while (!defined reap_child($pid, WNOHANG)) {
        my $remaining = $deadline - monotonic();
        if ($remaining <= 0) {
            kill 'KILL', $pid;
            reap_child($pid, 0);
            return;
        }
        sleep($remaining < 0.05 ? $remaining : 0.05);
    }
}

my ($protocol, $direction, $duration, $rate) = ($ENV{SSH_ORIGINAL_COMMAND} // '') =~
    /\Awatch-me-iperf-v1 (TCP|UDP) (send|receive|both) ([1-9][0-9]?) ([1-9][0-9]{0,2})\z/;
fail(64, 'invalid command') unless defined $protocol && $duration <= 30 &&
    $rate <= 200 && ($direction ne 'both' || $rate <= 100);
my $iperf = $ARGV[0];
fail(69, 'expected one absolute path to an executable iperf3') unless
    @ARGV == 1 && $iperf =~ m{\A/} && -f $iperf && -x _;

my @args = ('--client', '192.168.0.241', '--port', '5201',
    '--bind', '192.168.0.8', '--version4', '--time', $duration,
    '--bitrate', "${rate}M", '--interval', '1', '--connect-timeout', '3000',
    '--json-stream', '--json-stream-full-output', '--forceflush');
push @args, '--udp' if $protocol eq 'UDP';
push @args, '--reverse' if $direction eq 'receive';
push @args, '--bidir' if $direction eq 'both';
push @args, '--rcv-timeout', '5000' if $direction ne 'send';

my %signals = (HUP => SIGHUP, INT => SIGINT, QUIT => SIGQUIT, TERM => SIGTERM, PIPE => SIGPIPE);
my $interrupted;
for my $signal (keys %signals) {
    my $code = 128 + $signals{$signal};
    $SIG{$signal} = sub { $interrupted //= $code; };
}
$SIG{CHLD} = 'DEFAULT';

my $runner = abs_path($0) // fail(71, 'cannot locate runner');
my $lock_path = dirname($runner) . '/.qlab-iperf.lock';
sysopen(my $lock, $lock_path, O_CREAT | O_NOFOLLOW | O_NONBLOCK | O_WRONLY, 0600)
    or fail(73, 'cannot open test lock');
fail(73, 'test lock is not a regular file') unless -f $lock;
unless (flock($lock, LOCK_EX | LOCK_NB)) {
    fail(75, 'another test is running') if $! == EWOULDBLOCK || $! == EAGAIN;
    fail(73, 'cannot acquire test lock');
}
# Keep the lock held by iperf3 too if the supervisor is killed abruptly.
fcntl($lock, F_SETFD, 0) or fail(73, 'cannot preserve test lock');

my @failure = channel_failure(0);
fail(@failure) if @failure;
fail($interrupted, 'interrupted') if defined $interrupted;
my $deadline = monotonic() + $duration + 8;
my $pid = fork();
fail(71, 'cannot fork iperf3') unless defined $pid;
if ($pid == 0) {
    $SIG{$_} = 'DEFAULT' for keys %signals;
    _exit($interrupted) if defined $interrupted;
    open(STDIN, '<', '/dev/null') or fail(74, 'cannot isolate iperf3 stdin');
    exec {$iperf} $iperf, @args or fail(126, 'cannot execute iperf3');
}

while (1) {
    if (defined $interrupted) {
        @failure = ($interrupted, 'interrupted');
    } else {
        my $remaining = $deadline - monotonic();
        @failure = $remaining <= 0 ? (124, 'test timed out')
            : channel_failure($remaining < 0.05 ? $remaining : 0.05);
    }
    last if @failure;
    next if defined $interrupted;
    my $status = reap_child($pid, WNOHANG);
    if (defined $status) {
        @failure = channel_failure(0);
        fail(@failure) if @failure;
        fail($interrupted, 'interrupted') if defined $interrupted;
        exit WEXITSTATUS($status) if WIFEXITED($status);
        exit 128 + WTERMSIG($status) if WIFSIGNALED($status);
        fail(71, 'unexpected iperf3 status');
    }
}
stop_child($pid);
fail(@failure);
