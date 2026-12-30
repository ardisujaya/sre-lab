// What the page says about each tool. The server says which tools exist and what they need.

export const GROUPS = {
  "Website": ["check", "redirects", "ssl", "headers", "security", "http"],
  "Domain and DNS": ["dns", "propagation", "whois", "caa"],
  "Email": ["email", "blocklist"],
  "Address and network": ["ping", "traceroute", "port", "owner", "myip", "subnet"],
};

export const TOOLS = {
  check: ["Full check", "Find out why a website isn't working. Checks its DNS, its certificate and its home page together."],
  redirects: ["Redirects and timing", "Follows every redirect, and shows where the time goes on the way to the page."],
  ssl: ["SSL certificate", "Shows which names the certificate covers, who issued it, and which TLS versions the server accepts."],
  headers: ["HTTP headers", "Shows what the web server sends before the page."],
  security: ["Security headers", "Checks five headers that protect a site's visitors."],
  http: ["HTTP versions", "Tests whether the site speaks HTTP/2 and HTTP/3, which load pages faster."],
  dns: ["DNS lookup", "Shows one type of DNS record. PTR finds the name of an IP address."],
  propagation: ["DNS propagation", "Asks public DNS services around the world, to see if a DNS change has reached them."],
  whois: ["WHOIS", "Shows who the domain is registered with, until when, and whether its DNS is signed (DNSSEC)."],
  caa: ["CAA records", "Shows which companies may issue certificates for the domain."],
  email: ["Email health", "Checks the DNS records that deliver email and stop others from faking it."],
  blocklist: ["Email blocklists", "Looks for a mail server in five lists of known spam senders. Enter a domain or its IP address."],
  ping: ["Ping", "Sends 4 small packets and times the answers."],
  traceroute: ["Traceroute", "Lists the routers between this server and the domain."],
  port: ["Port check", "Tries to connect to one port. Pick a common port, or enter your own."],
  owner: ["IP owner", "Shows which network an address belongs to, and the country it's registered in."],
  myip: ["What is my IP?", "Shows the address that websites see when you visit them, and whose network it is."],
  subnet: ["Subnet calculator", "Works out the size and the address range of a network."],
};

// The kinds of input. "fits" decides if what you typed for one tool also works for the next.
const isNetwork = text => /^[\d.a-f:]+\/\d+$/i.test(text);
const isAddress = text => /^[\d.]+$/.test(text) || /^[\da-f]*:[\da-f:]+$/i.test(text);
export const INPUTS = {
  domain: { label: "Domain", example: "example.com", fits: text => !isNetwork(text) && !isAddress(text) },
  host: { label: "Domain or IP address", example: "example.com or 8.8.8.8", fits: text => !isNetwork(text) },
  subnet: { label: "Network", example: "192.168.1.0/24", fits: isNetwork },
  nothing: { label: "", example: "", fits: () => true },
};
