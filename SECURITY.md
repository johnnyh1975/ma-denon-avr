# Security

## Reporting a vulnerability

Please report a vulnerability **privately**, not as an issue:
[report it here](https://github.com/johnnyh1975/ma-denon-avr/security/advisories/new).
You get an answer within 7 days. Say which version you use and, if you can,
how to reproduce it.

## Supported versions

Fixes go into the newest version only. Update through the Music Assistant marketplace.

## What the provider talks to

- **The receiver, on the local network only:** its web interface (HTTP, port 80 or 8080),
  telnet (port 23, only with "Instant updates over telnet" on), its UPnP media renderer
  (for Zone 2 and Zone 3 playback), and SSDP on the local network to find receivers
  (can be switched off). Music Assistant always opens the connection; nothing listens
  for the receiver.
- **The receiver fetches the stream** of Zone 2 and Zone 3 from Music Assistant's own
  stream server.

There is no account, no cloud service and no data sent anywhere else.
