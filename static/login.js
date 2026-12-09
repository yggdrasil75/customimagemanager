/* Login page behavior. Kept separate from static/auth.js (which runs on the
 * main app shell); this only loads on /login. */
(function () {
  const err = document.getElementById('login_err');
  const hint = document.getElementById('login_hint');
  const sub = document.getElementById('login_sub');
  const btn = document.getElementById('login_go');
  const user = document.getElementById('login_user');
  const pass = document.getElementById('login_pass');
  const totpBox = document.getElementById('login_totp_box');
  const totp = document.getElementById('login_totp');

  // a provider flow (OIDC) that failed comes back here as /login?error=...
  const back = new URLSearchParams(location.search).get('error');
  if (back) err.textContent = back;

  /** @brief One button per login provider; the provider's route runs the flow. */
  function renderProviders(list) {
    const box = document.getElementById('login_providers');
    const btns = document.getElementById('login_provider_buttons');
    if (!box || !btns || !list || !list.length) return;
    for (const p of list) {
      const a = document.createElement('a');
      a.className = 'block w-full py-2 text-center bg-gray-700 hover:bg-gray-600 border border-gray-600 rounded font-bold text-sm';
      a.textContent = p.label;
      a.href = p.url;
      btns.appendChild(a);
    }
    box.classList.remove('hidden');
  }

  fetch('/api/auth/config')
    .then(r => r.json())
    .then(c => {
      renderProviders(c.providers);
      if (c.needs_bootstrap) {
        sub.textContent = _t('login.first_run');
        hint.textContent = _t('login.first_run_hint');
      } else {
        hint.textContent = _t('login.mode', { mode: c.mode });
      }
    })
    .catch(() => {});

  async function login() {
    err.textContent = '';
    btn.disabled = true;
    try {
      const r = await fetch('/api/auth/login', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ username: user.value, password: pass.value,
                               totp: totp && totp.value ? totp.value.trim() : undefined }),
      });
      const d = await r.json();
      if (!r.ok) {
        // a module asked for a second factor: reveal the code field and resend with it
        if (d.second_factor && totpBox) {
          totpBox.classList.remove('hidden');
          err.textContent = r.status === 403 ? '' : (d.error || _t('login.failed'));
          hint.textContent = _t('login.enter_code');
          btn.disabled = false;
          totp.focus();
          return;
        }
        err.textContent = d.error || _t('login.failed');
        btn.disabled = false;
        return;
      }
      location.href = '/';
    } catch (e) {
      err.textContent = _t('errors.network_error');
      btn.disabled = false;
    }
  }

  btn.onclick = login;
  pass.addEventListener('keydown', e => { if (e.key === 'Enter') login(); });
  if (totp) totp.addEventListener('keydown', e => { if (e.key === 'Enter') login(); });
})();