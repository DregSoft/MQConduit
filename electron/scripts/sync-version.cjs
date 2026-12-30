const fs = require('node:fs');
const path = require('node:path');

const electronDir = path.resolve(__dirname, '..');
const versionFile = path.resolve(electronDir, '..', 'VERSION');
const version = fs.readFileSync(versionFile, 'utf8').trim();

const versionParts = version.match(/^(\d+)\.(\d+)\.(\d+)\.(\d+)$/);
if (!versionParts) {
  throw new Error(`Invalid version in ${versionFile}: ${version}`);
}
const packageVersion = `${versionParts[1]}.${versionParts[2]}.${versionParts[3]}-${versionParts[4]}`;

for (const fileName of ['package.json', 'package-lock.json']) {
  const filePath = path.join(electronDir, fileName);
  const data = JSON.parse(fs.readFileSync(filePath, 'utf8'));
  data.version = packageVersion;

  if (fileName === 'package.json') {
    data.build.mac.artifactName = `MQConduit-${version}-\${arch}.\${ext}`;
    data.build.win.artifactName = `MQConduit Setup ${version}.\${ext}`;
  }

  if (fileName === 'package-lock.json') {
    data.packages[''].version = packageVersion;
  }

  fs.writeFileSync(filePath, `${JSON.stringify(data, null, 2)}\n`);
}

console.log(`Synchronized Electron package metadata to ${packageVersion} (release ${version})`);