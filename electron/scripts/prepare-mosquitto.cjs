const crypto = require('node:crypto');
const fs = require('node:fs');
const https = require('node:https');
const os = require('node:os');
const path = require('node:path');
const { execFileSync } = require('node:child_process');

const version = '2.1.2';
const windowsInstallerUrl = `https://mosquitto.org/files/binary/win64/mosquitto-${version}-install-windows-x64.exe`;
const windowsInstallerSha256 = '58008ad7a22ada0b4073afa415801746e027c5f583e4fa52d0f4e9193b98d6aa';
const sourceTag = `v${version}`;
const electronDir = path.resolve(__dirname, '..');
const stagingRoot = path.join(electronDir, 'dist', 'mosquitto');
const platformArg = process.argv.find((argument) => argument.startsWith('--platform='));
const platformIndex = process.argv.indexOf('--platform');
const targetPlatform = platformArg
  ? platformArg.slice('--platform='.length)
  : platformIndex >= 0
    ? process.argv[platformIndex + 1]
    : process.platform;

function run(command, args, options = {}) {
  try {
    return execFileSync(command, args, { encoding: 'utf8', stdio: ['ignore', 'pipe', 'pipe'], ...options }).trim();
  } catch (error) {
    const details = error.stderr ? String(error.stderr).trim() : error.message;
    throw new Error(`${command} ${args.join(' ')} failed: ${details}`);
  }
}

async function download(url, destination, expectedSha256) {
  for (let attempt = 0; attempt < 3; attempt += 1) {
    try {
      await downloadOnce(url, destination, expectedSha256);
      return;
    } catch (error) {
      fs.rmSync(destination, { force: true });
      if (attempt === 2) throw error;
      await new Promise((resolve) => setTimeout(resolve, 500 * (attempt + 1)));
    }
  }
}

function downloadOnce(url, destination, expectedSha256) {
  return new Promise((resolve, reject) => {
    const parsedUrl = new URL(url);
    if (parsedUrl.protocol !== 'https:' || !['mosquitto.org', 'raw.githubusercontent.com'].includes(parsedUrl.hostname)) {
      reject(new Error(`Refusing download from untrusted host: ${parsedUrl.hostname}`));
      return;
    }

    const request = https.get(parsedUrl, (response) => {
      if ([301, 302, 303, 307, 308].includes(response.statusCode)) {
        response.resume();
        const redirect = response.headers.location;
        if (!redirect) {
          reject(new Error(`Download redirect from ${url} had no location`));
          return;
        }
        downloadOnce(new URL(redirect, parsedUrl).toString(), destination, expectedSha256).then(resolve, reject);
        return;
      }
      if (response.statusCode !== 200) {
        response.resume();
        reject(new Error(`Download from ${url} returned HTTP ${response.statusCode}`));
        return;
      }

      const digest = crypto.createHash('sha256');
      const output = fs.createWriteStream(destination);
      response.on('data', (chunk) => digest.update(chunk));
      response.on('error', reject);
      output.on('error', reject);
      output.on('finish', () => {
        const actualSha256 = digest.digest('hex');
        if (expectedSha256 && actualSha256 !== expectedSha256) {
          reject(new Error(`SHA-256 mismatch for ${url}: expected ${expectedSha256}, got ${actualSha256}`));
          return;
        }
        resolve();
      });
      response.pipe(output);
    });
    request.on('error', reject);
  });
}

function findFile(root, filename) {
  for (const entry of fs.readdirSync(root, { withFileTypes: true })) {
    const entryPath = path.join(root, entry.name);
    if (entry.isFile() && entry.name.toLowerCase() === filename.toLowerCase()) return entryPath;
    if (entry.isDirectory()) {
      const found = findFile(entryPath, filename);
      if (found) return found;
    }
  }
  return null;
}

function copyMosquittoRuntime(source, destination) {
  fs.mkdirSync(destination, { recursive: true });
  const requiredFiles = new Set(['mosquitto.exe']);
  for (const entry of fs.readdirSync(source, { withFileTypes: true })) {
    if (!entry.isFile()) continue;
    if (requiredFiles.has(entry.name.toLowerCase()) || /\.dll$/i.test(entry.name) || /^notice\.md$/i.test(entry.name)) {
      fs.copyFileSync(path.join(source, entry.name), path.join(destination, entry.name));
    }
  }
}

function stageWindows(tempRoot, destination) {
  if (process.arch !== 'x64') {
    throw new Error('The packaged Windows app currently targets x64; build Mosquitto on an x64 Windows host.');
  }

  const installer = path.join(tempRoot, `mosquitto-${version}-windows-x64.exe`);
  const extracted = path.join(tempRoot, 'windows-extracted');
  fs.mkdirSync(extracted, { recursive: true });
  return download(windowsInstallerUrl, installer, windowsInstallerSha256).then(() => {
    const sevenZip = require('7zip-bin-full').path7z;
    run(sevenZip, ['x', installer, `-o${extracted}`, '-y']);
    const broker = findFile(extracted, 'mosquitto.exe');
    if (!broker) throw new Error('The official Mosquitto installer did not contain mosquitto.exe');
    copyMosquittoRuntime(path.dirname(broker), destination);
    if (!fs.existsSync(path.join(destination, 'mosquitto.exe'))) {
      throw new Error('Could not stage mosquitto.exe from the official installer');
    }
  });
}

function resolveMacPath(reference, loaderPath, executablePath) {
  const resolveToken = (value) => value
    .replaceAll('@loader_path', path.dirname(loaderPath))
    .replaceAll('@executable_path', path.dirname(executablePath));

  if (reference.startsWith('/')) {
    return fs.existsSync(reference) ? fs.realpathSync(reference) : null;
  }
  if (reference.startsWith('@loader_path/') || reference.startsWith('@executable_path/')) {
    const candidate = path.resolve(resolveToken(reference));
    return fs.existsSync(candidate) ? fs.realpathSync(candidate) : null;
  }
  if (reference.startsWith('@rpath/')) {
    const rpaths = run('otool', ['-l', loaderPath])
      .split(/\r?\n/)
      .flatMap((line, index, lines) => {
        if (line.trim() !== 'cmd LC_RPATH') return [];
        const pathLine = lines.slice(index + 1, index + 5).find((candidate) => candidate.trim().startsWith('path '));
        const match = pathLine && pathLine.trim().match(/^path (.+) \(offset \d+\)$/);
        return match ? [resolveToken(match[1])] : [];
      });
    for (const rpath of rpaths) {
      const candidate = path.resolve(rpath, reference.slice('@rpath/'.length));
      if (fs.existsSync(candidate)) return fs.realpathSync(candidate);
    }
  }
  return null;
}

function macDependencies(binaryPath) {
  return run('otool', ['-L', binaryPath])
    .split(/\r?\n/)
    .slice(1)
    .map((line) => line.trim().replace(/\s+\(compatibility version.*$/, ''))
    .filter(Boolean);
}

function stageMac(destination) {
  if (process.arch !== 'arm64') {
    throw new Error('The packaged macOS app currently targets Apple Silicon; build Mosquitto on an ARM64 Mac.');
  }
  const installedVersion = run('brew', ['list', '--versions', 'mosquitto']).split(/\s+/)[1];
  const installedRelease = installedVersion && installedVersion.replace(/_\d+$/, '');
  if (installedRelease !== version) {
    throw new Error(`The macOS bundle requires Homebrew Mosquitto ${version}; found ${installedVersion || 'not installed'}`);
  }
  const prefix = run('brew', ['--prefix', 'mosquitto']);
  const brokerSource = ['sbin/mosquitto', 'bin/mosquitto']
    .map((relativePath) => path.join(prefix, relativePath))
    .find((candidate) => fs.existsSync(candidate));
  if (!brokerSource) throw new Error('Homebrew Mosquitto must provide the mosquitto broker executable');

  fs.mkdirSync(destination, { recursive: true });
  const entries = [
    { source: fs.realpathSync(brokerSource), destination: path.join(destination, 'mosquitto'), kind: 'executable' },
  ];
  const records = [];
  const bySource = new Map();
  const addRecord = (source, kind, outputName) => {
    const realSource = fs.realpathSync(source);
    if (bySource.has(realSource)) return bySource.get(realSource);
    const output = kind === 'executable'
      ? path.join(destination, outputName)
      : path.join(destination, 'lib', path.basename(realSource));
    const record = { source: realSource, destination: output, kind, dependencies: [] };
    bySource.set(realSource, record);
    records.push(record);
    if (kind === 'executable') fs.mkdirSync(destination, { recursive: true });
    else fs.mkdirSync(path.dirname(output), { recursive: true });
    for (const reference of macDependencies(realSource)) {
      if (reference.startsWith('/System/Library/') || reference.startsWith('/usr/lib/')) continue;
      const resolved = resolveMacPath(reference, realSource, entries[0].source);
      if (!resolved) {
        throw new Error(`Could not resolve Mosquitto dependency ${reference} from ${realSource}`);
      }
      const dependency = addRecord(resolved, 'library');
      record.dependencies.push({ reference, dependency });
    }
    return record;
  };

  for (const entry of entries) addRecord(entry.source, entry.kind, path.basename(entry.destination));
  for (let index = 0; index < records.length; index += 1) {
    const record = records[index];
    if (record.kind === 'library') {
      const existing = records.find((item) => item !== record && path.basename(item.destination) === path.basename(record.destination));
      if (existing) {
        throw new Error(`Mosquitto dependencies contain conflicting library names: ${path.basename(record.destination)}`);
      }
    }
    fs.copyFileSync(record.source, record.destination);
    fs.chmodSync(record.destination, fs.statSync(record.source).mode);
    if (record.kind === 'library') {
      run('install_name_tool', ['-id', `@loader_path/${path.basename(record.destination)}`, record.destination]);
    }
    for (const { reference, dependency } of record.dependencies) {
      const rewrittenPath = record.kind === 'executable'
        ? `@executable_path/lib/${path.basename(dependency.destination)}`
        : `@loader_path/${path.basename(dependency.destination)}`;
      run('install_name_tool', ['-change', reference, rewrittenPath, record.destination]);
    }
  }
}

async function stageLicenses(destination, tempRoot) {
  const licenses = path.join(destination, 'licenses');
  fs.mkdirSync(licenses, { recursive: true });
  await Promise.all([
    download(`https://raw.githubusercontent.com/eclipse-mosquitto/mosquitto/${sourceTag}/epl-v20`, path.join(licenses, 'EPL-2.0.txt')),
    download(`https://raw.githubusercontent.com/eclipse-mosquitto/mosquitto/${sourceTag}/edl-v10`, path.join(licenses, 'EDL-1.0.txt')),
  ]);
  if (targetPlatform !== 'darwin') return;

  const dependencies = run('brew', ['deps', 'mosquitto']).split(/\r?\n/).filter(Boolean);
  for (const formula of ['mosquitto', ...dependencies]) {
    const formulaPrefix = run('brew', ['--prefix', formula]);
    const docRoot = path.join(formulaPrefix, 'share', 'doc');
    if (!fs.existsSync(docRoot)) continue;
    for (const licensePath of findLicenseFiles(docRoot)) {
      const name = `${formula}-${path.basename(licensePath)}`;
      fs.copyFileSync(licensePath, path.join(licenses, name));
    }
  }
}

function findLicenseFiles(root) {
  const matches = [];
  for (const entry of fs.readdirSync(root, { withFileTypes: true })) {
    const entryPath = path.join(root, entry.name);
    if (entry.isDirectory()) {
      matches.push(...findLicenseFiles(entryPath));
    } else if (/^(license|copying|notice)([-_.].*)?$/i.test(entry.name)) {
      matches.push(entryPath);
    }
  }
  return matches;
}

async function main() {
  const folder = targetPlatform === 'win32' ? 'windows' : targetPlatform === 'darwin' ? 'macos' : null;
  if (!folder) throw new Error(`Mosquitto packaging is not configured for ${targetPlatform}`);

  const destination = path.join(stagingRoot, folder);
  const tempRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'mqconduit-mosquitto-'));
  try {
    fs.rmSync(stagingRoot, { recursive: true, force: true });
    fs.mkdirSync(destination, { recursive: true });
    if (targetPlatform === 'win32') await stageWindows(tempRoot, destination);
    else stageMac(destination);
    await stageLicenses(destination, tempRoot);
    console.log(`Staged Mosquitto ${version} for ${folder} in ${destination}`);
  } finally {
    fs.rmSync(tempRoot, { recursive: true, force: true });
  }
}

main().catch((error) => {
  console.error(error.message);
  process.exitCode = 1;
});
