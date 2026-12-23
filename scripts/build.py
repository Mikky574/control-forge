"""Build the Windows desktop executable in a dedicated Python environment."""
from pathlib import Path
import argparse
import hashlib
import json
import platform
import subprocess
import sys

tool = Path(__file__).resolve().parents[1]
repository = tool
parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('--output', type=Path, default=repository / 'dist')
parser.add_argument('--workdir', type=Path, default=tool / '_build')
parser.add_argument('--name', default='ControlForge')
parser.add_argument('--freecall', action='store_true', help='Build the standalone Freecall folder')
args = parser.parse_args()
output = args.output.resolve()
work = args.workdir.resolve()
icon = tool / 'assets' / 'app-icon.ico'
browser_files = tool / 'control_forge' / 'browser'
if not icon.is_file():
    parser.error('Missing application icon: ' + str(icon))


def source_digest(path):
    data = path.read_bytes()
    if path.suffix.lower() in {'.py', '.js', '.mjs', '.cjs', '.ps1', '.cmd', '.cs', '.md', '.txt', '.json', '.svg', '.html'}:
        data = data.replace(b'\r\n', b'\n')
    return hashlib.sha256(data).hexdigest()


def source_manifest():
    inputs = list(tool.glob('*.py'))
    inputs.append(Path(__file__).resolve())
    if args.freecall:
        inputs.append(tool / "scripts/freecall-icon.ps1")
    inputs.extend(path for directory in ('control_forge', 'assets', 'skills', 'zcode-extension')
                  for path in (tool / directory).rglob('*')
                  if path.is_file() and '__pycache__' not in path.parts and path.suffix not in {'.pyc', '.pyo', '.exe'})
    return {path.relative_to(tool).as_posix(): source_digest(path) for path in sorted(inputs)}


source_files = source_manifest()
sys.path.insert(0, str(tool))
from control_forge.desktop.freecall import compile_observer

work.mkdir(parents=True, exist_ok=True)
if args.freecall:
    import os
    from shutil import copyfile
    fx = Path(os.environ["SystemRoot"]) / "Microsoft.NET/Framework64/v4.0.30319"
    src = tool / "control_forge/freecall"
    package = output / "Freecall"
    package.mkdir(parents=True, exist_ok=True)
    mark = work / "Freecall.ico"
    subprocess.run(["powershell.exe", "-NoProfile", "-STA", "-File",
                    str(tool / "scripts/freecall-icon.ps1"), str(mark)], check=True)
    subprocess.run([
        str(fx / "csc.exe"), "/nologo", "/codepage:65001", "/target:winexe",
        "/out:" + str(package / "Freecall.exe"),
        "/win32icon:" + str(mark),
        "/r:System.Web.Extensions.dll", "/r:System.Xaml.dll", "/r:System.Drawing.dll",
        "/r:System.Windows.Forms.dll",
        *("/r:" + str(fx / "WPF" / (ref + ".dll"))
          for ref in ("PresentationCore", "PresentationFramework", "WindowsBase")),
        str(src / "Freecall.cs"),
    ], check=True)
    subprocess.run([
        sys.executable, "-m", "PyInstaller", "--noconfirm", "--onedir", "--console",
        "--name", "FreecallHost", "--distpath", str(work / "host"),
        "--workpath", str(work / "build"), "--specpath", str(work / "spec"),
        "--add-data", str(browser_files / "page_picker.js") + ";control_forge/browser",
        "--add-data", str(src / "consult-host.mjs") + ";control_forge/freecall",
        str(tool / "freecall.py"),
    ], check=True)
    if source_files != source_manifest():
        raise RuntimeError("Source changed during build")
    import shutil
    shutil.copytree(work / "host/FreecallHost", package / "runtime", dirs_exist_ok=True)
    if (tool / "docs/freecall-desktop.md").exists():
        copyfile(tool / "docs/freecall-desktop.md", package / "README.md")
    (work / "freecall-info.json").write_text(json.dumps({"sourceFiles": source_files,
        "version": "0.4.0", "sha256": source_digest(package / "Freecall.exe")},
        indent=2), encoding="utf8")
    print(package)
    sys.exit(0)
observer = work / 'Observer.exe'
compile_observer(observer)
subprocess.run([
    sys.executable, '-m', 'PyInstaller', '--noconfirm', '--onefile', '--windowed',
    '--name', args.name, '--distpath', str(output),
    '--workpath', str(work / 'build'), '--specpath', str(work / 'spec'),
    '--icon', str(icon),
    '--add-binary', str(observer) + ';freecall-bin',
    '--add-data', str(tool / 'assets') + ';assets',
    '--add-data', str(browser_files / 'page_picker.js') + ';control_forge/browser',
    '--add-data', str(browser_files / 'cdp_task.js') + ';control_forge/browser',
    '--add-data', str(repository / 'skills') + ';skills',
    '--add-data', str(tool / 'zcode-extension') + ';zcode-extension',
    str(tool / 'app.py'),
], check=True)
if source_files != source_manifest():
    raise RuntimeError('Source changed during build; rebuild before testing or publishing.')
executable = output / (args.name + '.exe')
manifest = {'schemaVersion': 1, 'executable': executable.name,
            'executableSha256': hashlib.sha256(executable.read_bytes()).hexdigest(),
            'targetPlatform': sys.platform, 'buildMachine': platform.machine(),
            'pythonVersion': platform.python_version(),
            'handoffBackend': 'zcode-native-extension-host',
            'sourceFiles': source_files}
(work / 'build-info.json').write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
print('Build source hashes written to ' + str(work / 'build-info.json'))
