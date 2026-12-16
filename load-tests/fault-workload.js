// load-tests/fault-workload.js
import { config, requestWorkload, saveSummary, workloadThresholds } from './common.js';

const configuredRate = __ENV.FAULT_RATE === undefined ? 10 : Number(__ENV.FAULT_RATE);
if (!Number.isFinite(configuredRate) || configuredRate < 1 || configuredRate > 100) {
  throw new Error('FAULT_RATE must be between 1 and 100');
}

export const options = {
  scenarios: {
    overload: {
      executor: 'constant-arrival-rate',
      rate: configuredRate,
      timeUnit: '1s',
      duration: '90s',
      preAllocatedVUs: Math.min(config.maxVus, Math.max(6, Math.round(configuredRate))),
      maxVUs: config.maxVus,
      gracefulStop: '15s',
    },
  },
  thresholds: workloadThresholds(true),
};
export default requestWorkload;
export function handleSummary(data) { return saveSummary(data); }
