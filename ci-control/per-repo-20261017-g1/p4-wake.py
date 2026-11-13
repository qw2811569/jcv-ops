#!/usr/bin/python3
"""P4 VM lane 永久停用；保留舊呼叫介面，不能靠 job／ref／變數重新開啟。"""
REPO = 'qw2811569/jcv-courses'
NAME = 'jcv-ci-1-p4'
LABELS = {'self-hosted', 'linux', 'x64', 'jcv-ci-1', 'p4'}


def matches(job):
    return False


def demand(run):
    # 不查 GitHub，故任何 queued job（含 fork PR）都不構成 VM 需求。
    return []


def guarded_demand(wake):
    return []


def serial(wake, op, token=None):
    # 連直接呼叫也拒絕；不建立 serial transport、不接收或傳送 token。
    raise RuntimeError('P4 VM lane disabled')


def admit(wake, jobs, hours):
    # 忽略外部傳入的 jobs；不 mint registration token、不登記 runner。
    return None
