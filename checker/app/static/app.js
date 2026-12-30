// The address bar holds the state: #dns/example.com/MX is the DNS lookup of example.com, type MX.
// So every result can be shared, and the back button works.
import { GROUPS, INPUTS, TOOLS } from "./tools.js";
import { el, showJourney, showResult } from "./results.js";
import { watchStatus } from "./status.js";

const $ = id => document.getElementById(id);
const OTHER_PORT = "other";
let available = { check: { takes: "domain", options: [] } };
let tool = "check";
let request = new AbortController();

// --- the address bar ---

const addressOf = (...parts) => "#" + parts.filter(Boolean).map(encodeURIComponent).join("/");

function readAddress() {
  try {
    const [name, target = "", option = ""] = location.hash.slice(1).split("/").map(decodeURIComponent);
    return { name: name in available ? name : "check", target, option };
  } catch {  // someone broke the link
    return { name: "check", target: "", option: "" };
  }
}

// Keep what you typed when you change tools, if the next tool can use it.
function linkTo(name) {
  const target = $("target").value.trim();
  return addressOf(name, INPUTS[available[name].takes].fits(target) ? target : "");
}

// --- the form ---

function drawPanel() {
  $("panel").replaceChildren(...Object.entries(GROUPS).map(([title, names]) => {
    const links = names.filter(name => name in available).map(name => {
      const link = el("a", "", TOOLS[name][0]);
      link.dataset.tool = name;
      return link;
    });
    return el("div", "", el("h2", "", title), ...links);
  }));
}

function updateLinks() {
  for (const link of $("panel").querySelectorAll("a")) {
    link.href = linkTo(link.dataset.tool);
    if (link.dataset.tool === tool) link.setAttribute("aria-current", "page");
    else link.removeAttribute("aria-current");
  }
}

function showOptions(chosen) {
  const { options } = available[tool];
  const choices = options.map(option => new Option(option));
  if (tool === "port") choices.push(new Option("Other…", OTHER_PORT));
  $("option").replaceChildren(...choices);
  $("option").hidden = !options.length;
  $("option").setAttribute("aria-label", tool === "port" ? "Port" : "Record type");
  if (options.includes(chosen)) $("option").value = chosen;
  else if (tool === "port") {
    $("option").value = chosen ? OTHER_PORT : "443";
    $("port").value = chosen;
  }
}

function showInput() {
  const kind = tool === "dns" && $("option").value === "PTR" ? "host" : available[tool].takes;
  const otherPort = $("option").value === OTHER_PORT;
  $("ask").hidden = kind === "nothing";
  $("target").placeholder = INPUTS[kind].example;
  $("target").setAttribute("aria-label", INPUTS[kind].label);
  $("port").hidden = $("port").disabled = !otherPort;  // disabled, or the form would insist on it
}

function chosenOption() {
  if ($("option").hidden) return "";
  return $("option").value === OTHER_PORT ? $("port").value : $("option").value;
}

function open() {
  const { name, target, option } = readAddress();
  tool = name;
  const [title, about] = TOOLS[tool];
  $("title").textContent = $("current").textContent = title;
  $("about").textContent = about;
  $("target").value = target;
  $("menu").setAttribute("aria-expanded", "false");
  document.title = target ? `${title}: ${target}` : title === "Full check" ? "Domain tools" : title;
  showOptions(option);
  showInput();
  updateLinks();
  if (target || available[tool].takes === "nothing") run();
  else showExample();
}

function showExample() {
  request.abort();
  const example = available[tool].takes === "subnet" ? "192.168.1.0/24" : "ardisujaya.id";
  const link = el("a", "", example);
  link.href = addressOf(tool, example);
  $("results").replaceChildren(el("p", "", "Not sure what to type? Try ", link, "."));
}

// --- running a tool ---

async function ask(signal) {
  const query = new URLSearchParams({ domain: $("target").value, option: chosenOption() });
  const response = await fetch(tool === "check" ? `/api/check?${query}` : `/api/tools/${tool}?${query}`, { signal });
  if (response.status === 429) throw new Error("Too many checks at once. Wait a few seconds and try again.");
  const answer = await response.json().catch(() => ({ detail: "The checker did not answer. Try again in a minute." }));
  if (!response.ok) throw new Error(answer.detail);
  return answer.checks ? showJourney(answer.checks, linkTo) : showResult(answer.result);
}

async function run() {
  request.abort();  // only the newest question matters
  request = new AbortController();
  const { signal } = request;
  $("results").replaceChildren(el("p", "waiting", "Checking…"));
  try {
    const answer = await ask(signal);
    if (!signal.aborted) $("results").replaceChildren(...answer);
  } catch (error) {
    if (signal.aborted) return;
    const text = error instanceof TypeError ? "Could not reach the checker. Is your internet connection working?" : error.message;
    $("results").replaceChildren(el("p", "message", text));
  }
}

$("form").addEventListener("submit", event => {
  event.preventDefault();
  const address = addressOf(tool, $("target").value.trim(), chosenOption());
  if (address === location.hash) run();
  else location.hash = address;
});
$("option").addEventListener("change", () => {
  showInput();
  if (!$("port").hidden) $("port").focus();
});
$("target").addEventListener("input", updateLinks);
$("menu").addEventListener("click", () => {
  $("menu").setAttribute("aria-expanded", $("menu").getAttribute("aria-expanded") !== "true");
});

try {
  Object.assign(available, await (await fetch("/api/options")).json());
} catch { /* the full check still works */ }
drawPanel();
window.addEventListener("hashchange", open);
open();
watchStatus();
