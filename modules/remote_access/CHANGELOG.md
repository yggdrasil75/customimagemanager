# remote_access changelog

## 1.0.1

- The Info section shows only to requesters who may read `settings.modules`, like the status route.

## 1.1.0

- The encrypted link can travel inside requests to the server's own URL (`sealed.py`, `link.SealedTunnel`): same pinned keys and handshake, no UDP, gateway or DHT. The desktop app and the uploader use it first.
- A dial tries the addresses it was given before STUN, gateways or the DHT.
- DHT: the desktop app and the uploader keep their node list (`dht.json` beside `link.json`). A lookup also keeps nodes it only heard of, up to 200, and saves them at once; a lookup nobody answers (offline) drops none; the routers are asked as soon as the first cached nodes are silent.
- The DHT search looks the server up and leaves its own address at the same time, and repeats until connected.
