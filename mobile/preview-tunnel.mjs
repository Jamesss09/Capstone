// Run with Node on the Docker host. Only forward routes used by the scanner.
import { spawn } from 'node:child_process';
import { createServer, request } from 'node:http';

const routes = {
  GET: /^\/api\/(?:me|folders\?status=Active|omr-jobs\/\d+)$/,
  POST: /^\/api\/(?:login|refresh|mobile\/logout|sheets\/upload|results\/\d+\/file)$/,
};

const server = createServer((req, res) => {
  res.setHeader('Cache-Control', 'no-store');
  res.setHeader('Content-Type', 'application/json');
  function reject(status) {
    if (!res.headersSent) res.writeHead(status).end('{"message":"Scanner request unavailable."}');
    else res.destroy();
  }

  if (!Object.hasOwn(routes, req.method) || !routes[req.method].test(req.url)) return reject(404);
  const headers = { accept: 'application/json' };
  for (const key of ['authorization', 'content-type', 'content-length']) {
    if (req.headers[key]) headers[key] = req.headers[key];
  }
  const upstream = request({
    hostname: '127.0.0.1', port: 8000, path: req.url, method: req.method, headers,
  }, (response) => {
    const status = response.statusCode;
    if (!response.headers['content-type']?.startsWith('application/json') ||
        ![200, 201, 202, 204, 400, 401, 403, 409, 422, 429].includes(status)) {
      response.resume();
      return reject(status >= 400 ? status : 502);
    }
    response.on('error', () => reject(502));
    if (status >= 400) {
      // Never expose Laravel exception traces from a debug environment.
      let body = '';
      response.setEncoding('utf8');
      response.on('data', chunk => { if (body.length < 65536) body += chunk; });
      response.on('end', () => {
        try {
          const { message, errors, exception } = JSON.parse(body);
          if (exception && status !== 401) return reject(status);
          res.writeHead(status, { 'X-TMC-Preview': '1' }).end(JSON.stringify({ message, errors }));
        } catch {
          reject(status);
        }
      });
      return;
    }
    res.writeHead(status);
    response.pipe(res);
  });
  upstream.on('error', () => reject(502));
  upstream.setTimeout(60000, () => upstream.destroy());
  req.on('aborted', () => upstream.destroy());
  req.pipe(upstream);
});

server.listen(0, '127.0.0.1', () => {
  const origin = `http://127.0.0.1:${server.address().port}`;
  const tunnel = spawn('cloudflared', ['tunnel', '--url', origin, '--protocol', 'http2'], {
    stdio: 'inherit',
  });
  tunnel.on('exit', code => {
    server.close();
    process.exitCode = code ?? 0;
  });
  process.on('SIGINT', () => tunnel.kill());
  process.on('SIGTERM', () => tunnel.kill());
});
