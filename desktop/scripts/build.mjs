import { copyFile, mkdir } from 'node:fs/promises';
import { build } from 'esbuild';

await mkdir('dist', { recursive: true });
await Promise.all([
  build({
    entryPoints: { main: 'src/main.ts', preload: 'src/preload.ts' },
    bundle: true,
    platform: 'node',
    format: 'cjs',
    outdir: 'dist',
    outExtension: { '.js': '.cjs' },
    external: ['electron'],
  }),
  build({ entryPoints: ['src/renderer.ts'], bundle: true, outdir: 'dist' }),
  copyFile('src/index.html', 'dist/index.html'),
  copyFile('assets/icon.png', 'dist/icon.png'),
]);
