// Turns the server's answers into page elements.
// Always textContent, never innerHTML: DNS records and headers are text a stranger wrote.

export function el(tag, className = "", ...children) {
  const node = document.createElement(tag);
  node.className = className;
  node.append(...children);
  return node;
}

const MARKS = { ok: ["✓", "OK"], problem: ["✕", "Problem"], error: ["?", "Couldn't check"], info: ["–", "Note"] };
const STAGES = {
  dns: ["Finding the server", "DNS lookup", "dns"],
  ssl: ["Proving it's the right server", "SSL certificate", "ssl"],
  http: ["Opening the home page", "Redirects and timing", "redirects"],
};
const PARTS = { dns_ms: "DNS", connect_ms: "connect", tls_ms: "TLS", first_byte_ms: "first byte" };
const LABELS = {
  address: "Address", all_addresses: "All addresses", average_ms: "Average", broadcast: "Broadcast", changed: "Last changed",
  country: "Registered in", days_left: "Days left", dnssec: "DNSSEC", domain: "Domain", expires: "Expires", fastest_ms: "Fastest",
  first_host: "First device", headers: "Headers", hops: "Route", issuer: "Issuer", key: "Key", kind: "Kind", last_host: "Last device",
  may_issue: "May issue", may_issue_wildcards: "May issue wildcards", name: "Name", name_servers: "Name servers",
  names_covered: "Names covered", netmask: "Netmask", network: "Network", owner: "Owner", page: "Page", received: "Answered",
  redirects_to: "Redirects to", registered: "Registered", registrar: "Registrar", registry: "Registry",
  report_to: "Report problems to", response_ms: "Response time", scheme: "Protocol", sent: "Sent", server: "Server", set_on: "Set on",
  slowest_ms: "Slowest", status: "Status", usable_hosts: "Usable addresses", valid_from: "Valid from", wildcard: "Wildcard mask",
};

function mark(outcome) {
  const [sign, meaning] = MARKS[outcome];
  const node = el("span", `mark ${outcome}`, el("span", "unseen", `${meaning}: `));
  const visible = el("span", "", sign);
  visible.setAttribute("aria-hidden", "true");
  node.append(visible);
  return node;
}

// Dates arrive as 2027-03-27T23:42:09+00:00. WHOIS often has only the day. Show both as 27 March 2027.
function readable(key, value) {
  if (Array.isArray(value)) return value.join("\n");
  if (key.endsWith("_ms")) return `${value} ms`;
  if (key === "country") return countryName(value);
  if (!/^\d{4}-\d\d-\d\d([T ]|$)/.test(value) || isNaN(Date.parse(value))) return String(value);
  return new Date(value).toLocaleDateString("en-GB", { dateStyle: "long", timeZone: "UTC" });
}

function countryName(code) {
  try { return new Intl.DisplayNames("en", { type: "region" }).of(code); } catch { return code; }
}

function facts(details) {
  const list = el("dl", "facts");
  for (const [key, value] of Object.entries(details))
    list.append(el("dt", "", LABELS[key] ?? key), el("dd", "", readable(key, value)));
  return list;
}

function findingList(findings) {
  return el("ul", "findings", ...findings.map(({ name, outcome, text }) =>
    el("li", "", mark(outcome), el("b", "", name), el("span", "", text))));
}

function block(title, content) {
  return el("div", "block", el("h4", "", title), content);
}

// One step of the way to the page, with a bar for each part of the time.
function step(details, longest) {
  const outcome = details.status >= 500 ? "problem" : details.status >= 400 ? "info" : "ok";
  const bar = el("div", "timeline"), parts = el("ul", "parts");
  for (const [key, label] of Object.entries(PARTS)) {
    if (!details[key]) continue;
    const piece = el("i", key);
    piece.style.width = `${details[key] / longest * 100}%`;
    bar.append(piece);
    parts.append(el("li", "", el("i", key), `${label} ${details[key]} ms`));
  }
  bar.setAttribute("aria-hidden", "true");  // the list under it says the same
  return el("li", "", mark(outcome), el("p", "", el("span", "url", details.url), ` answers ${details.status}`), bar, parts);
}

function stepList(steps) {
  const time = item => Object.keys(PARTS).reduce((sum, key) => sum + item[key], 0);
  const longest = Math.max(1, ...steps.map(time));
  return el("ol", "cable block", ...steps.map(item => step(item, longest)));
}

function verdict(result, stage = "") {
  const [, headline, explanation] = result.message.match(/^(.+?\.)(?: ([A-Z0-9].+))?$/s) ?? [, result.message];
  const node = el("div", "verdict", mark(result.outcome), el("h3", "", headline));
  if (stage) node.prepend(el("p", "stage", stage));
  if (explanation) node.append(el("p", "why", explanation));
  node.append(el("p", "time", `Took ${result.duration_ms} ms`));
  return node;
}

function body(details) {
  const { records = {}, findings, steps, chain, ...rest } = details;
  const nodes = [];
  if (steps) nodes.push(stepList(steps));
  if (findings) nodes.push(findingList(findings));
  if (Object.keys({ ...records, ...rest }).length) nodes.push(facts({ ...records, ...rest }));
  if (chain) nodes.push(block("Chain of trust the server sends", el("ol", "cable", ...chain.map(text => el("li", "", el("span", "mark"), text)))));
  return nodes;
}

export function showResult(result) {
  return [verdict(result), ...body(result.details)];
}

// The full check is a journey, so its three parts hang on one cable, in order.
export function showJourney(checks, linkTo) {
  return [el("ol", "cable", ...Object.entries(checks).map(([name, result]) => {
    const [stage, more, tool] = STAGES[name];
    const link = el("a", "more", `Look closer with ${more}`);
    link.href = linkTo(tool);
    return el("li", "", verdict(result, stage), ...body(result.details), link);
  }))];
}
