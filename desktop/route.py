"""! @file
@brief The desktop app over the end-to-end encrypted link (Remote access on the server).

Pairing, from the window: sign in once where the server answers (at home), then
Server > Pair this app for the encrypted link. pair_with_server() makes this app's key
(link.json beside the desktop config), adds it to the account's My devices through
the API, and stores the server's code - which also says how to find the server from
outside. The app's code says it is the desktop app, so the server lets this key reach
the whole app over the link (every request still needs the sign-in, as on the LAN).
Nothing is copied by hand.

Check words. Pairing swaps public keys over whatever connection there is, and over
plain HTTP someone on the network could swap them for their own and sit in the middle
of every later link. So the code asks the server to hold this key, and both ends show
four words made from the two keys (upload.check_words / pairing.code_words): this app
in its window, the server on this device's row in My devices. A swapped key changes
the words. Only "They match" there lets the key onto the link - and the server takes
that click only over HTTPS, on itself, or from a network the admin treats as local,
since whoever could swap a key could also rewrite a plain-HTTP page and click for you.

Where the server can't be signed in to directly, the sign-in window can still swap
codes by hand (own_code / take_code), like the uploader's --pair.

Routes (the sign-in window's "Encrypted link" choice, `--link`):

  auto  the server URL directly when it answers and accepts plain HTTP from this
        machine (or is HTTPS, or this machine); the link when it doesn't answer or
        refuses plain HTTP from here. A server on this machine is always direct, so
        "start a local server" keeps working. Once paired from the window, a plain HTTP
        address uses the link every time.
  on    always the link: nothing crosses the network unencrypted, at home or away.
  off   never.

While the server's URL answers, a paired app's link travels inside requests to that URL
(remote_access/sealed.py): over HTTPS a second layer under TLS, over plain HTTP the
encryption. Only when it can't does the link dial UDP: the URL's host first, then gateways
and the DHT. An HTTPS server without such a link (older, or Remote access off) is used over
its TLS alone in "auto".

The link is a 127.0.0.1 port on this machine (upload.LinkTunnel): the client, the
thumbnails and "Open the web app" all use it while it is up.
"""

import os

import upload

from .server import is_local

MODES = ("auto", "on", "off")
## @brief Sign-in window labels, in MODES order.
LABELS = ("Auto: when the server is unreachable or refuses plain HTTP",
          "Always: everything over the encrypted link",
          "Never")
APP = "desktop"
WHO = "the desktop app"
PAIR_HINT = "sign-in window -> Encrypted link, or: python -m desktop --pair"


def default_path(config_path):
    """! @brief link.json beside the desktop app's config.json."""
    return os.path.join(os.path.dirname(config_path), "link.json")


def mode_of(label_or_mode):
    """! @brief A MODES value from a mode or a LABELS entry (unknown -> auto)."""
    if label_or_mode in MODES:
        return label_or_mode
    return MODES[LABELS.index(label_or_mode)] if label_or_mode in LABELS else "auto"


def label_of(mode):
    return LABELS[MODES.index(mode)] if mode in MODES else LABELS[0]


def paired(path):
    cfg = upload.read_link_config(path)
    return bool(cfg.get("priv") and cfg.get("server_pub"))


def status(path):
    """! @brief One line saying whether and with which server this app is paired."""
    cfg = upload.read_link_config(path)
    if not cfg.get("priv"):
        return "Not paired. Sign in, then Server > Pair this app for the encrypted link."
    if cfg.get("server_pub") and cfg.get("confirm_pending"):
        return ("Paired as {}, waiting for its check words to be confirmed: {}. In My devices this app's "
                "row must show the same words; press \"They match\" there (over HTTPS, on the server, or "
                "from a local network).".format(cfg.get("name"), " ".join(words(path))))
    if not cfg.get("server_pub"):
        return ("This app's code is made ({}); paste the server's \"Code for the app\" below."
                .format(cfg.get("name")))
    return "Paired as {} with {} (key {}).".format(cfg.get("name"), cfg.get("server_name") or "the server",
                                                   upload.fingerprint(cfg["server_pub"]))


def words(path):
    """! @brief This pairing's four check words ([] before the server's code is in)."""
    cfg = upload.read_link_config(path)
    if not (cfg.get("pub") and cfg.get("server_pub")):
        return []
    return upload.check_words(cfg["server_pub"], cfg["pub"])


def own_code(path, name=""):
    """! @brief This app's pairing code, making its key on first use.
    @throws RuntimeError when the link code can't load (the cryptography package)."""
    cfg = upload.read_link_config(path)
    upload.new_link_identity(cfg, name, APP, sas=True)
    upload.write_link_config(cfg, path)
    return upload.pairing_code(cfg)


def take_code(path, code):
    """! @brief Store the server's "Code for the app" (making this app's key if needed).
    @throws ValueError (a bad code) / RuntimeError (no cryptography)."""
    cfg = upload.read_link_config(path)
    upload.new_link_identity(cfg, "", APP, sas=True)
    upload.take_server_code(cfg, code)
    cfg["confirm_pending"] = True           # until a link comes up: the server took the key
    upload.write_link_config(cfg, path)
    return cfg


def pair_with_server(client, path, service, name=""):
    """! @brief Pair over a signed-in session: add this app to the account's devices (or
    re-key the device it was paired as before), then store the server's code.
    @param client   a signed-in desktop Client (a password session: an API key can't pair).
    @param service  the server's "device_pairing" client service (/api/module_ui
                    client_services): {save_url, key_url}; whichever module offers it.
    @return the link config. @throws ValueError with the server's reason."""
    code = own_code(path, name)
    cfg = upload.read_link_config(path)
    body = {"name": cfg["name"], "pairing_code": code}
    if cfg.get("device_id"):
        body["id"] = cfg["device_id"]
    j = client.post(service["save_url"], body)
    if not j.get("ok") and body.get("id"):           # removed on the server since: a new device
        body.pop("id")
        j = client.post(service["save_url"], body)
    if not j.get("ok"):
        raise ValueError(j.get("error") or "the server did not add this app to its devices")
    k = client.post(service["key_url"], {"id": j["id"], "mode": "remote"})
    if not k.get("ok") or not k.get("pairing_code"):
        raise ValueError(k.get("error") or "the server did not hand out its code")
    cfg = take_code(path, k["pairing_code"])
    cfg["device_id"] = j["id"]
    upload.write_link_config(cfg, path)
    if k.get("note"):
        cfg["note"] = k["note"]                      # e.g. Remote access is off: the link can't work yet
    return cfg


def open_route(url, mode, path, say=lambda text: None):
    """! @brief How to reach `url` with route `mode`. @return (base_url, tunnel or None, error)."""
    if mode == "auto" and is_local(url):
        return url, None, ""                # this machine (maybe a server to start): direct
    base, tunnel, err = upload.open_route(url, mode, (), False, True, path, say=say, who=WHO,
                                          pair_hint=PAIR_HINT)
    cfg = upload.read_link_config(path)
    if tunnel is not None and cfg.get("confirm_pending"):
        cfg.pop("confirm_pending")          # the server let this key in: the words were confirmed
        upload.write_link_config(cfg, path)
    elif err and cfg.get("confirm_pending") and cfg.get("server_pub"):
        err += (" - the server only lets this app in once its check words ({}) are confirmed in "
                "My devices.".format(" ".join(words(path))))
    return base, tunnel, err