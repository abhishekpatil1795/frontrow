import http from 'k6/http';
import { check, sleep } from 'k6';
import exec from 'k6/execution';
import { Trend } from 'k6/metrics';

const api = __ENV.API_URL;
const event = __ENV.EVENT_ID;
const tokens = __ENV.BENCH_TOKENS.split(',');
const journey = new Trend('booking_journey_ms', true);
const acceptedHold = http.expectedStatuses(201, 409);

export const options = {
  scenarios: {
    bookings: {
      executor: 'shared-iterations',
      vus: Number(__ENV.BENCH_VUS),
      iterations: Number(__ENV.BENCH_ITERATIONS),
      maxDuration: '2m',
    },
  },
  summaryTrendStats: ['med', 'p(95)', 'p(99)'],
  thresholds: { checks: ['rate==1'], http_req_failed: ['rate==0'] },
};

export default function () {
  const start = Date.now();
  const seat = exec.scenario.iterationInTest + 1;
  // Shared iterations are distributed unevenly. Each journey gets a distinct
  // buyer so a fast VU cannot exhaust a single buyer's event quota.
  const user = tokens[exec.scenario.iterationInTest];
  const headers = { Authorization: 'Bearer ' + user, 'Content-Type': 'application/json' };
  const params = (key, name) => ({
    headers: { ...headers, 'Idempotency-Key': key },
    tags: { name },
  });
  const path = api + '/events/' + event + '/holds';
  const body = JSON.stringify({ seat_ids: [seat] });
  const attempts = [0, 1].map(i => ({
    method: 'POST', url: path, body,
    params: { ...params('hold-' + event + '-' + seat + '-' + i, 'hold'),
              responseCallback: acceptedHold },
  }));
  const responses = http.batch(attempts);
  if (!check(responses, {
    'one successful hold and one conflict': ([a, b]) =>
      [a.status, b.status].sort().join() === '201,409',
  })) return;
  const order = responses.find(r => r.status === 201).json('order_id');
  const checkout = http.post(api + '/orders/' + order + '/checkout', null,
                             params('checkout-' + order, 'checkout'));
  if (!check(checkout, { 'checkout accepted': r => r.status === 202 })) return;
  const payment = http.post(__ENV.PROVIDER_URL + '/control/' + order,
                            JSON.stringify({ status: 'succeeded' }), {
    headers: { 'X-Provider-Token': __ENV.PROVIDER_TOKEN, 'Content-Type': 'application/json' },
    tags: { name: 'provider_success' },
  });
  if (!check(payment, { 'payment scheduled': r => r.status === 200 })) return;
  let confirmed = false;
  for (let i = 0; i < 80 && !confirmed; i++) {
    const history = http.get(api + '/orders', { headers, tags: { name: 'history' } });
    confirmed = history.status === 200 &&
      history.json().some(row => row.id === order && row.status === 'CONFIRMED');
    if (!confirmed) sleep(0.1);
  }
  if (check(confirmed, { 'booking confirmed': value => value })) {
    journey.add(Date.now() - start);
  }
}

export function handleSummary(data) {
  return { stdout: 'BOOKING_SUMMARY=' + JSON.stringify(data) + '\n' };
}
