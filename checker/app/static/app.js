// The address bar holds the state: #dns/example.com/MX is the DNS lookup of example.com, type MX.
// So every result can be shared, and the back button works.
import { GROUPS, INPUTS, TOOLS } from "./tools.js";
import { el, showJourney, showResult } from "./results.js";
import { watchStatus } from "./status.js";

const $ = id => document.getElementById(id);
const MAX_FOUND = 6;  // as many as fit without moving the page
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

// Every word must start a word in the tool's name, its description or its other words.
// Tools with a match in their name come first.
function findTools(text) {
  const wanted = text.toLowerCase().split(/\s+/).filter(Boolean);
  const matches = content => wanted.every(word => content.toLowerCase().split(/[^a-z0-9]+/).some(w => w.startsWith(word)));
  const names = Object.values(GROUPS).flat().filter(name => name in available && matches(TOOLS[name].join(" ")));
  return names.sort((a, b) => matches(TOOLS[b][0]) - matches(TOOLS[a][0]));
}

function showFound() {
  const text = $("search").value.trim();
  $("panel").classList.toggle("found", text !== "");
  if (!text) drawPanel();
  else {
    const links = findTools(text).slice(0, MAX_FOUND).map(name => {
      const link = el("a", "", el("b", "", TOOLS[name][0]), " ", el("span", "", TOOLS[name][1]));
      link.dataset.tool = name;
      return link;
    });
    $("panel").replaceChildren(...links.length ? links : [el("p", "", "No tool found. Try another word, such as DNS or email.")]);
  }
  updateLinks();
}

function endSearch() {
  $("search").value = "";
  $("menu").setAttribute("aria-expanded", "false");
  showFound();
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
  $("option").replaceChildren(...options.map(option => new Option(option)));
  $("option").hidden = !options.length;
  if (options.includes(chosen)) $("option").value = chosen;
  $("port").value = chosen;
}

function showInput() {
  const kind = tool === "dns" && $("option").value === "PTR" ? "host" : available[tool].takes;
  $("ask").hidden = kind === "nothing";
  $("target").placeholder = INPUTS[kind].example;
  $("target").setAttribute("aria-label", INPUTS[kind].label);
  $("port").hidden = $("port").disabled = tool !== "port";  // disabled, or the form would insist on it
}

function chosenOption() {
  return tool === "port" ? $("port").value : $("option").value;
}

function open() {
  const { name, target, option } = readAddress();
  tool = name;
  const [title, about] = TOOLS[tool];
  $("title").textContent = $("current").textContent = title;
  $("about").textContent = about;
  $("target").value = target;
  document.title = target ? `${title}: ${target}` : title === "Full check" ? "Domain tools" : title;
  showOptions(option);
  showInput();
  endSearch();
  const ready = target && (tool !== "port" || option);
  if (ready || available[tool].takes === "nothing") run();
  else showExample();
}

function showExample() {
  request.abort();
  const example = available[tool].takes === "subnet" ? "192.168.1.0/24" : tool === "history" ? "chess.com" : "ardisujaya.id";
  const link = el("a", "", example);
  link.href = addressOf(tool, example, tool === "port" ? "443" : "");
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
$("option").addEventListener("change", showInput);
$("target").addEventListener("input", updateLinks);
$("search").addEventListener("input", showFound);
$("search").addEventListener("keydown", event => {
  const best = $("panel").querySelector("a");
  if (event.key !== "Enter" || !$("search").value.trim() || !best) return;
  event.preventDefault();  // or the same key press also submits the form, where the focus goes next
  best.click();
  $("target").focus();
});
// After the browser has followed the link. The tool may already be open, and then nothing else ends the search.
$("panel").addEventListener("click", event => {
  if (event.target.closest("a")) setTimeout(endSearch);
});
$("menu").addEventListener("click", () => {
  $("menu").setAttribute("aria-expanded", $("menu").getAttribute("aria-expanded") !== "true");
});

try {
  Object.assign(available, await (await fetch("/api/options")).json());
} catch { /* the full check still works */ }
window.addEventListener("hashchange", open);
open();
watchStatus();
