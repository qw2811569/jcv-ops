#!/usr/bin/env python3
"""Serve and check two short-lived TCP endpoints controlled by the Mac owner."""
import argparse
import errno
import ipaddress
import json
import os
import re
import selectors
import socket
import stat
import sys
import uuid

PRIVATE = tuple(ipaddress.ip_network(net) for net in
                ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))
PROXY_KEYS = {"ftp_proxy", "http_proxy", "https_proxy", "no_proxy", "all_proxy"}


def private_ip(address):
    ip = ipaddress.IPv4Address(address)
    if any(ip in net for net in PRIVATE) and ip not in ipaddress.ip_network("192.168.5.0/24"):
        return str(ip)
    raise ValueError("請使用與 Lima 網段不重疊的私人 IPv4")


def serve(address):
    stamp = str(uuid.uuid4())
    with (socket.socket(socket.AF_INET, socket.SOCK_STREAM) as loopback,
          socket.socket(socket.AF_INET, socket.SOCK_STREAM) as lan,
          selectors.DefaultSelector() as selector):
        for listener, endpoint in ((loopback, ("127.0.0.1", 18091)), (lan, (address, 443))):
            listener.bind(endpoint)
            listener.listen(8)
            selector.register(listener, selectors.EVENT_READ)
        if os.getuid() == 0:
            # Keep only the already-open sockets after binding the low port.
            uid, gid = int(os.environ["SUDO_UID"]), int(os.environ["SUDO_GID"])
            if not uid or not gid:
                raise ValueError("請從一般管理員帳號用 sudo 啟動")
            os.setgroups([])
            os.setgid(gid)
            os.setuid(uid)
        print(f"測試服務已就緒  IP={address}  ID={stamp}", flush=True)
        while True:
            for key, _ in selector.select():
                with key.fileobj.accept()[0] as client:
                    try:
                        client.settimeout(1)
                        client.sendall((stamp + "\n").encode("ascii"))
                    except OSError:
                        pass


def check(address, port, stamp, blocked):
    try:
        with socket.create_connection((address, port), timeout=3) as connection:
            if blocked:
                raise ValueError("應該拒絕的 TCP 連線卻成功")
            with connection.makefile("rb") as stream:
                if stream.readline(64) != (stamp + "\n").encode("ascii"):
                    raise ValueError("連到的服務不是本輪測試端點")
    except OSError as error:
        if blocked and (isinstance(error, TimeoutError) or error.errno in
                        (errno.ECONNREFUSED, errno.EHOSTUNREACH, errno.ENETUNREACH,
                         errno.EACCES, errno.EPERM)):
            print(f"PASS TCP {address}:{port} 已拒絕")
            return
        raise
    print(f"PASS TCP {address}:{port} 本輪服務可達")


def check_proxy_env():
    if any(key.lower() in PROXY_KEYS and value for key, value in os.environ.items()):
        raise ValueError("登入或執行環境有 proxy 設定")


def check_apt(lines):
    for line in lines:
        key, _, value = line.strip().partition(" ")
        parts = key.lower().split("::")
        if not parts or parts[0] != "acquire":
            continue
        if any(part in ("proxy-auto-detect", "proxyautodetect") for part in parts):
            if value.strip().rstrip(";").strip('"'):
                raise ValueError("APT 啟用了 proxy 自動偵測")
        elif "proxy" in parts:
            if value.strip().rstrip(";").strip('"').upper() not in ("", "DIRECT"):
                raise ValueError("APT 設定了 proxy")


def check_system_env(lines):
    for line in lines:
        match = re.match(r"^\s*(?:export\s+)?(\w+)\s*=\s*(.*)$", line)
        if match and match[1].lower() in PROXY_KEYS and match[2].strip() not in ("", '""', "''"):
            raise ValueError("系統環境留有 proxy 設定")


def check_host_ips(lines):
    local = (*PRIVATE, ipaddress.ip_network("127.0.0.0/8"), ipaddress.ip_network("169.254.0.0/16"))
    addresses = [ipaddress.IPv4Address(line.strip()) for line in lines if line.strip()]
    if not addresses or any(not any(address in net for net in local) for address in addresses):
        raise ValueError("Mac 的 IPv4 介面超出本輪私人網段範圍")


def registration_id(name, path=".runner"):
    with open(path, encoding="utf-8-sig") as file:
        registration = json.load(file)
    runner_id = registration["agentId"]
    if registration["agentName"] != name or type(runner_id) is not int or runner_id <= 0:
        raise ValueError("runner 登記讀回不符")
    return runner_id


def confirmed_runner(path, name):
    if not re.fullmatch(r"/private/tmp/ops39-confirm\.[A-Za-z0-9]{8}", path):
        raise ValueError("請使用核對後印出的確認檔位置")
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(descriptor, "r", encoding="utf-8") as file:
        info = os.fstat(file.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o222:
            raise ValueError("確認檔須由管理員交付且唯讀")
        confirmation = json.load(file)
    if confirmation["runnerName"] != name:
        raise ValueError("確認檔與本輪 clone 名稱不符")
    run_id, runner_id = confirmation["runId"], confirmation["runnerId"]
    if (type(run_id) is not int or run_id <= 0 or type(runner_id) is not int or runner_id <= 0
            or not re.fullmatch(r"[0-9a-f]{32}", confirmation["requestId"])):
        raise ValueError("確認檔缺少有效的派工或 runner 識別")
    return run_id, runner_id


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    address = commands.add_parser("private-ip")
    address.add_argument("address", type=private_ip)
    server = commands.add_parser("serve")
    server.add_argument("address", type=private_ip)
    client = commands.add_parser("check")
    client.add_argument("address")
    client.add_argument("port", type=int)
    client.add_argument("stamp", type=uuid.UUID)
    client.add_argument("--blocked", action="store_true")
    registration = commands.add_parser("runner-id")
    registration.add_argument("name")
    registration.add_argument("path", nargs="?", default=".runner")
    confirmation = commands.add_parser("confirmed-runner")
    confirmation.add_argument("path")
    confirmation.add_argument("name")
    for name in ("proxy-env", "apt-proxy", "system-proxy", "host-ips"):
        commands.add_parser(name)
    args = parser.parse_args()
    try:
        if args.command == "serve":
            serve(args.address)
        elif args.command == "private-ip":
            print(args.address)
        elif args.command == "check":
            check(args.address, args.port, str(args.stamp), args.blocked)
        elif args.command == "proxy-env":
            check_proxy_env()
        elif args.command == "apt-proxy":
            check_apt(sys.stdin)
        elif args.command == "system-proxy":
            check_system_env(sys.stdin)
        elif args.command == "runner-id":
            print(registration_id(args.name, args.path))
        elif args.command == "confirmed-runner":
            print(*confirmed_runner(args.path, args.name))
        else:
            check_host_ips(sys.stdin)
    except (OSError, ValueError, KeyError, TypeError) as error:
        print(str(error), file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
