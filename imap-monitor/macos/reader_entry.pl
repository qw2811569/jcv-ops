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
#   3. 核准配置與載入相依（只支援 macOS 與唯一核准的 runtime：CLT Python 3.9 framework，見 %APPROVED）：
#      直譯器本體位置、每個架構連結的固定相依、前綴內唯一的標準庫目錄與 landmark、沒有 python39.zip，
#      getpath 會看的位置（本體與 framework dylib 所在目錄及其上一層）都沒有 pyvenv.cfg／Modules/Setup.local／
#      pybuilddir.txt，因此啟動搜尋路徑在 exec 前就確定。前綴內每個 Mach-O 的每個架構都不得有 LC_RPATH、
#      @rpath 相依、LC_DYLD_ENVIRONMENT，dylinker 必須是 /usr/lib/dyld；其餘相依依宣告它的映像展開後，
#      必須是樹內一般檔，或系統封存卷路徑且經 CLT dyld_info 證明在磁碟或 shared cache 中找得到。
#      symlink 逐段解析，每一段都要在樹內。
#   4. 驗過才 exec：/usr/bin/arch -arm64 <python> -I -B -S -c <內嵌 loader> …（只在 Apple Silicon 上；環境只留
#      PATH=/usr/bin:/bin、LANG=C）。啟動設定的查詢目錄必須只能由信任身分寫入。loader 只用
#      標準庫，先核實際載入範圍，再從確切路徑讀入已驗檔案、核 SHA-256 後 compile／exec。
# 任一步不符：stderr 印 `READER_LAUNCH_REFUSED <代碼>`，結束碼 2，不 exec。
#
# 已核准的 SSD 程式樹（HA 12/3 14:0x／15:0x）：本檔所在目錄的實際路徑恰好是 $APPROVED_PROGRAM_PARENT/<40 位小寫
# 十六進位 SHA>，而且所在卷就是以 noowners 掛載在 $APPROVED_PROGRAM_VOLUME 的 apfs 時，入口檔與 bootstrap 的路徑改照
# approved_chain：卷以上各層照信任前提，卷內各層不是 symlink、同一個卷、無延伸 ACL、group／other 不可寫；owner 不當
# 依據（noowners 的 owner 是合成值）。service 模式另在直譯器啟動前算整棵程式樹摘要（與
# reader_bootstrap.program_digest 同一演算法與規則：無 symlink／hard link／特殊檔／__pycache__／.pyc），必須等於
# --program-digest（root 保管的 plist 釘選）才繼續。其他路徑、其他卷一律照舊規則。client 模式不在本例外內。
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
use IO::Select;
use IPC::Open3 qw(open3);
use Symbol qw(gensym);

# service 模式（正式入口）：核准的 LaunchAgent 以 `/usr/bin/env -i PATH=/usr/bin:/bin LANG=C` 啟動本入口，
# 所以 launchd 帶來的環境（含 launchctl setenv、PERL5*、DYLD_*）在 perl 啟動前就被清掉。這裡先核對環境恰好是
# 這兩個值，否則拒絕：入口前生效的環境由核准參數決定、在這裡被證明，而不是取樣。
if (@ARGV && $ARGV[0] eq 'service') {
    my @keys = sort keys %ENV;
    unless (@keys == 2 && $keys[0] eq 'LANG' && $keys[1] eq 'PATH' && $ENV{LANG} eq 'C' && $ENV{PATH} eq '/usr/bin:/bin') {
        print STDERR "READER_LAUNCH_REFUSED environment_not_clean\n";
        exit 2;
    }
}
%ENV = (PATH => '/usr/bin:/bin', LANG => 'C');  # 入口自己呼叫的系統工具也不受呼叫端環境影響
my $HERE = dirname(realpath(__FILE__));
# 已核准 SSD 程式樹的固定位置（與 reader_bootstrap.py 相同；不取自參數或環境）
my $APPROVED_PROGRAM_VOLUME = '/Volumes/JCV-Projects';
my $APPROVED_PROGRAM_PARENT = '/Volumes/JCV-Projects/runtime/jcv-ops';

# 唯一核准的 runtime 配置（最小可驗）：Command Line Tools 的 Python 3.9 framework。啟動搜尋路徑與載入相依在
# exec 前由這個配置決定：直譯器本體位於前綴內固定位置；每個架構都只連結固定三個相依（其中 framework dylib
# 是前綴內的 Python3），Python3 每個架構只連結固定兩個系統相依；任何 Mach-O 都沒有 runpath；前綴內恰好一個
# 標準庫目錄 lib/python3.9（含 landmark os.py 與 lib-dynload），沒有 python39.zip；getpath 會看的位置都沒有
# pyvenv.cfg／Modules/Setup.local／pybuilddir.txt。不符就拒絕，不支援其他 runtime。
my %APPROVED = (
    version    => '3.9',
    executable => 'Resources/Python.app/Contents/MacOS/Python',
    dependencies => join("\n", sort(('/System/Library/Frameworks/CoreFoundation.framework/Versions/A/CoreFoundation',
                                      '@executable_path/../../../../Python3', '/usr/lib/libSystem.B.dylib'))),
    framework_dependencies => join("\n", sort(('/System/Library/Frameworks/CoreFoundation.framework/Versions/A/CoreFoundation',
                                                '/usr/lib/libSystem.B.dylib'))),
);
my $DYLD_INFO = '/Library/Developer/CommandLineTools/usr/bin/dyld_info';

# 直譯器啟動後第一段（也是唯一一段來自檔案以外的）程式碼：只用標準庫。先核實際載入範圍，再從確切路徑
# 讀入已驗檔案、核 SHA-256 與本入口剛算出的值相同，才 compile／exec；不經名稱查找載入任何本地模組。
my $LOADER = <<'PYTHON';
import hashlib, json, os, sys, types
mode, root, prefix, pins = sys.argv[1], sys.argv[2], sys.argv[3], json.loads(sys.argv[4])
def refuse(code):
    sys.stderr.write('READER_LAUNCH_REFUSED ' + code + '\n')
    if mode == 'client':
        print(json.dumps({'error': 'MONITOR_READER_UNAVAILABLE'}))
    sys.exit(2)
if not (sys.flags.isolated and sys.flags.no_site and sys.flags.dont_write_bytecode):
    refuse('runtime_flags')
if any(os.path.realpath(p) != prefix for p in (sys.prefix, sys.exec_prefix, sys.base_prefix, sys.base_exec_prefix)):
    refuse('runtime_prefix')
if any(e and not (os.path.realpath(e) + '/').startswith(prefix + '/') for e in sys.path):
    refuse('runtime_path')
for module in list(sys.modules.values()):
    path = getattr(module, '__file__', None)
    if path and not os.path.realpath(path).startswith(prefix + '/'):
        refuse('runtime_module')
def load(name, as_main=False):
    path = os.path.join(root, name + '.py')
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(fd, 'rb') as handle:
        data = handle.read()
    if hashlib.sha256(data).hexdigest() != pins.get(name):
        refuse('program_digest_mismatch')
    module = types.ModuleType('__main__' if as_main else name)
    module.__file__ = path
    sys.modules['__main__' if as_main else name] = module
    exec(compile(data, path, 'exec'), module.__dict__)
    return module
if mode == 'client':
    load('reader_protocol')
    load('reader_boundary')
    sys.exit(load('reader_client').main(sys.argv[5:]))
sys.argv = [os.path.join(root, 'reader_bootstrap.py')] + sys.argv[5:]
load('reader_bootstrap', as_main=True)
PYTHON
my @HELPERS = ('reader_client.py', 'reader_protocol.py', 'reader_boundary.py');
my %LINUX_TYPES = map { $_ => 1 } qw(ext2 ext3 ext4 xfs btrfs tmpfs);

sub refuse { print STDERR "READER_LAUNCH_REFUSED $_[0]\n"; exit 2; }
# 原型 ($$) 讓條件一律在純量語境求值：否則「… && $x =~ /re/」比對失敗時在串列語境回傳空串列，
# 錯誤代碼會被當成條件而誤判為成立。
sub require_that ($$) { refuse($_[1]) unless $_[0]; }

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

# ---- 外部工具：stdout 與 stderr 一起收，必須正常結束（結束碼 0）；否則以 $code 拒絕 --------------------
sub run_tool {
    my ($code, @command) = @_;
    my ($out, $err) = (gensym(), gensym());
    my $pid = eval { open3(my $in, $out, $err, @command) };
    refuse($code) unless $pid;
    my $select = IO::Select->new($out, $err);
    my (%buffer, $deadline) = ();
    $deadline = time + 60;
    my $fail = sub { kill 'KILL', $pid; waitpid($pid, 0); refuse($code); };
    while ($select->count) {
        $fail->() if time > $deadline;
        for my $handle ($select->can_read(5)) {
            my $got = sysread($handle, my $chunk, 65536);
            $fail->() unless defined $got;   # 讀取錯誤不是 EOF：輸出不完整，拒絕
            if ($got == 0) { $select->remove($handle); next; }
            $buffer{$handle == $out ? 'out' : 'err'} .= $chunk;
        }
    }
    refuse($code) unless waitpid($pid, 0) == $pid;
    my $status = $?;
    # 診斷（stderr）與結果（stdout）分開收：結束碼不是 0、或 stderr 有任何內容，都視為工具失敗。
    refuse($code) unless $status == 0 && ($buffer{err} // '') eq '';
    my $text = $buffer{out} // '';
    refuse($code) unless $text eq '' || substr($text, -1) eq "\n";  # 最後一行不完整：輸出被截斷
    return split /\n/, $text;
}

# ---- 檔案系統所有權 -----------------------------------------------------------------
my %mounts;    # 掛載點 => [類型, 選項]
{
    my $tool = -x '/sbin/mount' ? '/sbin/mount' : '/bin/mount';
    for my $line (run_tool('ownership_not_enforced', $tool)) {
        if ($^O eq 'darwin' && $line =~ /^.* on (.*) \(([^,)]+)((?:, [^)]*)?)\)$/) { $mounts{$1} = [$2, $3]; }
        elsif ($line =~ /^\S+ on (.*) type (\S+) \(([^)]*)\)$/) { $mounts{$1} = [$2, $3]; }
        else { refuse('ownership_not_enforced'); }  # 認不得的輸出：無法完整判讀
    }
    refuse('ownership_not_enforced') unless %mounts;
}
my %fs_checked;
sub require_ownership_enforced {
    my ($path, $dev) = @_;
    return if $fs_checked{$dev};
    my @lines = run_tool('ownership_not_enforced', '/bin/df', '-P', $path);
    refuse('ownership_not_enforced') unless @lines == 2 && $lines[0] =~ /^Filesystem\s/;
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
sub require_no_acl {
    my ($path, $recursive, $code, $deny_only_ok) = @_;
    my @args = $^O eq 'darwin' ? ($recursive ? ('-lReAn') : ('-lden')) : ($recursive ? ('-lRAn') : ('-ldn'));
    # 查不到（ls 失敗或有錯誤輸出、沒有輸出）就當作無法證明沒有 ACL：拒絕。
    my @lines = run_tool($code, '/bin/ls', @args, $path);
    # 完整驗證輸出結構：只允許長格式的項目行（權限欄後只可有 @ 表示 xattr；Linux 另可有 . 表示 SELinux），
    # 遞迴時另可有空行、total 行與目錄標頭。ACL 行（「 0: …」）、權限欄後的 +、或任何認不得的行都拒絕。
    # 另外核對覆蓋：遞迴時回傳 ls 實際列出的項目（相對路徑；symlink 為「名稱 -> 目標」），呼叫端逐項比對走訪結果。
    my $marker = $^O eq 'darwin' ? '@?' : '[.]?';
    my $entry = qr/^[-dlbcps][-rwxsStT]{9}$marker +\d+ +\d+ +\d+ +\d+ +\S+ +\S+ +\S+ (.+)$/;
    require_that(@lines > 0, $code);
    if ($recursive) {
        my (%listed, $current) = ();
        $current = '';
        for my $line (@lines) {
            next if $line eq '' || $line =~ /^total \d+$/;
            if ($line =~ m{^(/.*):$}) {
                my $dir = $1;
                if ($dir eq $path) { $current = ''; next; }  # GNU ls 也為起點目錄印標頭
                require_that(index($dir, "$path/") == 0, $code);
                $current = substr($dir, length($path) + 1) . '/';
                next;
            }
            require_that($line =~ $entry, $code);
            my $key = $current . $1;
            require_that(!$listed{$key}, $code);
            $listed{$key} = 1;
        }
        return \%listed;
    }
    if ($deny_only_ok && $^O eq 'darwin') {
        # 核准用途的嚴格祖先（HA 12/5 08:3x；與 reader_bootstrap.ancestor_acl_kind 同一規則）：沒有 ACL，或 `ls -lden`
        # 列出的每一項都是 deny。權限欄後可有 @ 或 +；項目行必須是「 <序號>: <UUID> [inherited ]deny <權限>」，序號從 0
        # 連號；allow、認不得的行、標了 + 卻沒有項目行，都拒絕。
        my $relaxed = qr/^[-dlbcps][-rwxsStT]{9}[\@+]? +\d+ +\d+ +\d+ +\d+ +\S+ +\S+ +\S+ (.+)$/;
        require_that(@lines >= 1 && $lines[0] =~ $relaxed && $1 eq $path, $code);
        my $plus = $lines[0] =~ /^\S{10}\+/;
        my $hex = '[0-9A-Fa-f]';
        my $ace = qr/^ (\d+): ${hex}{8}-${hex}{4}-${hex}{4}-${hex}{4}-${hex}{12} (?:inherited )?deny [a-z_,]+$/;
        for my $index (1 .. $#lines) {
            require_that($lines[$index] =~ $ace && $1 == $index - 1, $code);
        }
        require_that(!$plus || @lines > 1, $code);
        return undef;
    }
    require_that(@lines == 1 && $lines[0] =~ $entry && $1 eq $path, $code);
    return undef;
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
# $anchor（只給核准用途：--python 的 --python-prefix、runtime 前綴本身）：anchor 的嚴格祖先接受只含 deny 項的延伸 ACL；
# anchor 本身與以下照舊拒任何延伸 ACL。
sub trusted_chain {
    my ($path, $code, $anchor) = @_;
    require_that($path =~ m{^/} && (realpath($path) // '') eq $path, $code);
    my @parts = grep { length } split m{/}, $path;
    my $relaxed = 0;
    if (defined $anchor) {
        require_that($anchor =~ m{^/} && ($path eq $anchor || index($path, "$anchor/") == 0), $code);
        $relaxed = scalar(grep { length } split m{/}, $anchor);
    }
    for my $i (0 .. scalar @parts) {
        my $p = '/' . join('/', @parts[0 .. $i - 1]);
        my @st = trusted_entry($p, $i == scalar @parts, $code);
        require_that(!S_ISLNK($st[2]), $code);
        require_no_acl($p, 0, $code, $i < $relaxed);
    }
}

# ---- 已核准的 SSD 程式樹（noowners 核准卷）-------------------------------------------------
# 位置相符且所在卷是 noowners 掛載的核准卷才回 1；位置相符但卷執行所有權時回 0（照一般規則）。
sub approved_program_tree {
    my ($root) = @_;
    return 0 unless $^O eq 'darwin' && dirname($root) eq $APPROVED_PROGRAM_PARENT
        && File::Basename::basename($root) =~ /\A[0-9a-f]{40}\z/ && (realpath($root) // '') eq $root;
    my @lines = run_tool('program_untrusted', '/bin/df', '-P', $root);
    refuse('program_untrusted') unless @lines == 2 && $lines[0] =~ /^Filesystem\s/;
    my $mount = (split /\s+/, $lines[-1], 6)[5] // '';
    my $entry = $mounts{$mount} or refuse('program_untrusted');
    return 0 unless $mount eq $APPROVED_PROGRAM_VOLUME;
    my ($type, $options) = @$entry;
    return $type eq 'apfs' && $options =~ /\bnoowners\b/ ? 1 : 0;
}
my $APPROVED_DEV;
sub approved_volume_dev {
    return $APPROVED_DEV if defined $APPROVED_DEV;
    my @st = lstat($APPROVED_PROGRAM_VOLUME) or refuse('program_untrusted');
    require_that(S_ISDIR($st[2]), 'program_untrusted');
    $APPROVED_DEV = $st[0];
    return $APPROVED_DEV;
}
# 核准卷內一項：不是 symlink、同一個卷、group／other 不可寫（無 sticky 例外）、無延伸 ACL（由呼叫端查）。owner 不看。
sub approved_entry {
    my ($path, $code) = @_;
    my @st = lstat($path) or refuse($code);
    require_that(!S_ISLNK($st[2]) && $st[0] == approved_volume_dev() && !($st[2] & 022), $code);
    return @st;
}
sub approved_chain {
    my ($path, $code) = @_;
    require_that($path =~ m{^/} && (realpath($path) // '') eq $path && index($path, "$APPROVED_PROGRAM_PARENT/") == 0, $code);
    my @parts = grep { length } split m{/}, $path;
    for my $i (0 .. scalar @parts) {
        my $p = '/' . join('/', @parts[0 .. $i - 1]);
        my @st;
        if (inside($p, $APPROVED_PROGRAM_VOLUME)) {
            @st = approved_entry($p, $code);
            require_that($i == scalar @parts || S_ISDIR($st[2]), $code);
        } else {
            @st = trusted_entry($p, 0, $code);
            require_that(!S_ISLNK($st[2]), $code);
        }
        require_no_acl($p, 0, $code);
    }
}
sub approved_file {
    my ($path, $sha, $code, $digest_code) = @_;
    approved_chain($path, $code);
    my @st = lstat($path);
    require_that(S_ISREG($st[2]) && $st[3] == 1, $code);
    require_that(sha_file($path) eq $sha, $digest_code) if defined $sha;
}
# 整棵程式樹的摘要（與 reader_bootstrap.program_digest 同一演算法）：每項走 approved_entry，只收目錄與單一連結的一般檔；
# symlink、特殊檔、__pycache__、.pyc／.pyo、hard link 拒絕（program_tree_invalid）；ACL 由 ls 遞迴查核並逐項對應。
sub approved_program_digest {
    my ($root) = @_;
    approved_chain($root, 'program_untrusted');
    my $listed = require_no_acl($root, 1, 'program_untrusted');
    my (%walked, $walk);
    my $text = '';
    $walk = sub {
        my ($dir, $prefix) = @_;
        opendir(my $dh, $dir) or refuse('program_untrusted');
        my @names = sort grep { $_ ne '.' && $_ ne '..' } readdir $dh;
        closedir $dh;
        for my $name (@names) {
            my $path = "$dir/$name";
            my $relative = $prefix . $name;
            my @l = lstat($path) or refuse('program_untrusted');
            refuse('program_tree_invalid') if S_ISLNK($l[2]);
            my @st = approved_entry($path, 'program_untrusted');
            refuse('program_untrusted') unless $listed->{$relative};  # ACL 查核沒涵蓋這個項目
            $walked{$relative} = 1;
            if (S_ISDIR($st[2])) {
                refuse('program_tree_invalid') if $name eq '__pycache__';
                $walk->($path, "$relative/");
            } elsif (S_ISREG($st[2])) {
                refuse('program_tree_invalid') if $name =~ /\.py[co]\z/ || $st[3] != 1;
                $text .= "$relative\0" . sha_file($path) . "\n";
            } else {
                refuse('program_tree_invalid');
            }
        }
    };
    $walk->($root, '');
    refuse('program_untrusted') unless keys(%walked) == keys(%$listed);
    return Digest::SHA::sha256_hex($text);
}

sub sha_file { my ($path) = @_; my $d = Digest::SHA->new(256); $d->addfile($path, 'b') or refuse('runtime_invalid'); return $d->hexdigest; }

# ---- symlink 逐段解析 ----------------------------------------------------------------------
sub inside { my ($path, $root) = @_; return $path eq $root || index($path, "$root/") == 0; }

# 從 $base（已在樹內）逐段走 $relative：每一段（含 `..` 之後的位置）都必須在樹內且存在；途中遇到 symlink
# 就以 resolve_within 同樣解析（最多 16 層）。回傳最後的實際路徑。
sub walk_within {
    my ($root, $base, $relative, $depth) = @_;
    for my $part (split m{/}, $relative) {
        next if $part eq '' || $part eq '.';
        if ($part eq '..') {
            $base = dirname($base);
            refuse('runtime_symlink_outside') unless inside($base, $root);
            next;
        }
        my $candidate = "$base/$part";
        refuse('runtime_symlink_outside') unless inside($candidate, $root);
        if (-l $candidate) {
            $base = resolve_within($root, $candidate, $depth + 1);
        } else {
            refuse('runtime_symlink_outside') unless -e $candidate;
            $base = $candidate;
        }
    }
    return $base;
}

# 解析 symlink $link：絕對目標必須以樹根開頭，之後從樹根逐段走；相對目標從 symlink 所在目錄逐段走。
sub resolve_within {
    my ($root, $link, $depth) = @_;
    refuse('runtime_symlink_outside') if $depth > 16;
    my $target = readlink($link) // refuse('runtime_symlink_outside');
    if ($target =~ m{^/}) {
        refuse('runtime_symlink_outside') unless index($target, "$root/") == 0;
        return walk_within($root, $root, substr($target, length($root) + 1), $depth);
    }
    return walk_within($root, dirname($link), $target, $depth);
}

# ---- Mach-O 載入相依（exec 前封閉 runtime 的載入範圍）---------------------------------------
# 固定 runtime 不需要 runpath：核准配置的任何 Mach-O、任何架構都不得有 LC_RPATH、@rpath 相依或
# LC_DYLD_ENVIRONMENT，dylinker 必須是 /usr/lib/dyld。這樣 dyld 的解析只剩 @executable_path／@loader_path
# 與絕對路徑，不需要模擬依賴鏈上的 runpath 搜尋。每個架構（fat 檔的每個 slice）分開判讀。
our @MACHO;
my %DYLIB_COMMANDS = map { $_ => 1 } (0xc, 0x20, 0x80000018, 0x8000001f, 0x80000023);
my $LC_RPATH = 0x8000001c;
my $LC_LOAD_DYLINKER = 0xe;
my $LC_DYLD_ENVIRONMENT = 0x27;

sub read_bytes {
    my ($fh, $offset, $length) = @_;
    seek($fh, $offset, 0) or return undef;
    my $got = read($fh, my $buffer, $length);
    return defined $got && $got == $length ? $buffer : undef;
}

sub is_macho {
    # 三種結果分開：確定是 Mach-O（1）、確定不是（0）；開檔、讀取失敗或短讀（讀到的少於應有的）無法分類，直接拒絕。
    my ($path) = @_;
    open(my $fh, '<:raw', $path) or refuse('runtime_dependency_unreadable');
    my $size = -s $fh;
    refuse('runtime_dependency_unreadable') unless defined $size;
    my $want = $size < 4 ? $size : 4;
    my $magic = '';
    if ($want > 0) {
        my $got = sysread($fh, $magic, $want);
        refuse('runtime_dependency_unreadable') unless defined $got && $got == $want;
    }
    close $fh;
    return 0 if $want < 4;   # 不到 4 bytes：確定不是 Mach-O
    # SDK（mach-o/loader.h、mach-o/fat.h）定義的所有 magic 都算 Mach-O（含反位元組序的 MH_CIGAM／MH_CIGAM_64、
    # FAT_CIGAM／FAT_CIGAM_64）；macho_slices 只解析核准配置會出現的格式，其餘已知格式在那裡拒絕，不會被跳過。
    my $be = unpack('N', $magic);
    return (grep { $be == $_ } 0xcafebabe, 0xcafebabf, 0xbebafeca, 0xbfbafeca,
                               0xfeedface, 0xfeedfacf, 0xcefaedfe, 0xcffaedfe) ? 1 : 0;
}

# 回傳每個 slice 的 { cpu, filetype, deps => [...], rpaths => [...], dylinkers => [...], environment => N }。
sub macho_slices {
    my ($path) = @_;
    open(my $fh, '<:raw', $path) or refuse('runtime_dependency_unreadable');
    my $head = read_bytes($fh, 0, 8) // refuse('runtime_dependency_unreadable');
    my @offsets;
    my $be = unpack('N', substr($head, 0, 4));
    # 已知但不支援的格式（反位元組序的 fat 標頭）：無法照核准格式解析，拒絕
    refuse('runtime_architecture') if $be == 0xbebafeca || $be == 0xbfbafeca;
    if ($be == 0xcafebabe || $be == 0xcafebabf) {
        my $count = unpack('N', substr($head, 4, 4));
        refuse('runtime_dependency_unreadable') if $count < 1 || $count > 16;
        my $size = $be == 0xcafebabe ? 20 : 32;
        my $file_size = -s $fh;
        for my $i (0 .. $count - 1) {
            my $arch = read_bytes($fh, 8 + $i * $size, $size) // refuse('runtime_dependency_unreadable');
            my ($cpu, $subtype) = unpack('N N', substr($arch, 0, 8));
            my ($offset, $length) = $be == 0xcafebabe ? unpack('N N', substr($arch, 8, 8))
                : (unpack('N', substr($arch, 8, 4)) * 4294967296 + unpack('N', substr($arch, 12, 4)),
                   unpack('N', substr($arch, 16, 4)) * 4294967296 + unpack('N', substr($arch, 20, 4)));
            refuse('runtime_dependency_unreadable') if $offset < 8 + $count * $size || $offset + $length > $file_size;
            push @offsets, [$offset, $cpu, $subtype, $length];
        }
    } else {
        push @offsets, [0, undef, undef, -s $fh];
    }
    my @slices;
    for my $item (@offsets) {
        my ($base, $fat_cpu, $fat_subtype, $length) = @$item;
        refuse('runtime_dependency_unreadable') if $length < 32;
        my $header = read_bytes($fh, $base, 32) // refuse('runtime_dependency_unreadable');
        my $magic = unpack('V', substr($header, 0, 4));
        # 反位元組序（big-endian）的 Mach-O：已知但不支援，拒絕（Apple Silicon 的映像都是 little-endian）
        refuse('runtime_architecture') if $magic == 0xcefaedfe || $magic == 0xcffaedfe;
        refuse('runtime_dependency_unreadable') unless $magic == 0xfeedface || $magic == 0xfeedfacf;
        my ($cpu, $subtype) = unpack('V V', substr($header, 4, 8));
        # fat 表記載的架構必須與 slice 本身的 header 一致。
        refuse('runtime_architecture') if defined $fat_cpu && ($fat_cpu != $cpu || $fat_subtype != $subtype);
        my ($filetype, $ncmds, $sizeofcmds) = unpack('V V V', substr($header, 12, 12));
        refuse('runtime_dependency_unreadable') if $ncmds > 4096 || $sizeofcmds > 16 * 1024 * 1024;
        my $header_size = $magic == 0xfeedfacf ? 32 : 28;
        # header 與 load commands 必須整段落在這個 slice 的範圍內（不讀到別的 slice 或檔尾之外）。
        refuse('runtime_dependency_unreadable') if $header_size + $sizeofcmds > $length;
        my $at = $base + $header_size;
        my $commands = read_bytes($fh, $at, $sizeofcmds) // refuse('runtime_dependency_unreadable');
        refuse('runtime_dependency_unreadable') unless length($commands) == $sizeofcmds;
        my %slice = (cpu => $cpu, subtype => $subtype & 0x00ffffff, filetype => $filetype, deps => [], rpaths => [],
                     dylinkers => [], environment => 0);
        my $position = 0;
        my $align = $magic == 0xfeedfacf ? 8 : 4;
        for (1 .. $ncmds) {
            refuse('runtime_dependency_unreadable') if $position + 8 > length $commands;
            my ($cmd, $cmdsize) = unpack('V V', substr($commands, $position, 8));
            # 每條 load command：至少 8 bytes、依架構對齊、完整落在 sizeofcmds 內
            refuse('runtime_dependency_unreadable')
                if $cmdsize < 8 || $cmdsize % $align || $position + $cmdsize > length $commands;
            if ($DYLIB_COMMANDS{$cmd} || $cmd == $LC_RPATH || $cmd == $LC_LOAD_DYLINKER || $cmd == $LC_DYLD_ENVIRONMENT) {
                my $minimum = $DYLIB_COMMANDS{$cmd} ? 24 : 12;  # dylib_command／其餘含字串的指令的固定欄位長度
                refuse('runtime_dependency_unreadable') if $cmdsize < $minimum;
                my $name_offset = unpack('V', substr($commands, $position + 8, 4));
                refuse('runtime_dependency_unreadable') if $name_offset < $minimum || $name_offset >= $cmdsize;
                my $name = substr($commands, $position + $name_offset, $cmdsize - $name_offset);
                refuse('runtime_dependency_unreadable') unless $name =~ s/\0.*//s && length $name;  # 必須在指令內以 NUL 結尾
                if ($cmd == $LC_RPATH) { push @{ $slice{rpaths} }, $name }
                elsif ($cmd == $LC_LOAD_DYLINKER) { push @{ $slice{dylinkers} }, $name }
                elsif ($cmd == $LC_DYLD_ENVIRONMENT) { $slice{environment}++ }
                else { push @{ $slice{deps} }, $name }
            }
            $position += $cmdsize;
        }
        refuse('runtime_dependency_unreadable') unless $position == $sizeofcmds;  # 逐條消耗的總長必須恰好等於 sizeofcmds
        push @slices, \%slice;
    }
    close $fh;
    return \@slices;
}

# 系統封存卷上的路徑（/usr/lib、/System/Library）視為作業系統的一部分；其餘一律要在 runtime 樹內、存在。
sub system_path { my ($p) = @_; return $p =~ m{^/(usr/lib|System/Library)/} && $p !~ m{/\.\./}; }

sub expand_loader_paths {
    my ($name, $executable, $loader) = @_;
    $name =~ s{^\@executable_path}{dirname($executable)}e;
    $name =~ s{^\@loader_path}{dirname($loader)}e;   # 宣告該相依的映像本身所在目錄
    return $name;
}

# 沒有 runpath 時，dyld 的解析是確定的：@executable_path／@loader_path 展開後的單一路徑，或絕對路徑。
# 回傳 ('system', 路徑) 或 ('tree', 實際路徑)；其餘拒絕。
sub resolve_dependency {
    my ($root, $executable, $loader, $name) = @_;
    refuse('runtime_rpath_present') if $name =~ m{^\@rpath/};
    my $candidate = expand_loader_paths($name, $executable, $loader);
    return ('system', $candidate) if system_path($candidate);
    refuse('runtime_dependency_outside') unless index($candidate, "$root/") == 0 && -e $candidate;
    my $real = walk_within($root, $root, substr($candidate, length($root) + 1), 0);
    refuse('runtime_dependency_outside') unless -f $real && !-l $real;
    return ('tree', $real);
}

# 以 Command Line Tools 的 dyld_info 證明每個系統相依在磁碟或 dyld shared cache 裡找得到（工具本身先驗信任前提）。
# 核准配置只在 Apple Silicon 以 arm64 執行（exec 時以 /usr/bin/arch -arm64 強制），只需證明 arm64 的相依。
# 以 Command Line Tools 的 dyld_info（先驗它的路徑信任前提）證明每個系統相依在磁碟或 arm64 的 dyld shared cache
# 裡找得到。dyld_info 找不到時仍以結束碼 0 結束，所以要求：管線正常關閉、結束碼 0、沒有任何錯誤行、每個路徑
# 都有一行「路徑 [arm64 或 arm64e]:」。任何一項不成立都視為查核失敗。
sub system_present {
    my (@paths) = @_;
    return unless @paths;
    trusted_file($DYLD_INFO, undef, 'runtime_dependency_unverifiable', undef);
    # 只需要證明「dyld 找得到每個系統路徑」（在磁碟或 shared cache），所以查固定格式的 -platform 區段，而不是
    # 長度不定的相依清單：每個請求的路徑恰好一段、每段恰好四行，可逐段確認完成：
    #   「路徑 [arm64|arm64e]:」「    -platform:」「        platform     minOS      sdk」「 <macOS 平台> <版本> <版本>」
    # 下一段的標頭或輸出結尾（工具結束碼 0、讀到 EOF、最後一行完整）才算該段結束。其餘任何一行都拒絕。
    my @lines = run_tool('runtime_dependency_unverifiable', $DYLD_INFO, '-arch', 'arm64', '-platform', @paths);
    my %requested = map { $_ => 1 } @paths;
    my %found;
    refuse('runtime_dependency_unverifiable') unless @lines % 4 == 0;
    for (my $i = 0; $i < @lines; $i += 4) {
        my ($head, $label, $columns, $value) = @lines[$i .. $i + 3];
        my $ok = $head =~ /^(\/\S+) \[(arm64e?)\]:$/ && $requested{$1} && !$found{$1};
        my $path = $1;
        $ok &&= $label eq '    -platform:' && $columns =~ /^ {8}platform +minOS +sdk$/
            && $value =~ m{^ *(?:macOS|zippered\(macOS/Catalyst\)) +\d+(?:\.\d+)* +\d+(?:\.\d+)* *$};
        unless ($ok) {
            print STDERR "READER_LAUNCH_DETAIL unexpected dyld_info output near line " . ($i + 1) . "\n";
            refuse('runtime_dependency_unverifiable');
        }
        $found{$path} = 1;
    }
    for my $path (@paths) {
        next if $found{$path};
        print STDERR "READER_LAUNCH_DETAIL system dependency not found: $path\n";
        refuse('runtime_dependency_unverifiable');
    }
}

# 樹內相依的目標也要能被 arm64 的映像載入：必須是有 arm64 slice 的 Mach-O dylib（MH_DYLIB）。
my %TARGET_CHECKED;
sub require_arm64_dylib {
    my ($path) = @_;
    return if $TARGET_CHECKED{$path};
    refuse('runtime_architecture') unless is_macho($path);
    my @arm64 = grep { $_->{cpu} == 0x0100000c } @{ macho_slices($path) };
    refuse('runtime_architecture') unless @arm64 == 1 && $arm64[0]{filetype} == 6 && $arm64[0]{subtype} <= 1;
    $TARGET_CHECKED{$path} = 1;
}

# 回傳 { 檔案 => [每個 slice 排序後的相依清單（以 \n 連接）] }，供核准配置逐架構比對。
sub check_runtime_dependencies {
    my ($root, $executable, $verify_system) = @_;
    my (%system, %references);
    for my $file (@MACHO) {
        for my $slice (@{ macho_slices($file) }) {
            # 每個架構都不得有 runpath、@rpath 相依、dyld 環境、外來 dylinker；相依目標的解析與系統查核只對
            # 實際執行的 arm64（CPU_TYPE_ARM64）。
            refuse('runtime_rpath_present') if @{ $slice->{rpaths} } || (grep { m{^\@rpath/} } @{ $slice->{deps} });
            refuse('runtime_dyld_environment') if $slice->{environment};
            refuse('runtime_dylinker') if (grep { $_ ne '/usr/lib/dyld' } @{ $slice->{dylinkers} });
            # MH_EXECUTE：它自己執行時 @executable_path 指向它自己；dylib／bundle 載入到核准的 Python 時是它。
            my $main = $slice->{filetype} == 2 ? $file : $executable;
            my %unique = map { $_ => 1 } @{ $slice->{deps} };
            push @{ $references{$file} }, join("\n", sort keys %unique);
            next unless $slice->{cpu} == 0x0100000c;
            $references{"$file\0arm64"} = join("\n", sort keys %unique);
            for my $name (sort keys %unique) {
                my ($kind, $path) = resolve_dependency($root, $main, $file, $name);
                $system{$path} = 1 if $kind eq 'system';
                require_arm64_dylib($path) if $kind eq 'tree';
            }
        }
        # 每個 Mach-O 都要恰好一個 arm64 slice（核准配置在 arm64 上執行；extension 也由 arm64 行程載入）。
        refuse('runtime_architecture') unless (grep { $_->{cpu} == 0x0100000c && $_->{subtype} <= 1 } @{ macho_slices($file) }) == 1
            && (grep { $_->{cpu} == 0x0100000c } @{ macho_slices($file) }) == 1;
    }
    system_present(sort keys %system) if $verify_system;
    return \%references;
}

# CPython 3.9 framework 的啟動搜尋（Modules/getpath.c）只看這些位置：已載入的 framework dylib 所在目錄
# （前綴）與直譯器本體所在目錄，以及它們的上一層。這些位置都不得有 pyvenv.cfg、Modules/Setup.local、
# pybuilddir.txt；標準庫 landmark 與 lib-dynload 在前綴內，沒有 python39.zip。
sub check_approved_configuration {
    my ($prefix, $python, $references) = @_;
    my $version = $APPROVED{version};
    require_that((File::Basename::basename($prefix) eq $version) && $python eq "$prefix/$APPROVED{executable}", 'runtime_not_approved');
    my @executable_slices = @{ $references->{$python} || [] };
    require_that(@executable_slices && !(grep { $_ ne $APPROVED{dependencies} } @executable_slices), 'runtime_not_approved');
    my @dylib_slices = @{ $references->{"$prefix/Python3"} || [] };
    require_that(@dylib_slices && !(grep { $_ ne $APPROVED{framework_dependencies} } @dylib_slices), 'runtime_not_approved');
    require_that(-f "$prefix/Python3" && !-l "$prefix/Python3", 'runtime_not_approved');
    require_that(defined $references->{"$python\0arm64"} && defined $references->{"$prefix/Python3\0arm64"}, 'runtime_not_approved');
    opendir(my $lib, "$prefix/lib") or refuse('runtime_not_approved');
    my @stdlib = grep { /^python[0-9]/ } readdir $lib;
    closedir $lib;
    require_that(join(',', sort @stdlib) eq "python$version", 'runtime_not_approved');
    require_that(-f "$prefix/lib/python$version/os.py" && -d "$prefix/lib/python$version/lib-dynload", 'runtime_not_approved');
    (my $zip = "python$version") =~ s/\.//;
    require_that(!-e "$prefix/lib/$zip.zip", 'runtime_not_approved');
    for my $directory (dirname($python), dirname(dirname($python)), $prefix, dirname($prefix)) {
        # 啟動設定的查詢目錄必須只能由信任身分寫入（不適用 sticky 例外），這樣「現在不存在」到 Python 啟動時
        # 仍成立；再確認三種設定檔都不存在。
        my @st = lstat($directory);
        require_that(@st && S_ISDIR($st[2]) && $trusted{$st[4]} && !($st[2] & 022), 'runtime_search_path_writable');
        require_ownership_enforced($directory, $st[0]);
        # 前綴的上一層是前綴的嚴格祖先：只含 deny 項可接受（同 trusted_chain）；其餘三處在前綴之內，照舊
        require_no_acl($directory, 0, 'runtime_search_path_writable', $directory eq dirname($prefix));
        for my $name ('pyvenv.cfg', 'Modules', 'pybuilddir.txt') {
            require_that(!-e "$directory/$name" && !-l "$directory/$name", 'runtime_not_approved');
        }
    }
}

# ---- runtime 前綴摘要（與 reader_bootstrap.runtime_digest 相同）------------------------
sub runtime_digest {
    my ($root) = @_;
    trusted_chain($root, 'runtime_untrusted', $root);  # 前綴的嚴格祖先可只含 deny；前綴與整棵樹照舊
    my $listed = require_no_acl($root, 1, 'runtime_untrusted');
    my %walked;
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
            my $target = S_ISLNK($mode) ? (readlink($path) // refuse('runtime_untrusted')) : undef;
            my $key = defined $target ? "$relative -> $target" : $relative;
            refuse('runtime_untrusted') unless $listed->{$key};  # ACL 查核沒涵蓋這個項目：無法證明沒有 ACL
            $walked{$key} = 1;
            if (S_ISLNK($mode)) {
                resolve_within($root, $path, 0);  # 逐段解析：每一段都要在樹內、存在
                $text .= "$relative\0link:$target\n";
            } elsif (S_ISDIR($mode)) {
                trusted_entry($path, 0, 'runtime_untrusted');
                $walk->($path, "$relative/");
            } elsif (S_ISREG($mode)) {
                $text .= "$relative\0" . sha_file($path) . "\n";
                push @MACHO, $path if is_macho($path);
            } else {
                refuse('runtime_untrusted');
            }
        }
    };
    $walk->($root, '');
    refuse('runtime_untrusted') unless keys(%walked) == keys(%$listed);  # 兩邊項目必須一一對應
    return Digest::SHA::sha256_hex($text);
}

sub trusted_file {
    my ($path, $sha, $code, $digest_code, $anchor) = @_;
    trusted_chain($path, $code, $anchor);
    my @st = lstat($path);
    require_that(S_ISREG($st[2]), $code);
    require_that(sha_file($path) eq $sha, $digest_code) if defined $sha;
}

# ---- 驗證 -------------------------------------------------------------------------------
if ($mode eq 'digest') {  # 安裝卡與測試用：只印 runtime 前綴摘要（同樣先驗信任前提；給 --python 時一併核載入相依）
    my $digest = runtime_digest(single('--path'));
    my @executable = values_of('--python');
    check_runtime_dependencies(single('--path'), $executable[0], $^O eq 'darwin') if @executable;
    print "$digest\n";
    exit 0;
}
refuse('platform_unsupported') unless $^O eq 'darwin';  # 載入相依只會判讀 Mach-O：其他平台無法證明，拒絕
{   # 核准配置只在 Apple Silicon（arm64）上、以 arm64 執行
    my @machine = run_tool('platform_unsupported', '/usr/bin/uname', '-m');
    refuse('platform_unsupported') unless @machine == 1 && $machine[0] eq 'arm64' && -x '/usr/bin/arch';
}
my $APPROVED_TREE = approved_program_tree($HERE);
if ($APPROVED_TREE) { approved_file(realpath(__FILE__), undef, 'entry_untrusted', undef); }
else { trusted_file(realpath(__FILE__), undef, 'entry_untrusted', undef); }
require_that(index($python, "$prefix/") == 0, 'runtime_invalid');
trusted_file($python, single('--python-sha256'), 'runtime_untrusted', 'runtime_digest_mismatch', $prefix);
require_that(runtime_digest($prefix) eq single('--python-prefix-digest'), 'runtime_digest_mismatch');
# 載入相依（dyld 規則）與核准配置（啟動搜尋路徑）都在 exec 前證明。
check_approved_configuration($prefix, $python, check_runtime_dependencies($prefix, $python, 1));

my (%pins, @argv);
if ($mode eq 'service') {
    my $script = "$HERE/reader_bootstrap.py";
    if ($APPROVED_TREE) {
        approved_file($script, single('--bootstrap-sha256'), 'program_untrusted', 'program_digest_mismatch');
        # 已核准的 SSD 程式樹：owner 不是依據，直譯器啟動前先證明整棵樹（含本檔與相依）等於外部釘選。
        require_that(approved_program_digest($HERE) eq single('--program-digest'), 'program_digest_mismatch');
    } else {
        trusted_file($script, single('--bootstrap-sha256'), 'program_untrusted', 'program_digest_mismatch');
    }
    $pins{reader_bootstrap} = single('--bootstrap-sha256');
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
        my $sha = sha_file($path);
        $text .= "$name\0$sha\n";
        (my $module = $name) =~ s/\.py$//;
        $pins{$module} = $sha;
    }
    require_that(Digest::SHA::sha256_hex($text) eq single('--helper-digest'), 'helper_digest_mismatch');
    # helper 目錄不得有任何 bytecode 快取：直譯器只執行剛驗過的來源。
    opendir(my $hd, $HERE) or refuse('helper_untrusted');
    my @cached = grep { $_ eq '__pycache__' || /\.py[co]$/ } readdir $hd;
    closedir $hd;
    require_that(!@cached, 'helper_untrusted');
    @argv = @rest;
}
my $pins_json = '{' . join(',', map { "\"$_\":\"$pins{$_}\"" } sort keys %pins) . '}';
%ENV = (PATH => '/usr/bin:/bin', LANG => 'C');
exec { '/usr/bin/arch' } ('/usr/bin/arch', '-arm64', $python, '-I', '-B', '-S', '-c', $LOADER, $mode, $HERE, $prefix, $pins_json, @argv)
    or refuse('exec_failed');
