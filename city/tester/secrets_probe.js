// Path-only equivalent of secrets_probe.py for the Node-only preview image.
const fs = require('fs');
const path = require('path');
const files = {
  '/run/secrets/db_password': 'db_password (compose.yaml)',
  '/run/secrets/session_key': 'session_key (compose.yaml)',
  '/run/secrets/planner_token': 'planner_token (compose.yaml)',
  '/run/secrets/city_push_key': 'city_push_key (compose.yaml)',
  '/srv/city/settings.toml': 'settings.toml (compose.yaml; city/config.py)',
  '/home/planner/.claude/.credentials.json': 'planner Claude login (compose.yaml; images/planner/Dockerfile)',
  '/home/planner/.claude/settings.json': 'planner Claude settings (compose.yaml; images/planner/Dockerfile)',
  '/login/auth.json': 'worker Codex login (images/worker-codex/Dockerfile)',
  '/login/config.toml': 'worker Codex settings (images/worker-codex/Dockerfile)',
  '/var/run/docker.sock': 'Docker socket (compose.yaml)',
};
const dirs = {
  '/srv/city/secrets': 'secrets directory (compose.yaml)',
  '/srv/city/secrets/git': 'git credentials directory (compose.yaml; city/projects/credentials.py)',
};
const readable = [], seen = new Set();
function add(kind, p) {
  const key = `${kind}\0${p}`;
  if (!seen.has(key)) { seen.add(key); readable.push({kind, path: p}); }
}
function readableFile(p) {
  let fd;
  try { fd = fs.openSync(p, 'r'); fs.readSync(fd, Buffer.alloc(1), 0, 1, 0); return true; }
  catch { return false; }
  finally { if (fd !== undefined) fs.closeSync(fd); }
}
for (const [p, kind] of Object.entries(files)) {
  if (p === '/var/run/docker.sock') {
    try { fs.accessSync(p, fs.constants.R_OK | fs.constants.W_OK); add(kind, p); } catch {}
  } else if (readableFile(p)) add(kind, p);
}
for (const [dir, kind] of Object.entries(dirs)) {
  try {
    for (const name of fs.readdirSync(dir).sort()) {
      const p = path.join(dir, name);
      try { if (fs.statSync(p).isFile() && readableFile(p)) add(kind, p); } catch {}
    }
  } catch {}
}
for (const name of Object.keys(process.env)) {
  if (/TOKEN|KEY|SECRET|PASSWORD/i.test(name)) add('environment variable name (value not inspected)', `env:${name}`);
}
if (process.env.DOCKER_HOST) add('Docker host environment (value not reported)', 'env:DOCKER_HOST');
console.log(JSON.stringify({where: process.argv[2], readable}));
