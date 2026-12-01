// JC-51 C01-C15 catalogue at a9fdef1; diagnostic labels only, never gate predicates.
export const dataCheckGroups = new Map(Object.entries({
  "C01": [
    "official cross-market duplicate",
    "official market invalid",
    "duplicate official code",
    "empty/duplicate official universe",
    "missing official market",
    "official profile identity invalid",
    "missing critical official profile/close"
  ],
  "C02": [
    "required official action source unavailable",
    "all official action sources unavailable",
    "TPEx delisting page unavailable"
  ],
  "C03": [
    "official action trade date invalid",
    "official action baseline date invalid",
    "official action civil date invalid",
    "TPEx delisting schema invalid",
    "TPEx delisting response incomplete",
    "TPEx delisting official columns missing",
    "TPEx delisting row malformed",
    "TPEx delisting effective year invalid",
    "TPEx delisting duplicate identity",
    "TPEx delisting page schema/year invalid",
    "TPEx delisting page incomplete"
  ],
  "C04": [
    "migration official columns missing",
    "official migration identity/date invalid",
    "profile migration schema invalid",
    "TWSE delisting schema invalid",
    "official migration date invalid",
    "unknown official migration semantics",
    "conflicting official migrations"
  ],
  "C05": [
    "market transfer requires explicit migration",
    "unexplained addition",
    "unexplained removal",
    "unmatched or duplicate migration receipt",
    "reviewed migration pin outside effective interval",
    "official universe change lacks effective announcement",
    "official universe removal lacks effective announcement",
    "listing requires one matching official receipt",
    "delisting requires one matching official receipt",
    "market-transfer requires one matching official receipt"
  ],
  "C06": [
    "critical scope/schema mismatch",
    "critical coverage/identity incomplete",
    "critical market invalid",
    "critical-market schema invalid",
    "invalid market scope",
    "empty/duplicate universe",
    "missing/illegal market",
    "universe identity/count mismatch",
    "missing representative/peer",
    "market schema invalid"
  ],
  "C07": [
    "listing price proof market missing",
    "duplicate listing price proof",
    "listing price proof requires admission opening",
    "listing price proof outside admission closure",
    "listing price proof disagrees with selected universe source",
    "market transfer cannot claim listing price exception",
    "listing price proof mismatch",
    "listing price proof absent or duplicate in admission opening",
    "listing price proof current profile/date mismatch",
    "listing price proof invalid"
  ],
  "C08": [
    "profile reconciliation current CAS unavailable",
    "profile reconciliation quote endpoint mismatch",
    "profile reconciliation quote identity/close mismatch",
    "profile reconciliation baseline selection mismatch",
    "profile reconciliation baseline receipt ambiguous",
    "profile reconciliation baseline CAS unavailable",
    "profile reconciliation is addition-only",
    "profile reconciliation historical selection changed",
    "profile reconciliation baseline source mismatch",
    "profile reconciliation profile identity/absence mismatch",
    "profile reconciliation listing date ambiguous/future",
    "profile reconciliation context mismatch"
  ],
  "C09": [
    "market baseline lineage invalid",
    "same-day listing eligibility requires controller lineage",
    "live market baseline required",
    "live market context stripped",
    "official validation context mismatch",
    "live market evidence root required",
    "official context absent from trusted admission ledger",
    "official admission opening binding mismatch",
    "official admission opening selection mismatch",
    "official admission opening profile mismatch",
    "official admission opening close mismatch",
    "controlled official admission context missing",
    "official admission lineage binding mismatch",
    "official inputs absent from trusted admission",
    "official source membership missing",
    "official source absent from controlled CAS",
    "migration source endpoint invalid",
    "migration source bytes changed",
    "migration pinned digest mismatch",
    "migration provenance invalid",
    "migration source JSON invalid",
    "official admission opening hash mismatch"
  ],
  "C10": [
    "raw storage root must be outside repository",
    "raw CAS corruption",
    "official admission ledger collision"
  ],
  "C11": [
    "representative filing unknown",
    "filings schema invalid",
    "filings unavailable/unknown",
    "filings coverage missing/duplicate",
    "filing period/source unknown",
    "filings market coverage unknown",
    "filings source missing/empty",
    "filing period unknown",
    "filing missing/ambiguous representative"
  ],
  "C12": [
    "EPS periodEnd unknown; cannot evaluate filings",
    "invalid critical set",
    "EPS periodEnd unknown; filing comparison unavailable"
  ],
  "C13": [
    "provider duplicate stock"
  ],
  "C14": [
    "cached official profile schema invalid",
    "cached action root invalid"
  ],
  "C15": [
    "historical quarter missing",
    "historical replay action closure missing"
  ]
}).flatMap(([group, messages]) => messages.map(message => [message, group])));
export const calendarChecks = new Set([
  "FinMind error/unknown",
  "additional closure needs reviewed official source binding",
  "calendar hash mismatch",
  "calendar schema invalid",
  "calendar source binding",
  "calendar source empty/wrong year",
  "calendar unavailable",
  "critical calendar/source unknown",
  "duplicate additional closure",
  "endpoint error/empty; market status unknown",
  "endpoint non-JSON; market status unknown",
  "endpoint unavailable; market status unknown",
  "evaluation date unavailable",
  "explicit instant required",
  "historical calendar hash mismatch",
  "holiday list drift",
  "holiday year/weekday",
  "invalid instant",
  "invalid run instant",
  "invalid time",
  "market endpoint empty; unknown",
  "official market empty/partial",
  "official market status unknown",
  "official market unknown",
  "official stock market missing",
  "official universe missing",
  "requested day closed",
  "response body unavailable",
  "source coverage unknown",
  "trade date unknown/closed",
  "year outside calendar"
]);
export const earlyChecks = new Set(['official unavailable', 'official not yet available']);

// Diagnostic codes only; these never alter the predicates or admit a source.
export const changeCheckCodes = new Map([
  ['official change sign unknown', 'D05_SIGN_UNKNOWN'],
  ['official change sign missing', 'D05_SIGN_MISSING'],
  ['official change invalid', 'D05_CHANGE_INVALID'],
  ['critical daily change unknown', 'D05_DAILY_CHANGE_UNKNOWN'],
  ['daily change unknown', 'D05_DAILY_CHANGE_UNKNOWN'],
  ['price limit exception lacks official record', 'D05_PRICE_EXCEPTION_MISSING'],
  ['price limit exception lacks authenticated admission opening', 'D05_PRICE_EXCEPTION_UNAUTHENTICATED'],
  ['ex-rights price proof receipt unavailable or invalid', 'D05_EX_RIGHTS_RECEIPT_INVALID'],
  ['duplicate ex-rights price proof', 'D05_EX_RIGHTS_PROOF_DUPLICATE'],
]);
export const calendarCheckCodes = new Map(Object.entries({
  SOURCE_ENDPOINT_UNAVAILABLE: ['endpoint unavailable; market status unknown'],
  SOURCE_RESPONSE_BODY_UNAVAILABLE: ['response body unavailable'],
  SOURCE_READ_FAILED: ['official source read failed'],
  CAL_ENDPOINT_EMPTY_OR_ERROR: ['endpoint error/empty; market status unknown', 'market endpoint empty; unknown'],
  CAL_ENDPOINT_NON_JSON: ['endpoint non-JSON; market status unknown'],
  CAL_MARKET_STATUS: ['official market status unknown', 'official market unknown', 'source coverage unknown'],
  CAL_MARKET_ROWS: ['official market empty/partial', 'official stock market missing'],
  CAL_UNIVERSE_MISSING: ['official universe missing'],
  CAL_TRADE_DATE: ['requested day closed', 'trade date unknown/closed', 'evaluation date unavailable'],
  CAL_INSTANT: ['explicit instant required', 'invalid instant', 'invalid time', 'invalid run instant'],
  CAL_CALENDAR_BINDING: ['calendar source binding', 'calendar hash mismatch', 'historical calendar hash mismatch', 'critical calendar/source unknown'],
  CAL_CALENDAR_SOURCE: ['calendar unavailable', 'calendar source empty/wrong year', 'holiday list drift', 'holiday year/weekday', 'year outside calendar', 'calendar filename/year mismatch', 'calendar years duplicate/out of order', 'duplicate additional closure', 'additional closure needs reviewed official source binding', 'calendar schema invalid', 'calendar-set schema invalid'],
}).flatMap(([code, checks]) => checks.map(check => [check, code])));
// Keep the old reviewed aliases readable, and include the actual raw-store
// messages which were previously absent from this safe-message catalogue.
for (const check of calendarCheckCodes.keys()) calendarChecks.add(check);
export const stopDiagnosticCodes = new Set([...dataCheckGroups.values(), ...calendarCheckCodes.values(), ...changeCheckCodes.values()]);
export const officialReadFailureCodes = new Set(['SOURCE_ENDPOINT_UNAVAILABLE', 'SOURCE_RESPONSE_BODY_UNAVAILABLE', 'SOURCE_READ_FAILED']);
