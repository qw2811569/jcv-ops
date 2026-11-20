"""Bind the selected natural slot to the candidate's site and market evidence."""
_ops32_slot_bounds = slot_bounds


def slot_bounds(activated_at, slot):
    monday = instant(ACCEPTANCE_DATE + 'T00:00:00+08:00')
    lower = instant(DEPLOYMENT_FROM + ':00+08:00')
    require(lower <= activated_at < monday, 'ops34_activation_outside_weekend')
    return _ops32_slot_bounds(monday, slot)


def market_evidence(result):
    rid = result['attempt']['releaseId']
    manifest_raw = read(DATA / 'manifests' / (rid + '.json'))
    require(sha(manifest_raw) == result['manifestSha256'], 'readback_manifest_changed')
    manifest = json.loads(manifest_raw)
    require(manifest['marketTradeDate'] == result['attempt']['runDate'] == ACCEPTANCE_DATE
            and 'G-DATA-05' in manifest['gates'] and 'G-DATA-05' in result['attempt']['gates'],
            'ops34_trade_date_or_s4_gate')
    # Use the candidate's canonical JSON and official-row parser. Print only evidence identifiers.
    code = f"""
import {{readFileSync}} from 'node:fs';
import {{canonicalJson,sha256}} from './{DOMAIN}lib/core-data.mjs';
import {{isExRightsProof,exRightsPriceException}} from './{DOMAIN}pipeline/ex-rights.mjs';
import {{readStoredReceiptBytes}} from './{DOMAIN}pipeline/raw-store.mjs';
const [path, root] = process.argv.slice(1);
const raw = readFileSync(path);
const {{market}} = JSON.parse(raw);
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
console.log(JSON.stringify({{inputSha256:sha256(raw), marketSha256:sha256(canonicalJson(market)), cases}}));
"""
    process = subprocess.run([str(ROOT / 'runtime/bin/node'), '--input-type=module', '-e', code,
                              str(DATA / 'calculations' / rid / 'inputs.json'), str(DATA)],
                             cwd=ROOT / 'releases' / NEW, capture_output=True, timeout=45,
                             env={'PATH': '/usr/bin:/bin'})
    require(process.returncode == 0, 'ops34_ex_rights_evidence_invalid')
    evidence = json.loads(process.stdout)
    require(evidence['inputSha256'] == result['inputSha256']
            and evidence['marketSha256'] == manifest['inputs']['marketSha256'], 'ops34_market_evidence_hash')
    return evidence['cases']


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
        result = readback(point, 'full')
    finally:
        globals().update(scheduled_attempts=original_attempts, select_phase=original_select)
    require(result['finishSha256'] == summary['finishSha256']
            and result['journalInvocation'] == slot_result['journalInvocation'], 'slot_publication_identity')
    if result['status'] == 'NATURAL_PUBLICATION_VERIFIED':
        cases = market_evidence(result)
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
