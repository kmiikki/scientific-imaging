# Windows PowerShell 5.1 or PowerShell 7. All options are passed to argparse.
$ErrorActionPreference = 'Stop'
$previousPath = $env:Path
$previousPrefix = $env:CONDA_PREFIX
try {
    if ($env:OS -ne 'Windows_NT') { throw 'Use the Windows SPi launcher on Windows.' }
    $prefix = $env:SPI_SCIENCE_PREFIX
    if (!$prefix -and $env:CONDA_PREFIX -and ((Split-Path -Leaf $env:CONDA_PREFIX) -ieq 'science')) {
        $prefix = $env:CONDA_PREFIX
    }
    if (!$prefix -and $env:MAMBA_ROOT_PREFIX) {
        $prefix = Join-Path $env:MAMBA_ROOT_PREFIX 'envs\science'
    }
    if (!$prefix) {
        $choices = @((Join-Path $HOME 'micromamba\envs\science'))
        $registry = Join-Path $HOME '.conda\environments.txt'
        if (Test-Path -LiteralPath $registry -PathType Leaf) {
            $choices += @(Get-Content -LiteralPath $registry | Where-Object { $_ -and (Split-Path -Leaf $_) -ieq 'science' })
        }
        $choices = @($choices | Where-Object { Test-Path -LiteralPath (Join-Path $_ 'python.exe') -PathType Leaf } | Sort-Object -Unique)
        if ($choices.Count -ne 1) { throw 'Select the existing science environment using SPI_SCIENCE_PREFIX.' }
        $prefix = $choices[0]
    }
    $prefix = (Resolve-Path -LiteralPath $prefix).ProviderPath
    $python = Join-Path $prefix 'python.exe'
    if (!(Test-Path -LiteralPath $python -PathType Leaf) -or
        !(Test-Path -LiteralPath (Join-Path $prefix 'conda-meta\history') -PathType Leaf)) {
        throw "Existing Scientific Python conda environment required: $prefix"
    }
    $env:Path = "$prefix;$prefix\Library\bin;$prefix\Scripts;$previousPath"
    $env:CONDA_PREFIX = $prefix
    & $python -IB (Join-Path $PSScriptRoot 'spi_windows.py') @args
    $result = $LASTEXITCODE
} finally {
    $env:Path = $previousPath
    $env:CONDA_PREFIX = $previousPrefix
}
exit $result
