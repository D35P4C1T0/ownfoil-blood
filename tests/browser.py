"""Browser UI checks: isolated Blood verification, HTML/JS safety audit, and Node DOM behavioral tests."""
from html.parser import HTMLParser
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
BLOOD = Path(os.environ.get("BLOOD_BIN", Path.home() / ".blood/bin/blood"))
PAGES = ("library", "settings", "profile", "stats", "tasks")

ACTIVE_HREF = {
    "library": "/admin",
    "settings": "/admin/settings",
    "profile": "/profile",
    "stats": "/admin/stats",
    "tasks": "/admin/tasks",
}

FORBIDDEN_JS = (
    "innerHTML",
    "outerHTML",
    "insertAdjacentHTML",
    "document.write",
    "eval(",
    "new Function",
)


class PageInspector(HTMLParser):
    def __init__(self):
        super().__init__()
        self.scripts = []
        self._in_script = False
        self._buf = []
        self.nav_links = []
        self.current_links = []
        self.theme_options = []
        self._in_theme_select = False
        self.inline_handlers = []
        self.unsafe_hrefs = []
        self.ids = []
        self.tag_stack = []
        self.void_tags = {"meta", "input", "link", "br", "hr", "img", "source", "area", "base", "col", "embed", "param", "track", "wbr"}

    def handle_starttag(self, tag, attrs):
        attr_map = dict(attrs)
        for k, v in attrs:
            if k.lower().startswith("on"):
                self.inline_handlers.append((tag, k))
            if k.lower() in ("href", "src", "action") and v and v.strip().lower().startswith("javascript:"):
                self.unsafe_hrefs.append((tag, k, v))
        if "id" in attr_map:
            self.ids.append(attr_map["id"])
        if tag == "a" and "href" in attr_map:
            self.nav_links.append(attr_map["href"])
            if attr_map.get("aria-current") == "page":
                self.current_links.append(attr_map["href"])
        if tag == "select" and "data-theme-picker" in attr_map:
            self._in_theme_select = True
        if tag == "option" and self._in_theme_select:
            self.theme_options.append(attr_map.get("value", ""))
        if tag == "script":
            self._in_script = True
            self._buf = []
        if tag not in self.void_tags:
            self.tag_stack.append(tag)

    def handle_endtag(self, tag):
        if tag == "script" and self._in_script:
            self.scripts.append("".join(self._buf))
            self._in_script = False
            self._buf = []
        if tag == "select" and self._in_theme_select:
            self._in_theme_select = False
        if tag not in self.void_tags:
            assert self.tag_stack and self.tag_stack[-1] == tag, (
                f"Mismatched closing tag </{tag}>; open stack tail: {self.tag_stack[-5:]}"
            )
            self.tag_stack.pop()

    def handle_data(self, data):
        if self._in_script:
            self._buf.append(data)


def run_cmd(args, cwd):
    res = subprocess.run(args, cwd=cwd, capture_output=True, text=True)
    if res.returncode != 0:
        raise RuntimeError(
            f"Command failed ({res.returncode}): {' '.join(map(str, args))}\n"
            f"STDOUT:\n{res.stdout}\nSTDERR:\n{res.stderr}"
        )
    return res.stdout


def build_and_render_in_isolated_package(work: Path):
    pkg = work / "pkg"
    db = work / "db"
    pkg.mkdir(mode=0o700)
    db.mkdir(mode=0o700)
    os.chmod(db, 0o700)
    (pkg / "package.blood").write_text(
        'Package {\n'
        '    name: "ownfoil"\n'
        '    version: "0.1.0"\n'
        '    entry: "ownfoil.main"\n'
        '    toolchain: "0.0.28"\n'
        '}\n',
        encoding="utf-8",
    )
    sources = [ROOT / "setup.blood", ROOT / "browser.blood"]
    sources.extend(sorted(ROOT.glob("browser_*.blood")))
    for src in sources:
        shutil.copy2(src, pkg / src.name)

    # Tiny harness main to dump the exact rendered HTML from the Blood functions.
    (pkg / "main.blood").write_text(
        'namespace ownfoil\n\n'
        'pub fn main() -> u8 fails { std.sys.IoError } {\n'
        '    provide { std.sys.Host } {\n'
        '        let args = std.os.args()\n'
        '        if args.is_empty() { return 2 }\n'
        '        let out = args[0]\n'
        '        std.sys.write_text(std.path.join(out, "library.html"), library_page())?\n'
        '        std.sys.write_text(std.path.join(out, "settings.html"), settings_page())?\n'
        '        std.sys.write_text(std.path.join(out, "profile.html"), profile_page())?\n'
        '        std.sys.write_text(std.path.join(out, "stats.html"), stats_page())?\n'
        '        std.sys.write_text(std.path.join(out, "tasks.html"), tasks_page())?\n'
        '        0\n'
        '    }\n'
        '}\n',
        encoding="utf-8",
    )

    base = [str(BLOOD), "--db", str(db)]
    run_cmd([*base, "check"], pkg)
    test_out = run_cmd([*base, "test"], pkg)
    assert "failed=0" in test_out, test_out
    lint_out = run_cmd([*base, "lint"], pkg)
    assert "browser" not in lint_out, f"Unexpected lint findings in browser files:\n{lint_out}"
    out_dir = work / "rendered"
    out_dir.mkdir()
    run_cmd([*base, "run", "--", str(out_dir)], pkg)
    return {name: (out_dir / f"{name}.html").read_text(encoding="utf-8") for name in PAGES}


def audit_html_and_js(pages: dict[str, str], work: Path):
    js_dir = work / "js"
    js_dir.mkdir()
    extracted = {}
    for name, html in pages.items():
        parser = PageInspector()
        parser.feed(html)
        parser.close()
        assert not parser.tag_stack, f"{name}: unclosed tags {parser.tag_stack}"
        assert not parser.inline_handlers, f"{name}: inline handlers found {parser.inline_handlers}"
        assert not parser.unsafe_hrefs, f"{name}: unsafe hrefs found {parser.unsafe_hrefs}"
        assert len(parser.ids) == len(set(parser.ids)), f"{name}: duplicate element IDs {parser.ids}"
        assert parser.theme_options == ["dark", "light", "ownfoil"], (
            f"{name}: unexpected theme options {parser.theme_options}"
        )
        assert parser.current_links == [ACTIVE_HREF[name]], (
            f"{name}: expected aria-current on {ACTIVE_HREF[name]}, got {parser.current_links}"
        )
        for required_nav in ("/admin", "/setup", "/profile", "/admin/settings", "/admin/tasks", "/admin/stats", "/logout"):
            assert required_nav in parser.nav_links, f"{name}: missing nav link {required_nav}"
        assert len(parser.scripts) == 2, f"{name}: expected 2 scripts (theme + page), got {len(parser.scripts)}"

        for idx, script in enumerate(parser.scripts):
            for bad in FORBIDDEN_JS:
                assert bad not in script, f"{name} script[{idx}] contains forbidden pattern {bad!r}"
            assert not re.search(r"setTimeout\s*\(\s*['\"`]", script), (
                f"{name} script[{idx}] uses string-eval setTimeout"
            )
            js_file = js_dir / f"{name}_{idx}.js"
            js_file.write_text(script, encoding="utf-8")
            run_cmd(["node", "--check", str(js_file)], work)
        extracted[name] = parser.scripts
    return extracted


NODE_BEHAVIOR_HARNESS = r"""
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

const bundlePath = process.argv[2];
const pages = JSON.parse(fs.readFileSync(bundlePath, 'utf8'));

class ClassList {
  constructor(el) { this.el = el; this.set = new Set(); }
  add(...names) { for (const n of names) if (n) this.set.add(n); }
  remove(...names) { for (const n of names) this.set.delete(n); }
  toggle(name, force) {
    if (force === undefined) {
      if (this.set.has(name)) { this.set.delete(name); return false; }
      this.set.add(name); return true;
    }
    if (force) this.set.add(name); else this.set.delete(name);
    return !!force;
  }
  contains(name) { return this.set.has(name); }
}

class MockElement {
  constructor(tag, attrs = {}) {
    this.tagName = tag.toUpperCase();
    this.attrs = {};
    this.dataset = {};
    this.classList = new ClassList(this);
    this.style = { setProperty: () => {} };
    this.children = [];
    this.listeners = {};
    this._text = '';
    this.hidden = false;
    this.disabled = false;
    this.value = '';
    this.checked = false;
    this.href = '';
    this.download = '';
    this.type = '';
    this.name = '';
    this.id = '';
    this.colSpan = 1;
    this.title = '';
    this.max = 100;
    for (const [k, v] of Object.entries(attrs)) this.setAttribute(k, v);
  }
  set className(v) {
    this.classList.set = new Set(String(v || '').split(/\s+/).filter(Boolean));
  }
  get className() { return [...this.classList.set].join(' '); }
  set textContent(v) {
    this._text = String(v ?? '');
    this.children = [];
  }
  get textContent() {
    if (this.children.length) {
      return this.children.map(c => typeof c === 'string' ? c : c.textContent).join('');
    }
    return this._text;
  }
  setAttribute(k, v) {
    const val = String(v);
    this.attrs[k] = val;
    if (k === 'id') this.id = val;
    else if (k === 'class') this.className = val;
    else if (k === 'name') this.name = val;
    else if (k === 'type') this.type = val;
    else if (k === 'value') this.value = val;
    else if (k === 'href') this.href = val;
    else if (k === 'hidden') this.hidden = true;
    else if (k === 'checked') this.checked = true;
    else if (k.startsWith('data-')) {
      const prop = k.slice(5).replace(/-([a-z])/g, (_, c) => c.toUpperCase());
      this.dataset[prop] = val;
    }
  }
  getAttribute(k) { return Object.prototype.hasOwnProperty.call(this.attrs, k) ? this.attrs[k] : null; }
  hasAttribute(k) { return Object.prototype.hasOwnProperty.call(this.attrs, k); }
  append(...nodes) {
    for (const n of nodes) {
      if (n && n.isFragment) this.children.push(...n.children);
      else if (n !== undefined && n !== null) this.children.push(n);
    }
  }
  replaceChildren(...nodes) {
    this.children = [];
    this._text = '';
    this.append(...nodes);
  }
  addEventListener(ev, fn) {
    (this.listeners[ev] ||= []).push(fn);
  }
  async dispatch(ev, extra = {}) {
    const event = {
      type: ev,
      currentTarget: this,
      target: this,
      preventDefault() {},
      ...extra,
    };
    for (const fn of (this.listeners[ev] || [])) await fn(event);
    if (typeof this['on' + ev] === 'function') await this['on' + ev](event);
  }
  walk(fn) {
    fn(this);
    for (const c of this.children) if (c && typeof c === 'object' && c.walk) c.walk(fn);
  }
  get elements() {
    const map = {};
    this.walk(el => { if (el.name) map[el.name] = el; });
    return map;
  }
  reset() {
    this.walk(el => {
      if (el.tagName === 'INPUT') {
        if (el.type === 'checkbox') el.checked = el.hasAttribute('checked');
        else el.value = el.getAttribute('value') || '';
      }
    });
  }
  querySelector(sel) { return this.querySelectorAll(sel)[0] || null; }
  querySelectorAll(sel) {
    const out = [];
    const parts = sel.split(',').map(s => s.trim());
    this.walk(el => {
      if (el === this) return;
      for (const p of parts) {
        if (matchesSelector(el, p)) { out.push(el); break; }
      }
    });
    return out;
  }
}

function matchesSelector(el, sel) {
  if (sel.startsWith('#')) return el.id === sel.slice(1);
  if (sel.startsWith('[') && sel.endsWith(']')) {
    const attr = sel.slice(1, -1);
    return el.hasAttribute(attr);
  }
  if (sel === 'button[type="submit"]') return el.tagName === 'BUTTON' && el.type === 'submit';
  if (sel === 'button:not([type])') return el.tagName === 'BUTTON' && !el.type;
  return el.tagName.toLowerCase() === sel.toLowerCase();
}

function parseMiniDom(html) {
  const root = new MockElement('html');
  const stack = [root];
  const voidTags = new Set(['meta','input','link','br','hr','img','source','area','base','col','embed','param','track','wbr']);
  const stripped = html.replace(/<style[\s\S]*?<\/style>/gi, '').replace(/<script[\s\S]*?<\/script>/gi, '');
  const tokenRe = /<!--[\s\S]*?-->|<\/([a-zA-Z0-9-]+)>|<([a-zA-Z0-9-]+)([^>]*)>|([^<]+)/g;
  let m;
  while ((m = tokenRe.exec(stripped)) !== null) {
    if (m[1]) {
      const closing = m[1].toLowerCase();
      if (!voidTags.has(closing) && stack.length > 1) stack.pop();
    } else if (m[2]) {
      const tag = m[2].toLowerCase();
      const attrStr = m[3] || '';
      const attrs = {};
      const attrRe = /([a-zA-Z0-9_:-]+)(?:\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s"'>]+)))?/g;
      let a;
      while ((a = attrRe.exec(attrStr)) !== null) {
        attrs[a[1]] = a[2] ?? a[3] ?? a[4] ?? '';
      }
      const el = new MockElement(tag, attrs);
      stack[stack.length - 1].append(el);
      if (!voidTags.has(tag) && !attrStr.trim().endsWith('/')) stack.push(el);
    } else if (m[4] && m[4].trim()) {
      const cur = stack[stack.length - 1];
      if (!cur.children.length) cur._text += m[4];
    }
  }
  return root;
}

function createEnv(html, { pathname = '/', fetchImpl, storage = {} }) {
  const root = parseMiniDom(html);
  const byId = new Map();
  root.walk(el => { if (el.id) byId.set(el.id, el); });
  const winListeners = {};
  const timers = [];
  const doc = {
    hidden: false,
    documentElement: root,
    getElementById: id => byId.get(id) || null,
    querySelector: sel => root.querySelector(sel),
    querySelectorAll: sel => root.querySelectorAll(sel),
    createElement: tag => new MockElement(tag),
    createDocumentFragment: () => ({ isFragment: true, children: [], append(...xs) { this.children.push(...xs); } }),
  };
  const localStorage = {
    getItem: k => Object.prototype.hasOwnProperty.call(storage, k) ? storage[k] : null,
    setItem: (k, v) => { storage[k] = String(v); },
  };
  const location = { pathname, href: 'http://127.0.0.1:8465' + pathname };
  const sandbox = {
    document: doc,
    window: null,
    location,
    localStorage,
    fetch: fetchImpl,
    confirm: () => true,
    encodeURIComponent,
    URL,
    URLSearchParams,
    Set,
    Map,
    Array,
    Object,
    Number,
    String,
    Boolean,
    Math,
    Date,
    Error,
    JSON,
    Promise,
    setTimeout: (fn) => { timers.push(fn); return timers.length; },
    clearTimeout: () => {},
    setInterval: () => 1,
    clearInterval: () => {},
    addEventListener: (ev, fn) => { (winListeners[ev] ||= []).push(fn); },
  };
  sandbox.window = sandbox;
  const ctx = vm.createContext(sandbox);
  return {
    root,
    doc,
    location,
    storage,
    run(code) { vm.runInContext(code, ctx); },
    async fireWindow(ev) {
      for (const fn of (winListeners[ev] || [])) await fn({});
    },
  };
}

function jsonResp(obj, status = 200) {
  const txt = JSON.stringify(obj);
  return { status, ok: status >= 200 && status < 300, text: async () => txt, json: async () => JSON.parse(txt) };
}

async function flush() {
  for (let i = 0; i < 8; i++) await new Promise(r => setImmediate(r));
}

async function testTheme() {
  const storage = { 'ownfoil-theme': 'ownfoil' };
  const env = createEnv(pages.settings.html, { pathname: '/admin/settings', fetchImpl: async () => jsonResp({}), storage });
  env.run(pages.settings.scripts[0]);
  assert.equal(env.doc.documentElement.dataset.theme, 'ownfoil');
  await env.fireWindow('DOMContentLoaded');
  const picker = env.doc.querySelector('[data-theme-picker]');
  assert.equal(picker.value, 'ownfoil');
  picker.value = 'light';
  await picker.dispatch('change');
  assert.equal(env.doc.documentElement.dataset.theme, 'light');
  assert.equal(storage['ownfoil-theme'], 'light');

  // Invalid stored value falls back safely to dark.
  const bad = createEnv(pages.settings.html, {
    pathname: '/admin/settings',
    fetchImpl: async () => jsonResp({}),
    storage: { 'ownfoil-theme': '<script>alert(1)</script>' },
  });
  bad.run(pages.settings.scripts[0]);
  assert.equal(bad.doc.documentElement.dataset.theme, 'dark');
}

async function testLibrary() {
  const calls = [];
  const xssName = '<img src=x onerror=alert(1)> [0100000000000001][v0].nsp';
  let users = [
    { id: 1, user: 'admin', admin_access: true, shop_access: true, backup_access: true },
    { id: 4294967296, user: 'ext_user', admin_access: false, shop_access: true, backup_access: false },
  ];
  const env = createEnv(pages.library.html, {
    pathname: '/admin',
    fetchImpl: async (url, init = {}) => {
      calls.push([init.method || 'GET', url, init.body ? JSON.parse(init.body) : null]);
      if (url === '/api/titles') return jsonResp({games:[{owned:true,app_id:'0100000000000001',name:'Alpha <script>title</script>'}]});
      if (url === '/api/catalog') {
        return jsonResp({
          entries: [
            { id: '1', name: xssName, title_id: '0100000000000001', version: 0, kind: 'base', size: 2048, url: '/api/get_game/1' },
            { id: '2', name: 'Bad Link [0100000000000002][v65536].nsp', title_id: '0100000000000002', version: 65536, kind: 'update', size: 1024, url: 'javascript:alert(1)' },
          ],
        });
      }
      if (url === '/api/graphql') return jsonResp({data:{job:{id:'3'}}});
      if (url === '/api/users') return jsonResp(users);
      if (url === '/api/user/signup') {
        const b = JSON.parse(init.body);
        users.push({ id: 2, user: b.user, admin_access: b.admin_access, shop_access: b.shop_access, backup_access: b.backup_access });
        return jsonResp({ success: true });
      }
      if (url === '/api/library/scan') return jsonResp({ success: true, errors: [] });
      if (url === '/api/library/organize/preview') return jsonResp({ success: true, moves: [{ source: 'a.nsp', destination: 'Game/a.nsp' }] });
      throw new Error('Unexpected fetch: ' + url);
    },
  });
  env.run(pages.library.scripts[1]);
  await flush();
  assert.equal(env.doc.getElementById('count').textContent, '2 of 2 files');
  assert.equal(env.doc.getElementById('admin').hidden, false);
  const rows = env.doc.getElementById('list').children;
  assert.equal(rows.length, 2);
  // Safe URL kept, javascript: URL stripped.
  const links = env.doc.getElementById('list').querySelectorAll('a');
  assert.equal(links.length, 1);
  assert.equal(links[0].href, '/api/get_game/1');
  // XSS filename is strictly textContent.
  assert.ok(rows[0].textContent.includes(xssName));
  assert.ok(rows[0].textContent.includes('Alpha <script>title</script>'));

  const actions = rows[0].querySelectorAll('button');
  assert.equal(actions.length, 2);
  await actions[1].dispatch('click');
  assert.equal(calls.at(-1)[1], '/api/graphql');
  assert.ok(calls.at(-1)[2].query.includes('compressFile'));
  assert.equal(calls.at(-1)[2].variables.id, '1');

  // Filter by kind
  env.doc.getElementById('kind').value = 'update';
  await env.doc.getElementById('kind').dispatch('input');
  assert.equal(env.doc.getElementById('count').textContent, '1 of 2 files');

  // Preview organization
  await env.doc.getElementById('preview').dispatch('click');
  await flush();
  assert.equal(env.doc.getElementById('feedback').textContent, 'a.nsp → Game/a.nsp');

  // Create user
  const form = env.doc.getElementById('create');
  form.elements.user.value = 'alice';
  form.elements.password.value = 'secret123';
  form.elements.shop.checked = true;
  await form.dispatch('submit');
  await flush();
  assert.ok(calls.some(([m, u, b]) => m === 'POST' && u === '/api/user/signup' && b.user === 'alice'));
}

async function testSettings() {
  const calls = [];
  const state = {
    shop: {
      name: 'My Shop',
      host: 'shop.local',
      public: false,
      motd: 'Hello',
      clients: { tinfoil: { enabled: true, encrypt: true }, cyberfoil: { enabled: true }, sphaira: { enabled: true } },
    },
    services: { discovery: { enabled: true } },
    library: { paths: ['/lib/one'], watcher: { enabled: true, polling_interval: 45 } },
    server: { uid: 'uid-123' },
  };
  let users = [
    { id: 1, user: 'operator', admin_access: true, shop_access: true, backup_access: true },
    { id: 4294967296, user: 'yaml_user', admin_access: false, shop_access: true, backup_access: false },
  ];
  const env = createEnv(pages.settings.html, {
    pathname: '/admin/settings',
    fetchImpl: async (url, init = {}) => {
      const method = init.method || 'GET';
      const body = init.body ? JSON.parse(init.body) : null;
      calls.push([method, url, body]);
      if (method === 'GET' && url === '/api/settings') return jsonResp(state);
      if (method === 'GET' && url === '/api/settings/library/paths') return jsonResp({ success: true, errors: [], paths: state.library.paths });
      if (method === 'GET' && url === '/api/users') return jsonResp(users);
      if (method === 'POST' && url === '/api/settings/titles') {
        state.titles=body;
        return jsonResp({success:true});
      }
      if (method === 'POST' && url === '/api/settings/titledb/refresh') return jsonResp({success:true,id:1});
      if (method === 'POST' && url === '/api/settings/shop') {
        assert.deepEqual(Object.keys(body).sort(), ['host', 'motd', 'name', 'public']);
        Object.assign(state.shop, body);
        return jsonResp({ success: true, errors: [] });
      }
      if (method === 'POST' && url === '/api/settings/services') {
        assert.equal(typeof body.discovery.enabled, 'boolean');
        state.services.discovery.enabled = body.discovery.enabled;
        return jsonResp({ success: true, errors: [] });
      }
      if (method === 'POST' && url === '/api/settings/library/watcher') {
        assert.deepEqual(Object.keys(body).sort(), ['enabled', 'polling_interval']);
        state.library.watcher = body;
        return jsonResp({ success: true, errors: [] });
      }
      if (method === 'POST' && url === '/api/settings/library/paths') {
        state.library.paths.push(body.path);
        return jsonResp({ success: true, errors: [] });
      }
      if (method === 'DELETE' && url === '/api/settings/library/paths') {
        state.library.paths = state.library.paths.filter(p => p !== body.path);
        return jsonResp({ success: true, errors: [] });
      }
      if (method === 'POST' && url === '/api/library/scan') return jsonResp({ success: true, errors: [] });
      if (method === 'POST' && url === '/api/library/organize/preview') return jsonResp({ success: true, moves: [] });
      if (method === 'POST' && url === '/api/user/signup') {
        users.push({ id: 2, user: body.user, admin_access: body.admin_access, shop_access: body.shop_access, backup_access: body.backup_access });
        return jsonResp({ success: true });
      }
      if (method === 'DELETE' && url === '/api/user') {
        users = users.filter(u => u.id !== body.user_id);
        return jsonResp({ success: true });
      }
      throw new Error(`Unexpected ${method} ${url}`);
    },
  });
  env.run(pages.settings.scripts[1]);
  await flush();

  // Verify initial form population from GET /api/settings
  const shopForm = env.doc.getElementById('shop');
  assert.equal(shopForm.elements.name.value, 'My Shop');
  assert.equal(shopForm.elements.host.value, 'shop.local');
  assert.equal(shopForm.elements.motd.value, 'Hello');
  assert.equal(shopForm.elements.public.checked, false);
  assert.equal(env.doc.getElementById('services').elements.discovery.checked, true);
  assert.equal(env.doc.getElementById('watcher').elements.enabled.checked, true);
  assert.equal(env.doc.getElementById('watcher').elements.polling_interval.value, '45');

  env.doc.getElementById('area').value='JP';
  env.doc.getElementById('language').value='ja';
  await env.doc.getElementById('locale').dispatch('submit');
  await flush();
  assert.equal(state.titles.region,'JP');
  assert.equal(state.titles.language,'ja');
  await env.doc.getElementById('refresh-titles').dispatch('submit');
  await flush();
  assert.ok(calls.some(([method,url])=>method==='POST'&&url==='/api/settings/titledb/refresh'));

  // Submit Shop
  shopForm.elements.name.value = 'Updated Shop';
  shopForm.elements.public.checked = true;
  await shopForm.dispatch('submit');
  await flush();
  assert.equal(state.shop.name, 'Updated Shop');
  assert.equal(state.shop.public, true);

  // Submit Discovery
  const servicesForm = env.doc.getElementById('services');
  servicesForm.elements.discovery.checked = false;
  await servicesForm.dispatch('submit');
  await flush();
  assert.equal(state.services.discovery.enabled, false);

  // Submit Watcher
  const watcherForm = env.doc.getElementById('watcher');
  watcherForm.elements.enabled.checked = false;
  watcherForm.elements.polling_interval.value = '120';
  await watcherForm.dispatch('submit');
  await flush();
  assert.deepEqual(state.library.watcher, { enabled: false, polling_interval: 120 });

  // Add & Remove Library Path
  const pathForm = env.doc.getElementById('path-add');
  pathForm.elements.path.value = '/lib/two';
  await pathForm.dispatch('submit');
  await flush();
  assert.deepEqual(state.library.paths, ['/lib/one', '/lib/two']);

  const removeBtns = env.doc.getElementById('paths').querySelectorAll('button').filter(b => b.textContent === 'Remove');
  assert.equal(removeBtns.length, 2);
  await removeBtns[1].dispatch('click');
  await flush();
  assert.deepEqual(state.library.paths, ['/lib/one']);

  // Scan all & Preview
  await env.doc.getElementById('scan').dispatch('click');
  await env.doc.getElementById('preview').dispatch('click');
  await flush();
  assert.equal(env.doc.getElementById('preview-output').textContent, 'No moves planned.');

  // Partial settings JSON (without optional clients/server/titles) and error toast
  const partialEnv = createEnv(pages.settings.html, {
    pathname: '/admin/settings',
    fetchImpl: async (url, init = {}) => {
      const method = init.method || 'GET';
      if (method === 'GET' && url === '/api/settings') {
        return jsonResp({
          shop: { name: 'Minimal', host: '', public: true, motd: '' },
          services: { discovery: { enabled: false } },
          library: { paths: ['/only'], watcher: { enabled: false, polling_interval: 30 } },
        });
      }
      if (method === 'GET' && url === '/api/settings/library/paths') {
        return jsonResp({ success: true, errors: [], paths: ['/only'], watcher: false });
      }
      if (method === 'GET' && url === '/api/users') return jsonResp([]);
      if (method === 'DELETE' && url === '/api/settings/library/paths') {
        return jsonResp({ success: false, errors: [{ path: 'library/paths', error: 'At least one library path is required.' }] });
      }
      throw new Error(`Unexpected ${method} ${url}`);
    },
  });
  partialEnv.run(pages.settings.scripts[1]);
  await flush();
  assert.equal(partialEnv.doc.getElementById('client-summary').hidden, true);
  assert.equal(partialEnv.doc.getElementById('server-info').hidden, true);
  const delBtn = partialEnv.doc.getElementById('paths').querySelectorAll('button').find(b => b.textContent === 'Remove');
  await delBtn.dispatch('click');
  await flush();
  assert.equal(partialEnv.doc.getElementById('status').textContent, 'At least one library path is required.');
  assert.equal(partialEnv.doc.getElementById('status').classList.contains('error'), true);
}

async function testUnauthorizedRedirects() {
  for (const name of ['settings', 'profile', 'stats', 'tasks']) {
    const env = createEnv(pages[name].html, {
      pathname: '/' + name,
      fetchImpl: async () => jsonResp({}, 401),
    });
    env.run(pages[name].scripts[1]);
    await flush();
    assert.equal(env.location.href, '/login', `${name} did not redirect to /login on 401`);
  }
}

async function testProfile() {
  // Non-admin with backup access
  const env = createEnv(pages.profile.html, {
    pathname: '/profile',
    fetchImpl: async (url) => {
      assert.equal(url, '/api/profile');
      return jsonResp({ user: '<b>guest</b>', admin_access: false, shop_access: true, backup_access: true });
    },
  });
  env.run(pages.profile.scripts[1]);
  await flush();
  assert.equal(env.doc.getElementById('profile-user').textContent, '<b>guest</b>');
  assert.equal(env.doc.getElementById('profile-role').textContent, 'Shop & Backup');
  assert.ok(env.doc.getElementById('backup-note').textContent.includes('Backup access is enabled'));
  const adminLinks = env.doc.querySelectorAll('[data-admin-link]');
  assert.ok(adminLinks.length >= 3);
  for (const el of adminLinks) assert.equal(el.hidden, true);

  // Admin user sees admin links
  const adminEnv = createEnv(pages.profile.html, {
    pathname: '/profile',
    fetchImpl: async () => jsonResp({ user: 'operator', admin_access: true, shop_access: true, backup_access: true }),
  });
  adminEnv.run(pages.profile.scripts[1]);
  await flush();
  assert.equal(adminEnv.doc.getElementById('profile-role').textContent, 'Administrator');
  for (const el of adminEnv.doc.querySelectorAll('[data-admin-link]')) assert.equal(el.hidden, false);
}

async function testStats() {
  const env = createEnv(pages.stats.html, {
    pathname: '/admin/stats',
    fetchImpl: async (url) => {
      if (url === '/api/activity') return jsonResp({workers:[{name:'Library worker',status:'idle'}],stats:{totalFiles:3}});
      assert.equal(url, '/api/catalog');
      return jsonResp({
        entries: [
          { id: '1', name: 'Game A [0100000000000001][v0].nsp', title_id: '0100000000000001', kind: 'base', size: 1048576, url: '/api/get_game/1' },
          { id: '2', name: 'Game A Upd [0100000000000801][v65536].nsz', title_id: '0100000000000801', kind: 'update', size: 524288, url: '/api/get_game/2' },
          { id: '3', name: 'Unidentified.xci', title_id: null, kind: 'unknown', size: 262144, url: '/api/get_game/3' },
        ],
      });
    },
  });
  env.run(pages.stats.scripts[1]);
  await flush();
  assert.ok(env.doc.getElementById('workers').textContent.includes('Library worker · idle'));
  const totalsText = env.doc.getElementById('totals').textContent;
  assert.ok(totalsText.includes('Total files3'), totalsText);
  assert.ok(totalsText.includes('Unique titles2'), totalsText);
  assert.ok(totalsText.includes('Unidentified files1'), totalsText);
  assert.ok(env.doc.getElementById('formats').textContent.includes('.nsp'));
  assert.ok(env.doc.getElementById('formats').textContent.includes('.nsz'));
  assert.ok(env.doc.getElementById('formats').textContent.includes('.xci'));
  assert.ok(env.doc.getElementById('largest').textContent.includes('Game A [0100000000000001][v0].nsp'));
}

async function testTasks() {
  const calls = [];
  let tasks = [
    { id: 'scan/1?x=2', status: 'running', name: 'Scan library <script>' },
    { id: '2', status: 'completed', name: 'Initial index' },
    { id: '3', status: 'failed', name: 'Broken job', error: 'Disk full' },
  ];
  const env = createEnv(pages.tasks.html, {
    pathname: '/admin/tasks',
    fetchImpl: async (url, init = {}) => {
      const method = init.method || 'GET';
      calls.push([method, url]);
      if (method === 'GET' && url === '/api/tasks') return jsonResp({ tasks });
      if (method === 'POST' && url === '/api/tasks/scan%2F1%3Fx%3D2/cancel') {
        tasks[0].status = 'cancelled';
        return jsonResp({ success: true });
      }
      if (method === 'POST' && url === '/api/tasks/scan') {
        return jsonResp({ success: true, errors: [] });
      }
      throw new Error(`Unexpected ${method} ${url}`);
    },
  });
  env.run(pages.tasks.scripts[1]);
  await flush();
  assert.ok(env.doc.getElementById('task-summary').textContent.includes('Active1'));
  const cancelBtns = env.doc.getElementById('tasks').querySelectorAll('button').filter(b => b.textContent === 'Cancel');
  assert.equal(cancelBtns.length, 1);
  await cancelBtns[0].dispatch('click');
  await flush();
  assert.ok(calls.some(([m, u]) => m === 'POST' && u === '/api/tasks/scan%2F1%3Fx%3D2/cancel'));
  assert.ok(env.doc.getElementById('task-summary').textContent.includes('Cancelled1'));

  // Filter to failed only
  env.doc.getElementById('status-filter').value = 'failed';
  await env.doc.getElementById('status-filter').dispatch('change');
  assert.equal(env.doc.getElementById('tasks').children.length, 1);
  assert.ok(env.doc.getElementById('tasks').textContent.includes('Disk full'));

  // Trigger scan
  await env.doc.getElementById('scan').dispatch('click');
  await flush();
  assert.ok(calls.some(([m, u]) => m === 'POST' && u === '/api/tasks/scan'));
}

(async () => {
  await testTheme();
  await testLibrary();
  await testSettings();
  await testProfile();
  await testStats();
  await testTasks();
  await testUnauthorizedRedirects();
  console.log('Node browser behavioral tests passed');
})().catch(err => {
  console.error(err);
  process.exit(1);
});
"""


def run_node_behavior_tests(pages: dict[str, str], scripts: dict[str, list[str]], work: Path):
    bundle = {name: {"html": pages[name], "scripts": scripts[name]} for name in PAGES}
    bundle_path = work / "bundle.json"
    harness_path = work / "harness.cjs"
    bundle_path.write_text(json.dumps(bundle), encoding="utf-8")
    harness_path.write_text(NODE_BEHAVIOR_HARNESS, encoding="utf-8")
    out = run_cmd(["node", str(harness_path), str(bundle_path)], work)
    assert "Node browser behavioral tests passed" in out, out


def main():
    with tempfile.TemporaryDirectory(prefix="ownfoil-browser-test-") as tmp:
        work = Path(tmp)
        pages = build_and_render_in_isolated_package(work)
        scripts = audit_html_and_js(pages, work)
        run_node_behavior_tests(pages, scripts, work)
    print("Browser UI tests passed (Blood check/test/lint + HTML/JS safety + Node DOM workflows)")


if __name__ == "__main__":
    main()
