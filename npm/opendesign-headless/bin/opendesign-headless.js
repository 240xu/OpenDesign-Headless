#!/usr/bin/env node
'use strict';

// Thin npm entry point for the OpenDesign Headless bundles.
//
// The real bundles are 500-700 MB each and cannot be published to the public
// npm registry. This package stays tiny: it downloads the bundle for the
// current platform from the matching GitHub release, verifies it against the
// release SHA256SUMS, extracts it into a cache directory, and then executes
// the bundle's own launcher.
//
// Supported targets: linux-x64, darwin-arm64, win32-x64.
// Overrides:
//   OD_HEADLESS_VERSION   release version (default: this package's version)
//   OD_HEADLESS_REPO      GitHub owner/repo (default: 240xu/opendesign-linux)
//   OD_HEADLESS_BASE_URL  override the release download base URL (http(s))
//   OD_HEADLESS_CACHE     override the cache root
//   OD_HEADLESS_NAMESPACE bundle namespace (default: stable)

const crypto = require('node:crypto');
const fs = require('node:fs');
const http = require('node:http');
const https = require('node:https');
const os = require('node:os');
const path = require('node:path');
const { spawn, spawnSync } = require('node:child_process');
const { Transform } = require('node:stream');
const { pipeline } = require('node:stream/promises');

const pkg = require('../package.json');

const VERSION = process.env.OD_HEADLESS_VERSION || pkg.version;
const REPO = process.env.OD_HEADLESS_REPO || '240xu/opendesign-linux';
const NAMESPACE = process.env.OD_HEADLESS_NAMESPACE || 'stable';
const BASE_URL =
  process.env.OD_HEADLESS_BASE_URL ||
  `https://github.com/${REPO}/releases/download/v${VERSION}`;

const TARGETS = {
  'linux-x64': {
    asset: 'OpenDesign-Headless-linux-x64.tar.gz',
    kind: 'tar.gz',
    launcher: `opendesign-headless-${NAMESPACE}`,
  },
  'darwin-arm64': {
    asset: 'OpenDesign-Headless-macos-arm64.tar.gz',
    kind: 'tar.gz',
    launcher: `opendesign-headless-${NAMESPACE}`,
  },
  'win32-x64': {
    asset: 'OpenDesign-Headless-windows-x64.zip',
    kind: 'zip',
    launcher: `opendesign-headless-${NAMESPACE}.cmd`,
  },
};

function target() {
  const key = `${process.platform}-${process.arch}`;
  const found = TARGETS[key];
  if (found) return { key, ...found };
  if (key === 'darwin-x64') {
    throw new Error(
      'OpenDesign Headless does not publish an Intel macOS bundle yet. ' +
        'Only darwin-arm64 is available.',
    );
  }
  throw new Error(
    `OpenDesign Headless does not support ${key}. ` +
      `Supported: ${Object.keys(TARGETS).join(', ')}.`,
  );
}

function cacheRoot() {
  if (process.env.OD_HEADLESS_CACHE) {
    return path.resolve(process.env.OD_HEADLESS_CACHE);
  }
  if (process.platform === 'win32') {
    return path.join(
      process.env.LOCALAPPDATA || path.join(os.homedir(), 'AppData', 'Local'),
      'opendesign-headless',
    );
  }
  return path.join(
    process.env.XDG_CACHE_HOME || path.join(os.homedir(), '.cache'),
    'opendesign-headless',
  );
}

function fmtBytes(bytes) {
  if (!Number.isFinite(bytes) || bytes <= 0) return '0 B';
  const units = ['B', 'KB', 'MB', 'GB'];
  let value = bytes;
  let unit = 0;
  while (value >= 1024 && unit < units.length - 1) {
    value /= 1024;
    unit += 1;
  }
  return `${value.toFixed(unit === 0 ? 0 : 1)} ${units[unit]}`;
}

function openStream(url, redirectsLeft = 8) {
  return new Promise((resolve, reject) => {
    let parsed;
    try {
      parsed = new URL(url);
    } catch (error) {
      reject(error);
      return;
    }
    if (parsed.protocol !== 'http:' && parsed.protocol !== 'https:') {
      reject(new Error(`unsupported URL protocol: ${parsed.protocol}`));
      return;
    }
    const lib = parsed.protocol === 'http:' ? http : https;
    const req = lib.get(
      parsed,
      { headers: { 'user-agent': `opendesign-headless/${VERSION}` } },
      (res) => {
        const status = res.statusCode || 0;
        if ([301, 302, 303, 307, 308].includes(status)) {
          res.resume();
          if (redirectsLeft <= 0) {
            reject(new Error(`too many redirects for ${url}`));
            return;
          }
          const next = new URL(res.headers.location, parsed).toString();
          resolve(openStream(next, redirectsLeft - 1));
          return;
        }
        if (status !== 200) {
          res.resume();
          reject(new Error(`GET ${url} returned HTTP ${status}`));
          return;
        }
        resolve(res);
      },
    );
    req.on('error', reject);
    req.setTimeout(30000, () => req.destroy(new Error(`request timed out: ${url}`)));
  });
}

async function fetchText(url) {
  const res = await openStream(url);
  let body = '';
  for await (const chunk of res) body += chunk;
  return body;
}

async function download(url, destination, label) {
  const res = await openStream(url);
  const total = Number(res.headers['content-length'] || 0);
  let received = 0;
  let lastReport = 0;
  const isTty = process.stderr.isTTY;
  const counter = new Transform({
    transform(chunk, _encoding, callback) {
      received += chunk.length;
      const now = Date.now();
      if (now - lastReport >= 500 || (total > 0 && received >= total)) {
        lastReport = now;
        const pct = total > 0 ? Math.min(100, (received / total) * 100) : null;
        const line = pct == null
          ? `  ${label}: ${fmtBytes(received)}`
          : `  ${label}: ${fmtBytes(received)} / ${fmtBytes(total)} (${pct.toFixed(1)}%)`;
        if (isTty) process.stderr.write(`\r${line}\x1b[K`);
        else process.stderr.write(`${line}\n`);
      }
      callback(null, chunk);
    },
  });
  await pipeline(res, counter, fs.createWriteStream(destination, { mode: 0o600 }));
  if (isTty) process.stderr.write('\n');
  return received;
}

function sha256File(file) {
  return new Promise((resolve, reject) => {
    const hash = crypto.createHash('sha256');
    fs.createReadStream(file)
      .on('data', (chunk) => hash.update(chunk))
      .on('end', () => resolve(hash.digest('hex')))
      .on('error', reject);
  });
}

function expectedHash(sums, asset) {
  for (const line of sums.split('\n')) {
    const trimmed = line.trim();
    if (!trimmed) continue;
    const match = /^([a-fA-F0-9]{64})\s+\*?(.+)$/.exec(trimmed);
    if (match && match[2].trim().replace(/^\.\//, '') === asset) {
      return match[1].toLowerCase();
    }
  }
  throw new Error(`SHA256SUMS does not list ${asset}`);
}

function extract(archive, kind, destination) {
  fs.mkdirSync(destination, { recursive: true });
  const args = kind === 'zip'
    ? ['-xf', archive, '-C', destination]
    : ['-xzf', archive, '-C', destination];
  let result = spawnSync('tar', args, { stdio: 'inherit' });
  if (!result.error && result.status === 0) return;
  if (process.platform === 'win32' && kind === 'zip') {
    const quote = (value) => `'${value.replace(/'/g, "''")}'`;
    result = spawnSync(
      'powershell.exe',
      [
        '-NoProfile',
        '-NonInteractive',
        '-Command',
        `Expand-Archive -LiteralPath ${quote(archive)} -DestinationPath ${quote(destination)} -Force`,
      ],
      { stdio: 'inherit' },
    );
    if (!result.error && result.status === 0) return;
  }
  throw new Error(
    `failed to extract ${path.basename(archive)}` +
      (result.error ? `: ${result.error.message}` : ` (tar exit ${result.status})`),
  );
}

function findBundleRoot(directory) {
  if (fs.existsSync(path.join(directory, 'launcher'))) return directory;
  const children = fs
    .readdirSync(directory, { withFileTypes: true })
    .filter((entry) => entry.isDirectory());
  for (const child of children) {
    const candidate = path.join(directory, child.name);
    if (fs.existsSync(path.join(candidate, 'launcher'))) return candidate;
  }
  throw new Error(`cannot find a bundle root under ${directory}`);
}

async function ensureBundle(spec) {
  const root = path.join(cacheRoot(), VERSION, spec.key);
  const marker = path.join(root, '.complete.json');
  const launcher = path.join(root, 'launcher', spec.launcher);

  if (fs.existsSync(marker) && fs.existsSync(launcher)) {
    try {
      const metadata = JSON.parse(fs.readFileSync(marker, 'utf8'));
      if (metadata.asset === spec.asset && metadata.version === VERSION) return root;
    } catch {
      // Invalid marker: fall through and reinstall.
    }
  }

  const tmp = path.join(cacheRoot(), VERSION, `.tmp-${process.pid}-${Date.now()}`);
  fs.mkdirSync(tmp, { recursive: true });
  const archive = path.join(tmp, spec.asset);
  try {
    console.error(`OpenDesign Headless ${VERSION} (${spec.key}) is not cached.`);
    console.error(`Downloading ${spec.asset} from ${BASE_URL}`);
    const sums = await fetchText(`${BASE_URL}/SHA256SUMS`);
    const want = expectedHash(sums, spec.asset);
    await download(`${BASE_URL}/${spec.asset}`, archive, spec.asset);
    const got = await sha256File(archive);
    if (got !== want) {
      throw new Error(
        `sha256 mismatch for ${spec.asset}\n  expected ${want}\n  got      ${got}`,
      );
    }
    console.error('  sha256 ok');
    console.error('Extracting...');
    const unpack = path.join(tmp, 'unpack');
    extract(archive, spec.kind, unpack);
    const bundleRoot = findBundleRoot(unpack);
    fs.rmSync(root, { recursive: true, force: true });
    fs.mkdirSync(path.dirname(root), { recursive: true });
    fs.renameSync(bundleRoot, root);
    fs.writeFileSync(
      marker,
      JSON.stringify(
        { version: VERSION, asset: spec.asset, installedAt: new Date().toISOString() },
        null,
        2,
      ) + '\n',
    );
    console.error(`Installed to ${root}`);
  } finally {
    fs.rmSync(tmp, { recursive: true, force: true });
  }
  return root;
}

async function main() {
  const spec = target();
  const root = await ensureBundle(spec);
  const launcher = path.join(root, 'launcher', spec.launcher);
  if (!fs.existsSync(launcher)) {
    throw new Error(`launcher missing from bundle: ${launcher}`);
  }
  const env = { ...process.env, OD_ROOT: root };
  const argv = process.argv.slice(2);

  const child = process.platform === 'win32'
    ? spawn(launcher, argv, { stdio: 'inherit', env, shell: true })
    : spawn(launcher, argv, { stdio: 'inherit', env });

  child.on('error', (error) => {
    console.error(`OpenDesign Headless: failed to start launcher: ${error.message}`);
    process.exit(1);
  });
  child.on('exit', (code, signal) => {
    if (signal) {
      process.kill(process.pid, signal);
      return;
    }
    process.exit(code == null ? 1 : code);
  });
}

main().catch((error) => {
  console.error(`OpenDesign Headless: ${error.message}`);
  process.exit(1);
});
