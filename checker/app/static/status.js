// The sites we watch, and how well we keep our own promise.
import { el } from "./results.js";

const $ = id => document.getElementById(id);
const NOTES = { "chess.com": "(why not? :D)" };

// Round down, so that 99.99% is never shown as 100%.
const percent = share => share == null ? "No data" : `${Math.floor(share * 10000) / 100}%`;

function bar(share, hoursAgo) {
  const node = el("i", share == null ? "" : share === 1 ? "full" : share > 0.5 ? "part" : "down");
  node.title = `${hoursAgo ? hoursAgo + " h ago" : "Last hour"}: ${percent(share)}`;
  return node;
}

function siteRow(site) {
  const [label, tone] = site.up == null ? ["Unknown", "error"] : site.up ? ["Up", "ok"] : ["Down", "problem"];
  const name = el("span", "", site.domain);
  if (NOTES[site.domain]) name.append(" ", el("small", "", NOTES[site.domain]));

  const hours = el("div", "hours", ...site.hours.map((share, i) => bar(share, 23 - i)));
  hours.setAttribute("role", "img");
  hours.setAttribute("aria-label", `Uptime over 24 hours: ${percent(site.uptime_24h)}`);

  // Don't claim a full day when the history is shorter.
  const known = site.hours.filter(share => share != null).length;
  const period = known === 24 ? "in the last 24 hours" : `from at most ${known} hour${known === 1 ? "" : "s"} of data`;
  const facts = [known ? `${percent(site.uptime_24h)} uptime ${period}` : "No uptime data yet"];
  if (site.response_seconds != null) facts.push(`answers in ${Math.round(site.response_seconds * 1000)} ms`);
  if (site.certificate_days != null) facts.push(`certificate has ${site.certificate_days} days left`);
  return el("div", "", el("div", "row", name, el("span", tone, label)), hours, el("p", "uptime", facts.join(", ") + "."));
}

function budget(left) {
  if (left == null) return el("p", "", el("b", "", "No data"), " on the error budget");
  if (left < 0) return el("p", "", el("b", "problem", "Used up"), " the error budget");
  return el("p", "", el("b", "", `${Math.floor(left * 100)}%`), " of the error budget left");
}

async function refresh() {
  try {
    const response = await fetch("/api/status");
    const { detail, sites, slo } = await response.json();
    if (!response.ok) throw new Error(detail);
    $("sites").replaceChildren(...sites.map(siteRow));
    $("promise").textContent = `Our target: ${percent(slo.target)} of scheduled checks get a complete answer within 2 seconds, over 28 days.`;
    $("slo").replaceChildren(el("p", "", el("b", "", percent(slo.good_share)), " met the target so far"), budget(slo.budget_left));
    $("status").hidden = false;
    $("nostatus").hidden = true;
  } catch {  // say so: hiding the section would look like it never existed
    $("nostatus").textContent = "Uptime history is unavailable right now. The tools above may still work.";
    $("nostatus").hidden = false;
    $("status").hidden = true;
  }
}

export function watchStatus() {
  refresh();
  setInterval(refresh, 30000);
}
