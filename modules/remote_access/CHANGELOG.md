# remote_access changelog

## 1.0.1

- The Info section shows only to requesters who may read `settings.modules`, like the status route.

## 1.1.0

- The encrypted link can travel inside requests to the server's own URL (`sealed.py`, `link.SealedTunnel`): same pinned keys and handshake, no UDP, gateway or DHT. The desktop app and the uploader use it first.
- A dial tries the addresses it was given before STUN, gateways or the DHT.
- DHT: the desktop app and the uploader keep their node list (`dht.json` beside `link.json`). A lookup also keeps nodes it only heard of, up to 200, and saves them at once; a lookup nobody answers (offline) drops none; the routers are asked as soon as the first cached nodes are silent.
- The DHT search looks the server up and leaves its own address at the same time, and repeats until connected.

## 1.2.0

- Failed attempts on the encrypted link are logged: address, how it came (direct, gateway, DHT, or the server's URL), the device it named, why it was refused and how many so far. Links that come up, and dials to family peers that fail, name the key too.
- An address with 10 failed attempts in 15 minutes is held for an hour: unknown devices there are dropped unread, a paired device still gets in. Settings -> Info lists those addresses and blocks one for good (also "Blocked addresses" in the module's settings), which closes its live links too.
- Admins get a notification when an address is held, or when many addresses fail together.
- Several servers on one network are tested to keep apart, over the DHT and a gateway.

## 1.2.1

- The link's loop is a listed service, its device check and delayed restart are planned by the thread manager.
