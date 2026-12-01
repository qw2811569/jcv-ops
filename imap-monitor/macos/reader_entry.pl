#!/usr/bin/perl
# OPS-53 reader 續段：直譯器啟動「之前」的信任入口。
#
# 由作業系統內建、受系統卷封存保護的 /usr/bin/perl 執行（只用 perl 核心模組，外部只呼叫系統的
# /bin/ls、/bin/df、/sbin/mount 或 /bin/mount）。在任何 Python 程式碼載入前，先驗：
#   1. --python 本體、--python-prefix 整棵 runtime（標準庫、extension、framework）：每一項的 owner 在
#      信任集合、group／other 不可寫、沒有延伸 ACL（`ls -e`）、所在檔案系統執行所有權（macOS：apfs
#      且沒有 noowners；Linux：ext2-4／xfs／btrfs／tmpfs）；symlink 的實際目標必須存在且在樹內；
#      整棵摘要等於 --python-prefix-digest（與 reader_bootstrap.runtime_digest 同一演算法）；本體 SHA-256
#      等於 --python-sha256。
#   2. 要執行的 Python 檔：service 模式是 reader_bootstrap.py（SHA 等於 --bootstrap-sha256）；client 模式
#      是 requester helper 三檔（reader_client.py、reader_protocol.py、reader_boundary.py，摘要等於
#      --helper-digest）。本檔與這些檔的每一層路徑同樣驗信任前提。
#   3. 驗過才 exec：<python> -I -B <檔> <參數>（環境只留 PATH=/usr/bin:/bin、LANG=C）。
# 任一步不符：stderr 印 `READER_LAUNCH_REFUSED <代碼>`，結束碼 2，不 exec。
#
# 用法：
#   /usr/bin/perl reader_entry.pl service <reader_bootstrap.py 的全部參數> --bootstrap-sha256 <sha>
#   /usr/bin/perl reader_entry.pl client --trusted-uid U... --python P --python-sha256 S --python-prefix X
#       --python-prefix-digest D --helper-digest H -- <reader_client.py 的參數>
#   /usr/bin/perl reader_entry.pl digest --trusted-uid U... --path <runtime 前綴>   （只印摘要）
use strict;
use warnings;
use Cwd qw(realpath);
use Digest::SHA;
use Fcntl qw(:mode);
use File::Basename qw(dirname);

my $HERE = dirname(realpath(__FILE__));
my @HELPERS = ('reader_client.py', 'reader_protocol.py', 'reader_boundary.py');
my %LINUX_TYPES = map { $_ => 1 } qw(ext2 ext3 ext4 xfs btrfs tmpfs);

sub refuse { print STDERR "READER_LAUNCH_REFUSED $_[0]\n"; exit 2; }
sub require_that { refuse($_[1]) unless $_[0]; }

# ---- 參數 -----------------------------------------------------------------------------
my $mode = shift @ARGV // '';
refuse('arguments_invalid') unless $mode eq 'service' || $mode eq 'client' || $mode eq 'digest';
my (@own, @rest);
if ($mode eq 'client') {
    while (@ARGV) { my $a = shift @ARGV; last if $a eq '--'; push @own, $a; }
    @rest = @ARGV;
} else {
    @own = @ARGV;
}
sub values_of { my ($name) = @_; my @v; for my $i (0 .. $#own - 1) { push @v, $own[$i + 1] if $own[$i] eq $name } return @v; }
sub single { my @v = values_of($_[0]); refuse('arguments_invalid') unless @v == 1; return $v[0]; }

my @uids = values_of('--trusted-uid');
refuse('trusted_uids_invalid') unless @uids && !grep { !/^[0-9]+$/ || $_ == 99 } @uids;
my %trusted = map { $_ => 1 } @uids;
my ($python, $prefix);
unless ($mode eq 'digest') {
    $python = single('--python');
    $prefix = single('--python-prefix');
}

# ---- 檔案系統所有權 -----------------------------------------------------------------
my %mounts;    # 掛載點 => [類型, 選項]
{
    my $tool = -x '/sbin/mount' ? '/sbin/mount' : '/bin/mount';
    open(my $fh, '-|', $tool) or refuse('ownership_not_enforced');
    while (my $line = <$fh>) {
        chomp $line;
        if ($^O eq 'darwin' && $line =~ /^.* on (.*) \(([^,)]+)((?:, [^)]*)?)\)$/) { $mounts{$1} = [$2, $3]; }
        elsif ($line =~ /^\S+ on (.*) type (\S+) \(([^)]*)\)$/) { $mounts{$1} = [$2, $3]; }
    }
    close $fh;
}
my %fs_checked;
sub require_ownership_enforced {
    my ($path, $dev) = @_;
    return if $fs_checked{$dev};
    open(my $fh, '-|', '/bin/df', '-P', $path) or refuse('ownership_not_enforced');
    my @lines = <$fh>;
    close $fh;
    my @fields = split /\s+/, $lines[-1] // '', 6;
    my $mount = $fields[5] // '';
    chomp $mount;
    my $entry = $mounts{$mount} or refuse('ownership_not_enforced');
    my ($type, $options) = @$entry;
    if ($^O eq 'darwin') { require_that($type eq 'apfs' && $options !~ /\bnoowners\b/, 'ownership_not_enforced'); }
    else { require_that($LINUX_TYPES{$type}, 'ownership_not_enforced'); }
    $fs_checked{$dev} = 1;
}

# ---- 延伸 ACL ---------------------------------------------------------------------------
sub has_acl_lines {
    my ($fh) = @_;
    my ($found, $lines) = (0, 0);
    while (my $l = <$fh>) {
        $lines++;
        $found = 1 if $l =~ /^\s*\d+: / || $l =~ /^[-dlbcps][-rwxsStT]{9}\+/;
    }
    return ($found, $lines);
}
sub require_no_acl {
    my ($path, $recursive, $code) = @_;
    my @args = $^O eq 'darwin' ? ($recursive ? ('-lReAn') : ('-lden')) : ($recursive ? ('-lRAn') : ('-ldn'));
    open(my $fh, '-|', '/bin/ls', @args, $path) or refuse($code);
    my ($found, $lines) = has_acl_lines($fh);
    my $closed = close $fh;
    # 查不到（ls 失敗、沒有輸出）就當作無法證明沒有 ACL：拒絕。
    require_that($closed && $? == 0 && $lines > 0 && !$found, $code);
}

# ---- 單一項目與路徑鏈的信任前提 -------------------------------------------------------
sub trusted_entry {
    my ($path, $last, $code) = @_;
    my @st = lstat($path) or refuse($code);
    my ($dev, $mode, $uid) = @st[0, 2, 4];
    require_that($trusted{$uid}, $code);
    require_ownership_enforced(S_ISLNK($mode) ? dirname($path) : $path, $dev);
    return @st if S_ISLNK($mode);
    if ($mode & 022) {
        require_that(S_ISDIR($mode) && ($mode & S_ISVTX) && $uid == 0 && !$last, $code);
    }
    return @st;
}
sub trusted_chain {
    my ($path, $code) = @_;
    require_that($path =~ m{^/} && (realpath($path) // '') eq $path, $code);
    my @parts = grep { length } split m{/}, $path;
    for my $i (0 .. scalar @parts) {
        my $p = '/' . join('/', @parts[0 .. $i - 1]);
        my @st = trusted_entry($p, $i == scalar @parts, $code);
        require_that(!S_ISLNK($st[2]), $code);
        require_no_acl($p, 0, $code);
    }
}

sub sha_file { my ($path) = @_; my $d = Digest::SHA->new(256); $d->addfile($path, 'b') or refuse('runtime_invalid'); return $d->hexdigest; }

# ---- runtime 前綴摘要（與 reader_bootstrap.runtime_digest 相同）------------------------
sub runtime_digest {
    my ($root) = @_;
    trusted_chain($root, 'runtime_untrusted');
    require_no_acl($root, 1, 'runtime_untrusted');
    my $text = '';
    my $walk;
    $walk = sub {
        my ($dir, $prefix) = @_;
        opendir(my $dh, $dir) or refuse('runtime_untrusted');
        my @names = sort grep { $_ ne '.' && $_ ne '..' } readdir $dh;
        closedir $dh;
        for my $name (@names) {
            my $path = "$dir/$name";
            my $relative = $prefix . $name;
            my @st = trusted_entry($path, 1, 'runtime_untrusted');
            my $mode = $st[2];
            if (S_ISLNK($mode)) {
                my $target = readlink($path) // refuse('runtime_untrusted');
                # 絕對目標直接解析；相對目標相對於 symlink 所在目錄。
                my $resolved = realpath($target =~ m{^/} ? $target : dirname($path) . '/' . $target);
                require_that(defined $resolved && index($resolved, "$root/") == 0 && -e $resolved, 'runtime_symlink_outside');
                $text .= "$relative\0link:$target\n";
            } elsif (S_ISDIR($mode)) {
                trusted_entry($path, 0, 'runtime_untrusted');
                $walk->($path, "$relative/");
            } elsif (S_ISREG($mode)) {
                $text .= "$relative\0" . sha_file($path) . "\n";
            } else {
                refuse('runtime_untrusted');
            }
        }
    };
    $walk->($root, '');
    return Digest::SHA::sha256_hex($text);
}

sub trusted_file {
    my ($path, $sha, $code, $digest_code) = @_;
    trusted_chain($path, $code);
    my @st = lstat($path);
    require_that(S_ISREG($st[2]), $code);
    require_that(sha_file($path) eq $sha, $digest_code) if defined $sha;
}

# ---- 驗證 -------------------------------------------------------------------------------
if ($mode eq 'digest') {  # 安裝卡與測試用：只印 runtime 前綴摘要（同樣先驗信任前提）
    print runtime_digest(single('--path')), "\n";
    exit 0;
}
trusted_file(realpath(__FILE__), undef, 'entry_untrusted', undef);
require_that(index($python, "$prefix/") == 0, 'runtime_invalid');
trusted_file($python, single('--python-sha256'), 'runtime_untrusted', 'runtime_digest_mismatch');
require_that(runtime_digest($prefix) eq single('--python-prefix-digest'), 'runtime_digest_mismatch');

my ($script, @argv);
if ($mode eq 'service') {
    $script = "$HERE/reader_bootstrap.py";
    trusted_file($script, single('--bootstrap-sha256'), 'program_untrusted', 'program_digest_mismatch');
    @argv = @own;
    # --bootstrap-sha256 只給本入口用，不轉交。
    my @filtered;
    for (my $i = 0; $i <= $#argv; $i++) { if ($argv[$i] eq '--bootstrap-sha256') { $i++; next; } push @filtered, $argv[$i]; }
    @argv = @filtered;
} else {
    my $text = '';
    for my $name (@HELPERS) {
        my $path = "$HERE/$name";
        trusted_file($path, undef, 'helper_untrusted', undef);
        $text .= "$name\0" . sha_file($path) . "\n";
    }
    require_that(Digest::SHA::sha256_hex($text) eq single('--helper-digest'), 'helper_digest_mismatch');
    # helper 目錄不得有任何 bytecode 快取：直譯器只執行剛驗過的來源。
    opendir(my $hd, $HERE) or refuse('helper_untrusted');
    my @cached = grep { $_ eq '__pycache__' || /\.py[co]$/ } readdir $hd;
    closedir $hd;
    require_that(!@cached, 'helper_untrusted');
    $script = "$HERE/reader_client.py";
    @argv = ('--runtime-prefix', $prefix, @rest);
}
%ENV = (PATH => '/usr/bin:/bin', LANG => 'C');
exec { $python } ($python, '-I', '-B', '-S', $script, @argv) or refuse('exec_failed');
