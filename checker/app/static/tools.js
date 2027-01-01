// What the page says about each tool: its name, what it does, and other words people search for. The server says which tools exist and what they need.

export const GROUPS = {
  "Website": ["check", "redirects", "ssl", "headers", "security", "http"],
  "Domain and DNS": ["dns", "propagation", "history", "whois", "caa"],
  "Email": ["email", "blocklist"],
  "Address and network": ["ping", "traceroute", "port", "owner", "myip", "subnet"],
};

export const TOOLS = {
  check: ["Full check", "Find out why a website isn't working. Checks its DNS, its certificate and its home page together.", "down broken slow offline uptime dns ssl"],
  redirects: ["Redirects and timing", "Follows every redirect, and shows where the time goes on the way to the page.", "speed slow 301 302 loading"],
  ssl: ["SSL certificate", "Shows which names the certificate covers, who issued it, and which TLS versions the server accepts.", "tls https expired padlock"],
  headers: ["HTTP headers", "Shows what the web server sends before the page.", "server response curl"],
  security: ["Security headers", "Checks five headers that protect a site's visitors.", "hsts csp clickjacking"],
  http: ["HTTP versions", "Tests whether the site speaks HTTP/2 and HTTP/3, which load pages faster.", "http2 http3 quic"],
  dns: ["DNS lookup", "Shows one type of DNS record. PTR finds the name of an IP address.", "nameserver a aaaa cname mx ns txt soa ptr reverse dig nslookup"],
  propagation: ["DNS propagation", "Asks public DNS services around the world, to see if a DNS change has reached them.", "nameserver resolver"],
  history: ["IP history", "Shows the addresses a domain used before, when they were seen, and who owns them today.", "old past previous hosting passive dns"],
  whois: ["WHOIS", "Shows who the domain is registered with, until when, and whether its DNS is signed (DNSSEC).", "registrar expiry nameserver"],
  caa: ["CAA records", "Shows which companies may issue certificates for the domain.", "ssl issuer"],
  email: ["Email health", "Checks the DNS records that deliver email and stop others from faking it.", "mx spf dkim dmarc spam"],
  blocklist: ["Email blocklists", "Looks for a mail server in five lists of known spam senders. Enter a domain or its IP address.", "blacklist spam dnsbl reputation"],
  ping: ["Ping", "Sends 4 small packets and times the answers.", "latency icmp alive"],
  traceroute: ["Traceroute", "Lists the routers between this server and the domain.", "route hops"],
  port: ["Port check", "Tries to connect to one port, such as 443 for HTTPS. Enter a number from 1 to 65535.", "open closed firewall ssh"],
  owner: ["IP owner", "Shows which network an address belongs to, and the country it's registered in.", "asn whois hosting provider isp location"],
  myip: ["What is my IP?", "Shows the address that websites see when you visit them, and whose network it is.", "address isp vpn"],
  subnet: ["Subnet calculator", "Works out the size and the address range of a network.", "cidr netmask ip range"],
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
