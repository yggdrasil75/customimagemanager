# transport changelog

## 1.0.1

- minor update to improve logging of potential security incidents

## 1.1.0

- The app can answer HTTPS by itself (Settings > Connection security, HTTPS port; off by default). Use your own certificate (certbot's files work, a renewed one is picked up without a restart) or none: the server then signs one for its names and addresses with its own certificate authority and renews it.
- The authority's certificate is a download in the settings tab (`/api/transport/pub/ca.crt`): install it once per device and browsers stop warning. Its private key is stored encrypted.
- HSTS is not sent on the app's own HTTPS port: it covers every port of a host name, and would cut off the plain one.

## 1.1.1

- The HTTPS server's threads and its delayed restart are run by the thread manager.
