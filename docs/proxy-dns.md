# Behind a proxy: DNS, HTTP/3 and UDP

A proxied Camoucat claims to be a Firefox running on a machine at the proxy's
exit. A server, and the networks on the way to it, see more of that machine
than its address: which resolver asked for the server's name, whether the
ClientHello was encrypted, whether the browser spoke QUIC, and from which
address. This page says what Camoucat does for each, per kind of proxy, and
what the proxy has to do for it to hold.

## The three cases

| | SOCKS5, `proxy_dns="exit"` (default) | SOCKS5, `proxy_dns="doh"` | HTTP proxy |
|---|---|---|---|
| Who resolves a name | the proxy | the browser, by DoH through the proxy | the proxy |
| The proxy is given | names | addresses | names |
| HTTPS records, so real ECH | no (GREASE ECH) | yes | no (GREASE ECH) |
| HTTP/3 and WebTransport | over UDP ASSOCIATE, once the origin's `Alt-Svc` is known | over UDP ASSOCIATE, from the first connection where the HTTPS record offers it | no |
| WebRTC UDP | over UDP ASSOCIATE | over UDP ASSOCIATE | none |
| TLS early data, connection coalescing | off, as Firefox has them behind any proxy | as with no proxy | off |
| `domainLookupStart`/`End` in Resource Timing | equal: no lookup happened | a lookup's, as with no proxy | equal |
| Speculative connections (`<link rel=preconnect>`) | none, as Firefox has behind any proxy | none | none |

HTTP/3 needs nothing set: with a SOCKS5 proxy that grants UDP ASSOCIATE it is
used in both modes. `exit` is the default because it asks nothing of the proxy
but what a SOCKS5 proxy does. `doh` uses HTTP/3 a connection sooner and sends
real ECH, but a proxy that refuses the DoH host leaves it no resolver, and
every page then fails.

`proxy_dns` is a launch option of both packages. It applies to the launch
proxy. A context given its own proxy (`NewContext(proxy=...)`,
`new_context(proxy=...)`) is always in the `exit` or HTTP column: the browser has one
DoH client, which uses the launch proxy, and a context's names must not be
asked through another context's exit. What a page leaves behind when the
context closes (a beacon, a keepalive fetch, a service worker at work) keeps to
the context's proxy too, with its credentials
([`a-closed-context-keeps-its-proxy`](../ci/tribal-rules.yml)). A proxy
auto-config script of the machine's that fails does not send a page around
either proxy (`proxy-filter-after-pac-failure.patch`). A persistent context
(`persistent_context=True`) has the launch proxy, in the launch's column.

## `doh`: the browser resolves, through the proxy

Stock Firefox resolves names itself and connects to addresses. It asks for the
HTTPS record with the address, and the record is what carries an origin's ECH
configuration and its `alpn=h3`. A browser that hands the proxy a name has no
record: it sends a GREASE ECH extension where stock sends a real one, and it
learns about HTTP/3 only from `Alt-Svc`, one connection late.

With `proxy_dns="doh"` the launcher sets `network.trr.mode` to 3 (DoH only,
no fallback to this host's resolver) and `network.trr.uri` to
`https://mozilla.cloudflare-dns.com/dns-query`, the resolver Firefox's own DoH
rollout uses. Juggler then gives the launch proxy addresses instead of names
(`NetworkObserver.js`), except for the DoH request itself, whose host the exit
resolves. The proxy's own host name is the one name this host's resolver is
asked (`network.trr.excluded-domains`).

The resolver an authoritative DNS server sees is therefore Cloudflare's, asked
from the exit. That is what it sees of a stock Firefox in the countries where
Mozilla has rolled DoH out (the `doh-config` collection of Remote Settings on
2026-11-21: US, CA, RU and UA, all with `cloudflare-global` among the
providers). Elsewhere stock asks the network's own resolver, and a Firefox
user there who turned DoH on is the population this matches. Pass your own
`network.trr.uri` in `firefox_user_prefs` to use another resolver.

The resolver's timeouts are the ones Firefox has with DoH alone, and the
launcher changes none of them. A lookup waits up to 30 seconds for its answer
(`network.trr.request_timeout_mode_trronly_ms`), longer than a system resolver
waits, so a slow proxy delays a page rather than failing it. A proxy that
refuses the CONNECT to the DoH host leaves no resolver at all: every
navigation fails at once with `NS_ERROR_UNKNOWN_HOST`, and lookups succeed
again once the proxy accepts it. That error on every page means the proxy is
refusing or cannot reach the DoH host, not that the name is wrong
([`socks5-proxy-resolves-unless-doh-is-asked-for`](../ci/tribal-rules.yml)).

DNS prefetch stays on, as it is with no proxy. Firefox turns it off behind
any proxy, and Juggler turns it off for every other proxy before the first
load. In `doh` mode the prefetch is a DoH lookup through the proxy, so it is
what a resolver sees of a stock Firefox: a page's `<link rel=dns-prefetch>`
is asked for, and so is the HTTPS record of a WebSocket's host, which
Firefox asks for only by prefetch. uBlock Origin, which Camoucat loads by
default, turns prefetch off with its "Disable pre-fetching" setting, on by
default: with it, those names go unasked, as in a stock Firefox with uBlock
Origin. The DoH request itself is never prefetched
(`trr-prefetch-proxy-dns.patch`): its host is the exit's to resolve, and TRR
does not answer for its own server's name, so a prefetch would ask this host's
resolver for it.

The browser now picks the address family, so it has to know whether the exit
has IPv6. When the launch looks the exit up (`geoip`), it also asks an
IPv6-only host through the proxy, and sets `network:ipv4Only` when that fails.
Without `geoip` nothing is asked. Behind an exit that has no IPv6, a dual-stack
origin's QUIC is then tried at its IPv6 address and lost, and its pages stay on
HTTP/2 over TCP: pass `geoip=True`, or `network:ipv4Only` in the config.

## `exit`: the proxy resolves

The proxy is sent names, over CONNECT and in UDP ASSOCIATE datagrams (WebRTC's
STUN and TURN servers). Nothing is resolved by the browser, and the resolver an
authoritative server sees is the exit's. The cost is what the
table's first column lacks: no HTTPS records, so no real ECH, and Resource Timing shows no
lookup. HTTPS-First looks up the HTTPS record of an `http://` page by itself;
it asks for the page's proxy first (`https-first-proxy-dns.patch`), as before
that is known Firefox takes this host for the resolver.
HTTP/3 is learnt from `Alt-Svc` alone: the first connection to an
origin is TCP, and once its `Alt-Svc` is cached the next ones go over QUIC
through the relay, addressed by name. Without a record there is nothing to
start QUIC on before the first response, and no QUIC is tried blind. It works
with a proxy that cannot carry the DoH request, and shows an authoritative
server the exit's own resolver.

## Optimistic data: the ClientHello behind the CONNECT request

A Firefox with no proxy sends its ClientHello as soon as the TCP handshake is
done: an origin measured it 0.4 to 1.5 ms behind the handshake's last ACK.
Behind a SOCKS proxy the exit does that handshake, tells the browser, and the
browser sends the ClientHello then. The origin sees it one round trip between
the exit and the browser later, 37 to 70 ms in the same measurement, on every
TLS connection.

The pref `network.proxy.socks5_optimistic_data` (off by default; set it through
`firefox_user_prefs`) changes that. With it the SOCKS5 layer reports the
connection made once it has sent the CONNECT request, after the method and
username/password exchange, instead of when the proxy's reply has arrived
(`zz-socks5-optimistic-data.patch`). TLS starts at once, so the ClientHello
is on its way to the proxy before the proxy has connected, and a proxy that
keeps it can send it the moment its own handshake with the destination is
done. The proxy's reply is read, and consumed, by the SOCKS5 layer when TLS
first reads; what follows it is the ServerHello.

- **Only a TLS connection's first flight.** A connection with no TLS layer
  (plain HTTP) waits for the reply as before, as does SOCKS4, an HTTP proxy,
  and a UDP ASSOCIATE.
- **The origin receives the bytes it receives today.** The ClientHello is
  NSS's, written as NSS writes it with no proxy. On the hop to the proxy the
  request and the ClientHello are separate writes on a socket with Nagle's
  algorithm off. The origin sees nothing of how they are segmented: the exit's own
  TCP stack segments what the exit writes.
- **A refused CONNECT is the error it is without the pref**
  (`NS_ERROR_CONNECTION_REFUSED` and the others of RFC 1928 §6). The bytes
  sent ahead went nowhere. It is asked fewer times, though: a refusal met
  while connecting is retried by the connection attempt itself, and this one
  arrives after it (one navigation to a refusing destination: 2 CONNECTs
  without the pref, 1 with).
- **The connection counts as made earlier.** Resource Timing's `connectEnd`
  is when the request was sent, and the exit's handshake with the destination
  is inside the TLS time that follows. What runs only while connecting stops
  earlier too: the backup connection Firefox opens after 250 ms without one
  (`network.http.connection-retry-timeout`), the 90 second connect timeout
  (`network.http.connection-timeout`), and trying a name's next address after
  a refusal. A destination that never answers is given up when the proxy
  says so or when the TLS handshake times out
  (`network.http.tls-handshake-timeout`, 30 seconds).
- **It applies to every SOCKS5 proxy of the browser**, a context's own too:
  it is a pref, not a property of one proxy.

Turn it on only for a proxy that is known to forward those bytes, on every
hop. A proxy that discards what it received before its reply answers the
CONNECT, and the handshake then waits for a ServerHello that cannot come.
Every HTTPS navigation hangs: each handshake waits out
`network.http.tls-handshake-timeout` (30 seconds) and Firefox opens another,
as it does with a server that never answers. Measured, one navigation had not
failed after 200 seconds and six connections; with the timeout set to 5
seconds it failed with `NS_ERROR_NET_TIMEOUT` after 25 seconds or more and
two. A navigation with no proxy, to an origin that never answers a
ClientHello, had not failed after 60. The
browser cannot tell a lost ClientHello from a slow server, and does not retry
without the pref: that retry would be one more connection the origin sees
([`optimistic-data-is-opt-in-and-tls-only`](../ci/tribal-rules.yml)).

## QUIC through UDP ASSOCIATE

`zz-http3-socks5-udp.patch` sends every datagram of a QUIC connection through a
SOCKS5 UDP ASSOCIATE relay (RFC 1928 §7), on the proxy the request uses. The
association is the one WebRTC uses (`mozilla::net::Socks5UdpAssociation`).

- **One association per QUIC connection**, as each connection has a UDP socket
  of its own without a proxy. A relay that gives each association its own exit
  port shows a server what a NAT shows it.
- **Nothing leaves around the relay.** There is no direct path to fall back to
  and none to migrate to. The handshake starts when the relay is granted, so a
  slow proxy delays it rather than losing its first packets.
- **Which race decides between QUIC and TCP** follows Firefox's own
  `network.http.happy_eyeballs_enabled`. Camoucat leaves the pref at the value
  compiled into Firefox, false; Mozilla turns it on for release profiles by a
  rollout. Where it is false, Firefox's older timers decide: QUIC gets 50 ms
  from an HTTPS record (`network.dns.httpssvc.http3_fast_fallback_timeout`) or
  100 ms from Alt-Svc (`network.http.http3.backup_timer_delay`) before TCP is
  started too. Behind the proxy a timer that runs out starts again for the
  relay's setup and a round trip to the proxy
  ([`http3-is-raced-on-the-exits-clock`](../ci/tribal-rules.yml)). `exit` mode
  always uses these timers: a proxy given names has nothing to race.
- **With that pref on, `doh` mode races as Happy Eyeballs v3 does with no
  proxy.** A name's addresses and HTTPS record are asked for together, the
  connection the record names is tried first, and another is started beside it
  each time the newest has gone 50 ms without connecting
  (`network.http.happy_eyeballs_connection_attempt_delay`, doubling with every
  attempt in progress). Firefox turns this off behind any proxy; Camoucat keeps
  it for a SOCKS5 proxy that is given addresses.
- **That race runs on the exit's clock.** Behind the proxy an attempt sends
  nothing until the proxy has been asked for it, and its answer crosses the
  proxy: a QUIC attempt waits for its association, a TCP one for the SOCKS
  handshake. The 50 ms would run out on an attempt a Firefox at the exit is
  still waiting for, and the origin would get a connection stock never
  opens. So the clock the race reads is set back by what the proxy has cost
  the attempts in progress: the time each spent before its request to the
  proxy was sent, and the round trips to the proxy its answer needs (one,
  or two for a TCP connection without optimistic data, whose
  ClientHello waits for the proxy's reply). An attempt that loses the race
  is closed that much later, having reached the origin that much later.
- **A lookup in flight does not let TCP start ahead.** The race waits only
  25 ms for an HTTPS record once it has an address, which it has at once when
  something else resolved the name first (uBlock Origin does, for every
  request). A Firefox at the exit has its resolver beside it; behind the
  proxy the answer has the proxy to cross, the wait ran out, and the request
  went over TCP to the URL's port, with a GREASE ECH extension and no HTTP/3.
  So the race's clock stands still while an answer is outstanding. While a
  query waits to be sent, for a connection to the resolver through the
  proxy, it stands still for as long as that takes, up to the DoH request's
  timeout: a page that has had quick answers over an open connection would
  otherwise count the next query, which has a new connection to make, as
  late. Once the query is sent, the limit is measured on the DoH requests
  themselves, which are the only thing that crosses the whole path to the
  resolver: the time after which an answer is late by RFC 6298's rule, the
  smoothed answer time plus four times its variation, over the answers so
  far. Nothing is read from the SOCKS
  handshake for this: a proxy whose endpoint runs on the browser's machine
  and forwards to the exit answers the greeting at once, however far the exit
  is. The time the clock has stood still is not given back when the limit
  falls, as it does when answers speed up while one is still outstanding:
  the clock would jump ahead by it, and the race would start TCP beside a
  QUIC attempt that a Firefox at the exit is still waiting for. An answer
  that is lost, or slower than that limit, is given up as stock gives it up,
  25 ms later: the request goes over TCP without the record.
- **A connection closed before its relay is ready sends nothing.** All it
  has to say by then is that it closed, in the first datagram of a
  connection its peer never saw.
- **A proxy without UDP is a network without UDP.** If the proxy refuses the
  association, the connection's datagrams are dropped silently. Firefox then
  does what it does on a network that blocks UDP: the TCP connection it races
  wins, and HTTP/3 is not tried again for that origin for a while. TCP starts
  at the timers' next look after the refusal, 100 ms later at most.
- **A proxy that does not answer holds TCP back for less than two seconds.**
  The timers wait 1.8 seconds for a relay (`HttpConnectionUDP::RelayWait`) and
  then start TCP; a relay granted later can still win the request. After 5
  silent seconds the proxy is taken to have refused. WebRTC's associations
  have no such limit: nothing else is waiting for them.
- **An association lost in use ends its connection.** When the control
  connection closes under a relay that was carrying datagrams, the QUIC
  connection is reset as it is when its socket fails, and its requests are
  sent again over TCP. Left open, it would hold each of them for the 30
  second idle timeout.
- **The server sees stock's packets.** The framing is added below neqo, on the
  socket a direct connection uses, so transport parameters, Initial padding,
  datagram sizes, ECN marks and batching are the ones of a direct connection.
  The relay header (10 bytes for IPv4, 22 for IPv6) is on the hop to the proxy
  only.
- **The hop to the relay may fragment; the datagram is never made smaller.**
  Firefox forbids fragmenting on its QUIC socket and sends 1252 bytes to an
  IPv4 peer, 1232 to an IPv6 one. With the header on, and the relay's own IP
  and UDP headers, that is a packet of 1282 to 1310 bytes, which a 1280-byte
  link (a VPN or a tunnel to the proxy) does not carry. So the socket that
  reaches a relay allows fragmenting, and sends each datagram on its own: a
  segmented send cannot fragment. The relay reassembles and sends the peer the
  datagram a direct browser sends
  ([`relay-hop-may-fragment`](../ci/tribal-rules.yml)).
- **A proxy given names is sent names.** In `exit` mode, and through a
  context's own proxy, each datagram is addressed by the origin's name (the
  `Alt-Svc` host when it names one), and nothing is resolved on this machine.
  neqo needs a peer address, so the connection is given a placeholder from
  TEST-NET-1 (`192.0.2.1`) that never leaves the browser: replies addressed
  by the name, or from the address the relay resolved it to, are handed to
  neqo as coming from the placeholder. That address is IPv4, so neqo sizes
  its datagrams for an IPv4 peer, and no other address family is tried.
- **SOCKS5 only.** SOCKS4 and HTTP proxies carry no UDP, and are sent none.

## One connection for several hosts

Firefox sends a request over an HTTP/2 or HTTP/3 connection it already has to
another host, when both names have an address in common (or the server names
the host in an ORIGIN frame) and the certificate covers both. What it compares
says nothing about the proxy, and with a bypass list one context has
connections of both kinds. By default they stay apart by accident: Firefox
leaves the page's site out of a proxied connection's partition key, and has it
in a direct one's. With `privacy.partition.network_state.connection_with_proxy`
on, a proxied host joined a bypassed host's direct connection, and its server
saw this machine's address. So a request joins only a connection that uses the
same proxy, or no proxy as it does (`nsHttpConnectionInfo::SameProxy`).
`browser/tests/playwright/patches/proxy-bypass-coalescing.py` checks both ways
Firefox finds such a connection.

## What the proxy must do

For the claim "a Firefox at the exit" to hold, a SOCKS5 proxy has to:

1. Grant UDP ASSOCIATE, with the same credentials as CONNECT, and keep the
   association for as long as its control connection is open.
2. Send an association's datagrams from the address its CONNECTs exit from.
3. Give each association an exit port of its own and keep it for the
   association's life. Where it is free, make it the port the association's
   datagrams arrive from, as most home routers keep a machine's port: WebRTC
   sends them from its host candidate's port, so a STUN server then sees that
   port, as it would with no proxy.
4. Relay datagrams of at least 1500 bytes whole, in both directions, and send
   each to its destination as one unfragmented packet with don't-fragment set,
   as the browser's own socket would. On the hop to the client, accept
   fragments and fragment what does not fit: that hop carries the relay header
   too.
5. Copy the ECN bits of each datagram, in both directions. QUIC marks ECT(0)
   and validates the path; a relay that clears the bits makes every connection
   look like one on an ECN-bleaching path.
6. Accept IPv4 and IPv6 destinations, and relay to IPv6 where the exit has it.
7. Resolve names for `exit` mode and for the DoH request, from the exit: in
   CONNECT requests and as the destination of UDP ASSOCIATE datagrams. A
   relay may answer a datagram sent to a name from the name or from the
   address it resolved.
8. For `network.proxy.socks5_optimistic_data` only: keep every byte that arrives on a CONNECT's
   connection after the request, send it to the destination as soon as the
   destination is connected, in the order received and as one write, and only
   then reply. A chain of proxies has to do this on every hop.

## Differences from stock that remain

- The DoH requests travel over TCP, also after the resolver has announced
  HTTP/3 (`Alt-Svc`). Stock tries HTTP/3 first with Cloudflare; only the DoH
  provider can tell.
- In `exit` mode and behind an HTTP proxy, what their columns in the table lack.
  In `exit` mode the first connection to an origin is TCP where stock, which
  has the HTTPS record, may open QUIC at once, and an origin reachable only
  over IPv6 is sent datagrams of IPv4 size.
- Without optimistic data, a TLS connection's ClientHello reaches the
  origin a round trip between the exit and the browser after the TCP
  handshake. With it, `connectEnd` no longer marks the end of that handshake.
- Behind any proxy, a `<link rel=preconnect>` opens no connection.
- The first hop is 10 or 22 bytes larger per datagram than what the server
  receives, and is fragmented on a link too small for it. A network between
  the browser and the proxy that drops IP fragments loses those datagrams, and
  the browser falls back to TCP.
- A TCP connection raced against QUIC starts later than it does at the exit,
  by the delay of the proxy. An origin whose QUIC is slow or blocked sees the
  TCP connection that much later.
- An HTTPS record whose answer is lost is given up later than at the exit, by
  the time the resolver's answers have been taking through the proxy. The
  request then goes over TCP, as it does at the exit.
- What a TCP attempt costs behind the proxy is measured on the SOCKS greeting.
  A proxy whose endpoint runs on the browser's machine answers it at once, so
  a TCP attempt is charged nothing: an origin that announces HTTP/3 and
  answers none sees two TCP connections where it sees one from its exit.
- Timers inside QUIC and TLS run on the round trip of the whole path, the
  proxy's included. An origin whose record offers an ECH configuration it
  rejects sees more TCP connections than it does from its exit: the QUIC
  connection takes three probe timeouts to close, and TCP is raced meanwhile.
- Datagrams to a relay are sent one per system call. Nothing past the browser's
  own machine sees that.
- Path MTU discovery is off in Firefox 159 (`network.http.http3.pmtud`). If
  Mozilla turns it on, probes would measure the path through the relay.
