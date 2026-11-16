# No installs, elevation, ExecutionPolicy change, driver or registry changes.
[CmdletBinding()]
param(
    [string]$OutputDir = (Join-Path (Get-Location) 'windows-le-tests'),
    [ValidateRange(10,30)][int]$Duration = 10,
    [string]$Python = '',
    [string]$FFmpeg = 'ffmpeg',
    [string]$FFprobe = 'ffprobe',
    [string]$InstanceId = '',
    [int]$Width = 0,
    [int]$Height = 0,
    [string]$Fourcc = '',
    [string]$Fps = '',
    [string]$Roi = '',
    [ValidateRange(64,3840)][int]$PreviewWidth = 640,
    [double]$PreviewFps = 10,
    [string[]]$Skip = @(),
    [switch]$PreflightOnly,
    [switch]$IncludeVideos
)
$ErrorActionPreference = 'Stop'
try {
    if (-not $Python) {
        $command = Get-Command python -ErrorAction SilentlyContinue
        if ($command) { $Python = $command.Source }
        else {
            $launcher = Get-Command py -ErrorAction SilentlyContinue
            if (-not $launcher) { throw 'Python not found. Supply -Python with your existing interpreter path.' }
            $Python = (& $launcher.Source -3 -c 'import sys; print(sys.executable)').Trim()
        }
    }
    & $Python --version
    if ($LASTEXITCODE -ne 0) { throw 'Python interpreter could not start.' }
    foreach ($tool in @($FFmpeg,$FFprobe)) {
        if (-not (Get-Command $tool -ErrorAction SilentlyContinue)) {
            Write-Warning "$tool not found. Python preflight will report BLOCKED; nothing will be installed."
        }
    }
    $script = Join-Path $PSScriptRoot 'windows_le_smoke.py'
    $arguments = @($script,'--output-dir',$OutputDir,'--duration',"$Duration",'--ffmpeg',$FFmpeg,'--ffprobe',$FFprobe,
        '--preview-width',"$PreviewWidth",'--preview-fps',"$PreviewFps")
    if ($InstanceId) { $arguments += @('--instance-id',$InstanceId) }
    if ($Width) { $arguments += @('--width',"$Width") }
    if ($Height) { $arguments += @('--height',"$Height") }
    if ($Fourcc) { $arguments += @('--fourcc',$Fourcc) }
    if ($Fps) { $arguments += @('--fps',$Fps) }
    if ($Roi) { $arguments += @('--roi',$Roi) }
    if ($PreflightOnly) { $arguments += '--preflight-only' }
    if ($IncludeVideos) { $arguments += '--include-videos' }
    if ($Skip.Count) { $arguments += '--skip'; $arguments += $Skip }
    & $Python @arguments
    exit $LASTEXITCODE
} catch {
    Write-Error $_
    Write-Host 'No system settings were changed. If scripts are blocked, use the documented direct Python command.'
    exit 1
}
