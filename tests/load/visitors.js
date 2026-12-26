// Visitors who open the page, ask one question, read, and leave. Each has an address of its own.
// Optionally one more address floods the site at the same time. Run through scripts/load_test.py.
import http from "k6/http";
import { check, sleep } from "k6";
import { WebSocket } from "k6/websockets";
import { b64decode } from "k6/encoding";
import exec from "k6/execution";
import { Counter, Trend } from "k6/metrics";

const visit = JSON.parse(open("/load/visit.json"));
const opening = visit.open.map((text) => b64decode(text));
const question = b64decode(visit.ask);
const SITE = __ENV.SITE, ORIGIN = __ENV.ORIGIN;
const VISITORS = Number(__ENV.VISITORS), SECONDS = Number(__ENV.SECONDS);
const READING_S = 10;

const page = new Trend("page_ms", true), ready = new Trend("ready_ms", true), answer = new Trend("answer_ms", true);
const answered = new Counter("answered"), failed = new Counter("failed"), turnedAway = new Counter("turned_away"), refused = new Counter("visitor_refused");
const floodSent = new Counter("flood_requests"), floodRefused = new Counter("flood_refused"), floodMessages = new Counter("flood_messages");

const scenarios = {
  visitors: { executor: "constant-vus", vus: VISITORS, duration: `${SECONDS}s`, gracefulStop: "60s", exec: "visitor" },
};
if (__ENV.FLOOD === "1") {
  scenarios.flood_http = { executor: "constant-vus", vus: 20, duration: `${SECONDS}s`, exec: "floodPages" };
  scenarios.flood_socket = { executor: "per-vu-iterations", vus: 6, iterations: 1, maxDuration: `${SECONDS + 10}s`, exec: "floodSocket" };
}
export const options = { scenarios, summaryTrendStats: ["med", "p(95)", "max", "count"] };

const words = (text) => Array.from(text, (c) => c.charCodeAt(0));
function holds(buffer, wanted) {
  const bytes = new Uint8Array(buffer), last = bytes.length - wanted.length;
  for (let at = bytes.indexOf(wanted[0]); at !== -1 && at <= last; at = bytes.indexOf(wanted[0], at + 1)) {
    let same = 1;
    while (same < wanted.length && bytes[at + same] === wanted[same]) same++;
    if (same === wanted.length) return true;
  }
  return false;
}
const START = words("Revenue by sales channel"), DONE = words("Governed answer");

function socket(address) {
  const ws = new WebSocket(SITE.replace("http", "ws") + "/_stcore/stream", ["streamlit"], { headers: { Origin: ORIGIN, "X-Client-Address": address } });
  ws.binaryType = "arraybuffer";
  return ws;
}

export function visitor() {
  const id = exec.vu.idInTest, address = `203.0.${Math.floor(id / 250)}.${(id % 250) + 1}`;
  if (exec.vu.iterationInInstance === 0) sleep(Math.random() * READING_S); // not everybody at once
  const reply = http.get(SITE + "/", { headers: { "X-Client-Address": address } });
  page.add(reply.timings.duration);
  if (reply.status === 429) refused.add(1);
  check(reply, { "page is there": (r) => r.status === 200 });

  const began = Date.now();
  const ws = socket(address);
  let asked = 0, done = false, open = false;
  const giveUp = setTimeout(() => ws.close(), 60000);
  ws.onopen = () => { open = true; opening.forEach((message) => ws.send(message)); };
  ws.onmessage = (event) => {
    if (!asked && holds(event.data, START)) {
      ready.add(Date.now() - began);
      asked = -1;
      setTimeout(() => { asked = Date.now(); ws.send(question); }, 1000);
    } else if (asked > 0 && !done && holds(event.data, DONE)) {
      done = true;
      answer.add(Date.now() - asked);
      setTimeout(() => ws.close(), READING_S * 1000 * (0.5 + Math.random()));
    }
  };
  ws.onclose = () => {
    clearTimeout(giveUp);
    (done ? answered : open ? failed : turnedAway).add(1);
    if (!done) setTimeout(() => {}, 5000); // then try again, as the page does
  };
  ws.onerror = () => {};
}

const ATTACKER = { "X-Client-Address": "198.51.100.66" };
export function floodPages() {
  const reply = http.get(SITE + "/", { headers: ATTACKER });
  floodSent.add(1);
  if (reply.status === 429) floodRefused.add(1);
}
export function floodSocket() {
  const ws = socket("198.51.100.66");
  ws.onopen = () => {
    opening.forEach((message) => ws.send(message));
    const timer = setInterval(() => { for (let n = 0; n < 20; n++) { ws.send(question); floodMessages.add(1); } }, 100);
    setTimeout(() => { clearInterval(timer); ws.close(); }, SECONDS * 1000);
  };
  ws.onerror = () => {};
}

export function handleSummary(data) {
  const out = {};
  for (const [name, metric] of Object.entries(data.metrics)) out[name] = metric.values;
  return { stdout: JSON.stringify(out) };
}
