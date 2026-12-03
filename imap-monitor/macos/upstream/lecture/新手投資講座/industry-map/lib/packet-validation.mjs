import { readFileSync } from 'node:fs';
import Ajv2020 from 'ajv/dist/2020.js';
import { requireGate } from './core-data.mjs';

const ajv = new Ajv2020({ allErrors: true, strict: false });
const validate = ajv.compile(JSON.parse(readFileSync(new URL('../schema/packet-v1.schema.json', import.meta.url), 'utf8')));
export function validatePacket(packet) {
  requireGate(validate(packet), 'G-ENG-01', 'packet schema invalid');
  requireGate(packet.coverage.directions === packet.directions.length && packet.coverage.repriced + packet.coverage.notRepriced.length === packet.coverage.directions,
    'G-ENG-01', 'packet coverage mismatch');
  return packet;
}
