import { readFileSync } from 'node:fs';
import Ajv2020 from 'ajv/dist/2020.js';
import { requireGate } from './core-data.mjs';

const ajv = new Ajv2020({ strict: false, allErrors: true });
// These formats are used by the ledger contracts; existing snapshots use their own patterns.
const validDate = value => /^\d{4}-\d{2}-\d{2}$/.test(value) && Number.isFinite(Date.parse(value)) && new Date(value).toISOString().slice(0, 10) === value;
ajv.addFormat('date', validDate);
ajv.addFormat('date-time', value => /^\d{4}-\d{2}-\d{2}T(?:[01]\d|2[0-3]):[0-5]\d:[0-5]\d(?:\.\d+)?(?:Z|[+-](?:[01]\d|2[0-3]):[0-5]\d)$/.test(value) && validDate(value.slice(0, 10)) && Number.isFinite(Date.parse(value)));
const validators = new Map();
export function validateSnapshot(kind, value, reasonCode) {
  if (!validators.has(kind)) validators.set(kind, ajv.compile(JSON.parse(readFileSync(new URL('../schema/' + kind + '-v1.schema.json', import.meta.url), 'utf8'))));
  requireGate(validators.get(kind)(value), reasonCode, kind + ' schema invalid');
  return value;
}
