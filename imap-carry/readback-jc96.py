"""Bind the selected natural slot to the candidate's site and market evidence."""
_ops32_slot_bounds = slot_bounds


def slot_bounds(activated_at, slot):
    monday = instant(ACCEPTANCE_DATE + 'T00:00:00+08:00')
    lower = instant(DEPLOYMENT_FROM + ':00+08:00')
    require(lower <= activated_at < monday, 'ops34_activation_outside_weekend')
    return _ops32_slot_bounds(monday, slot)


def filing_canaries(stocks, html):
    for row in stocks:
        carried = row['code'] == '2883' and row['period'] == '2026Q2'
        if carried:
            require(row['carryForward'] and row['filingStatus']
                    and row['filingStatus'].get('label') == '財報：上季（新季尚未公布）'
                    and row['filingStatus'].get('carryUntil') == '2026-12-03'
                    and '財報：上季（新季尚未公布）'.encode() in html, 'ops34_carry_label')
        else:
            require(row['period'] == '2026Q3' and not row['carryForward'] and not row['filingStatus'],
                    'ops34_stock_period_or_carry')


DELISTING_1589 = [{'code': '1589', 'kind': 'delisting', 'date': '2026-11-18'}]


def prior_removal(before):
    earliest = instant('2026-11-18T00:00:00+08:00')
    for attempt in reversed(scheduled_attempts(earliest)):
        if attempt['started'] >= before or attempt['finish'] is None:
            continue
        finish = attempt['finish']
        report = finish['report']
        rid = report.get('releaseId')
        if not (report.get('status') == 'LOCAL_PUBLISHED' and report.get('scope') == 'full'
                and report.get('historicalReplay') is False and attempt['start'].get('historicalReplay') is False
                and {'G-PUB-01', 'G-DATA-03'} <= set(report.get('gates', []))
                and isinstance(rid, str) and re.fullmatch(r'[0-9]{8}-[0-9]{4}-[a-f0-9]{8}', rid)
                and instant(finish['finishedAt']) <= before):
            continue
        try:
            path = DATA / 'calculations' / rid / 'inputs.json'
            raw = read(path)
            manifest_raw = read(DATA / 'manifests' / (rid + '.json'))
        except FileNotFoundError:
            continue
        inputs, manifest = json.loads(raw), json.loads(manifest_raw)
        market = inputs['market']
        rows = [{key: event[key] for key in ('code', 'kind', 'date')}
                for event in market['universe']['removed'] if event['code'] == '1589']
        if rows != DELISTING_1589:
            continue
        require(manifest['schema'] == 'imap.internal-release/v1' and manifest['scope'] == inputs['scope'] == 'full'
                and manifest['releaseId'] == inputs['releaseId'] == rid
                and manifest['marketTradeDate'] == market['tradeDate'] == report['date']
                and 'G-DATA-03' in manifest['gates'] and not any(row['code'] == '1589' for row in market['stocks']),
                'ops34_prior_delisting_identity')
        code = f"""
import {{readFileSync}} from 'node:fs';
import {{canonicalJson,sha256}} from './{DOMAIN}lib/core-data.mjs';
const raw = readFileSync(process.argv[1]);
console.log(JSON.stringify([sha256(raw), sha256(canonicalJson(JSON.parse(raw).market))]));
"""
        evidence = candidate_node(code, str(path))
        require(evidence == [sha(raw), manifest['inputs']['marketSha256']], 'ops34_prior_market_hash')
        lower = attempt['started'] - timedelta(seconds=5)
        upper = min(before, instant(finish['finishedAt']) + timedelta(minutes=30))
        fmt = '%Y-%m-%d %H:%M:%S UTC'
        journal = command(['journalctl', '-u', 'jcv-imap.service', '--since', lower.strftime(fmt),
                           '--until', upper.strftime(fmt), '--no-pager', '--output=json', '-n', '10000'], timeout=30)
        ids, _ = journal_binding([json.loads(line) for line in journal.splitlines()], report)
        return {'releaseId': rid, 'attemptId': report['attemptId'], 'journalInvocation': ids,
                'manifestSha256': sha(manifest_raw), 'marketSha256': evidence[1]}
    return None


def candidate_node(code, *args):
    process = subprocess.run([str(ROOT / 'runtime/bin/node'), '--input-type=module', '-e', code, *args],
                             cwd=ROOT / 'releases' / NEW, capture_output=True, timeout=45,
                             env={'PATH': '/usr/bin:/bin'})
    require(process.returncode == 0, 'ops34_market_evidence_reader')
    return json.loads(process.stdout)


def market_evidence(result):
    rid = result['attempt']['releaseId']
    manifest_raw = read(DATA / 'manifests' / (rid + '.json'))
    require(sha(manifest_raw) == result['manifestSha256'], 'readback_manifest_changed')
    manifest = json.loads(manifest_raw)
    require(manifest['marketTradeDate'] == result['attempt']['runDate'] == ACCEPTANCE_DATE
            and 'G-DATA-05' in manifest['gates'] and 'G-DATA-05' in result['attempt']['gates'],
            'ops34_trade_date_or_s4_gate')
    closure = manifest['codeClosure']
    observed = {path: closure.get(path) for path in MARKET_CODE}
    result.update(candidateProgramConfirmed=observed == MARKET_CODE, marketCodeSha256=observed)
    if result['candidateProgramConfirmed'] is False:
        return None
    # Use the candidate's canonical JSON and official-row parser. Print only evidence identifiers.
    code = f"""
import {{readFileSync}} from 'node:fs';
import {{canonicalJson,sha256}} from './{DOMAIN}lib/core-data.mjs';
import {{isExRightsProof,exRightsPriceException}} from './{DOMAIN}pipeline/ex-rights.mjs';
import {{readStoredReceiptBytes}} from './{DOMAIN}pipeline/raw-store.mjs';
const [path, root] = process.argv.slice(1);
const raw = readFileSync(path);
const {{market, filings}} = JSON.parse(raw);
const stocks = new Map(market.stocks.map(stock => [stock.code, stock]));
const cases = market.events.filter(isExRightsProof).map(event => {{
  const stock = stocks.get(event.code);
  const sourceBytes = readStoredReceiptBytes({{...event, root}});
  if (!stock || !sourceBytes || Math.abs(stock.dailyChangePct) <= 10 ||
      market.source.rawSha256?.['ex-rights-' + stock.market] !== event.rawSha256 ||
      canonicalJson(exRightsPriceException({{...event, sourceBytes}}, stock, market.tradeDate)) !== canonicalJson(event)) {{
    throw new Error('ex_rights_evidence');
  }}
  return {{code:stock.code, market:stock.market, tradeDate:market.tradeDate,
           dailyChangePct:stock.dailyChangePct, sourceSha256:event.rawSha256}};
}});
const rows = market.universe.removed.filter(row => row.code === '1589').map(({{code,kind,date}}) => ({{code,kind,date}}));
console.log(JSON.stringify({{inputSha256:sha256(raw), marketSha256:sha256(canonicalJson(market)),
  filingsSha256:sha256(canonicalJson(filings)), tradeDate:market.tradeDate, contains1589:stocks.has('1589'), rows, cases}}));
"""
    evidence = candidate_node(code, str(DATA / 'calculations' / rid / 'inputs.json'), str(DATA))
    require(evidence['inputSha256'] == result['inputSha256']
            and evidence['marketSha256'] == manifest['inputs']['marketSha256']
            and evidence['filingsSha256'] == manifest['inputs']['filingsSha256']
            and evidence['tradeDate'] == ACCEPTANCE_DATE, 'ops34_market_or_filing_hash')
    return evidence


def publication_for_slot(point, slot_result):
    # The shared verifier must inspect the exact attempt OPS-32 associated with this slot.
    summary = slot_result['attempt']
    attempt = read_attempt_pair(summary['attemptId'])
    require(sha(attempt['startRaw']) == summary['startSha256']
            and sha(attempt['finishRaw']) == summary['finishSha256'], 'slot_attempt_changed')
    original_attempts, original_select = scheduled_attempts, select_phase
    globals()['scheduled_attempts'] = lambda after: [attempt] if attempt['started'] >= after else []
    globals()['select_phase'] = lambda values, _at, _phase: (
        next(iter(values), None), {key: slot_result[key] for key in
                                  ('readbackPhase', 'slotFrom', 'slotThroughExclusive')})
    try:
        result = _shared_readback(point, 'full')
    finally:
        globals().update(scheduled_attempts=original_attempts, select_phase=original_select)
    require(result['finishSha256'] == summary['finishSha256']
            and result['journalInvocation'] == slot_result['journalInvocation'], 'slot_publication_identity')
    if result['status'] == 'NATURAL_PUBLICATION_VERIFIED':
        evidence = market_evidence(result)
        if result['candidateProgramConfirmed'] is False:
            result.update(status='NATURAL_PUBLICATION_PROGRAM_UNCONFIRMED', fullAcceptance=False,
                          readbackChecksStatus='UNPROVEN_PROGRAM')
            return result
        rows = evidence['rows']
        prior = prior_removal(attempt['started']) if not rows and not evidence['contains1589'] else None
        if evidence['contains1589'] or (rows != DELISTING_1589 and prior is None):
            result.update(status='NATURAL_FULL_1589_EVIDENCE_MISMATCH', fullAcceptance=False,
                          readbackChecksStatus='FAIL_1589_DELISTING_EVIDENCE')
            return result
        require(os.readlink(SITE / 'current') == 'releases/' + result['attempt']['releaseId']
                and sha(read(attempt['finishPath'])) == summary['finishSha256'], 'ops34_site_changed_during_readback')
        result.update(universeRemoved1589=DELISTING_1589,
                      delisting1589Source={'releaseId': result['attempt']['releaseId']} if prior is None else prior)
        cases = evidence['cases']
        result.update(s3SourceResponseBodyUnavailable=False, exRightsCases=cases,
                      exRightsStatus='VERIFIED_IN_SLOT' if cases else 'NO_CASE_IN_SLOT',
                      notProven=['Whether the upstream timeout actually required a retry.',
                                 *([] if cases else ['No qualifying ex-rights case in this slot.'])])
    return result


def main(options, deadline):
    if options.get('action') != 'readback':
        return _jc93_main(options, deadline)
    slot = options.get('phase')
    context = {'readbackPhase': 'full', 'slotLocal': slot, 'fullAcceptance': False,
               'mutationStarted': False, 'runtimeChanged': False}
    try:
        require(slot in SLOT_THROUGH, 'ops34_slot_scope')
        point = Path(options['restore_point'])
        status, reason, code = slot_readback(point, slot, context)
    except Exception as error:
        status, reason, code = 'READBACK_INCOMPLETE', str(error) if isinstance(error, RuntimeError) else type(error).__name__, 2
    if status == 'NATURAL_ATTEMPT_RECORDED' and context['attempt']['status'] == 'LOCAL_PUBLISHED':
        try:
            publication = publication_for_slot(point, context)
            status = publication['status']
            context.update(publication)
        except Exception as error:
            context['publicationReasonCode'] = str(error) if isinstance(error, RuntimeError) else type(error).__name__
    emit({**context, 'status': status, 'reasonCode': reason})
    return code
