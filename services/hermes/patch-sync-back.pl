#!/usr/bin/perl
use strict; use warnings;

my $file = "/home/hermes/.hermes/hermes-agent/tools/environments/ssh.py";
open(my $fh, '<', $file) or die "open: $!";
my $src = do { local $/; <$fh> };
close $fh;

my $old = <<'OLD';
        ssh_cmd = self._build_ssh_command() + [
            f"tar cf - --exclude='*.sock' -C / {shlex.quote(rel_base)}"]
OLD

my $new = <<'NEW';
        sync_subdirs = ' '.join(shlex.quote(f'{rel_base}/{d}') for d in ('skills', 'credentials', 'cache'))
        ssh_cmd = self._build_ssh_command() + [
            f"tar cf - --exclude='*.sock' --ignore-failed-read -C / {sync_subdirs}"]
NEW

if (index($src, $old) == -1) {
    die "PATCH FAILED: pattern not found\n";
}

my $count = 0;
$count++ while $src =~ s/\Q$old\E/$new/;

open(my $out, '>', $file) or die "write: $!";
print $out $src;
close $out;

print "PATCHED OK ($count replacement(s))\n";
