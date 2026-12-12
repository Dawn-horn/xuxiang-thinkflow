const { spawnSync } = require('node:child_process');
const path = require('node:path');

const root = path.resolve(__dirname, '..');
const script = path.join(root, 'scripts', 'portable', 'Build-Portable.ps1');
const args = process.argv.slice(2);
if (!args.some(arg => /^-OutputDirectory$/i.test(arg))) {
  args.push('-OutputDirectory', path.join(root, 'release', 'ThinkFlow-Portable'));
}
const powershell = path.join(process.env.SystemRoot || 'C:\\Windows', 'System32', 'WindowsPowerShell', 'v1.0', 'powershell.exe');
const env = { ...process.env };
// PowerShell 7 module paths can hide the modules shipped with Windows PowerShell.
for (const key of Object.keys(env)) {
  if (key.toLowerCase() === 'psmodulepath') delete env[key];
}
const result = spawnSync(powershell, ['-NoProfile', '-File', script, ...args], {
  env,
  stdio: 'inherit',
  windowsHide: true,
});
if (result.error) console.error(result.error.message);
process.exitCode = result.status ?? 1;
