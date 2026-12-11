# Called from Test-Portable-Windows.ps1 against a frozen worker.
function New-CellStlFixture([string]$Path, [array]$X, [array]$Y, [array]$Z, [string[]]$EmptyCells) {
    $vertices = [Collections.Generic.List[object]]::new()
    $faces = [Collections.Generic.List[object]]::new()
    $sides = @(
        @{ delta = @(0,0,-1); facets = @(@(0,2,1), @(0,3,2)) },
        @{ delta = @(0,0,1);  facets = @(@(4,5,6), @(4,6,7)) },
        @{ delta = @(0,-1,0); facets = @(@(0,1,5), @(0,5,4)) },
        @{ delta = @(1,0,0);  facets = @(@(1,2,6), @(1,6,5)) },
        @{ delta = @(0,1,0);  facets = @(@(2,3,7), @(2,7,6)) },
        @{ delta = @(-1,0,0); facets = @(@(3,0,4), @(3,4,7)) }
    )
    for ($i = 0; $i -lt $X.Count - 1; $i++) {
        for ($j = 0; $j -lt $Y.Count - 1; $j++) {
            for ($k = 0; $k -lt $Z.Count - 1; $k++) {
                if ($EmptyCells -contains "$i,$j,$k") { continue }
                $first = $vertices.Count
                foreach ($corner in @(@(0,0,0), @(1,0,0), @(1,1,0), @(0,1,0),
                        @(0,0,1), @(1,0,1), @(1,1,1), @(0,1,1))) {
                    $vertices.Add(@($X[$i + $corner[0]], $Y[$j + $corner[1]], $Z[$k + $corner[2]]))
                }
                foreach ($side in $sides) {
                    $n = @(($i + $side.delta[0]), ($j + $side.delta[1]), ($k + $side.delta[2]))
                    $outside = $n[0] -lt 0 -or $n[0] -ge $X.Count - 1 -or
                        $n[1] -lt 0 -or $n[1] -ge $Y.Count - 1 -or $n[2] -lt 0 -or $n[2] -ge $Z.Count - 1
                    if ($outside -or $EmptyCells -contains ($n -join ',')) {
                        foreach ($facet in $side.facets) {
                            $faces.Add(@(($first + $facet[0]), ($first + $facet[1]), ($first + $facet[2])))
                        }
                    }
                }
            }
        }
    }
    New-StlFixture $Path ($vertices.ToArray()) ($faces.ToArray())
}

function New-VolumeRequest([string]$Directory, [string]$Source, [bool]$Analyze, [hashtable]$Overrides,
        [string]$DiagnosticsDirectory) {
    [void][IO.Directory]::CreateDirectory($Directory)
    $settings = @{
        method = 'exact'; surface = 'none'; units = 'mm'
        margin_mm = 3.0; pitch_mm = $null
        max_faces = 4000; max_triangles = 4000
        max_grid_points = 2000000; memory_mib = 1536; timeout_seconds = 120
        angle_deg = $null; distance_mm = $null; probe = @()
    }
    foreach ($key in $Overrides.Keys) { $settings[$key] = $Overrides[$key] }
    $request = @{ source = $Source; analyze = $Analyze; volume = $settings }
    if ($DiagnosticsDirectory) {
        [void][IO.Directory]::CreateDirectory($DiagnosticsDirectory)
        $request.volume_directory = $DiagnosticsDirectory
    }
    $path = Join-Path $Directory 'job.json'
    [IO.File]::WriteAllText($path, ($request | ConvertTo-Json -Depth 8), [Text.UTF8Encoding]::new($false))
    return $path
}

function Invoke-VolumeTest([string]$Name, [string]$Source, [bool]$Analyze, [hashtable]$Settings,
        [string]$ExpectedStatus, [switch]$SeparateDiagnostics) {
    $directory = Join-Path $volumeRoot $Name
    $external = if ($SeparateDiagnostics) { Join-Path $volumeRoot "$Name saved diagnostics" } else { '' }
    $path = New-VolumeRequest $directory $Source $Analyze $Settings $external
    $before = Get-ContentHash $Source
    $expectedExit = if ($ExpectedStatus -eq 'rejected') { 2 } else { 0 }
    $stats = Invoke-BundledApp "volume worker $Name" @('--_worker', $path) $expectedExit
    $result = Read-Json (Join-Path $directory 'result.json')
    $output = if ($external) { $external } else { Join-Path $directory 'volume' }
    $report = Read-Json (Join-Path $output 'report.json')
    if ($result.report.status -ne $ExpectedStatus -or $report.status -ne $ExpectedStatus) {
        throw "The $Name worker reported $($report.status), expected $ExpectedStatus."
    }
    if ((Get-ContentHash $Source) -ne $before -or $report.source.sha256 -ne $before) {
        throw "The $Name worker changed or misidentified the source STL."
    }
    $summary = Join-Path $output 'validation.txt'
    if (-not (Test-Path -LiteralPath $summary -PathType Leaf) -or
            [IO.File]::ReadAllText($summary) -notmatch "Outcome  $ExpectedStatus" -or
            $report.worker_elapsed_seconds -le 0 -or $report.worker_peak_working_set_bytes -le 0) {
        throw "The $Name worker did not persist a readable validation or resource report."
    }
    $step = Join-Path $directory 'result.step'
    if ($ExpectedStatus -eq 'accepted') {
        if (-not $report.accepted_step -or -not (Test-Path -LiteralPath $step -PathType Leaf) -or
                (Get-ContentHash (Join-Path $output $report.accepted_step)) -ne (Get-ContentHash $step)) {
            throw "The $Name publish candidate did not match the validated STEP artifact."
        }
    } elseif ($report.accepted_step -or (Test-Path -LiteralPath $step)) {
        throw "The $Name worker promoted a STEP without an accepted result."
    }
    foreach ($entry in $report.artifacts.PSObject.Properties) {
        $artifact = $entry.Value
        $file = Get-Item -LiteralPath (Join-Path $output $artifact.path)
        if ($file.Length -ne $artifact.bytes -or (Get-ContentHash $file.FullName) -ne $artifact.sha256) {
            throw "The $Name artifact $($artifact.path) did not match its checksum or size."
        }
    }
    return [pscustomobject]@{ report = $report; output = $output; stats = $stats; step = $step }
}

function Assert-ExactVolumeCase($Case, [int]$Faces, [double]$Volume, [int[]]$Genera, [int]$MoldSolids) {
    $report = $Case.report
    $stages = $report.stages
    $recovery = $stages.negative_and_refill
    $topology = $stages.comparison.topology
    $step = [IO.File]::ReadAllText($Case.step)
    if ($step -notmatch '^ISO-10303-21;' -or $step -notmatch 'END-ISO-10303-21;\s*$' -or
            [regex]::Matches($step, '\b(MANIFOLD_SOLID_BREP|BREP_WITH_VOIDS)\s*\(').Count -ne 1 -or
            [regex]::Matches($step, '\bADVANCED_FACE\s*\(').Count -ne $Faces -or
            $topology.faces -ne $Faces -or -not $topology.valid -or $topology.solids -ne 1 -or
            ($topology.shell_genera -join ',') -ne ($Genera -join ',') -or
            [Math]::Abs($topology.volume_mm3 - $Volume) -gt 0.0001 -or
            $stages.enclosure.minimum_clearance_mm -le 0 -or
            $recovery.negative.solids -ne $MoldSolids -or
            $recovery.positive.faces -ne $stages.source.input_triangles -or
            [Math]::Abs($recovery.negative_volume_balance_error_mm3) -gt 0.0001 -or
            $recovery.symmetric_difference_mm3 -gt 0.0001) {
        throw "Unexpected exact recovery geometry in $($Case.output)."
    }
    if (-not (Test-Path -LiteralPath (Join-Path $Case.output 'source-faceted.step')) -or
            -not (Test-Path -LiteralPath (Join-Path $Case.output 'negative-mold.step')) -or
            -not (Test-Path -LiteralPath (Join-Path $Case.output 'recovered.step'))) {
        throw "Missing exact recovery diagnostics in $($Case.output)."
    }
    foreach ($distance in @($stages.comparison.surface_distance_mm.source_to_output,
                           $stages.comparison.surface_distance_mm.output_to_source)) {
        if ($distance.sample_count -le 0 -or $distance.max_mm -lt 0 -or
                $distance.p95_mm -gt $distance.p99_mm -or $distance.p99_mm -gt $distance.max_mm) {
            throw "Missing or inconsistent bidirectional surface statistics in $($Case.output)."
        }
    }
}

function Assert-SampledVolumeCase($Case, [double]$Pitch, [string]$BoreState) {
    $sampled = $Case.report.stages.sampled_negative_and_refill
    $contour = $sampled.stages.contour
    $stl = Join-Path $Case.output 'diagnostic-contour.stl'
    $warnings = $Case.report.stages.analysis.warnings -join ' '
    if ($sampled.grid.pitch_mm -ne $Pitch -or -not $sampled.stages.recovered.matches_source_samples -or
            $sampled.stages.recovered.cell_volume_estimate_mm3 -le 0 -or
            $contour.physical_volume_mm3 -le 0 -or
            [Math]::Abs([Math]::Abs($contour.raw_signed_volume_mm3) - $contour.physical_volume_mm3) -gt 0.000001 -or
            $contour.winding_reversed -ne ($contour.raw_signed_volume_mm3 -lt 0) -or
            $sampled.test_points[0].source -ne 'outside' -or $sampled.test_points[0].recovered -ne $BoreState -or
            $sampled.test_points[0].contour -ne $BoreState -or
            -not (Test-Path -LiteralPath (Join-Path $Case.output 'volume-fields.npz')) -or
            -not (Test-Path -LiteralPath $stl) -or
            @(Get-ChildItem -LiteralPath $Case.output -Filter '*.step' -File).Count -or
            $warnings -notmatch 'Sampling may miss holes or walls') {
        throw "Unexpected sampled volume diagnostics in $($Case.output)."
    }
    $text = [IO.File]::ReadAllText($stl)
    if ($text -notmatch '^solid sampled-contour' -or $text -notmatch 'endsolid sampled-contour\s*$' -or
            [regex]::Matches($text, '(?m)^facet normal ').Count -ne $contour.triangles) {
        throw "The diagnostic contour does not match its reported triangle count in $($Case.output)."
    }
}

function Assert-VolumeWorkerCancellation([string]$Source) {
    $directory = Join-Path $volumeRoot 'cancelled'
    $path = New-VolumeRequest $directory $Source $false @{
        method = 'sdf'; pitch_mm = 0.035; margin_mm = 0.5; max_grid_points = 2000000
    }
    $progress = Join-Path $directory 'volume\report.json'
    $watch = [Diagnostics.Stopwatch]::StartNew()
    $before = Get-ContentHash $Source
    $app = Start-BundledApp @('--_worker', $path)
    $started = $false
    try {
        while (-not $app.WaitForExit(40) -and $watch.Elapsed.TotalSeconds -lt 40) {
            if (-not (Test-Path -LiteralPath $progress -PathType Leaf)) { continue }
            try { $state = Read-Json $progress }
            catch [IO.IOException] { continue }
            if ($state.last_stage -eq 'sampled_negative_and_refill' -and $state.status -eq 'running') {
                $started = $true
                break
            }
        }
    } finally {
        if (-not $app.HasExited) { $app.Kill(); $app.WaitForExit() }
        $app.Dispose()
    }
    if (-not $started -or (Test-Path -LiteralPath (Join-Path $directory 'result.step')) -or
            (Test-Path -LiteralPath (Join-Path $directory 'result.json')) -or
            (Get-ContentHash $Source) -ne $before) {
        throw 'Could not cancel an active sampled worker before publication.'
    }
    Write-Host 'PASS frozen volume worker terminated during active sampling without publishing or changing the STL'
    return [pscustomobject]@{ case = 'volume worker active cancellation'; elapsed_seconds = $watch.Elapsed.TotalSeconds }
}

function Assert-ComparisonWorkerCancellation([string]$Source) {
    $directory = Join-Path $volumeRoot 'comparison-cancelled'
    $path = New-VolumeRequest $directory $Source $false @{
        method = 'compare'; angle_deg = 0.06; distance_mm = 0.002
    }
    $progress = Join-Path $directory 'volume\report.json'
    $before = Get-ContentHash $Source
    $watch = [Diagnostics.Stopwatch]::StartNew()
    $app = Start-BundledApp @('--_worker', $path)
    $child = $null
    $caseName = $null
    try {
        while (-not $app.WaitForExit(30) -and $watch.Elapsed.TotalSeconds -lt 40) {
            if (-not (Test-Path -LiteralPath $progress -PathType Leaf)) { continue }
            try { $state = Read-Json $progress }
            catch [IO.IOException] { continue }
            if ($state.status -ne 'running' -or -not $state.PSObject.Properties['active_case'] -or
                    -not $state.active_case) { continue }
            $workerId = [int]$state.active_case.worker_process_id
            if ($workerId -le 0 -or $workerId -eq $app.Id) { continue }
            try { $child = [Diagnostics.Process]::GetProcessById($workerId) }
            catch [ArgumentException] { continue }
            if ($child.WaitForExit(0)) { $child.Dispose(); $child = $null; continue }
            $caseName = $state.active_case.name
            $app.Kill()
            if (-not $app.WaitForExit(5000) -or -not $child.WaitForExit(5000)) {
                throw 'Terminating comparison left its active case worker running.'
            }
            break
        }
        if (-not $caseName -or (Test-Path -LiteralPath (Join-Path $directory 'result.step')) -or
                (Test-Path -LiteralPath (Join-Path $directory 'result.json')) -or (Get-ContentHash $Source) -ne $before) {
            throw 'The comparison cancellation could not verify an active case or left unexpected output.'
        }
        $evidence = [pscustomobject]@{
            case = 'comparison worker and active child cancellation'
            active_case = $caseName
            coordinator_process_id = $app.Id
            worker_process_id = $child.Id
            elapsed_seconds = $watch.Elapsed.TotalSeconds
            source_sha256 = $before
        }
        $evidence | ConvertTo-Json | Set-Content -LiteralPath (Join-Path $directory 'cancellation-evidence.json') -Encoding UTF8
        Write-Host 'PASS comparison coordinator and active case worker both exited on cancellation'
        return $evidence
    } finally {
        if (-not $app.HasExited) { $app.Kill(); $app.WaitForExit() }
        if ($null -ne $child) {
            if (-not $child.HasExited) { $child.Kill(); $child.WaitForExit() }
            $child.Dispose()
        }
        $app.Dispose()
    }
}

function Test-VolumeWorkers([string]$Plate, [string]$Box, [string]$ArtifactsDirectory) {
    $volumeRoot = Join-Path $scratch 'volume smoke'
    $privateFixtures = Join-Path $volumeRoot 'fixtures'
    [void][IO.Directory]::CreateDirectory($privateFixtures)
    $twoHoles = Join-Path $privateFixtures 'two-through-holes.stl'
    $blind = Join-Path $privateFixtures 'blind-recess.stl'
    $sealed = Join-Path $privateFixtures 'sealed-void.stl'
    $small = Join-Path $privateFixtures 'small-bore.stl'
    New-CellStlFixture $twoHoles @(-5,-3,-2,2,3,5) @(-3,-1,1,3) @(-1,1) @('1,1,0','3,1,0')
    New-CellStlFixture $blind @(-3,-1,1,3) @(-3,-1,1,3) @(-3,-1,1,3) @('1,1,2')
    New-CellStlFixture $sealed @(-3,-1,1,3) @(-3,-1,1,3) @(-3,-1,1,3) @('1,1,1')
    New-CellStlFixture $small @(-6,-0.4,0.4,6) @(-4,-0.4,0.4,4) @(-2,2) @('1,1,0')

    $analysis = Invoke-VolumeTest 'plate-analyze' $Plate $true @{} 'analysis_complete'
    if ($analysis.report.stages.analysis.input_triangles -ne 520 -or
            $analysis.report.stages.analysis.estimated_working_set_bytes -le 0 -or
            $analysis.report.stages.enclosure.minimum_clearance_mm -le 0 -or
            @(Get-ChildItem -LiteralPath $analysis.output -File |
                Where-Object Extension -In @('.step','.stl','.npz')).Count) {
        throw 'Volume Analyze must report source bounds and estimated cost without exporting geometry.'
    }
    $analysis.stats

    $boreAndMaterial = @(@(0,0,0), @(12,0,0))
    $refill = Invoke-VolumeTest 'plate-refill' $Plate $false @{ probe = $boreAndMaterial } 'accepted'
    $merged = Invoke-VolumeTest 'plate-merged' $Plate $false @{ probe = $boreAndMaterial; surface = 'exact' } 'accepted' -SeparateDiagnostics
    Assert-ExactVolumeCase $refill 520 14364.0911100443 @(1) 1
    Assert-ExactVolumeCase $merged 132 14364.0911100443 @(1) 1
    if ((($merged.report.stages.negative_and_refill.probes | ForEach-Object negative) -join ',') -ne 'inside,outside' -or
            (($merged.report.stages.negative_and_refill.probes | ForEach-Object positive) -join ',') -ne 'outside,inside') {
        throw 'The plate bore must be mold material and remain open in the recovered positive.'
    }
    $refill.stats
    $merged.stats

    $threeProbes = @(@(-2.5,0,0), @(2.5,0,0), @(0,0,0))
    $double = Invoke-VolumeTest 'two-holes' $twoHoles $false @{ surface = 'exact'; probe = $threeProbes } 'accepted'
    Assert-ExactVolumeCase $double 14 112 @(2) 1
    if ((($double.report.stages.negative_and_refill.probes | ForEach-Object negative) -join ',') -ne 'inside,inside,outside' -or
            (($double.report.stages.negative_and_refill.probes | ForEach-Object positive) -join ',') -ne 'outside,outside,inside') {
        throw 'Both through-holes must be part of the exterior mold and remain open after refill.'
    }
    $double.stats

    $recess = Invoke-VolumeTest 'blind-recess' $blind $false @{
        surface = 'exact'; probe = @(@(0,0,2), @(0,0,0))
    } 'accepted'
    Assert-ExactVolumeCase $recess 11 208 @(0) 1
    if ((($recess.report.stages.negative_and_refill.probes | ForEach-Object negative) -join ',') -ne 'inside,outside' -or
            (($recess.report.stages.negative_and_refill.probes | ForEach-Object positive) -join ',') -ne 'outside,inside') {
        throw 'Blind recess material and the floor below did not retain their classifications.'
    }
    $recess.stats

    $cavity = Invoke-VolumeTest 'sealed-cavity' $sealed $false @{
        surface = 'exact'; probe = @(@(0,0,0), @(2,0,0))
    } 'accepted'
    Assert-ExactVolumeCase $cavity 12 208 @(0,0) 2
    if ((($cavity.report.stages.negative_and_refill.negative.components | ForEach-Object role |
            Sort-Object) -join ',') -ne 'exterior,sealed_void') {
        throw 'The mold must distinguish the sealed void from the exterior.'
    }
    $cavity.stats
    $cap = Invoke-VolumeTest 'face-cap' $Plate $false @{ max_faces = 20 } 'rejected'
    if ($cap.report.error -notmatch 'face cap|complexity') { throw 'Expected an exact face cap rejection.' }
    $cap.stats
    $budget = Invoke-VolumeTest 'memory-budget' $Box $false @{ memory_mib = 128 } 'rejected'
    if ($budget.report.error -notmatch 'memory budget before CAD construction') {
        throw 'The volume worker did not reject an undersized memory budget before CAD construction.'
    }
    $budget.stats

    if ($FullGuiWorkflow) {
        # One interior vertex is 0.001 mm above an otherwise planar top face.
        $noisy = Join-Path $privateFixtures 'noisy-near-plane.stl'
        New-StlFixture $noisy @(
            @(-10,-8.5,-3), @(10,-8.5,-3), @(10,8.5,-3), @(-10,8.5,-3),
            @(-10,-8.5,3), @(10,-8.5,3), @(10,8.5,3), @(-10,8.5,3), @(0,0,3.001)
        ) @(
            @(0,2,1), @(0,3,2), @(4,5,8), @(5,6,8), @(6,7,8), @(7,4,8),
            @(0,1,5), @(0,5,4), @(1,2,6), @(1,6,5), @(2,3,7), @(2,7,6), @(3,0,4), @(3,4,7)
        )
        $fit = Invoke-VolumeTest 'near-planar-movement' $noisy $false @{
            surface = 'approximate'; angle_deg = 0.06; distance_mm = 0.002
            probe = @(@(0,0,0), @(0,0,3.01))
        } 'accepted'
        Assert-ExactVolumeCase $fit 6 2040 @(0) 1
        $surface = $fit.report.stages.surface_processing
        if ($surface.approximate_planar_regions -lt 1 -or $surface.max_vertex_move_mm -lt 0.0009 -or
                $surface.max_vertex_move_mm -gt 0.002) {
            throw 'The near-planar fit did not move the interior vertex within its configured bound.'
        }
        $fit.stats
    }

    foreach ($method in @('occupancy','sdf')) {
        $probe = @(,@(0,0,0))
        $fine = Invoke-VolumeTest "$method-fine-bore" $small $false @{
            method = $method; pitch_mm = 0.5; probe = $probe
        } 'diagnostics_only'
        Assert-SampledVolumeCase $fine 0.5 'outside'
        $fine.stats
        $coarse = Invoke-VolumeTest "$method-coarse-bore" $small $false @{
            method = $method; pitch_mm = 1.0; probe = $probe
        } 'rejected'
        Assert-SampledVolumeCase $coarse 1.0 'inside'
        if (($coarse.report.rejection_reasons -join ' ') -notmatch 'topology|genus|classification') {
            throw 'The coarse field should report the loss of the narrow bore.'
        }
        $coarse.stats
    }

    $comparison = Invoke-VolumeTest 'comparison-box' $Box $false @{
        method = 'compare'; angle_deg = 0.06; distance_mm = 0.002
    } 'diagnostics_only'
    $matrix = Join-Path $comparison.output 'comparison.csv'
    if (-not (Test-Path -LiteralPath $matrix -PathType Leaf) -or
            @(Import-Csv -LiteralPath $matrix).Count -ne 6 -or
            @($comparison.report.comparison_cases).Count -ne 6) {
        throw 'The same-input comparison was missing one or more of the six methods.'
    }
    $expectedFaces = @{ direct = 6; 'exact-refill' = 12; 'exact-merge' = 6; 'near-planar-fit' = 6 }
    $csvRows = @(Import-Csv -LiteralPath $matrix)
    $caseWorkerIds = @()
    foreach ($row in $comparison.report.comparison_cases) {
        $info = Read-Json (Join-Path $comparison.output $row.report)
        if ($info.source.sha256 -ne $comparison.report.source.sha256) {
            throw "The comparison case $($row.case) did not use the same source."
        }
        if ($FullGuiWorkflow) {
            $csvRow = $csvRows | Where-Object case -EQ $row.case
            if ($row.worker_process_id -le 0 -or $row.worker_peak_working_set_bytes -le 0 -or
                    $row.elapsed_seconds -le 0 -or $info.worker_process_id -ne $row.worker_process_id -or
                    $info.worker_peak_working_set_bytes -ne $row.worker_peak_working_set_bytes -or
                    [int]$csvRow.worker_process_id -ne $row.worker_process_id -or
                    [long]$csvRow.worker_peak_working_set_bytes -ne $row.worker_peak_working_set_bytes) {
                throw "The comparison case $($row.case) lacks consistent per-worker runtime evidence."
            }
            $caseWorkerIds += $row.worker_process_id
        }
        if ($expectedFaces.ContainsKey($row.case)) {
            if ($row.status -ne 'accepted' -or $row.step_faces -ne $expectedFaces[$row.case] -or
                    -not $row.accepted_step -or
                    -not (Test-Path -LiteralPath (Join-Path $comparison.output $row.accepted_step) -PathType Leaf)) {
                throw "The comparison case $($row.case) did not retain its expected STEP result."
            }
        } elseif ($row.case -notin @('occupancy','signed-distance') -or
                $row.status -ne 'diagnostics_only' -or $row.accepted_step -or $row.contour_triangles -le 0) {
            throw "The comparison case $($row.case) did not report diagnostics only."
        }
    }
    if ($FullGuiWorkflow) {
        if (@($caseWorkerIds | Sort-Object -Unique).Count -ne 6) {
            throw 'Expected an isolated process for each of the six comparison cases.'
        }
        Write-Host 'PASS each comparison row reports a distinct worker and its own peak working set'
        Assert-ComparisonWorkerCancellation $Plate
    }
    $comparison.stats

    Assert-VolumeWorkerCancellation $Box
    Write-Host 'PASS exact volume, post-recovery merge, through-holes, blind recess, sealed cavity, and sampled topology checks'
    if ($ArtifactsDirectory) {
        $evidence = (New-Item -ItemType Directory -Force -Path $ArtifactsDirectory).FullName
        Copy-Item -LiteralPath $volumeRoot -Destination $evidence -Recurse -Force
    }
}

