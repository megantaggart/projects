// Rebuild the V3 STL parts, cutting templates and optional OpenSCAD previews.
// node build.cjs [--previews]; set OPENSCAD if the executable is elsewhere.
const fs = require('node:fs');
const path = require('node:path');
const {spawnSync} = require('node:child_process');
const executable = process.env.OPENSCAD || (process.platform === 'win32'
  ? path.join(process.env.ProgramFiles || 'C:\\Program Files', 'OpenSCAD', 'openscad.com')
  : 'openscad');
const source = path.join(__dirname, 'penrose_side_mount_v3.scad');
function build(filename, angle, part, options = []) {
  const result = spawnSync(executable, [
    '--hardwarnings', '-o', path.join(__dirname, filename),
    '-D', `rhomb_angle=${angle}`, '-D', `part=${part}`,
    ...options, source,
  ], {encoding: 'utf8', windowsHide: true, maxBuffer: 8*1024*1024});
  if (result.error || result.status !== 0 || /ERROR:|WARNING:/.test(result.stderr || '')) {
    process.stderr.write(result.stderr || '');
    throw result.error || Error(`OpenSCAD failed for ${filename}: ${result.status}`);
  }
  if (!fs.existsSync(path.join(__dirname, filename))) throw Error(`Missing export: ${filename}`);
  process.stdout.write(`${filename}: ${fs.statSync(path.join(__dirname, filename)).size} bytes\n`);
}
for (const [name, angle] of [['wide',72], ['thin',36]]) {
  for (const [suffix, part] of [['back',0],['diffuser',1],['front_frame',2]]) {
    build(`${name}_${suffix}_v3.stl`, angle, part, ['--export-format','binstl']);
  }
  build(`${name}_card_template.svg`, angle, 7);
}
build('sideways_clip_fit_samples_v3.stl', 72, 3, ['--export-format','binstl']);
if (process.argv.includes('--previews')) {
  const view = ['--imgsize','1400,1000','--autocenter','--viewall',
                '--projection','o','--colorscheme','Tomorrow','--preview'];
  build('wide_back_preview.png', 72, 0, [...view,'--camera','160,-220,180,0,0,0']);
  build('wide_exploded_preview.png', 72, 5, [...view,'--camera','160,-220,180,0,0,30']);
  build('wide_cutaway_preview.png', 72, 6, [...view,'--camera','140,-230,110,0,0,10']);
}
