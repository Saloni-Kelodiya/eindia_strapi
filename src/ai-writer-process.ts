// Python AI writer ko Strapi khud chalata hai: Strapi start = AI writer start.
// - Python folder: ai-writer/ (Strapi folder ke andar), ya AI_WRITER_DIR
// - Pehli baar: venv banata hai aur requirements install karta hai (background me)
// - Crash ho to 5 second baad dobara start; Strapi band = AI writer band
// - Agar AI writer pehle se chal raha hai (port par /health OK) to doosra nahi chalata
// Band karna ho (jaise AI writer kisi aur server par ho): AI_WRITER_AUTOSTART=false
import { spawn, execFileSync, ChildProcess } from 'child_process';
import crypto from 'crypto';
import fs from 'fs';
import http from 'http';
import net from 'net';
import path from 'path';

let child: ChildProcess | null = null;
let stopping = false;
let restarts = 0;
let reloading = false;
let watching = false;
let currentPort = '';
let bindFailed = false;

// Windows: the venv python.exe is a launcher that starts the real Python as its own child. Killing only the
// launcher leaves the real writer running and holding the port, so stop the whole process tree there.
const killTree = (proc: ChildProcess | null) => {
  if (!proc || proc.killed || !proc.pid) return;
  if (process.platform === 'win32') {
    try {
      execFileSync('taskkill', ['/pid', String(proc.pid), '/T', '/F'], { stdio: 'ignore' });
      return;
    } catch {
      /* already gone - fall through */
    }
  }
  proc.kill('SIGTERM');
};

// Same files and hash as code_version() in main.py (every .py module except tests, sorted, then rules.md and
// brand.md): when it differs, the running writer is old code. Was main.py / rules.md / brand.md only, so the two
// hashes never matched and changes to social_embed.py, movie.py, celebrity.py... were not picked up.
const codeFiles = (dir: string) => {
  let py: string[] = [];
  try {
    py = fs.readdirSync(dir).filter((f) => f.endsWith('.py') && !f.startsWith('test_')).sort();
  } catch {
    /* folder missing: empty list */
  }
  return [...py, 'rules.md', 'brand.md'];
};
const codeVersion = (dir: string) =>
  crypto
    .createHash('md5')
    .update(Buffer.concat(codeFiles(dir).map((f) => (fs.existsSync(path.join(dir, f)) ? fs.readFileSync(path.join(dir, f)) : Buffer.alloc(0)))))
    .digest('hex');

const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms));

const health = (port: string | number) =>
  new Promise<any>((resolve) => {
    const req = http.get({ hostname: '127.0.0.1', port, path: '/health', timeout: 3000 }, (res) => {
      let body = '';
      res.on('data', (d) => (body += d));
      res.on('end', () => {
        try {
          resolve(JSON.parse(body));
        } catch {
          resolve(null);
        }
      });
    });
    req.on('error', () => resolve(null));
    req.on('timeout', () => {
      req.destroy();
      resolve(null);
    });
  });

const postShutdown = (port: string | number) =>
  new Promise<number>((resolve) => {
    const req = http.request(
      { hostname: '127.0.0.1', port, path: '/shutdown', method: 'POST', timeout: 5000,
        headers: { 'x-ai-writer-secret': process.env.AI_WRITER_SECRET || '', 'content-length': 0 } },
      (res) => {
        res.resume();
        resolve(res.statusCode || 0);
      }
    );
    req.on('error', () => resolve(0));
    req.on('timeout', () => {
      req.destroy();
      resolve(0);
    });
    req.end();
  });

// Old writers (before /shutdown existed): stop only a process that really is our uvicorn main:app
const killOurWriterOnPort = (port: string | number, log: any) => {
  if (process.platform === 'win32') {
    // netstat -> pid listening on the port; stop it only if its command line is our uvicorn main:app
    try {
      const out = execFileSync('netstat', ['-ano', '-p', 'tcp'], { encoding: 'utf8' });
      const pids = new Set(
        out
          .split(/\r?\n/)
          .filter((l) => /LISTENING/i.test(l) && new RegExp(`:${port}\\s`).test(l))
          .map((l) => l.trim().split(/\s+/).pop() as string)
          .filter((pid) => /^\d+$/.test(pid) && pid !== '0')
      );
      for (const pid of pids) {
        const cmd = execFileSync(
          'powershell',
          ['-NoProfile', '-Command', `(Get-CimInstance Win32_Process -Filter "ProcessId=${pid}").CommandLine`],
          { encoding: 'utf8' }
        );
        if (/uvicorn/.test(cmd) && /main:app/.test(cmd)) {
          execFileSync('taskkill', ['/pid', pid, '/T', '/F'], { stdio: 'ignore' });
          log.info(`[ai-writer] stopped a leftover AI writer (pid ${pid}) that was holding port ${port}`);
        }
      }
    } catch {
      /* netstat / powershell not available or nothing found */
    }
    return;
  }
  try {
    const pids = execFileSync('lsof', ['-ti', `tcp:${port}`, '-sTCP:LISTEN'], { encoding: 'utf8' }).split(/\s+/).filter(Boolean);
    for (const pid of pids) {
      const cmd = execFileSync('ps', ['-p', pid, '-o', 'command='], { encoding: 'utf8' });
      if (/uvicorn/.test(cmd) && /main:app/.test(cmd)) {
        process.kill(Number(pid), 'SIGTERM');
        log.info(`[ai-writer] stopped old AI writer (pid ${pid})`);
      }
    }
  } catch {
    /* lsof missing or nothing found */
  }
};

// Replace an outdated writer that is still running (waits for an article in progress to finish)
const stopOldWriter = async (port: string | number, log: any) => {
  for (let i = 0; i < 90; i += 1) {
    const info = await health(port);
    if (!info?.ok) return true;
    if (info.busy) {
      if (i === 0) log.info('[ai-writer] old AI writer is still writing an article - replacing it when that finishes');
      await sleep(10000);
      continue;
    }
    const code = await postShutdown(port);
    if (code === 404 || code === 405) killOurWriterOnPort(port, log);
    for (let j = 0; j < 20; j += 1) {
      await sleep(500);
      if ((await probe(port)) === 'free') return true;
    }
    killOurWriterOnPort(port, log);
    await sleep(1500);
    return (await probe(port)) === 'free';
  }
  return false;
};

const truthy = (v?: string) => !/^(0|false|no|off)$/i.test(String(v ?? '').trim());

const writerUrl = () => {
  try {
    return new URL(process.env.AI_WRITER_URL || 'http://127.0.0.1:8317/ai-article-writer');
  } catch {
    return new URL('http://127.0.0.1:8317/ai-article-writer');
  }
};

const isLocal = (u: URL) => ['localhost', '127.0.0.1', '0.0.0.0', '::1'].includes(u.hostname);

// 'writer' = our AI writer answers; 'other' = a different program uses this port; 'free' = nothing there
const probe = (port: string | number) =>
  new Promise<'writer' | 'other' | 'free'>((resolve) => {
    const req = http.get({ hostname: '127.0.0.1', port, path: '/health', timeout: 3000 }, (res) => {
      let body = '';
      res.on('data', (d) => (body += d));
      res.on('end', () => {
        try {
          resolve(res.statusCode === 200 && JSON.parse(body)?.ok === true ? 'writer' : 'other');
        } catch {
          resolve('other');
        }
      });
    });
    req.on('error', (e: any) => resolve(e?.code === 'ECONNREFUSED' ? 'free' : 'other'));
    req.on('timeout', () => {
      req.destroy();
      resolve('other');
    });
  });

// is the port really free to listen on?
const canListen = (port: number) =>
  new Promise<boolean>((resolve) => {
    const srv = net.createServer();
    srv.once('error', () => resolve(false));
    srv.listen(port, '127.0.0.1', () => srv.close(() => resolve(true)));
  });

const findFreePort = async (from: number) => {
  for (let p = from; p < from + 50; p += 1) if (await canListen(p)) return p;
  throw new Error(`no free port found between ${from} and ${from + 49}`);
};

const run = (cmd: string, args: string[], cwd: string, log: any) =>
  new Promise<void>((resolve, reject) => {
    const p = spawn(cmd, args, { cwd, stdio: ['ignore', 'pipe', 'pipe'] });
    const out = (d: Buffer) => String(d).split('\n').filter(Boolean).forEach((l) => log.info(`[ai-writer setup] ${l}`));
    p.stdout?.on('data', out);
    p.stderr?.on('data', out);
    p.on('error', reject);
    p.on('exit', (code) => (code === 0 ? resolve() : reject(new Error(`${cmd} ${args.join(' ')} exited with ${code}`))));
  });

const venvPython = (dir: string) =>
  process.platform === 'win32' ? path.join(dir, 'venv', 'Scripts', 'python.exe') : path.join(dir, 'venv', 'bin', 'python');

// venv + packages (sirf pehli baar, ya requirements.txt badalne par)
const ensureVenv = async (dir: string, log: any) => {
  const py = venvPython(dir);
  const req = path.join(dir, 'requirements.txt');
  const stamp = path.join(dir, 'venv', '.requirements-installed');
  const reqText = fs.existsSync(req) ? fs.readFileSync(req, 'utf8') : '';
  if (fs.existsSync(py) && fs.existsSync(stamp) && fs.readFileSync(stamp, 'utf8') === reqText) return py;

  const system = process.env.AI_WRITER_SYSTEM_PYTHON || (process.platform === 'win32' ? 'python' : 'python3');
  if (!fs.existsSync(py)) {
    log.info(`[ai-writer] creating Python environment in ${path.join(dir, 'venv')} ...`);
    await run(system, ['-m', 'venv', 'venv'], dir, log);
  }
  log.info('[ai-writer] installing Python packages (first start only, takes a minute) ...');
  await run(py, ['-m', 'pip', 'install', '--disable-pip-version-check', '-q', '-r', 'requirements.txt'], dir, log);
  fs.writeFileSync(stamp, reqText);
  return py;
};

const startChild = (py: string, dir: string, port: string, log: any) => {
  child = spawn(py, ['-m', 'uvicorn', 'main:app', '--host', '127.0.0.1', '--port', port], {
    cwd: dir,
    // Sirf zaroori system variables; keys Python/.env se aati hain (Strapi ke DB passwords nahi bhejte)
    env: {
      ...Object.fromEntries(
        ['PATH', 'HOME', 'LANG', 'LC_ALL', 'TMPDIR', 'TEMP', 'TMP', 'SYSTEMROOT', 'USERPROFILE', 'SSL_CERT_FILE', 'HTTPS_PROXY', 'HTTP_PROXY', 'NO_PROXY']
          .filter((k) => process.env[k])
          .map((k) => [k, process.env[k] as string])
      ),
      PYTHONUNBUFFERED: '1',
    },
    stdio: ['ignore', 'pipe', 'pipe'],
  });
  currentPort = port;
  const forward = (d: Buffer) =>
    String(d)
      .split('\n')
      .filter((l) => l.trim())
      .forEach((l) => {
        if (/10048|address already in use|error while attempting to bind/i.test(l)) bindFailed = true;
        /error|traceback|exception/i.test(l) ? log.error(`[python] ${l}`) : log.info(`[python] ${l}`);
      });
  child.stdout?.on('data', forward);
  child.stderr?.on('data', forward);
  child.on('exit', (code, signal) => {
    child = null;
    if (stopping) return;
    if (reloading) {
      reloading = false;
      log.info('[ai-writer] restarting the Python AI writer with the updated code');
      startChild(py, dir, currentPort || port, log);
      return;
    }
    if (bindFailed) {
      // the port is taken: never loop on it - use a running writer, clear a leftover one, or move port
      bindFailed = false;
      recoverPort(py, dir, port, log).catch((e) => log.error(`[ai-writer] could not recover: ${e.message}`));
      return;
    }
    restarts += 1;
    const wait = Math.min(60, 5 * restarts);
    log.error(`[ai-writer] Python AI writer stopped (code ${code ?? signal}); restarting in ${wait}s`);
    setTimeout(() => !stopping && startChild(py, dir, port, log), wait * 1000);
  });
  log.info(`[ai-writer] Python AI writer started on http://127.0.0.1:${port} (pid ${child.pid}, version ${codeVersion(dir).slice(0, 8)})`);
  watchCode(dir, port, log);
  // 2 minute tak theek chala to restart counter reset
  setTimeout(() => {
    if (child) restarts = 0;
  }, 120000);
};

// main.py / rules.md / brand.md changed: restart the writer (after the article in progress, if any)
// Python could not open its port (Windows error 10048 / address already in use)
const recoverPort = async (py: string, dir: string, port: string, log: any) => {
  if ((await probe(port)) === 'writer') {
    const info = await health(port);
    if (info?.version === codeVersion(dir)) {
      log.info(`[ai-writer] an up-to-date AI writer is already answering on port ${port} - using it`);
      return;
    }
    if (await stopOldWriter(port, log)) return startChild(py, dir, port, log);
  }
  killOurWriterOnPort(port, log); // a leftover writer of ours from an earlier Strapi start
  await sleep(1500);
  if ((await probe(port)) === 'free' && (await canListen(Number(port)))) return startChild(py, dir, port, log);
  const free = String(await findFreePort(Number(port) + 1));
  const url = writerUrl();
  url.port = free;
  url.hostname = '127.0.0.1';
  process.env.AI_WRITER_URL = url.toString();
  log.warn
    ? log.warn(`[ai-writer] port ${port} is taken by another program - the AI writer now uses port ${free}`)
    : log.info(`[ai-writer] port ${port} is taken by another program - the AI writer now uses port ${free}`);
  startChild(py, dir, free, log);
};

let watched: string[] = [];
const watchCode = (dir: string, port: string, log: any) => {
  if (watching) return;
  watching = true;
  let timer: NodeJS.Timeout | null = null;
  const check = async () => {
    const info = await health(currentPort || port);
    if (!child || stopping || !info?.ok || info.version === codeVersion(dir)) return;
    if (info.busy) {
      timer = setTimeout(check, 10000);
      return;
    }
    log.info('[ai-writer] AI writer files changed - reloading');
    reloading = true;
    killTree(child);
  };
  watched = codeFiles(dir).map((f) => path.join(dir, f));
  for (const file of watched) {
    fs.watchFile(file, { interval: 3000 }, () => {
      if (timer) clearTimeout(timer);
      timer = setTimeout(check, 3000);
    });
  }
};

export const startAiWriter = async (strapi: any) => {
  const log = strapi.log;
  stopping = false;
  if (child) return; // develop-mode reload: already running
  const url = writerUrl();
  if (!truthy(process.env.AI_WRITER_AUTOSTART)) {
    log.info('[ai-writer] AI_WRITER_AUTOSTART=false - not starting the Python AI writer');
    return;
  }
  if (!isLocal(url)) {
    log.info(`[ai-writer] AI_WRITER_URL points to ${url.host} - using that server, not starting one here`);
    return;
  }
  const candidates = [path.join(process.cwd(), 'ai-writer'), path.join(process.cwd(), '..', 'Python')];
  const dir = path.resolve(
    process.env.AI_WRITER_DIR || candidates.find((d) => fs.existsSync(path.join(d, 'main.py'))) || candidates[0]
  );
  if (!fs.existsSync(path.join(dir, 'main.py'))) {
    log.error(`[ai-writer] Python AI writer not found in ${dir} (set AI_WRITER_DIR in .env)`);
    return;
  }
  let port = url.port || '8317';
  const state = await probe(port);
  if (state === 'writer') {
    const info = await health(port);
    if (info?.version && info.version === codeVersion(dir)) {
      log.info(`[ai-writer] Python AI writer already running on port ${port} (up to date) - using it`);
      return;
    }
    log.info(`[ai-writer] an OLD version of the AI writer is running on port ${port} - replacing it with the current code`);
    if (!(await stopOldWriter(port, log))) {
      log.error(`[ai-writer] could not stop the old AI writer on port ${port}; stop it manually (or restart the computer)`);
      return;
    }
  }
  if (state === 'other' || !(await canListen(Number(port)))) {
    // another program (e.g. a different local project) uses this port: pick a free one
    const free = await findFreePort(Number(port) + 1);
    log.warn
      ? log.warn(`[ai-writer] port ${port} is used by another program - using port ${free} for the AI writer`)
      : log.info(`[ai-writer] port ${port} is used by another program - using port ${free} for the AI writer`);
    port = String(free);
  }
  // Strapi sends articles to this exact address (services/ai-article.ts reads it on every request)
  url.port = port;
  url.hostname = '127.0.0.1';
  process.env.AI_WRITER_URL = url.toString();
  try {
    const py = await ensureVenv(dir, log);
    startChild(py, dir, port, log);
  } catch (error: any) {
    log.error(`[ai-writer] could not start the Python AI writer: ${error.message}. ` +
      'Is Python 3.10+ installed on this server? (python3 --version)');
  }
};

export const stopAiWriter = () => {
  stopping = true;
  watching = false;
  for (const file of watched) fs.unwatchFile(file);
  killTree(child);
};

// Strapi process kisi bhi tarah band ho (Ctrl+C, crash, pm2 restart) to Python bhi band ho
process.once('exit', () => stopAiWriter());
