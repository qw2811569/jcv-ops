#!/usr/bin/env python3
"""OPS-16 唯讀收集；外層 Assistant 執行，原件只寫指定的新暫存目錄。"""
import argparse
import concurrent.futures
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import subprocess
from urllib.parse import quote

PROJECT = 'jcv-code-dev-20261005'
ACCOUNT = 'joyce.lee@cctech-support.com'
MOLI = '/home/chenkuichen/.local/bin/moli'


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--out', type=Path, required=True)
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=False)
    env = {**os.environ, 'CLOUDSDK_CORE_DISABLE_PROMPTS': '1'}
    receipts = []

    def run(name, argv, timeout=120):
        started = dt.datetime.now(dt.timezone.utc).isoformat()
        try:
            result = subprocess.run(argv, capture_output=True, timeout=timeout, env=env)
            stdout, stderr, rc = result.stdout, result.stderr, result.returncode
        except subprocess.TimeoutExpired as exc:
            stdout, stderr, rc = exc.stdout or b'', exc.stderr or b'', 124
        except OSError as exc:
            stdout, stderr, rc = b'', str(exc).encode(), 127
        (args.out / (name + '.out')).write_bytes(stdout)
        (args.out / (name + '.err')).write_bytes(stderr)
        row = dict(name=name, argv=argv, started=started,
                   finished=dt.datetime.now(dt.timezone.utc).isoformat(), rc=rc,
                   stdout_sha256=hashlib.sha256(stdout).hexdigest())
        receipts.append(row)
        return stdout, rc

    def gc(name, words, fields):
        return run(name, ['gcloud', *words, '--account=' + ACCOUNT,
                         '--project=' + PROJECT, '--quiet', '--format=json(' + fields + ')'])

    run('shared-context-check', ['python3', '/home/chenkuichen/.config/jcv-development/shared-context.py', 'check'])
    run('moli-version', [MOLI, '--version'])
    gc('billing', ['billing', 'projects', 'describe', PROJECT],
       'projectId,billingAccountName,billingEnabled')
    enabled, _ = gc('enabled-services', ['services', 'list', '--enabled'], 'config.name')
    try:
        services = {row['config']['name'] for row in json.loads(enabled)}
    except (ValueError, KeyError, TypeError):
        services = set()

    jobs = [
        ('instances', ['compute', 'instances', 'list'],
         'name,zone,status,lastStartTimestamp,lastStopTimestamp,machineType,disks,networkInterfaces,serviceAccounts.email'),
        ('disks', ['compute', 'disks', 'list'],
         'name,zone,region,sizeGb,type,status,users,creationTimestamp,sourceImage,sourceSnapshot'),
        ('snapshots', ['compute', 'snapshots', 'list'],
         'name,status,storageBytes,storageLocations,sourceDisk,creationTimestamp'),
        ('addresses', ['compute', 'addresses', 'list'],
         'name,address,addressType,ipVersion,status,region,users,purpose,networkTier'),
        ('images', ['compute', 'images', 'list', '--no-standard-images'],
         'name,status,diskSizeGb,archiveSizeBytes,storageLocations,creationTimestamp'),
        ('forwarding-rules', ['compute', 'forwarding-rules', 'list'], 'name,region,IPAddress,loadBalancingScheme'),
        ('backend-services', ['compute', 'backend-services', 'list'], 'name,region,loadBalancingScheme'),
        ('routers', ['compute', 'routers', 'list'], 'name,region,nats'),
        ('vpn-tunnels', ['compute', 'vpn-tunnels', 'list'], 'name,region,status'),
        ('reservations', ['compute', 'reservations', 'list'], 'name,zone,status,specificReservation'),
        ('commitments', ['compute', 'commitments', 'list'], 'name,region,status,plan,resources,startTimestamp,endTimestamp'),
        ('resource-policies', ['compute', 'resource-policies', 'list'], 'name,region,snapshotSchedulePolicy'),
        ('service-accounts', ['iam', 'service-accounts', 'list'], 'email,displayName,disabled'),
        ('custom-roles', ['iam', 'roles', 'list'], 'name,title,stage,deleted'),
        ('project-iam', ['projects', 'get-iam-policy', PROJECT], 'bindings'),
        ('asset-inventory', ['asset', 'search-all-resources', '--scope=projects/' + PROJECT],
         'name,assetType,location,state,createTime,updateTime'),
    ]
    optional = [
        ('storage.googleapis.com', 'buckets', ['storage', 'buckets', 'list'], 'name,location,storageClass'),
        ('sqladmin.googleapis.com', 'sql', ['sql', 'instances', 'list'], 'name,region,state,settings.tier'),
        ('container.googleapis.com', 'gke', ['container', 'clusters', 'list'], 'name,location,status,currentNodeCount'),
        ('run.googleapis.com', 'cloud-run', ['run', 'services', 'list', '--platform=managed'], 'metadata.name,metadata.labels,status.url'),
        ('artifactregistry.googleapis.com', 'artifact-registry', ['artifacts', 'repositories', 'list', '--location=all'], 'name,format,sizeBytes'),
        ('pubsub.googleapis.com', 'pubsub-subscriptions', ['pubsub', 'subscriptions', 'list'], 'name,topic,retentionDuration'),
        ('bigquery.googleapis.com', 'bigquery-assets', ['asset', 'search-all-resources', '--scope=projects/' + PROJECT, '--asset-types=bigquery.googleapis.com/Dataset'], 'name,assetType,location'),
        ('logging.googleapis.com', 'logging-buckets-global', ['logging', 'buckets', 'list', '--location=global'], 'name,retentionDays,lifecycleState'),
    ]
    jobs += [(name, words, fields) for api, name, words, fields in optional if api in services]
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(lambda job: gc(*job), jobs))

    # 只取 GitHub 索引，不下載附件、不讀 secrets、不寫遠端。
    for repo in ('jcv-ops', 'portfolio-dashboard', 'jcv-agent-bridge', 'jcv-podcast', 'jcv-courses'):
        prefix = 'repos/qw2811569/' + repo
        run('gh-' + repo + '-releases', ['gh', 'api', prefix + '/releases?per_page=100',
            '--paginate', '--jq', '.[] | {tag_name,target_commitish,published_at,assets:[.assets[]|{name,size,digest,updated_at}]}'])
        run('gh-' + repo + '-artifacts', ['gh', 'api', prefix + '/actions/artifacts?per_page=100',
            '--paginate', '--jq', '.artifacts[] | {id,name,size_in_bytes,expired,created_at,expires_at,digest,workflow_run}'])
    run('gh-p1-canary-vars', ['gh', 'api', 'repos/qw2811569/portfolio-dashboard/actions/variables?per_page=100',
        '--paginate', '--jq', '.variables[] | select(.name | startswith("JCV_CANARY_")) | {name,value:(if (.value | test("^/|^[0-9a-f]{64}$")) then .value else "REDACTED_NON_PATH_OR_SHA" end)}'])

    pages = {
        'free-program': 'https://cloud.google.com/free/docs/free-cloud-features',
        'billing-disable': 'https://cloud.google.com/billing/docs/how-to/modify-project',
        'billing-close': 'https://cloud.google.com/billing/docs/how-to/close-or-reopen-billing-account',
        'billing-issues': 'https://cloud.google.com/billing/docs/how-to/resolve-issues',
        'stop-instance': 'https://cloud.google.com/compute/docs/instances/stop-start-instance',
        'disk-pricing': 'https://cloud.google.com/compute/disks-image-pricing',
        'ip-pricing': 'https://cloud.google.com/vpc/network-pricing',
        'snapshot-pricing': 'https://cloud.google.com/compute/disks-image-pricing#disk',
        'snapshot-storage': 'https://cloud.google.com/compute/docs/disks/snapshots',
    }
    queries = [
        'site:cloud.google.com free trial ends 30 days resources deleted billing',
        'site:cloud.google.com billing suspended unpaid resources deleted persistent disk',
        'site:cloud.google.com Taiwan asia-east1 balanced persistent disk snapshot price',
        'site:cloud.google.com external IPv4 static unused stopped instance pricing',
        'site:cloud.google.com promotional credits exhausted paid account charges',
        'site:cloud.google.com billing disable reserved IP deleted resources',
    ]
    engines = ('https://search.brave.com/search?q=',
               'https://html.duckduckgo.com/html/?q=', 'https://search.yahoo.com/search?p=')
    search_pages = {'search-' + str(i): engines[i % 3] + quote(query)
                    for i, query in enumerate(queries)}

    def fetch(job):
        name, url = job
        _, rc = run('moli-' + name, [MOLI, 'fetch', '--dump', 'markdown', '--wait-until', 'done', url])
        if rc:
            run('moli-' + name + '-domcontentloaded',
                [MOLI, 'fetch', '--dump', 'markdown', '--wait-until', 'domcontentloaded', url])

    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(fetch, [*search_pages.items(), *pages.items()]))
    (args.out / 'manifest.json').write_text(json.dumps(sorted(receipts, key=lambda x: x['name']), indent=2) + '\n')
    print(json.dumps({'output': str(args.out), 'commands': len(receipts),
                      'failed': [row['name'] for row in receipts if row['rc']]}))


if __name__ == '__main__':
    main()
