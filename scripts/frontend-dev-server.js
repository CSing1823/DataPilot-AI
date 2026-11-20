const fs = require('node:fs');
const http = require('node:http');
const path = require('node:path');

const frontendRoot = path.resolve(__dirname, '..', 'frontend');
const host = '127.0.0.1';
const port = 5501;
const reloadClients = new Set();
const watchers = [];
const MIME_TYPES = {
  '.css': 'text/css; charset=utf-8',
  '.html': 'text/html; charset=utf-8',
  '.ico': 'image/x-icon',
  '.js': 'text/javascript; charset=utf-8',
  '.json': 'application/json; charset=utf-8',
  '.png': 'image/png',
  '.svg': 'image/svg+xml',
  '.txt': 'text/plain; charset=utf-8',
};
const RELOAD_CLIENT = `<script>
(() => {
  const events = new EventSource('/__dev/reload-events');
  events.addEventListener('reload', () => window.location.reload());
})();
</script>`;

function sendReload() {
  for (const response of reloadClients) response.write('event: reload\ndata: source-changed\n\n');
  process.stdout.write('Frontend source changed; connected browsers will refresh.\n');
}

let reloadTimer;
function scheduleReload(directory, filename) {
  if (filename) {
    const file = filename.toString();
    if (file.startsWith('.') || !['.html', '.css', '.js'].includes(path.extname(file).toLowerCase())) return;
    if (path.resolve(directory, file).startsWith(path.resolve(frontendRoot, 'node_modules') + path.sep)) return;
  }
  clearTimeout(reloadTimer);
  reloadTimer = setTimeout(sendReload, 180);
}

function watchDirectory(directory) {
  const watcher = fs.watch(directory, { persistent: true }, (_event, filename) => {
    scheduleReload(directory, filename);
  });
  watcher.on('error', error => {
    console.error(`Frontend watcher failed for ${directory}: ${error.message}`);
    process.exitCode = 1;
    shutdown();
  });
  watchers.push(watcher);
}

function injectReloadClient(html) {
  if (html.toLowerCase().includes('/__dev/reload-events')) return html;
  if (/<\/body\s*>/i.test(html)) return html.replace(/<\/body\s*>/i, `${RELOAD_CLIENT}</body>`);
  return `${html}\n${RELOAD_CLIENT}`;
}

async function serveFile(request, response) {
  let pathname;
  try {
    pathname = decodeURIComponent(new URL(request.url, `http://${host}:${port}`).pathname);
  } catch {
    response.writeHead(400).end('Bad request');
    return;
  }

  if (pathname === '/__dev/reload-events') {
    response.writeHead(200, {
      'Cache-Control': 'no-cache, no-transform',
      'Connection': 'keep-alive',
      'Content-Type': 'text/event-stream; charset=utf-8',
      'X-Accel-Buffering': 'no',
    });
    response.write(': connected\n\n');
    reloadClients.add(response);
    response.on('close', () => reloadClients.delete(response));
    return;
  }

  const relativePath = pathname.replace(/^\/+/, '') || 'index.html';
  let filePath = path.resolve(frontendRoot, relativePath);
  if (filePath !== frontendRoot && !filePath.startsWith(frontendRoot + path.sep)) {
    response.writeHead(403).end('Forbidden');
    return;
  }

  try {
    let stats = await fs.promises.stat(filePath);
    if (stats.isDirectory()) {
      filePath = path.join(filePath, 'index.html');
      stats = await fs.promises.stat(filePath);
    }
    if (!stats.isFile()) throw Object.assign(new Error('Not a file'), { code: 'ENOENT' });
    const extension = path.extname(filePath).toLowerCase();
    const contentType = MIME_TYPES[extension] || 'application/octet-stream';
    const html = extension === '.html'
      ? injectReloadClient(await fs.promises.readFile(filePath, 'utf8'))
      : null;
    response.writeHead(200, {
      'Cache-Control': 'no-store',
      'Content-Length': html === null ? stats.size : Buffer.byteLength(html),
      'Content-Type': contentType,
    });
    if (request.method === 'HEAD') {
      response.end();
      return;
    }
    if (extension === '.html') {
      response.end(html);
      return;
    }
    fs.createReadStream(filePath).pipe(response);
  } catch (error) {
    const status = error.code === 'ENOENT' || error.code === 'ENOTDIR' ? 404 : 500;
    response.writeHead(status, { 'Content-Type': 'text/plain; charset=utf-8' });
    response.end(status === 404 ? 'Not found' : 'Unable to read file');
  }
}

const server = http.createServer((request, response) => {
  if (request.method !== 'GET' && request.method !== 'HEAD') {
    response.writeHead(405, { 'Allow': 'GET, HEAD' }).end('Method not allowed');
    return;
  }
  void serveFile(request, response);
});

let shuttingDown = false;
function shutdown() {
  if (shuttingDown) return;
  shuttingDown = true;
  clearTimeout(reloadTimer);
  watchers.forEach(watcher => watcher.close());
  reloadClients.forEach(response => response.end());
  reloadClients.clear();
  server.close(() => process.exit(process.exitCode || 0));
  setTimeout(() => process.exit(process.exitCode || 0), 1500).unref();
}

process.on('SIGINT', shutdown);
process.on('SIGTERM', shutdown);

for (const directory of [frontendRoot, path.join(frontendRoot, 'css'), path.join(frontendRoot, 'js')]) {
  watchDirectory(directory);
}

server.on('error', error => {
  console.error(`Frontend server failed: ${error.message}`);
  process.exitCode = 1;
  shutdown();
});

server.listen(port, host, () => {
  console.log(`Static frontend with live reload available at http://${host}:${port}`);
  console.log('Watching frontend HTML, CSS, and JavaScript files.');
});
