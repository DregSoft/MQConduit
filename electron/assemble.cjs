const fs = require('node:fs');
const path = require('node:path');

// index.html is split into files under views/. A line holding only
// <!-- @include views/name.html --> is replaced by that file, which may include more files.
const includePattern = /^([ \t]*)<!--\s*@include\s+([\w./-]+)\s*-->[ \t]*$/gm;
const maxDepth = 8;

function assembleHtml(rootDir, relativePath, depth = 0) {
  if (depth > maxDepth) throw new Error(`Includes nested too deeply at ${relativePath}`);
  rootDir = path.resolve(rootDir);
  const full = path.resolve(rootDir, relativePath);
  if (full !== rootDir && !full.startsWith(rootDir + path.sep)) throw new Error(`Include outside the app folder: ${relativePath}`);
  const source = fs.readFileSync(full, 'utf8');
  return source.replace(includePattern, (_match, indent, target) => {
    const body = assembleHtml(rootDir, target, depth + 1).replace(/\n+$/, '');
    return body.split('\n').map((line) => (line ? indent + line : line)).join('\n');
  });
}

module.exports = { assembleHtml };
