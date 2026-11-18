"""OPS-23 fixed read-only STOP probe. No locks, child processes, imports of P4, or writes."""
import argparse
import gzip
import io
import re

ATTEMPTS = {
    '0b69d1b1-5a93-495b-9bec-908f2d668555': (
        '74f525a964ddcfdf9bed71c7669cc731d735caaa81d1d815e5f5fd42c64485d8',
        'e5d235a3780d1ef9d53c910c93d65840f3ab08bef0c89b03b4e4d2e47fcd0115'),
    'ad5847a7-77b6-497d-82c5-46c21c69f6d1': (
        '0dfebc628eda99ad3a10dac841273e3205cef9db2037f70e58694513d047b785',
        'd3935fe9579986b1a0ba9de699681607afe9526cfeb1dff72181f83747e38023'),
    'a856630d-4420-4b06-9872-e48ff1740516': (
        'f23dc532cf6ffd6c868850f1a05519e71d1658fdf6f46194b0ba7fb7e07a12ca',
        '049d2ce8196601f2ac8091d314773a71c99dce66a8a4000b0f9f10143d6a14e1'),
}
FULL_ATTEMPT, EARLY_ATTEMPT, _ = ATTEMPTS
MAX_JSON = 32 * 1024**2


def json_bytes(path, limit=MAX_JSON):
    require(facts(path).get('bytes', limit + 1) <= limit, 'probe_file_limit')
    raw = read(path)
    require(len(raw) <= limit, 'probe_file_limit')
    return raw, json.loads(raw)


def instant(value):
    result = datetime.fromisoformat(value.replace('Z', '+00:00'))
    require(result.tzinfo is not None, 'probe_timestamp_offset')
    return result


def field(value, name):
    present = isinstance(value, dict) and name in value
    raw = value.get(name) if present else None
    if raw is not None and not isinstance(raw, (str, bool, int, float)):
        return {'present': present, 'value': None, 'omitted': 'NON_SCALAR_FIELD_NOT_EXPORTED'}
    require(not isinstance(raw, str) or len(raw) <= 4096, 'probe_field_limit')
    # Private STOP projections already use the producer's safe catalogue. Do not
    # release obvious credential/transport strings from an optional older failure.
    if isinstance(raw, str) and re.search(r'https?://|Bearer\s|(?:token|password|api[_-]?key|authorization)\s*[=:]', raw, re.I):
        return {'present': present, 'value': None, 'omitted': 'SENSITIVE_TEXT_NOT_EXPORTED'}
    return {'present': present, 'value': raw}


def errors(value):
    result = []
    for name, node in [('root', value), ('report', value.get('report'))]:
        if not isinstance(node, dict):
            continue
        for suffix, item in [('', node), ('.stopDetail', node.get('stopDetail')),
                             ('.error', node.get('error')), ('.failure', node.get('failure'))]:
            if not isinstance(item, dict):
                continue
            row = {'location': name + suffix, **{key: field(item, key) for key in ['message', 'code', 'subcase', 'reasonCode', 'gate']},
                   'cause.message': field(item.get('cause'), 'message')}
            if isinstance(item.get('missingReason'), dict):
                row['missingReason'] = {key: field(item['missingReason'], key) for key in ['message', 'code', 'subcase']}
            result.append(row)
    return result


def critical_codes(judgment):
    representatives, peers = set(), set()
    for row in judgment['directions']:
        representatives.add(row['representative']['code'])
        valuation = row['valuation']
        if valuation['method'] == 'pb' and valuation['pb']['mode'] != 'fixed':
            peers.add(valuation['pb']['peer']['code'])
    require(all(re.fullmatch('[0-9]{4}', code) for code in representatives | peers), 'probe_stock_code')
    return sorted(representatives), sorted(peers), sorted(representatives | peers)


def urls(date):
    require(re.fullmatch('2026-11-18', date or ''), 'probe_fixed_trade_date')
    return {
        'TWSE-close': 'https://www.twse.com.tw/exchangeReport/MI_INDEX?response=json&date=20261118&type=ALLBUT0999',
        'TPEx-close': 'https://www.tpex.org.tw/www/zh-tw/afterTrading/dailyQuotes?date=2026/11/18&response=json',
        'TWSE-profile': 'https://openapi.twse.com.tw/v1/opendata/t187ap03_L',
        'TPEx-profile': 'https://www.tpex.org.tw/openapi/v1/mopsfin_t187ap03_O',
    }


def selected_indices(indices, attempt):
    start, finish, report = attempt['start'], attempt['finish'], attempt['finish']['report']
    allowed = urls(report['date'])
    direct = {(row.get('url'), row.get('rawSha256')) for row in (report.get('endpoints') or [])}
    result = []
    for index in indices:
        source = next((name for name, url in allowed.items() if index['url'] == url), None)
        if source is None:
            continue
        reference = (index['url'], index['sha256']) in direct
        timed = instant(start['startedAt']) <= instant(index['fetchedAt']) <= instant(finish['finishedAt'])
        if reference or timed:
            result.append({**index, 'source': source,
                           'association': 'DIRECT_REPORT_ENDPOINT' if reference else 'FETCH_TIME_WITHIN_ATTEMPT_NOT_DIRECT_BINDING'})
    return result


def raw_document(index):
    digest = index['sha256']
    require(re.fullmatch('[a-f0-9]{64}', digest), 'probe_raw_sha_path')
    path = DATA / 'raw' / (digest + '.json.gz')
    require(facts(path).get('bytes', MAX_JSON + 1) <= MAX_JSON, 'probe_compressed_limit')
    compressed = read(path)
    require(len(compressed) <= MAX_JSON, 'probe_compressed_limit')
    with gzip.GzipFile(fileobj=io.BytesIO(compressed)) as stream:
        raw = stream.read(MAX_JSON + 1)
    require(len(raw) <= MAX_JSON and len(raw) == index['bytes'] and sha(raw) == digest, 'probe_raw_content_sha')
    return json.loads(raw), sha(compressed)


def close_rows(doc, market, codes):
    code_field = '證券代號' if market == 'TWSE' else '代號'
    tables = doc.get('tables', []) if isinstance(doc, dict) else []
    table = next((item for item in tables if isinstance(item, dict) and code_field in item.get('fields', [])
                  and any(isinstance(name, str) and name.startswith('收盤') for name in item['fields'])), None)
    if table is None:
        return []
    fields, result = table['fields'], []
    for row in table['data']:
        require(isinstance(row, list), 'probe_close_row_shape')
        position = fields.index(code_field)
        if position >= len(row) or str(row[position]) not in codes:
            continue
        cells = {}
        for name in ['漲跌(+/-)', '漲跌價差', '漲跌']:
            values = {name: row[fields.index(name)]} if name in fields and fields.index(name) < len(row) else {}
            cells[name] = field(values, name)
        result.append({'code': str(row[position]), **cells})
    return result


def probe():
    host = identity()
    require((ROOT / 'current').resolve() == ROOT / 'releases' / NEW, 'probe_program_pointer')
    program = ROOT / 'releases' / NEW
    manifest_raw, manifest = json_bytes(program / 'bundle-manifest.json')
    require(sha(manifest_raw) == MANIFEST, 'probe_program_manifest_sha')
    judgment_path = DOMAIN + 'research/judgment/2026-10-09-c.json'
    judgment_raw, judgment = json_bytes(program / judgment_path)
    expected = next(row['sha256'] for row in manifest['files'] if row['path'] == judgment_path)
    require(sha(judgment_raw) == expected and judgment['bundleId'] == '2026-10-09-c', 'probe_judgment_sha')
    representatives, peers, codes = critical_codes(judgment)
    require(len(representatives) == 20 and peers == ['2882'] and len(codes) == 21, 'probe_critical_set')
    attempts, receipt_rows = {}, []
    for aid, expected_hashes in ATTEMPTS.items():
        phases = {}
        for phase, expected_hash in zip(['start', 'finish'], expected_hashes):
            path = DATA / 'runs/attempts' / (aid + '-' + phase + '.json')
            raw, value = json_bytes(path)
            require(sha(raw) == expected_hash and value['attemptId'] == aid, 'probe_attempt_sha')
            phases[phase] = value
            if phase == 'finish':
                receipt_rows.append({'attemptId': aid, 'receipt': str(path.relative_to(DATA)),
                                     'sha256': sha(raw), 'fields': errors(value)})
        failure = DATA / 'runs/attempts' / (aid + '-failure.json')
        if failure.exists() or failure.is_symlink():
            raw, value = json_bytes(failure)
            require(value.get('attemptId') == aid, 'probe_failure_attempt')
            receipt_rows.append({'attemptId': aid, 'receipt': str(failure.relative_to(DATA)),
                                 'sha256': sha(raw), 'fields': errors(value)})
        else:
            receipt_rows.append({'attemptId': aid, 'receipt': str(failure.relative_to(DATA)), 'present': False})
        attempts[aid] = phases
    input_raw, inputs = json_bytes(DATA / 'runs/input-manifest.json')
    directory = DATA / 'indices'
    names = sorted(path.name for path in directory.iterdir() if re.fullmatch('[a-f0-9]{64}[.]json', path.name))
    require(len(names) <= 30000, 'probe_index_limit')
    indices = []
    for name in names:
        check_deadline()
        raw, row = json_bytes(directory / name, 65536)
        require(sha(raw) + '.json' == name and row['schema'] == 'imap.raw-index/v1', 'probe_index_sha')
        indices.append({key: row[key] for key in ['url', 'sha256', 'fetchedAt', 'bytes']} | {'indexSha256': sha(raw)})
    sources = []
    for aid in [EARLY_ATTEMPT, FULL_ATTEMPT]:
        selected = selected_indices(indices, attempts[aid])
        if aid == EARLY_ATTEMPT:
            selected = [index for index in selected if index['source'].endswith('-close')]
        for index in selected:
            doc, compressed_sha = raw_document(index)
            row = {'attemptId': aid, 'source': index['source'], 'rawSha256': index['sha256'],
                   'compressedSha256': compressed_sha, 'indexSha256': index['indexSha256'],
                   'fetchedAt': index['fetchedAt'], 'association': index['association']}
            if aid == EARLY_ATTEMPT:
                row['rows'] = close_rows(doc, index['source'].split('-')[0], codes)
            else:
                row['marketStatus'] = field(doc, 'marketStatus')
                row['officialStatusFields'] = {name: field(doc, name) for name in ['stat', 'status', 'date']}
            sources.append(row)
        expected_sources = {'TWSE-close', 'TPEx-close'}
        if aid == FULL_ATTEMPT:
            expected_sources |= {'TWSE-profile', 'TPEx-profile'}
        for name in sorted(expected_sources - {index['source'] for index in selected}):
            sources.append({'attemptId': aid, 'source': name, 'storedSource': None,
                            'missingReason': 'NO_MATCHING_STORED_INDEX_IN_ATTEMPT'})
    after_names = sorted(path.name for path in directory.iterdir() if re.fullmatch('[a-f0-9]{64}[.]json', path.name))
    after_input = read(DATA / 'runs/input-manifest.json')
    return {'status': 'READONLY_PROBE_RECORDED', 'at': datetime.now(ZoneInfo('Asia/Taipei')).isoformat(),
            'identity': host, 'mutationStarted': False, 'runtimeChanged': False,
            'receipts': receipt_rows, 'judgmentSha256': sha(judgment_raw),
            'representativeCodes': representatives, 'pbPeerCodes': peers, 'criticalCodes': codes,
            'officialSources': sources,
            'inputManifest': {'sha256': sha(input_raw), 'evaluationDate': field(inputs, 'evaluationDate'),
                              'changedDuringProbe': after_input != input_raw, 'afterSha256': sha(after_input)},
            'indexNamesSha256': sha('\n'.join(names).encode()), 'indexSetChangedDuringProbe': names != after_names}


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--restore-point')
    args = parser.parse_args()
    try:
        require(args.restore_point == '/opt/jcv-imap/backups/ops23-20261118T124450+0800-55302c7d', 'probe_restore_point')
        DEADLINE = time.monotonic() + 90
        emit(probe())
    except Exception as error:
        emit({'status': 'STOP_NO_CHANGE', 'reasonCode': str(error) if isinstance(error, RuntimeError) else type(error).__name__,
              'mutationStarted': False, 'runtimeChanged': False})
        raise SystemExit(2)
