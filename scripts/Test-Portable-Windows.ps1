# Tests the extracted Windows bundle without a developer toolchain in the child environment.
[CmdletBinding()]
param(
    [string]$ApplicationPath = '',
    [string]$ArchivePath = '',
    [string]$PlatePath = '',
    [string]$ArtifactsDirectory = '',
    [switch]$SkipManifest,
    [switch]$SkipVolume,
    [switch]$SkipGuiLaunch,
    [switch]$FullGuiWorkflow
)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest

function Get-ExtendedPath([string]$Path) {
    if ($Path.StartsWith('\\')) { return '\\?\UNC\' + $Path.Substring(2) }
    return '\\?\' + $Path
}

function Get-ContentHash([string]$Path) {
    $stream = [IO.File]::OpenRead((Get-ExtendedPath $Path))
    $sha = [Security.Cryptography.SHA256]::Create()
    try { return [BitConverter]::ToString($sha.ComputeHash($stream)).Replace('-', '') }
    finally { $sha.Dispose(); $stream.Dispose() }
}

function Read-Json([string]$Path) {
    return [IO.File]::ReadAllText((Get-ExtendedPath $Path)) | ConvertFrom-Json
}

function Assert-ReleaseManifest([string]$Folder) {
    foreach ($required in @('Demeshify.exe', '_internal', 'README_RELEASE.txt', 'LICENSE.txt',
            'DEPENDENCIES.txt', 'THIRD_PARTY_NOTICES.txt', 'SHA256SUMS.txt')) {
        if (-not (Test-Path -LiteralPath (Join-Path $Folder $required))) {
            throw "Missing release entry $required"
        }
    }
    $prefix = $Folder + [IO.Path]::DirectorySeparatorChar
    $manifest = Join-Path $Folder 'SHA256SUMS.txt'
    $entries = @{}
    foreach ($line in [IO.File]::ReadAllLines($manifest)) {
        if ($line -notmatch '^([0-9a-fA-F]{64})\s+\*?(.+)$') {
            throw "Invalid SHA256SUMS.txt entry: $line"
        }
        $path = [IO.Path]::GetFullPath((Join-Path $Folder $Matches[2]))
        if (-not $path.StartsWith($prefix, [StringComparison]::OrdinalIgnoreCase) -or
                $path -eq $manifest -or $entries.ContainsKey($path)) {
            throw "Unsafe or repeated manifest path: $path"
        }
        $entries.Add($path, $Matches[1])
    }
    $files = @(Get-ChildItem -LiteralPath $Folder -Recurse -Force -File |
        Where-Object FullName -NE $manifest)
    if ($entries.Count -ne $files.Length) {
        throw "Manifest lists $($entries.Count) files, but $($files.Length) were extracted."
    }
    foreach ($file in $files) {
        if (-not $entries.ContainsKey($file.FullName) -or
                (Get-ContentHash $file.FullName) -ne $entries[$file.FullName]) {
            throw "Missing or incorrect SHA-256 entry for $($file.FullName)"
        }
    }
    Write-Host "PASS release manifest ($($entries.Count) files verified)"
}

function New-StlFixture([string]$Path, [array]$Vertices, [array]$Faces) {
    $stl = [Text.StringBuilder]::new()
    [void]$stl.AppendLine('solid frozen-test')
    foreach ($face in $Faces) {
        [void]$stl.AppendLine('facet normal 0 0 0').AppendLine('outer loop')
        foreach ($index in $face) {
            $v = $Vertices[$index]
            [void]$stl.AppendLine([string]::Format([Globalization.CultureInfo]::InvariantCulture,
                'vertex {0:R} {1:R} {2:R}', [double]$v[0], [double]$v[1], [double]$v[2]))
        }
        [void]$stl.AppendLine('endloop').AppendLine('endfacet')
    }
    [void]$stl.AppendLine('endsolid frozen-test')
    [IO.File]::WriteAllText((Get-ExtendedPath $Path), $stl.ToString(), [Text.Encoding]::ASCII)
}

function Start-BundledApp([string[]]$Arguments) {
    # Microsoft C runtime quoting. All flags and generated absolute file paths are quote-free
    # and no argument ends in a backslash.
    if (@($Arguments | Where-Object { $_ -match '[\"\\]$|"' }).Count) {
        throw 'Unsupported smoke-test argument.'
    }
    $processInfo = [Diagnostics.ProcessStartInfo]::new()
    $processInfo.FileName = $exe
    $processInfo.Arguments = ($Arguments | ForEach-Object { '"' + $_ + '"' }) -join ' '
    $processInfo.WorkingDirectory = $scratch
    $processInfo.UseShellExecute = $false
    $processInfo.CreateNoWindow = $true
    foreach ($name in @($processInfo.EnvironmentVariables.Keys)) {
        if ($name -match '^(PYTHON|PIP|CONDA|MAMBA|MICROMAMBA|_PYI|VIRTUAL_ENV|TCL_LIBRARY|TK_LIBRARY)') {
            $processInfo.EnvironmentVariables.Remove($name)
        }
    }
    $processInfo.EnvironmentVariables['PATH'] = "$env:SystemRoot\System32;$env:SystemRoot"
    $processInfo.EnvironmentVariables['APPDATA'] = $profile
    $processInfo.EnvironmentVariables['LOCALAPPDATA'] = $profile
    return [Diagnostics.Process]::Start($processInfo)
}

function Invoke-BundledApp([string]$Label, [string[]]$Arguments, [int]$ExpectedExit = 0,
        [int]$TimeoutSeconds = 120) {
    $timer = [Diagnostics.Stopwatch]::StartNew()
    $process = Start-BundledApp $Arguments
    $peakBytes = 0
    try {
        while (-not $process.WaitForExit(100)) {
            $process.Refresh()
            try { $peakBytes = [Math]::Max($peakBytes, $process.PeakWorkingSet64) }
            catch [InvalidOperationException] { }
            if ($timer.Elapsed.TotalSeconds -gt $TimeoutSeconds) {
                throw "$Label did not finish within $TimeoutSeconds seconds."
            }
        }
        if ($process.ExitCode -ne $ExpectedExit) {
            throw "$Label returned exit $($process.ExitCode) (expected $ExpectedExit)."
        }
    } finally {
        if (-not $process.HasExited) { $process.Kill(); $process.WaitForExit() }
        $process.Dispose()
    }
    $stats = [pscustomobject]@{
        case = $Label
        elapsed_seconds = [Math]::Round($timer.Elapsed.TotalSeconds, 3)
        peak_working_set_mib = [Math]::Round($peakBytes / 1MB, 1)
        exit_code = $ExpectedExit
    }
    Write-Host ('PASS {0} ({1} s, {2} MiB EXE working set)' -f $Label,
        $stats.elapsed_seconds, $stats.peak_working_set_mib)
    return $stats
}

function Assert-Step([string]$Path, [int]$Triangles, [int]$Faces, [int]$FacesWithHoles,
        [double]$Volume) {
    $text = [IO.File]::ReadAllText((Get-ExtendedPath $Path))
    $reportPath = [IO.Path]::ChangeExtension($Path, '.report.json')
    $report = Read-Json $reportPath
    $actualFaces = [regex]::Matches($text, '\bADVANCED_FACE\s*\(').Count
    $holeFaces = [regex]::Matches($text,
        "\bADVANCED_FACE\s*\('[^']*',\s*\(\s*#\d+\s*,\s*#\d+").Count
    if ($text -notmatch '^ISO-10303-21;' -or $text -notmatch 'END-ISO-10303-21;\s*$' -or
            [regex]::Matches($text, '\bMANIFOLD_SOLID_BREP\s*\(').Count -ne 1 -or
            $actualFaces -ne $Faces -or $holeFaces -ne $FacesWithHoles -or
            -not $report.output_valid -or $report.input_triangles -ne $Triangles -or
            $report.output_cad_faces -ne $Faces -or
            [Math]::Abs($report.output_volume_mm3 - $Volume) -gt 0.01) {
        throw "Unexpected single-solid STEP topology or validation report for $Path (faces=$actualFaces, faces with inner loops=$holeFaces)."
    }
    Write-Host "PASS $Triangles STL triangles -> $actualFaces STEP faces, $holeFaces faces with inner loops"
    return $report
}

function Assert-GuiLaunch {
    $app = Start-BundledApp @()
    try {
        $timer = [Diagnostics.Stopwatch]::StartNew()
        while ($timer.Elapsed.TotalSeconds -le 30) {
            $app.Refresh()
            if ($app.HasExited) { throw "GUI exited before opening ($($app.ExitCode))." }
            if ($app.MainWindowTitle -like 'Demeshify*') {
                if (-not $app.Responding) { throw 'The GUI window is unresponsive.' }
                Write-Host "PASS no-argument GUI launch: $($app.MainWindowTitle)"
                return
            }
            Start-Sleep -Milliseconds 100
        }
        throw "No Demeshify GUI window appeared within 30 seconds. Window title: $($app.MainWindowTitle)"
    } finally {
        if (-not $app.HasExited) {
            [void]$app.CloseMainWindow()
            if (-not $app.WaitForExit(5000)) { $app.Kill(); $app.WaitForExit() }
        }
        $app.Dispose()
    }
}

function Test-FrozenGuiWorkflow([string]$Fixture, [string]$ArtifactsDirectory) {
    $work = Join-Path $scratch 'desktop GUI workflow'
    $resultPath = Join-Path $work 'desktop-gui-smoke.json'
    try {
        $stats = Invoke-BundledApp 'frozen Tk controls through run folders, a batch, active cancellation and prototype rebuild' (
            @('--_smoke-gui', $Fixture, $work)) 0 300
        $result = Read-Json $resultPath
        $required = 'workflow_choices,direct_analyze,direct_publication,units_confirmation,rebuild_analyze,rebuild_publication,warm_between_runs,batch_of_three,active_worker_cancel,mesh_3mf'
        if ($result.status -ne 'passed' -or -not $result.frozen -or ($result.cases -join ',') -ne $required) {
            throw 'The exact bundled GUI did not complete all acceptance steps.'
        }
        $step = Join-Path $work $result.step
        $text = [IO.File]::ReadAllText((Get-ExtendedPath $step))
        $sidecar = Read-Json ([IO.Path]::ChangeExtension($step, '.report.json'))
        $cancelled = Read-Json (Join-Path $work $result.cancelled_report)
        $summary = @([IO.File]::ReadAllText((Get-ExtendedPath (Join-Path $work $result.batch_summary))) | ConvertFrom-Csv)
        if ($summary.Count -ne 3 -or @($summary | Where-Object { $_.outcome -eq 'saved' -and $_.faces -eq '7' }).Count -ne 3) {
            throw 'The frozen GUI batch did not save the three parts with 7 faces each.'
        }
        if ((Get-ContentHash $step) -ne $result.step_sha256 -or
                (Get-ContentHash $Fixture) -ne $result.source_sha256 -or
                [regex]::Matches($text, '\bADVANCED_FACE\s*\(').Count -ne 132 -or
                $sidecar.output_cad_faces -ne 132 -or -not $sidecar.output_valid -or
                $cancelled.status -ne 'rejected' -or $cancelled.method -ne 'rebuild' -or $cancelled.accepted_step -or
                $cancelled.publication.status -ne 'not_published') {
            throw 'The published GUI STEP, its report, or the active cancellation did not agree.'
        }
        Write-Host 'PASS the frozen GUI offers Direct planar and Rebuild only, saved a checksummed 132-face STEP in its run folder and kept it on cancellation'
        Write-Host 'PASS the frozen GUI rebuilt a batch of 3 STLs, two at a time on warm workers and warm helpers, into a folder per part with a summary'
        Write-Host 'PASS the frozen GUI kept one warm worker from an analysis to the next build, did the batch on the workers it started when the STLs were chosen, and left no warm process after closing'
        $rebuiltStep = Join-Path $work $result.rebuilt_step
        $rebuiltText = [IO.File]::ReadAllText((Get-ExtendedPath $rebuiltStep))
        $rebuiltSidecar = Read-Json ([IO.Path]::ChangeExtension($rebuiltStep, '.report.json'))
        $rebuiltReport = Read-Json (Join-Path $work $result.rebuild_report)
        if ((Get-ContentHash $rebuiltStep) -ne $result.rebuilt_step_sha256 -or
                [regex]::Matches($rebuiltText, '\bADVANCED_FACE\s*\(').Count -ne 7 -or
                [regex]::Matches($rebuiltText, '\bCYLINDRICAL_SURFACE\s*\(').Count -ne 1 -or
                $rebuiltReport.status -ne 'accepted' -or $rebuiltReport.method -ne 'rebuild' -or
                $rebuiltReport.stages.result.faces -ne 7 -or
                $rebuiltSidecar.publication.status -ne 'published' -or
                $rebuiltSidecar.publication.sha256 -ne $result.rebuilt_step_sha256) {
            throw 'The rebuilt GUI STEP or its publication reports did not agree.'
        }
        Write-Host 'PASS the frozen GUI rebuilt the plate as 6 planes and 1 true cylinder and published it'
        $meshReport = Read-Json (Join-Path $work $result.mesh_3mf_report)
        if ($meshReport.status -ne 'accepted' -or $meshReport.source.format -ne '3mf' -or
                $meshReport.source.units_in_file -ne 'millimeter' -or $meshReport.stages.result.faces -ne 7) {
            throw 'The frozen GUI did not rebuild the 3MF of the plate as 7 faces.'
        }
        Write-Host 'PASS the frozen GUI took a 3MF through Browse STL... and rebuilt it as 6 planes and 1 true cylinder'
        return $stats
    } catch {
        if (Test-Path -LiteralPath $resultPath -PathType Leaf) {
            Write-Host (Get-Content -LiteralPath $resultPath -Raw)
        }
        throw
    } finally {
        if ($ArtifactsDirectory -and (Test-Path -LiteralPath $work -PathType Container)) {
            $output = (New-Item -ItemType Directory -Force -Path $ArtifactsDirectory).FullName
            Copy-Item -LiteralPath $work -Destination $output -Recurse -Force
        }
    }
}

$repo = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
if ($ApplicationPath -and $ArchivePath) { throw 'Choose either -ApplicationPath or -ArchivePath.' }
if (-not $ApplicationPath -and -not $ArchivePath) {
    $name = 'Demeshify-Windows-x64-v0.6.1.zip'
    $ArchivePath = Join-Path $repo "release\$name"
}
if (-not $SkipVolume -and $ArchivePath -like '*Demeshify-Windows-x64-v0.6.1.zip') { $FullGuiWorkflow = $true }
if (-not $PlatePath) { $PlatePath = Join-Path $repo 'examples\example_plate_with_hole.stl' }
$sample = (Resolve-Path -LiteralPath $PlatePath).Path
$tempRoot = [IO.Path]::GetFullPath([IO.Path]::GetTempPath()).TrimEnd('\')
$scratch = Join-Path $tempRoot ('DemeshifyPortableSmoke-' + [Guid]::NewGuid().ToString('N'))
$profile = Join-Path $scratch 'app profile'
[void][IO.Directory]::CreateDirectory($profile)
$extractionRootLength = $null
$extractionMethod = $null
$manifestVerified = $false
try {
    if ($ArchivePath) {
        $archive = (Resolve-Path -LiteralPath $ArchivePath).Path
        if ([IO.Path]::GetFileName($archive) -like 'Demeshify-Windows-x64-v*.zip') {
            # Exercise the Windows ZIP API with an ordinary long destination.
            $padding = 175 - $scratch.Length - 1
            $launchPadding = 140 - $scratch.Length - 1
            if ($launchPadding -lt 1) { throw 'The smoke test needs a shorter temporary base directory.' }
            $extract = Join-Path $scratch ('e' * $padding)
            Add-Type -AssemblyName System.IO.Compression.FileSystem
            [IO.Compression.ZipFile]::ExtractToDirectory($archive, $extract)
            $extractionMethod = '.NET ZipFile.ExtractToDirectory'
            $extractionRootLength = $extract.Length
            Write-Host "PASS $extractionMethod to a $extractionRootLength-character destination"
            if (-not $SkipManifest) {
                Assert-ReleaseManifest $extract
                $manifestVerified = $true
            }
            # The CAD DLL loader has its own path constraints. Test execution
            # from a shallower installation after verifying the deep extract.
            $launch = Join-Path $scratch ('r' * $launchPadding)
            $from = (Get-Item -LiteralPath $extract).FullName
            $to = [IO.Path]::GetFullPath($launch)
            $prefix = $scratch + [IO.Path]::DirectorySeparatorChar
            if (-not $from.StartsWith($prefix, [StringComparison]::OrdinalIgnoreCase) -or
                    -not $to.StartsWith($prefix, [StringComparison]::OrdinalIgnoreCase)) {
                throw 'Unexpected relocation path for the extracted test application.'
            }
            [IO.Directory]::Move($from, $to)
            $extract = $to
        } else {
            $extract = Join-Path $scratch 'extracted app'
            [void][IO.Directory]::CreateDirectory($extract)
            & "$env:SystemRoot\System32\tar.exe" -xf $archive -C $extract
            if ($LASTEXITCODE -ne 0) { throw "Could not extract $archive." }
            $extractionMethod = 'Windows tar'
            $extractionRootLength = $extract.Length
            Write-Host "PASS $extractionMethod to a $extractionRootLength-character destination"
        }
        $ApplicationPath = Join-Path $extract 'Demeshify.exe'
        if (-not (Test-Path -LiteralPath $ApplicationPath -PathType Leaf)) {
            $ApplicationPath = Join-Path $extract 'Demeshify\Demeshify.exe'
        }
    }
    $exe = (Resolve-Path -LiteralPath $ApplicationPath).Path
    if (-not $SkipManifest -and -not $manifestVerified) {
        Assert-ReleaseManifest ([IO.Path]::GetDirectoryName($exe))
    }

    # Unicode and a genuinely long path, independent of the host's long-path policy defaults.
    $unicode = [string][char]0x6A5F + [char]0x68B0 + [char]0x00E9
    $fixtureFolder = Join-Path $scratch ("$unicode " + ('a' * 100))
    $fixtureFolder = Join-Path $fixtureFolder ("nested test " + ('b' * 100))
    [void][IO.Directory]::CreateDirectory((Get-ExtendedPath $fixtureFolder))
    $plate = Join-Path $fixtureFolder "$unicode source plate with circular hole.stl"
    $plateStep = Join-Path $fixtureFolder "$unicode converted plate with circular hole.step"
    if ($plate.Length -lt 260 -or $plateStep.Length -lt 260) { throw 'Long path fixture is too short.' }
    [IO.File]::Copy((Get-ExtendedPath $sample), (Get-ExtendedPath $plate))
    $plateHash = Get-ContentHash $plate
    $analysis = Join-Path $scratch 'analysis.json'

    $box = Join-Path $scratch 'box.stl'
    $boxStep = Join-Path $scratch 'box.step'
    New-StlFixture $box @(
        @(0,0,0), @(4,0,0), @(4,3,0), @(0,3,0),
        @(0,0,2), @(4,0,2), @(4,3,2), @(0,3,2)
    ) @(
        @(0,2,1), @(0,3,2), @(4,5,6), @(4,6,7),
        @(0,1,5), @(0,5,4), @(1,2,6), @(1,6,5),
        @(2,3,7), @(2,7,6), @(3,0,4), @(3,4,7)
    )
    $boxHash = Get-ContentHash $box
    $sphere = Join-Path $scratch 'sphere.stl'
    $phi = (1 + [Math]::Sqrt(5)) / 2
    $negativePhi = -$phi
    New-StlFixture $sphere @(
        @(-1,$phi,0), @(1,$phi,0), @(-1,$negativePhi,0), @(1,$negativePhi,0),
        @(0,-1,$phi), @(0,1,$phi), @(0,-1,$negativePhi), @(0,1,$negativePhi),
        @($phi,0,-1), @($phi,0,1), @($negativePhi,0,-1), @($negativePhi,0,1)
    ) @(
        @(0,11,5), @(0,5,1), @(0,1,7), @(0,7,10), @(0,10,11),
        @(1,5,9), @(5,11,4), @(11,10,2), @(10,7,6), @(7,1,8),
        @(3,9,4), @(3,4,2), @(3,2,6), @(3,6,8), @(3,8,9),
        @(4,9,5), @(2,4,11), @(6,2,10), @(8,6,7), @(9,8,1)
    )

    $strict = @('--units', 'mm', '--angle', '0.01', '--distance', '0.00002')
    $results = @()
    $runtimeJson = Join-Path $scratch 'runtime.json'
    $results += Invoke-BundledApp 'bundled Python, Tcl/Tk and CAD runtime' @('--verify-runtime', $runtimeJson)
    $runtime = Read-Json $runtimeJson
    foreach ($dependency in @('python', 'tcl', 'tk', 'cadquery', 'ocp', 'trimesh', 'numpy', 'scipy')) {
        if (-not $runtime.$dependency) { throw "Runtime verification did not report $dependency." }
    }
    if ([Math]::Abs($runtime.box_volume_mm3 - 24) -gt 0.0001) {
        throw 'The bundled CAD runtime produced an unexpected box volume.'
    }
    $results += Invoke-BundledApp 'strict plate analysis with spaces, Unicode and a long path' (
        @($plate, '--analyze', '--report-json', $analysis) + $strict)
    $preflight = Read-Json $analysis
    if ($preflight.input_triangles -ne 520 -or $preflight.output_cad_faces -ne 132 -or
            [IO.File]::Exists((Get-ExtendedPath ([IO.Path]::ChangeExtension($plate, '.step'))))) {
        throw 'Preflight returned an unexpected face prediction or wrote a STEP.'
    }
    $results += Invoke-BundledApp 'strict box export' (@($box, $boxStep) + $strict)
    $boxReport = Assert-Step $boxStep 12 6 0 24
    $results += Invoke-BundledApp 'strict plate export with spaces, Unicode and a long path' (
        @($plate, $plateStep) + $strict)
    $plateReport = Assert-Step $plateStep 520 132 2 14364.0911100443

    # Exercise the frozen GUI's separate job entry point without desktop automation.
    foreach ($analyze in @($true, $false)) {
        $operation = if ($analyze) { 'analysis' } else { 'export' }
        $workerDir = Join-Path $scratch "GUI worker $operation"
        [void][IO.Directory]::CreateDirectory($workerDir)
        $workerRequest = Join-Path $workerDir 'job.json'
        $request = @{
            source = $plate; analyze = $analyze
            options = @{
                angle_deg = 0.01; plane_tolerance_mm = 0.00002
                max_faces = 4000; max_triangles = 300000; units_to_mm = 1.0
            }
        } | ConvertTo-Json -Depth 4
        [IO.File]::WriteAllText($workerRequest, $request, [Text.UTF8Encoding]::new($false))
        $results += Invoke-BundledApp "GUI worker $operation" @('--_worker', $workerRequest)
        $workerResult = (Read-Json (Join-Path $workerDir 'result.json')).report
        $workerStep = Join-Path $workerDir 'result.step'
        if ($workerResult.input_triangles -ne 520 -or $workerResult.output_cad_faces -ne 132 -or
                [IO.File]::Exists($workerStep) -eq $analyze) {
            throw "Unexpected result from GUI worker $operation."
        }
        if (-not $analyze) { $null = Assert-Step $workerStep 520 132 2 14364.0911100443 }
    }

    $rejectedOutput = Join-Path $scratch 'rejected.step'
    $rejectedReport = Join-Path $scratch 'sphere-error.json'
    $results += Invoke-BundledApp 'sphere rejection' (
        @($sphere, $rejectedOutput, '--report-json', $rejectedReport) + $strict) 2
    if ((Read-Json $rejectedReport).error -notmatch 'planar region|triangulated STEP') {
        throw 'The sphere did not report the expected explanation.'
    }
    $rejectedReport = Join-Path $scratch 'cap-error.json'
    $results += Invoke-BundledApp 'complexity cap rejection' (
        @($plate, $rejectedOutput, '--report-json', $rejectedReport, '--max-faces', '20') + $strict) 2
    if ((Read-Json $rejectedReport).error -notmatch 'complexity.*132 faces.*limit of 20') {
        throw 'The complexity cap did not report the expected face counts.'
    }
    $rejectedReport = Join-Path $scratch 'tolerance-error.json'
    $results += Invoke-BundledApp 'invalid tolerance rejection' @($box, $rejectedOutput,
        '--distance', '-1', '--report-json', $rejectedReport) 2
    if ((Read-Json $rejectedReport).error -notmatch 'tolerance') {
        throw 'Invalid tolerance did not report the expected explanation.'
    }
    $results += Invoke-BundledApp 'invalid units rejection' @($box, $rejectedOutput, '--units', 'unknown') 2
    if ((Test-Path -LiteralPath $rejectedOutput) -or
            (Test-Path -LiteralPath ([IO.Path]::ChangeExtension($rejectedOutput, '.report.json'))) -or
            (Get-ContentHash $plate) -ne $plateHash -or (Get-ContentHash $box) -ne $boxHash) {
        throw 'A rejected case wrote output, or an input STL was modified.'
    }
    Write-Host 'PASS source hashes preserved and rejected jobs left no STEP or STEP report'

    # Prototype rebuild through the packaged command line and its watched worker.
    $rebuildDir = Join-Path $scratch 'rebuild run'
    $rebuildStep = Join-Path $scratch 'rebuilt plate.step'
    $results += Invoke-BundledApp 'prototype rebuild of the plate with spaces, Unicode and a long path' (
        @('--rebuild', $plate, '--units', 'mm', '--output-dir', $rebuildDir, '--step-output', $rebuildStep)) 0 300
    $rebuild = Read-Json (Join-Path $rebuildDir 'report.json')
    $rebuildText = [IO.File]::ReadAllText((Get-ExtendedPath $rebuildStep))
    $scriptPath = Join-Path $rebuildDir $rebuild.artifacts.'fusion-script'.path
    if ($rebuild.status -ne 'accepted' -or $rebuild.stages.result.route -ne 'sections' -or
            $rebuild.stages.result.faces -ne 7 -or $rebuild.stages.result.face_kinds.plane -ne 6 -or
            $rebuild.stages.result.face_kinds.cylinder -ne 1 -or
            $rebuild.stages.result.max_deviation_mm -gt 0.01 -or
            $rebuild.stages.result.direct_planar_faces -ne 132 -or
            $rebuild.stages.result.surface_area.surfaces_balanced -ne 7 -or
            $rebuild.stages.result.volume_overlay.coinciding_percent -lt 99.9 -or
            $rebuild.publication.status -ne 'published' -or
            (Get-ContentHash $rebuildStep) -ne $rebuild.artifacts.result.sha256 -or
            [regex]::Matches($rebuildText, '\bADVANCED_FACE\s*\(').Count -ne 7 -or
            [regex]::Matches($rebuildText, '\bCYLINDRICAL_SURFACE\s*\(').Count -ne 1 -or
            -not (Test-Path -LiteralPath (Join-Path $rebuildDir 'sections.dxf') -PathType Leaf) -or
            -not (Test-Path -LiteralPath $scriptPath -PathType Leaf) -or
            -not (Test-Path -LiteralPath (Join-Path $rebuildDir 'validation.txt') -PathType Leaf)) {
        throw 'The packaged rebuild did not produce the expected seven-face STEP, DXF, script and report.'
    }
    Write-Host 'PASS 520 STL triangles -> 7 rebuilt faces (6 planes, 1 cylinder), section DXF and Fusion script'
    Write-Host 'PASS the area of all 7 rebuilt surfaces balances and the overlay of both bodies coincides'
    if ($ArchivePath -and [IO.Path]::GetFileName($ArchivePath) -match '^Demeshify-Windows-x64-v(.+)\.zip$') {
        if ($rebuild.software.flatface_rebuild -ne $Matches[1]) {
            throw "The packaged engine reports version $($rebuild.software.flatface_rebuild), not $($Matches[1])."
        }
        Write-Host "PASS the packaged engine reports version $($Matches[1])"
    }

    # A part the constructed body cannot fully match keeps the STL surface in that place.
    $bossSource = Join-Path ([IO.Path]::GetDirectoryName($exe)) 'examples\example_twisted_boss.stl'
    if (-not (Test-Path -LiteralPath $bossSource -PathType Leaf)) {
        if ($ArchivePath) { throw 'The archive does not contain examples\example_twisted_boss.stl.' }
        $bossSource = Join-Path $repo 'examples\example_twisted_boss.stl'
    }
    $bossHash = Get-ContentHash $bossSource
    $bossDir = Join-Path $scratch 'rebuild boss'
    $bossStep = Join-Path $scratch 'rebuilt twisted boss.step'
    $results += Invoke-BundledApp 'prototype rebuild of the twisted boss on the STL surface' (
        @('--rebuild', $bossSource, '--units', 'mm', '--output-dir', $bossDir, '--step-output', $bossStep)) 0 300
    $boss = Read-Json (Join-Path $bossDir 'report.json')
    $bossText = [IO.File]::ReadAllText((Get-ExtendedPath $bossStep))
    if ($boss.status -ne 'accepted' -or
            $boss.stages.result.route -ne 'on the STL surface' -or
            $boss.stages.on_mesh.cylinder_faces -ne 4 -or
            $boss.stages.on_mesh.triangle_faces -le 0 -or
            $boss.stages.splice.places -ne 1 -or
            $boss.stages.result.face_kinds.cylinder -ne 4 -or
            $boss.stages.result.faces -ge $boss.stages.result.direct_planar_faces -or
            $boss.stages.result.max_deviation_mm -gt 0.1 -or
            $boss.stages.result.volume_overlay.coinciding_percent -lt 99.9 -or
            $boss.publication.status -ne 'published' -or
            (Get-ContentHash $bossStep) -ne $boss.artifacts.result.sha256 -or
            [regex]::Matches($bossText, '\bADVANCED_FACE\s*\(').Count -ne $boss.stages.result.faces -or
            [regex]::Matches($bossText, '\bCYLINDRICAL_SURFACE\s*\(').Count -ne 4 -or
            (Get-ContentHash $bossSource) -ne $bossHash) {
        throw 'The packaged rebuild did not build the twisted boss on the STL surface as expected.'
    }
    Write-Host ("PASS twisted boss -> $($boss.stages.result.faces) faces on the STL surface, 4 true cylinders, " +
        "$($boss.stages.on_mesh.triangle_faces) triangles kept as facets (Direct planar: $($boss.stages.result.direct_planar_faces))")
    # Fillets and the tori they run into come back as true faces on the STL surface.
    $pocketSource = Join-Path ([IO.Path]::GetDirectoryName($exe)) 'examples\example_filleted_pocket.stl'
    if (-not (Test-Path -LiteralPath $pocketSource -PathType Leaf)) {
        if ($ArchivePath) { throw 'The archive does not contain examples\example_filleted_pocket.stl.' }
        $pocketSource = Join-Path $repo 'examples\example_filleted_pocket.stl'
    }
    $pocketHash = Get-ContentHash $pocketSource
    $pocketDir = Join-Path $scratch 'rebuild pocket'
    $pocketStep = Join-Path $scratch 'rebuilt filleted pocket.step'
    $results += Invoke-BundledApp 'prototype rebuild of the filleted pocket with true fillets and tori' (
        @('--rebuild', $pocketSource, '--units', 'mm', '--output-dir', $pocketDir, '--step-output', $pocketStep)) 0 300
    $pocket = Read-Json (Join-Path $pocketDir 'report.json')
    $pocketText = [IO.File]::ReadAllText((Get-ExtendedPath $pocketStep))
    if ($pocket.status -ne 'accepted' -or
            $pocket.stages.result.route -ne 'on the STL surface' -or
            $pocket.stages.result.faces -ne 23 -or
            $pocket.stages.result.face_kinds.plane -ne 11 -or
            $pocket.stages.result.face_kinds.cylinder -ne 8 -or
            $pocket.stages.result.face_kinds.torus -ne 4 -or
            $pocket.stages.on_mesh.torus_faces -ne 4 -or
            $pocket.stages.on_mesh.triangle_faces -ne 0 -or
            $pocket.stages.result.max_deviation_mm -gt 0.05 -or
            $pocket.stages.result.surface_area.surfaces_balanced -ne 23 -or
            $pocket.stages.result.volume_overlay.coinciding_percent -lt 99.9 -or
            $pocket.publication.status -ne 'published' -or
            (Get-ContentHash $pocketStep) -ne $pocket.artifacts.result.sha256 -or
            [regex]::Matches($pocketText, '\bADVANCED_FACE\s*\(').Count -ne 23 -or
            [regex]::Matches($pocketText, '\bTOROIDAL_SURFACE\s*\(').Count -ne 4 -or
            (Get-ContentHash $pocketSource) -ne $pocketHash) {
        throw 'The packaged rebuild did not bring the filleted pocket back as 23 true faces.'
    }
    Write-Host ("PASS filleted pocket -> 23 faces: 11 planes, 8 true cylinders, 4 true tori, no facets left " +
        "(Direct planar: $($pocket.stages.result.direct_planar_faces))")
    # Fillets that meet in mitres and a hole drilled at a slant: cylinders that end in ellipses.
    $mitredSource = Join-Path ([IO.Path]::GetDirectoryName($exe)) 'examples\example_mitred_block.stl'
    if (-not (Test-Path -LiteralPath $mitredSource -PathType Leaf)) {
        if ($ArchivePath) { throw 'The archive does not contain examples\example_mitred_block.stl.' }
        $mitredSource = Join-Path $repo 'examples\example_mitred_block.stl'
    }
    $mitredHash = Get-ContentHash $mitredSource
    $mitredDir = Join-Path $scratch 'rebuild mitred'
    $mitredStep = Join-Path $scratch 'rebuilt mitred block.step'
    $results += Invoke-BundledApp 'prototype rebuild of the mitred block with ellipses as true edges' (
        @('--rebuild', $mitredSource, '--units', 'mm', '--output-dir', $mitredDir, '--step-output', $mitredStep)) 0 300
    $mitred = Read-Json (Join-Path $mitredDir 'report.json')
    $mitredText = [IO.File]::ReadAllText((Get-ExtendedPath $mitredStep))
    if ($mitred.status -ne 'accepted' -or
            $mitred.stages.result.route -ne 'on the STL surface' -or
            $mitred.stages.result.faces -ne 11 -or
            $mitred.stages.result.face_kinds.plane -ne 6 -or
            $mitred.stages.result.face_kinds.cylinder -ne 5 -or
            $mitred.stages.on_mesh.elliptical_edges -ne 6 -or
            $mitred.stages.on_mesh.triangle_faces -ne 0 -or
            $mitred.stages.result.max_deviation_mm -gt 0.05 -or
            $mitred.stages.result.surface_area.surfaces_balanced -ne 11 -or
            $mitred.stages.result.volume_overlay.coinciding_percent -lt 99.9 -or
            $mitred.publication.status -ne 'published' -or
            (Get-ContentHash $mitredStep) -ne $mitred.artifacts.result.sha256 -or
            [regex]::Matches($mitredText, '\bADVANCED_FACE\s*\(').Count -ne 11 -or
            [regex]::Matches($mitredText, '\bELLIPSE\s*\(').Count -lt 6 -or
            (Get-ContentHash $mitredSource) -ne $mitredHash) {
        throw 'The packaged rebuild did not bring the mitred block back as 11 true faces.'
    }
    Write-Host ("PASS mitred block -> 11 faces: 6 planes, 5 true cylinders, 6 edges that are ellipses, no facets left " +
        "(Direct planar: $($mitred.stages.result.direct_planar_faces))")
    # Fillets that run on into a free-form bend: true cylinders that end where the STL's facets go on.
    $bendSource = Join-Path ([IO.Path]::GetDirectoryName($exe)) 'examples\example_s_bend_plate.stl'
    if (-not (Test-Path -LiteralPath $bendSource -PathType Leaf)) {
        if ($ArchivePath) { throw 'The archive does not contain examples\example_s_bend_plate.stl.' }
        $bendSource = Join-Path $repo 'examples\example_s_bend_plate.stl'
    }
    $bendHash = Get-ContentHash $bendSource
    $bendDir = Join-Path $scratch 'rebuild bend'
    $bendStep = Join-Path $scratch 'rebuilt s-bend plate.step'
    $results += Invoke-BundledApp 'prototype rebuild of the plate with a free-form bend, its fillets ending on facets' (
        @('--rebuild', $bendSource, '--units', 'mm', '--output-dir', $bendDir, '--step-output', $bendStep)) 0 300
    $bend = Read-Json (Join-Path $bendDir 'report.json')
    if ($bend.status -ne 'accepted' -or
            $bend.stages.result.route -ne 'on the STL surface' -or
            $bend.stages.result.faces -ne 181 -or
            $bend.stages.result.face_kinds.plane -ne 176 -or
            $bend.stages.result.face_kinds.cylinder -ne 5 -or
            $bend.stages.on_mesh.ends_on_facets -ne 2 -or
            $bend.stages.on_mesh.triangle_faces -ne 153 -or
            $bend.stages.on_mesh.tier -ne 'flat faces, cylinders, cones and blends' -or
            $bend.stages.result.max_deviation_mm -gt 0.05 -or
            $bend.stages.result.faces_not_measured -ne 0 -or
            $bend.publication.status -ne 'published' -or
            (Get-ContentHash $bendStep) -ne $bend.artifacts.result.sha256 -or
            (Get-ContentHash $bendSource) -ne $bendHash) {
        throw 'The packaged rebuild did not draw the fillets of the plate with a free-form bend as true cylinders.'
    }
    Write-Host ("PASS plate with a free-form bend -> 181 faces: 5 true cylinders, 2 thin faces where two of them end on the facets " +
        "of the bend (Direct planar: $($bend.stages.result.direct_planar_faces))")
    # A set-screw hole through both walls of a bored boss: cylinders that share the curves in which they cross.
    $screwSource = Join-Path ([IO.Path]::GetDirectoryName($exe)) 'examples\example_set_screw_boss.stl'
    if (-not (Test-Path -LiteralPath $screwSource -PathType Leaf)) {
        if ($ArchivePath) { throw 'The archive does not contain examples\example_set_screw_boss.stl.' }
        $screwSource = Join-Path $repo 'examples\example_set_screw_boss.stl'
    }
    $screwHash = Get-ContentHash $screwSource
    $screwDir = Join-Path $scratch 'rebuild set screw'
    $screwStep = Join-Path $scratch 'rebuilt set-screw boss.step'
    $results += Invoke-BundledApp 'prototype rebuild of the boss with a set-screw hole, its cylinders crossing' (
        @('--rebuild', $screwSource, '--units', 'mm', '--output-dir', $screwDir, '--step-output', $screwStep)) 0 300
    $screw = Read-Json (Join-Path $screwDir 'report.json')
    if ($screw.status -ne 'accepted' -or
            $screw.stages.result.route -ne 'on the STL surface' -or
            $screw.stages.result.faces -ne 12 -or
            $screw.stages.result.face_kinds.plane -ne 7 -or
            $screw.stages.result.face_kinds.cylinder -ne 4 -or
            $screw.stages.result.face_kinds.torus -ne 1 -or
            $screw.stages.on_mesh.crossing_edges -ne 4 -or
            $screw.stages.on_mesh.triangle_faces -ne 0 -or
            $screw.stages.on_mesh.tier -ne 'flat faces, cylinders, cones and blends' -or
            $screw.stages.result.max_deviation_mm -gt 0.05 -or
            $screw.stages.result.faces_not_measured -ne 0 -or
            $screw.publication.status -ne 'published' -or
            (Get-ContentHash $screwStep) -ne $screw.artifacts.result.sha256 -or
            (Get-ContentHash $screwSource) -ne $screwHash) {
        throw 'The packaged rebuild did not draw the curves in which the cylinders of the set-screw boss cross.'
    }
    Write-Host ("PASS boss with a set-screw hole -> 12 faces: 7 planes, 4 true cylinders, 1 true torus, 4 edges where two cylinders " +
        "cross, no facets left (Direct planar: $($screw.stages.result.direct_planar_faces))")
    # A rounded channel that runs out through a free-form end: the channel and its rounded edges are drawn whole, up to the
    # STL's own straight edges where they meet that end, and each of those edges states its gap.
    $channelSource = Join-Path ([IO.Path]::GetDirectoryName($exe)) 'examples\example_channel_with_free_form_end.stl'
    if (-not (Test-Path -LiteralPath $channelSource -PathType Leaf)) {
        if ($ArchivePath) { throw 'The archive does not contain examples\example_channel_with_free_form_end.stl.' }
        $channelSource = Join-Path $repo 'examples\example_channel_with_free_form_end.stl'
    }
    $channelHash = Get-ContentHash $channelSource
    $channelDir = Join-Path $scratch 'rebuild channel'
    $channelStep = Join-Path $scratch 'rebuilt channel with free-form end.step'
    $results += Invoke-BundledApp 'prototype rebuild of the channel with a free-form end, drawn whole' (
        @('--rebuild', $channelSource, '--units', 'mm', '--output-dir', $channelDir, '--step-output', $channelStep)) 0 300
    $channel = Read-Json (Join-Path $channelDir 'report.json')
    if ($channel.status -ne 'accepted' -or
            $channel.stages.result.route -ne 'on the STL surface' -or
            $channel.stages.result.faces -ne 129 -or
            $channel.stages.result.face_kinds.plane -ne 124 -or
            $channel.stages.result.face_kinds.cylinder -ne 5 -or
            $channel.stages.on_mesh.drawn_whole_on_straight_edges -ne 5 -or
            $channel.stages.on_mesh.edges_stating_a_gap -lt 1 -or
            $channel.stages.on_mesh.largest_stated_gap_mm -gt 0.02 -or
            $channel.stages.on_mesh.triangle_faces -ne 112 -or
            $channel.stages.on_mesh.tier -ne 'flat faces, cylinders, cones and blends' -or
            $channel.stages.result.max_deviation_mm -gt 0.05 -or
            $channel.stages.result.faces_not_measured -ne 0 -or
            $channel.publication.status -ne 'published' -or
            (Get-ContentHash $channelStep) -ne $channel.artifacts.result.sha256 -or
            (Get-ContentHash $channelSource) -ne $channelHash) {
        throw 'The packaged rebuild did not draw the channel with a free-form end whole.'
    }
    Write-Host ("PASS channel with a free-form end -> 129 faces: 5 true cylinders drawn whole, " +
        "$($channel.stages.on_mesh.edges_stating_a_gap) edges stating a gap of at most " +
        "$([math]::Round($channel.stages.on_mesh.largest_stated_gap_mm, 4)) mm (Direct planar: $($channel.stages.result.direct_planar_faces))")
    $openBox = Join-Path $scratch 'open box.stl'
    New-StlFixture $openBox @(
        @(0,0,0), @(4,0,0), @(4,3,0), @(0,3,0),
        @(0,0,2), @(4,0,2), @(4,3,2), @(0,3,2)
    ) @(
        @(0,2,1), @(0,3,2), @(4,5,6), @(4,6,7),
        @(0,1,5), @(0,5,4), @(1,2,6), @(1,6,5),
        @(2,3,7), @(2,7,6), @(3,0,4)
    )
    $refusedDir = Join-Path $scratch 'rebuild refused'
    $results += Invoke-BundledApp 'prototype rebuild refusal of an open mesh' (
        @('--rebuild', $openBox, '--units', 'mm', '--output-dir', $refusedDir)) 2 300
    $refused = Read-Json (Join-Path $refusedDir 'report.json')
    if ($refused.status -ne 'rejected' -or $refused.error -notmatch 'not one closed' -or
            @(Get-ChildItem -LiteralPath $refusedDir -Filter '*.step').Count -ne 0 -or
            (Get-ContentHash $plate) -ne $plateHash) {
        throw 'The packaged rebuild did not refuse an open mesh cleanly.'
    }
    Write-Host 'PASS the packaged rebuild refused an open mesh and wrote no STEP'
    if (-not $SkipVolume) {
        . (Join-Path $PSScriptRoot 'Smoke-Volume.ps1')
        $results += @(Test-VolumeWorkers $plate $box $ArtifactsDirectory)
    }
    if (-not $SkipGuiLaunch) { Assert-GuiLaunch }
    if ($FullGuiWorkflow) { $results += Test-FrozenGuiWorkflow $plate $ArtifactsDirectory }

    if ($ArtifactsDirectory) {
        $artifacts = (New-Item -ItemType Directory -Force -Path $ArtifactsDirectory).FullName
        foreach ($item in @(
            @($analysis, 'plate-analysis.json'),
            @($runtimeJson, 'runtime.json'),
            @($plateStep, 'plate.step'),
            @([IO.Path]::ChangeExtension($plateStep, '.report.json'), 'plate.report.json'),
            @($boxStep, 'box.step'),
            @([IO.Path]::ChangeExtension($boxStep, '.report.json'), 'box.report.json'),
            @($rebuildStep, 'rebuilt-plate.step'),
            @((Join-Path $rebuildDir 'report.json'), 'rebuilt-plate.report.json'),
            @((Join-Path $rebuildDir 'validation.txt'), 'rebuilt-plate.validation.txt'),
            @((Join-Path $rebuildDir 'sections.dxf'), 'rebuilt-plate.sections.dxf'),
            @($scriptPath, 'rebuilt-plate.fusion-script.py'),
            @($bossStep, 'rebuilt-twisted-boss.step'),
            @((Join-Path $bossDir 'report.json'), 'rebuilt-twisted-boss.report.json'),
            @((Join-Path $bossDir 'validation.txt'), 'rebuilt-twisted-boss.validation.txt'),
            @($pocketStep, 'rebuilt-filleted-pocket.step'),
            @((Join-Path $pocketDir 'report.json'), 'rebuilt-filleted-pocket.report.json'),
            @((Join-Path $pocketDir 'validation.txt'), 'rebuilt-filleted-pocket.validation.txt'),
            @($mitredStep, 'rebuilt-mitred-block.step'),
            @((Join-Path $mitredDir 'report.json'), 'rebuilt-mitred-block.report.json'),
            @((Join-Path $mitredDir 'validation.txt'), 'rebuilt-mitred-block.validation.txt'),
            @($bendStep, 'rebuilt-s-bend-plate.step'),
            @((Join-Path $bendDir 'report.json'), 'rebuilt-s-bend-plate.report.json'),
            @((Join-Path $bendDir 'validation.txt'), 'rebuilt-s-bend-plate.validation.txt'),
            @($screwStep, 'rebuilt-set-screw-boss.step'),
            @((Join-Path $screwDir 'report.json'), 'rebuilt-set-screw-boss.report.json'),
            @((Join-Path $screwDir 'validation.txt'), 'rebuilt-set-screw-boss.validation.txt'),
            @($channelStep, 'rebuilt-channel-with-free-form-end.step'),
            @((Join-Path $channelDir 'report.json'), 'rebuilt-channel-with-free-form-end.report.json'),
            @((Join-Path $channelDir 'validation.txt'), 'rebuilt-channel-with-free-form-end.validation.txt'),
            @((Join-Path $refusedDir 'report.json'), 'rebuild-refused.report.json')
        )) {
            [IO.File]::Copy((Get-ExtendedPath $item[0]), (Join-Path $artifacts $item[1]), $true)
        }
        [ordered]@{
            app = $exe
            extraction_method = $extractionMethod
            extraction_root_characters = $extractionRootLength
            launch_root_characters = ([IO.Path]::GetDirectoryName($exe)).Length
            long_path_characters = $plate.Length
            plate = $plateReport
            box = $boxReport
            cases = $results
            rebuild = $rebuild.stages.result
            rebuild_fallback = $boss.stages.result
            rebuild_blends = $pocket.stages.result
            rebuild_ellipses = $mitred.stages.result
            rebuild_ends = $bend.stages.result
            rebuild_crossings = $screw.stages.result
            rebuild_whole = $channel.stages.result
            volume_worker = -not $SkipVolume.IsPresent
            gui_launch = -not $SkipGuiLaunch.IsPresent
            full_gui_workflow = [bool]$FullGuiWorkflow
        } | ConvertTo-Json -Depth 8 |
            Set-Content -LiteralPath (Join-Path $artifacts 'smoke-results.json') -Encoding UTF8
    }
} finally {
    if (-not $scratch.StartsWith($tempRoot + '\DemeshifyPortableSmoke-', [StringComparison]::OrdinalIgnoreCase)) {
        throw "Unexpected smoke-test scratch path: $scratch"
    }
    [IO.Directory]::Delete((Get-ExtendedPath $scratch), $true)
}
