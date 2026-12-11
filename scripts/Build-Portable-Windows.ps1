# Developer-only Windows x64 build. The resulting ZIP runs without this script.
[CmdletBinding()]
param(
    [ValidatePattern('^\d+\.\d+(\.\d+)?(-preview)?$')]
    [string]$Version = '0.6.0',
    [string]$ReleaseRoot = 'release',
    [string]$Python = 'python.exe'
)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest

function Invoke-Checked {
    param([string]$Executable, [string[]]$Arguments)
    & $Executable @Arguments
    if ($LASTEXITCODE -ne 0) {
        throw "$Executable exited with code $LASTEXITCODE."
    }
}

$repo = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
Push-Location -LiteralPath $repo
try {
    $build = Join-Path $repo '.build'
    $venv = Join-Path $repo '.build-venv'
    $venvPython = Join-Path $venv 'Scripts\python.exe'
    $lock = Join-Path $repo 'requirements-windows-x64.lock'
    $targetCheck = "import sys,sysconfig; assert sys.version_info[:2] == (3,12) and sysconfig.get_platform() == 'win-amd64', 'Use Windows x64 CPython 3.12.'"
    if (-not (Test-Path -LiteralPath $venvPython)) {
        Invoke-Checked $Python @('-c', $targetCheck)
        Invoke-Checked $Python @('-m', 'venv', $venv)
    }
    Invoke-Checked $venvPython @('-c', $targetCheck)
    Invoke-Checked $venvPython @('-m', 'pip', 'install', '--disable-pip-version-check', '--only-binary=:all:', '-r', $lock)
    Invoke-Checked $venvPython @('-m', 'pip', 'check')
    Invoke-Checked $venvPython @('scripts/package_windows.py', '--check-lock', $lock)
    Invoke-Checked $venvPython @('-c', 'import tkinter, cadquery, OCP, trimesh, numpy, scipy; from vtkmodules.vtkImagingHybrid import vtkSampleFunction')
    # The compiled kernels (Rust, native/): needs a Rust toolchain, https://rustup.rs
    Invoke-Checked $venvPython @('scripts/build_native.py')
    Invoke-Checked $venvPython @('scripts/rust_licenses.py', '--check')
    Invoke-Checked $venvPython @('-m', 'unittest', 'discover', '-s', 'tests', '-v')

    $site = Join-Path $venv 'Lib\site-packages'
    $dist = Join-Path $build 'dist'
    New-Item -ItemType Directory -Force -Path $build, $dist | Out-Null
    # OCP's Windows loader expects the wheel's DLL directories as siblings of OCP.
    # Keep the original filenames and directories, including VTK's native dependencies.
    # Demeshify does not use Numba's alternate TBB scheduler.
    $freezeArgs = @(
        '-m', 'PyInstaller', '--noconfirm', '--noupx', '--onedir', '--windowed',
        '--name', 'Demeshify', '--distpath', $dist,
        '--workpath', (Join-Path $build 'pyinstaller-work'), '--specpath', (Join-Path $build 'spec'),
        '--collect-all', 'OCP', '--hidden-import', 'cadquery', '--hidden-import', 'flatface._native',
        '--copy-metadata', 'cadquery',
        '--copy-metadata', 'cadquery-ocp', '--copy-metadata', 'trimesh', '--copy-metadata', 'numpy',
        '--copy-metadata', 'scipy', '--copy-metadata', 'vtk',
        '--collect-data', 'cadquery', '--collect-data', 'trimesh',
        '--exclude-module', 'numba.np.ufunc.tbbpool',
        '--add-binary', "${site}/cadquery_ocp.libs/*.dll:cadquery_ocp.libs",
        '--add-binary', "${site}/vtk.libs/*.dll:vtk.libs",
        'flatface_app.py'
    )
    Invoke-Checked $venvPython $freezeArgs

    $releaseDir = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($ReleaseRoot)
    $zip = Join-Path $releaseDir ("Demeshify-Windows-x64-v{0}.zip" -f $Version)
    Invoke-Checked $venvPython @(
        'scripts/package_windows.py', (Join-Path $dist 'Demeshify'), $zip
    )
}
finally {
    Pop-Location
}
