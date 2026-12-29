// Signs visitors of docs/index.html in with a GitHub App and starts the workflows for them, in their own fork.
// The app may do a lot with their repositories, so their token never gets to the browser: the page only has it
// encrypted, and can only ask for what is in `api` below.
//
// Set up once, as described in README.md: /setup?key=<SETUP_KEY> creates the GitHub App.
const OWNER = 'GitHub30', REPO = 'gha-chrome';
const PAGE = 'https://github30.github.io/gha-chrome/';
const WORKFLOWS = ['chrome-tunnel.yml', 'gnome-tunnel.yml'];

const enc = new TextEncoder(), dec = new TextDecoder();
const base64 = bytes => btoa(String.fromCharCode(...new Uint8Array(bytes))).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
const unbase64 = text => Uint8Array.from(atob(text.replace(/-/g, '+').replace(/_/g, '/')), c => c.charCodeAt(0));
const random = () => base64(crypto.getRandomValues(new Uint8Array(24)));
const same = (a, b) => !!a && !!b && a.length === b.length && [...a].reduce((sum, c, i) => sum | c.charCodeAt(0) ^ b.charCodeAt(i), 0) === 0;

const key = async env => crypto.subtle.importKey('raw', await crypto.subtle.digest('SHA-256', enc.encode(env.SESSION_KEY)), 'AES-GCM', false, ['encrypt', 'decrypt']);
async function seal(value, env) {
  const iv = crypto.getRandomValues(new Uint8Array(12));
  return base64(iv) + '.' + base64(await crypto.subtle.encrypt({ name: 'AES-GCM', iv }, await key(env), enc.encode(JSON.stringify(value))));
}
async function unseal(text, env) {
  try {
    const [iv, data] = text.split('.').map(unbase64);
    const value = JSON.parse(dec.decode(await crypto.subtle.decrypt({ name: 'AES-GCM', iv }, await key(env), data)));
    return value.expires > Date.now() ? value : null;
  } catch {
    return null;
  }
}

class Failure extends Error {
  constructor(status, body) { super(body.error); this.status = status; this.body = body; }
}

async function github(path, token, method = 'GET', body) {
  const res = await fetch('https://api.github.com' + path, {
    method,
    body: body && JSON.stringify(body),
    headers: { accept: 'application/vnd.github+json', 'user-agent': REPO, ...token && { authorization: 'Bearer ' + token } },
  });
  const data = await res.json().catch(() => ({}));
  if (res.status === 401) throw new Failure(401, { error: 'signed out' });
  return { ok: res.ok, status: res.status, data, message: String(data.message || '') };
}

const redirect = (url, headers) => new Response(null, { status: 302, headers: { location: url, 'cache-control': 'no-store', 'referrer-policy': 'no-referrer', ...headers } });
const text = (message, status = 200) => new Response(message, { status, headers: { 'content-type': 'text/plain; charset=utf-8' } });
const toPage = values => redirect(PAGE + '#' + new URLSearchParams(values), { 'set-cookie': cookie('') });
const cookie = value => `state=${value}; Path=/; Max-Age=${value ? 1800 : 0}; HttpOnly; Secure; SameSite=Lax`;

// Creates the GitHub App with one click. GitHub sends its secret to /setup/done.
async function setup(url, env) {
  if (!same(url.searchParams.get('key'), env.SETUP_KEY)) return text('Not found', 404);
  if (await env.CONFIG.get('app')) return text('The GitHub App exists already.');
  const manifest = {
    name: 'gha-chrome-' + url.hostname.split('.')[1], url: PAGE, public: true,
    redirect_url: url.origin + '/setup/done', callback_urls: [url.origin + '/callback'], request_oauth_on_install: true,
    hook_attributes: { url: url.origin + '/', active: false },
    // Administration: to fork and to enable Actions in the fork.
    default_permissions: { actions: 'write', administration: 'write', contents: 'read', metadata: 'read' }, default_events: [],
  };
  const state = await seal({ setup: true, expires: Date.now() + 3600e3 }, env);
  return new Response(`<!DOCTYPE html><html lang="ja"><meta charset="utf-8"><meta name="viewport" content="width=device-width"><title>GitHub App</title>
<body style="font:16px/1.7 system-ui;max-width:560px;margin:40px auto;padding:0 16px">
<h1 style="font-size:22px">GitHub Appを作成</h1><p>${OWNER} でGitHubにログインした状態で押してください。次の画面で「Create GitHub App」を押すと完了です。</p>
<form method="post" action="https://github.com/settings/apps/new?state=${state}">
<input type="hidden" name="manifest" value="${JSON.stringify(manifest).replace(/&/g, '&amp;').replace(/"/g, '&quot;')}">
<button style="font:inherit;padding:10px 20px">GitHub Appを作成する</button></form>`, { headers: { 'content-type': 'text/html; charset=utf-8', 'cache-control': 'no-store', 'referrer-policy': 'no-referrer' } });
}

async function setupDone(url, env) {
  if (!(await unseal(url.searchParams.get('state') || '', env))?.setup) return text('Not found', 404);
  if (await env.CONFIG.get('app')) return text('The GitHub App exists already.');
  const { ok, data } = await github(`/app-manifests/${encodeURIComponent(url.searchParams.get('code'))}/conversions`, null, 'POST');
  if (!ok) return text('GitHub did not accept the code. Start again.', 400);
  if (data.owner.login.toLowerCase() !== OWNER.toLowerCase()) return text(`The app must belong to ${OWNER}. Delete it and start again.`, 400);
  await env.CONFIG.put('app', JSON.stringify({ id: data.id, slug: data.slug, client_id: data.client_id, client_secret: data.client_secret }));
  return redirect(`https://github.com/apps/${data.slug}/installations/new`);
}

// The nonce comes from the page and goes back to it, so that nobody else can sign a visitor in.
async function login(url, app, env, nonce = url.searchParams.get('nonce'), installing = url.searchParams.has('install')) {
  if (!/^[\w-]{16,64}$/.test(nonce || '')) return text('Bad request', 400);
  const state = await seal({ nonce, id: random(), installing, expires: Date.now() + 1800e3 }, env);
  const to = installing ? new URL(`https://github.com/apps/${app.slug}/installations/new`) : new URL('https://github.com/login/oauth/authorize');
  to.searchParams.set('state', state);
  if (!installing) {
    to.searchParams.set('client_id', app.client_id);
    to.searchParams.set('redirect_uri', url.origin + '/callback');
  }
  return redirect(to.href, { 'set-cookie': cookie(state) });
}

async function callback(request, url, app, env) {
  const state = url.searchParams.get('state');
  const saved = /(?:^|; )state=([^;]+)/.exec(request.headers.get('cookie') || '')?.[1];
  const known = same(state, saved) && await unseal(state, env);
  // GitHub also comes here when the app was installed or changed on its own page.
  if (!known) return toPage({ error: 'state' });
  const { nonce } = known;
  if (!url.searchParams.get('code')) return toPage({ error: 'denied', nonce });
  const res = await fetch('https://github.com/login/oauth/access_token', {
    method: 'POST',
    headers: { accept: 'application/json', 'content-type': 'application/json' },
    body: JSON.stringify({ client_id: app.client_id, client_secret: app.client_secret, code: url.searchParams.get('code') }),
  });
  const { access_token: token, expires_in } = await res.json().catch(() => ({}));
  if (!token) return toPage({ error: 'code', nonce });
  const user = (await github('/user', token)).data.login;
  const installations = (await github('/user/installations?per_page=100', token)).data.installations || [];
  if (!installations.some(i => i.app_id === app.id && i.account.login === user)) {
    return known.installing ? toPage({ error: 'install', nonce }) : login(url, app, env, nonce, true);
  }
  const session = await seal({ token, user, expires: Date.now() + Math.min(expires_in || 28800, 28800) * 1000 - 60e3 }, env);
  return toPage({ session, user, nonce });
}

// The visitor's fork, which is created when there is none. The owner uses the original.
async function repository({ token, user }) {
  if (user.toLowerCase() === OWNER.toLowerCase()) return { name: `${OWNER}/${REPO}`, own: true };
  const { ok, data } = await github(`/repos/${user}/${REPO}`, token);
  if (ok && data.fork && data.parent?.full_name === `${OWNER}/${REPO}`) return { name: data.full_name, created: Date.parse(data.created_at) };
  // This also finds a fork with another name.
  const fork = await github(`/repos/${OWNER}/${REPO}/forks`, token, 'POST', { default_branch_only: true });
  if (!fork.ok) throw refused(fork, 'fork');
  return { name: fork.data.full_name, created: Date.parse(fork.data.created_at) };
}

const refused = (res, step) => new Failure(409, /not accessible by integration/i.test(res.message) ? { error: 'install' } : { error: step, detail: `${res.status} ${res.message}`.slice(0, 200) });

function checkRun({ user }, repo, id) {
  const [owner, name, more] = String(repo).split('/');
  if (more !== undefined || owner.toLowerCase() !== user.toLowerCase() || !/^gha-chrome(-\d+)?$/.test(name) || !/^\d+$/.test(id)) throw new Failure(400, { error: 'bad request' });
  return `/repos/${owner}/${name}/actions/runs/${id}`;
}

const api = {
  // Returns { wait: true } while the fork is being created; then the page asks again.
  async start(session, { workflow, password, language, minutes }) {
    if (!WORKFLOWS.includes(workflow) || !/^[0-9a-f]{32}$/.test(password) || !/^[\w-]{0,35}$/.test(language ?? '') || !/^\d{0,3}$/.test(minutes ?? '')) throw new Failure(400, { error: 'bad request' });
    const { token } = session;
    const repo = await repository(session);
    const actions = `/repos/${repo.name}/actions`;
    const inputs = { password, ...language && { language }, ...minutes && { minutes } };
    let outdated = false;
    const send = () => github(`${actions}/workflows/${workflow}/dispatches`, token, 'POST', { ref: 'main', inputs, return_run_details: true });
    const dispatch = async () => {
      const res = await send();
      // An older fork does not know all inputs. GitHub says: Unexpected inputs provided: ["language", "minutes"]
      const unknown = res.status === 422 && /unexpected inputs/i.test(res.message) ? ['language', 'minutes'].filter(name => inputs[name] && res.message.includes(`"${name}"`)) : [];
      if (!unknown.length) return res;
      for (const name of unknown) delete inputs[name];
      outdated = true;
      return send();
    };
    let run = await dispatch();
    if (!run.ok && !repo.own) {
      // Actions are off in a new fork.
      await github(`${actions}/permissions`, token, 'PUT', { enabled: true, allowed_actions: 'all' });
      await github(`${actions}/workflows/${workflow}/enable`, token, 'PUT');
      run = await dispatch();
      if (!run.ok && Date.now() - repo.created < 45e3) return { wait: true };
      if (!run.ok && !/not accessible by integration/i.test(run.message)) {
        throw new Failure(409, { error: 'enable', url: `https://github.com/${repo.name}/actions`, detail: `${run.status} ${run.message}`.slice(0, 200) });
      }
    }
    if (!run.ok) throw refused(run, 'start');
    return { repo: repo.name, id: run.data.workflow_run_id, outdated, minutes: Number(inputs.minutes || (outdated ? 10 : 60)) };
  },
  async status(session, { repo, id }) {
    const path = checkRun(session, repo, id);
    const [jobs, artifacts] = await Promise.all([github(path + '/jobs', session.token), github(path + '/artifacts', session.token)]);
    if (jobs.status === 404) throw new Failure(404, { error: 'gone' });
    if (!jobs.ok || !artifacts.ok) throw new Failure(502, { error: 'github' });
    const job = jobs.data.jobs?.[0];
    const step = name => job?.steps?.find(s => s.name.startsWith(name));
    // The workflow publishes its address as the name of an artifact, as logs can't be read while it runs.
    const host = artifacts.data.artifacts.map(a => a.name).find(name => /^[a-z0-9-]+\.trycloudflare\.com$/.test(name));
    return {
      state: job?.status, conclusion: job?.conclusion, url: job?.html_url, host,
      ready: !!host && step('Check until')?.conclusion === 'success', since: step('Keep tunnel')?.started_at,
    };
  },
  async stop(session, { repo, id }) {
    const res = await github(checkRun(session, repo, id) + '/cancel', session.token, 'POST');
    if (!res.ok) throw new Failure(409, { error: 'stop' });
    return {};
  },
};

async function callApi(request, name, env) {
  const cors = { 'access-control-allow-origin': new URL(PAGE).origin, 'access-control-allow-headers': 'authorization, content-type', 'access-control-max-age': '86400', 'cache-control': 'no-store' };
  if (request.method === 'OPTIONS') return new Response(null, { status: 204, headers: cors });
  const reply = (body, status = 200) => Response.json(body, { status, headers: cors });
  if (request.method !== 'POST' || !Object.hasOwn(api, name)) return reply({ error: 'not found' }, 404);
  const session = await unseal((request.headers.get('authorization') || '').replace('Bearer ', ''), env);
  if (!session?.token) return reply({ error: 'signed out' }, 401);
  try {
    return reply(await api[name](session, await request.json()));
  } catch (e) {
    return e instanceof Failure ? reply(e.body, e.status) : reply({ error: 'github' }, 502);
  }
}

export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    if (url.pathname.startsWith('/api/')) return callApi(request, url.pathname.slice(5), env);
    if (request.method !== 'GET') return text('Not found', 404);
    if (url.pathname === '/setup') return setup(url, env);
    if (url.pathname === '/setup/done') return setupDone(url, env);
    if (url.pathname === '/login' || url.pathname === '/callback') {
      const app = JSON.parse(await env.CONFIG.get('app') || 'null');
      if (!app) return text('The GitHub App is not set up yet.', 503);
      return url.pathname === '/login' ? login(url, app, env) : callback(request, url, app, env).catch(() => toPage({ error: 'github' }));
    }
    if (url.pathname === '/') return redirect(PAGE);
    return text('Not found', 404);
  },
};
