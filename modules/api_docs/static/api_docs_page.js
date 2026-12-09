/* The /docs page (templates/api_docs.html): Swagger UI over the server's OpenAPI
 * document. "Try it out" runs as the signed-in browser: the session cookie goes
 * along (same origin) and every request that changes something gets the session's
 * X-CSRF-Token, read once from /api/auth/me. Loaded after swagger-ui-bundle.js;
 * the page holds <div id="swagger" data-doc-url="/api/openapi.json">. */
(function () {
  /** @brief Methods the server checks the CSRF token on (all but these). */
  const SAFE = ["GET", "HEAD", "OPTIONS"];

  /** @brief The session's CSRF token, or "" (signed out, auth off, network error). */
  function readCsrf() {
    return fetch('/api/auth/me', { credentials: 'same-origin' })
      .then(r => (r.ok ? r.json() : {}))
      .then(d => (d && d.csrf) || '')
      .catch(() => '');
  }

  /** @brief A Swagger UI requestInterceptor: the session's cookie on every request,
   *  its CSRF token on every changing one (unless the request already sets one).
   *  @param token  a promise of the token, asked once for the whole page. */
  function csrfInterceptor(token) {
    return async (req) => {
      req.headers = req.headers || {};
      const m = String(req.method || 'GET').toUpperCase();
      if (!SAFE.includes(m) && !req.headers['X-CSRF-Token']) {
        const t = await token;
        if (t) req.headers['X-CSRF-Token'] = t;
      }
      req.credentials = 'same-origin';
      return req;
    };
  }

  /** @brief Swagger UI's options for the document at `docUrl`, shown in `#swagger`. */
  function options(docUrl, token) {
    return {
      url: docUrl,
      dom_id: '#swagger',
      deepLinking: true,
      docExpansion: 'none',
      filter: true,
      tryItOutEnabled: false,
      requestInterceptor: csrfInterceptor(token),
    };
  }

  /** @brief Start Swagger UI on the page's #swagger element; null when there is none. */
  function start() {
    const el = document.getElementById('swagger');
    if (!el || typeof window.SwaggerUIBundle !== 'function') return null;
    window.ui = window.SwaggerUIBundle(options(el.dataset.docUrl || '/api/openapi.json', readCsrf()));
    return window.ui;
  }

  window.CIMApiDocs = { csrfInterceptor, options, readCsrf, start };
  start();
})();