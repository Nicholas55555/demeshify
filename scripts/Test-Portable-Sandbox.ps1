# Extracts and tests the release in a fresh Windows Sandbox with networking disabled.
[CmdletBinding()]
param(
    [string]$ArchivePath = '',
    [string]$EvidenceRoot = '',
    [switch]$SkipVolume,
    [switch]$InteractiveGui,
    [switch]$FullGuiWorkflow
)
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$repo = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
if (-not $ArchivePath) {
    $name = 'Demeshify-Windows-x64-v0.6.1.zip'
    $ArchivePath = Join-Path $repo "release\$name"
}
if (-not $SkipVolume -and $ArchivePath -like '*Demeshify-Windows-x64-v0.6.1.zip') { $FullGuiWorkflow = $true }
if (-not $EvidenceRoot) { $EvidenceRoot = Join-Path $repo '.build\portable-sandbox' }
$archive = Get-Item -LiteralPath $ArchivePath
$job = Join-Path $EvidenceRoot ("{0}-{1}" -f (Get-Date -Format 'yyyyMMdd-HHmmss'),
    [Guid]::NewGuid().ToString('N').Substring(0, 6))
$inputFiles = (New-Item -ItemType Directory -Path (Join-Path $job 'inputs') -Force).FullName
$evidence = (New-Item -ItemType Directory -Path (Join-Path $job 'evidence') -Force).FullName
Copy-Item -LiteralPath (Join-Path $PSScriptRoot 'Test-Portable-Windows.ps1') -Destination $inputFiles
if (-not $SkipVolume) {
    Copy-Item -LiteralPath (Join-Path $PSScriptRoot 'Smoke-Volume.ps1') -Destination $inputFiles
}
Copy-Item -LiteralPath (Join-Path $repo 'examples\example_plate_with_hole.stl') -Destination $inputFiles
@{ archive = $archive.Name; interactive_gui = $InteractiveGui.IsPresent; skip_volume = $SkipVolume.IsPresent
   full_gui_workflow = [bool]$FullGuiWorkflow } |
    ConvertTo-Json | Set-Content -LiteralPath (Join-Path $inputFiles 'test.json') -Encoding UTF8

@'
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$inputFiles = 'C:\DemeshifySmokeInput'
$evidence = 'C:\DemeshifySmokeEvidence'
$extract = Join-Path $env:USERPROFILE 'Demeshify smoke test'
$smoke = Join-Path $inputFiles 'Test-Portable-Windows.ps1'
$sample = Join-Path $inputFiles 'example_plate_with_hole.stl'
$options = Get-Content -LiteralPath (Join-Path $inputFiles 'test.json') -Raw | ConvertFrom-Json
$archive = Join-Path 'C:\DemeshifySmokeArchive' $options.archive
Start-Transcript -LiteralPath (Join-Path $evidence 'sandbox-transcript.txt') | Out-Null
try {
    $os = Get-ItemProperty -LiteralPath 'HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion'
    $principal = [Security.Principal.WindowsPrincipal]::new(
        [Security.Principal.WindowsIdentity]::GetCurrent())
    $adapters = @([Net.NetworkInformation.NetworkInterface]::GetAllNetworkInterfaces() |
        Where-Object NetworkInterfaceType -NE 'Loopback')
    $defaultRoutes = @($adapters | ForEach-Object { $_.GetIPProperties().GatewayAddresses })
    $toolNames = @('python.exe', 'python3.exe', 'py.exe', 'pip.exe', 'micromamba.exe',
        'mamba.exe', 'conda.exe', 'conda.bat')
    $tools = @(Get-Command -Name $toolNames -CommandType Application -ErrorAction SilentlyContinue |
        Where-Object Source -NotLike '*\Microsoft\WindowsApps\*' | Select-Object Name, Source)
    $environment = [ordered]@{
        edition = $os.EditionID
        version = $os.DisplayVersion
        build = "$($os.CurrentBuildNumber).$($os.UBR)"
        architecture = $env:PROCESSOR_ARCHITECTURE
        default_routes = $defaultRoutes.Count
        net_adapters = @($adapters | Select-Object Name, OperationalStatus, NetworkInterfaceType)
        host_python_or_package_manager = $tools
        sandbox_logon_elevated = $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
        archive_sha256 = (Get-FileHash -LiteralPath $archive).Hash
    }
    $environment | ConvertTo-Json -Depth 4 |
        Set-Content -LiteralPath (Join-Path $evidence 'sandbox-environment.json') -Encoding UTF8
    if ($defaultRoutes.Count -or @($adapters | Where-Object OperationalStatus -EQ 'Up').Count) {
        throw 'The Sandbox has an active network adapter or a default network route.'
    }
    if ($tools.Count) { throw 'The Sandbox has a non-alias Python interpreter or package manager.' }
    & $smoke -ArchivePath $archive -PlatePath $sample -ArtifactsDirectory $evidence `
        -SkipVolume:$options.skip_volume -FullGuiWorkflow:$options.full_gui_workflow
    if ($options.interactive_gui) {
        [void][IO.Directory]::CreateDirectory($extract)
        & "$env:SystemRoot\System32\tar.exe" -xf $archive -C $extract
        if ($LASTEXITCODE -ne 0) { throw 'Could not extract the ZIP for interactive testing.' }
        $app = Join-Path $extract 'Demeshify.exe'
        if (-not (Test-Path -LiteralPath $app -PathType Leaf)) {
            $app = Join-Path $extract 'Demeshify\Demeshify.exe'
        }
        $desktop = [Environment]::GetFolderPath('DesktopDirectory')
        $plate = Join-Path $desktop 'plate with circular hole.stl'
        Copy-Item -LiteralPath $sample -Destination $plate
        $instructions = @(
            "Browse STL to $plate"
            "Save output to $evidence\GUI plate.step."
        )
        if ($options.skip_volume) {
            $instructions += "Select Near-exact and run Analyze STL. Expect 520 triangles and 132 predicted STEP faces."
        } else {
            $instructions += @(
                'Select Volume first and confirm millimeters.'
                'Select exact solid and exact coplanar merge.'
                'Run Analyze STL, then Build STEP. Expect 132 faces and an open bore.'
                'Open the diagnostics folder to inspect the negative mold, recovered solid and report.'
            )
        }
        $instructions | Set-Content -LiteralPath (Join-Path $evidence 'gui-instructions.txt') -Encoding UTF8
        Start-Process -FilePath $app -WorkingDirectory $desktop
    }
    'PASSED' | Set-Content -LiteralPath (Join-Path $evidence 'sandbox-result.txt') -Encoding UTF8
} catch {
    "FAILED - $_" | Set-Content -LiteralPath (Join-Path $evidence 'sandbox-result.txt') -Encoding UTF8
    throw
} finally {
    Stop-Transcript | Out-Null
}
'@ | Set-Content -LiteralPath (Join-Path $inputFiles 'Start-SandboxTest.ps1') -Encoding UTF8

$archiveFolder = [Security.SecurityElement]::Escape($archive.DirectoryName)
$inputFolder = [Security.SecurityElement]::Escape($inputFiles)
$evidenceFolder = [Security.SecurityElement]::Escape($evidence)
$config = Join-Path $job 'Demeshify-Offline.wsb'
@"
<Configuration>
  <Networking>Disable</Networking>
  <vGPU>Disable</vGPU>
  <AudioInput>Disable</AudioInput>
  <ClipboardRedirection>Disable</ClipboardRedirection>
  <MappedFolders>
    <MappedFolder>
      <HostFolder>$archiveFolder</HostFolder>
      <SandboxFolder>C:\DemeshifySmokeArchive</SandboxFolder>
      <ReadOnly>true</ReadOnly>
    </MappedFolder>
    <MappedFolder>
      <HostFolder>$inputFolder</HostFolder>
      <SandboxFolder>C:\DemeshifySmokeInput</SandboxFolder>
      <ReadOnly>true</ReadOnly>
    </MappedFolder>
    <MappedFolder>
      <HostFolder>$evidenceFolder</HostFolder>
      <SandboxFolder>C:\DemeshifySmokeEvidence</SandboxFolder>
      <ReadOnly>false</ReadOnly>
    </MappedFolder>
  </MappedFolders>
  <LogonCommand>
    <Command>powershell.exe -NoProfile -ExecutionPolicy Bypass -File C:\DemeshifySmokeInput\Start-SandboxTest.ps1</Command>
  </LogonCommand>
</Configuration>
"@ | Set-Content -LiteralPath $config -Encoding UTF8
if ($InteractiveGui) {
    Start-Process -FilePath $config
} else {
    Start-Process -FilePath $config -WindowStyle Hidden
}
Write-Host "Windows Sandbox started with networking disabled. Evidence path: $evidence"
