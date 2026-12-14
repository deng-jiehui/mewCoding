import { spawnSync } from 'node:child_process';
import { cpSync, mkdirSync, readdirSync, realpathSync, rmSync } from 'node:fs';
import { join, relative, resolve } from 'node:path';

function run(command, args, capture = false) {
  const result = spawnSync(command, args, { encoding: 'utf8', stdio: capture ? ['ignore', 'pipe', 'inherit'] : 'inherit' });
  if (result.error) throw result.error;
  if (result.status !== 0) throw new Error(`${command} exited with status ${result.status}`);
  return result.stdout?.trim();
}

const uv = process.env.MEWCODE_UV || 'uv';
const python = run(uv, ['python', 'find', '--managed-python', '3.12'], true);
const inspect = 'import json, sys, sysconfig; print(json.dumps([sys.base_prefix, sys.executable, sysconfig.get_path("purelib")]))';
const [prefix, executable, sitePackages] = JSON.parse(run(realpathSync(python), ['-I', '-c', inspect], true));
const engine = resolve('build', 'engine');
rmSync(engine, { recursive: true, force: true });
mkdirSync(engine, { recursive: true });
cpSync(prefix, engine, { recursive: true, verbatimSymlinks: true });

const bundledPython = join(engine, relative(prefix, executable));
const bundledPackages = join(engine, relative(prefix, sitePackages));
const install = ['pip', 'install', '--link-mode', 'copy', '--python', bundledPython, '--target', bundledPackages];
run(uv, [...install, '--no-deps', resolve('..')]);
const readRequirements = 'import json, tomllib, sys; print(json.dumps(tomllib.load(open(sys.argv[1], "rb"))["project"]["dependencies"]))';
const dependencies = JSON.parse(run(bundledPython, ['-I', '-c', readRequirements, resolve('..', 'pyproject.toml')], true));
const cliDependencies = new Set(['prompt-toolkit', 'rich']);
run(uv, [...install, ...dependencies.filter((dependency) => !cliDependencies.has(dependency.split(/[<>=!~ ;\[]/, 1)[0]))]);

for (const entry of ['cli.py', '__main__.py', 'tui', 'commands', 'prompt.py']) {
  rmSync(join(bundledPackages, 'mewcode', entry), { recursive: true, force: true });
}
for (const directory of ['bin', 'Scripts']) {
  for (const entry of ['mewcode', 'mewcode.exe']) {
    rmSync(join(bundledPackages, directory, entry), { force: true });
  }
}
for (const entry of readdirSync(bundledPackages).filter((name) => /^mewcode-.*\.dist-info$/.test(name))) {
  rmSync(join(bundledPackages, entry, 'entry_points.txt'), { force: true });
}
run(bundledPython, ['-I', '-B', '-c', 'import mewcode.desktop']);
