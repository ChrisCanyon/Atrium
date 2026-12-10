#!/usr/bin/env node
// Add only the packaged desktop origin; retain OpenCode authentication.
import { spawn } from 'node:child_process';
const binary = process.env.ATRIUM_OPENCODE_BINARY;
if (!binary) throw new Error('Managed OpenCode binary is missing');
const args = process.argv.slice(2);
if (args[0] === 'serve') {
  for (const origin of ['openchamber-ui://app', 'capacitor://localhost', 'https://localhost']) args.push('--cors', origin);
}
const child = spawn(binary, args, { stdio: 'inherit', windowsHide: true });
for (const signal of ['SIGINT', 'SIGTERM']) process.on(signal, () => child.kill(signal));
child.on('error', () => { process.exitCode = 1; });
child.on('exit', code => process.exit(code ?? 1));
